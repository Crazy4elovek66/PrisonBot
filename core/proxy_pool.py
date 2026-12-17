"""Гибридный пул прокси (ProxyPool) для разгрузки прямого IP от фоновых запросов."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import random
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import settings
from core.database import get_engine, get_session
from core.models import GlobalSetting

logger = logging.getLogger(__name__)

PROXY_POOL_SETTING_KEY = "proxy_pool_config"
_HTTP_PROXY_LINE_RE = re.compile(r"^http://([A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?):(\d{1,5})$", re.IGNORECASE)
_BAD_PROXY_STATUSES = {407, 502, 503, 504}
_QUARANTINE_MAXSIZE = 1000


@dataclass
class ProxyEntry:
    proxy_url: str
    country: str = ""
    latency_ms: float = 0.0
    ok_count: int = 0
    fail_count: int = 0
    last_checked_at: Optional[str] = None
    last_ok_mono: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proxy": self.proxy_url,
            "country": self.country,
            "latency_ms": round(self.latency_ms, 1),
            "ok_count": self.ok_count,
            "fail_count": self.fail_count,
            "last_checked_at": self.last_checked_at,
        }


def parse_proxy_lines(raw_text: str, *, country: str = "") -> List[Tuple[str, str]]:
    """Парсит список прокси формата http://host:port, отбрасывая socks4/socks5 и невалидные строки."""
    results: List[Tuple[str, str]] = []
    seen: set[str] = set()
    for raw_line in str(raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = _HTTP_PROXY_LINE_RE.match(line)
        if not m:
            continue
        host, port_s = m.group(1), m.group(2)
        try:
            port = int(port_s)
        except ValueError:
            continue
        if port < 1 or port > 65535:
            continue
        if ".." in host:
            continue
        norm_url = f"http://{host.lower()}:{port}"
        if norm_url not in seen:
            seen.add(norm_url)
            results.append((norm_url, str(country or "").upper()))
    return results


class ProxyPoolManager:
    """Управляет жизненным циклом, проверкой живости, карантином и выбором прокси из ProxyPool."""

    def __init__(self) -> None:
        self._lifecycle_lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self.checker_enabled: bool = False
        self.redirect_enabled: bool = False
        self._stop_event: Optional[asyncio.Event] = None
        self._checker_task: Optional[asyncio.Task] = None
        self._active_proxies: Dict[str, ProxyEntry] = {}
        self._quarantine: Dict[str, float] = {}
        self._rr_index: int = 0
        self.routed_requests_total: int = 0
        self.fallback_to_direct_total: int = 0
        self.proxy_429_total: int = 0
        self.last_check_at: Optional[str] = None
        self.last_check_duration_ms: float = 0.0
        self.last_check_mono: float = 0.0
        self._custom_probe_fn: Optional[Callable[[str, str], Awaitable[Optional[float]]]] = None
        self._custom_fetch_fn: Optional[Callable[[], Awaitable[List[Tuple[str, str]]]]] = None

    def _cleanup_quarantine(self, now_mono: Optional[float] = None) -> None:
        now = float(now_mono) if now_mono is not None else time.monotonic()
        expired = [k for k, exp in self._quarantine.items() if exp <= now]
        for k in expired:
            self._quarantine.pop(k, None)

    def _is_quarantined(self, proxy_url: str, now_mono: Optional[float] = None) -> bool:
        now = float(now_mono) if now_mono is not None else time.monotonic()
        exp = self._quarantine.get(proxy_url)
        if exp is None:
            return False
        if exp <= now:
            self._quarantine.pop(proxy_url, None)
            return False
        return True

    def _put_quarantine(self, proxy_url: str) -> None:
        now = time.monotonic()
        self._cleanup_quarantine(now)
        if len(self._quarantine) >= _QUARANTINE_MAXSIZE and proxy_url not in self._quarantine:
            oldest = min(self._quarantine.items(), key=lambda kv: kv[1])[0]
            self._quarantine.pop(oldest, None)
        q_sec = max(5.0, float(getattr(settings, "PROXY_POOL_QUARANTINE_SEC", 1800.0) or 1800.0))
        self._quarantine[proxy_url] = now + q_sec

    async def _evict_transport(self, proxy_url: str) -> None:
        try:
            from client.proxy_coordinator import evict_proxy
            await evict_proxy(proxy_url)
        except Exception as exc:
            logger.debug("ProxyPool evict_proxy(%s) skipped: %s", proxy_url, exc)

    async def load_from_db(self, engine: Optional[AsyncEngine] = None) -> Dict[str, Any]:
        """Загружает сохраненное состояние тумблеров из GlobalSetting и применяет его."""
        eng = engine or get_engine()
        checker = False
        redirect = False
        try:
            async with get_session(eng) as session:
                row = (
                    await session.execute(
                        select(GlobalSetting).where(GlobalSetting.key == PROXY_POOL_SETTING_KEY)
                    )
                ).scalar_one_or_none()
                if row and row.value_json:
                    data = json.loads(row.value_json)
                    if isinstance(data, dict):
                        checker = bool(data.get("checker_enabled", False))
                        redirect = bool(data.get("redirect_enabled", False)) if checker else False
        except Exception as exc:
            logger.warning("ProxyPool load_from_db failed (defaulting to OFF): %s", exc)
            checker = False
            redirect = False
        return await self.configure(checker_enabled=checker, redirect_enabled=redirect)

    async def save_to_db(self, engine: Optional[AsyncEngine] = None) -> None:
        """Сохраняет текущее состояние тумблеров ProxyPool в GlobalSetting."""
        eng = engine or get_engine()
        payload = json.dumps(
            {
                "checker_enabled": bool(self.checker_enabled),
                "redirect_enabled": bool(self.redirect_enabled),
            },
            ensure_ascii=False,
        )
        async with get_session(eng) as session:
            row = (
                await session.execute(
                    select(GlobalSetting).where(GlobalSetting.key == PROXY_POOL_SETTING_KEY)
                )
            ).scalar_one_or_none()
            if row is None:
                row = GlobalSetting(
                    key=PROXY_POOL_SETTING_KEY,
                    value_json=payload,
                    updated_at=datetime.utcnow(),
                )
                session.add(row)
            else:
                row.value_json = payload
                row.updated_at = datetime.utcnow()
            await session.commit()

    async def configure(self, *, checker_enabled: bool, redirect_enabled: bool) -> Dict[str, Any]:
        """Атомарно переключает тумблеры с инвариантом redirect -> checker и обратимым start/stop циклом."""
        chk = bool(checker_enabled)
        red = bool(redirect_enabled)
        if red and not chk:
            raise ValueError("Нельзя включить редирект при выключенной проверке прокси")

        async with self._lifecycle_lock:
            was_checker = self.checker_enabled
            if chk and not was_checker:
                self.checker_enabled = True
                self.redirect_enabled = red
                self._stop_event = asyncio.Event()
                self._checker_task = asyncio.create_task(self._checker_loop(), name="proxy_pool_checker")
            elif chk and was_checker:
                self.redirect_enabled = red
                if self._checker_task is None or self._checker_task.done():
                    self._stop_event = asyncio.Event()
                    self._checker_task = asyncio.create_task(self._checker_loop(), name="proxy_pool_checker")
            else:
                self.redirect_enabled = False
                self.checker_enabled = False
                if self._stop_event is not None:
                    self._stop_event.set()
                task = self._checker_task
                self._checker_task = None
                self._stop_event = None
                if task is not None and not task.done():
                    task.cancel()
                    try:
                        await asyncio.wait_for(task, timeout=3.0)
                    except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                        pass
                active_urls = list(self._active_proxies.keys())
                self._active_proxies.clear()
                self._quarantine.clear()
                for p_url in active_urls:
                    await self._evict_transport(p_url)
        return self.get_status()

    async def stop_checker(self) -> None:
        """Штатная остановка чекера и выгрузка всех динамических транспортов."""
        await self.configure(checker_enabled=False, redirect_enabled=False)

    async def _checker_loop(self) -> None:
        stop_ev = self._stop_event
        try:
            while self.checker_enabled and stop_ev is not None and not stop_ev.is_set():
                try:
                    await self.run_check_cycle()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("ProxyPool check cycle error: %s", exc)

                if not self.checker_enabled or stop_ev.is_set():
                    break
                interval = max(5.0, float(getattr(settings, "PROXY_POOL_CHECK_INTERVAL_SEC", 180.0) or 180.0))
                try:
                    await asyncio.wait_for(stop_ev.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            return

    async def _fetch_candidates(self) -> List[Tuple[str, str]]:
        if self._custom_fetch_fn is not None:
            raw_list = await self._custom_fetch_fn()
            candidates: List[Tuple[str, str]] = []
            seen: set[str] = set()
            for p_url, cc in raw_list:
                if p_url not in seen and not self._is_quarantined(p_url):
                    seen.add(p_url)
                    candidates.append((p_url, cc))
            return candidates

        countries = tuple(getattr(settings, "PROXY_POOL_COUNTRIES", ("DE", "NL", "FI")) or ("DE", "NL", "FI"))
        custom_sources = tuple(getattr(settings, "PROXY_POOL_SOURCES", ()) or ())
        sample_limit = max(1, int(getattr(settings, "PROXY_POOL_CANDIDATE_SAMPLE", 40) or 40))

        collected: List[Tuple[str, str]] = []
        seen_urls: set[str] = set()

        async with httpx.AsyncClient(verify=True, timeout=httpx.Timeout(6.0)) as client:
            for src_url in custom_sources:
                try:
                    resp = await client.get(str(src_url))
                    if resp.status_code == 200:
                        for p_url, cc in parse_proxy_lines(resp.text):
                            if p_url not in seen_urls and not self._is_quarantined(p_url):
                                seen_urls.add(p_url)
                                collected.append((p_url, cc))
                except Exception:
                    continue

            for cc in countries:
                cc_up = str(cc).strip().upper()
                if not cc_up:
                    continue
                urls = (
                    f"https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/countries/{cc_up}/data.txt",
                    f"https://cdn.jsdelivr.net/gh/proxifly/free-proxy-list@main/proxies/countries/{cc_up}/data.txt",
                )
                for u in urls:
                    try:
                        resp = await client.get(u)
                        if resp.status_code == 200 and resp.text:
                            for p_url, parsed_cc in parse_proxy_lines(resp.text, country=cc_up):
                                if p_url not in seen_urls and not self._is_quarantined(p_url):
                                    seen_urls.add(p_url)
                                    collected.append((p_url, parsed_cc))
                            break
                    except Exception:
                        continue

        random.shuffle(collected)
        return collected[:sample_limit]

    async def _probe_candidate(self, proxy_url: str, probe_url: str) -> Optional[float]:
        if self._custom_probe_fn is not None:
            return await self._custom_probe_fn(proxy_url, probe_url)

        max_lat = float(getattr(settings, "PROXY_POOL_MAX_LATENCY_MS", 800) or 800)
        try:
            async with httpx.AsyncClient(
                proxy=proxy_url,
                verify=True,
                timeout=httpx.Timeout(1.5, connect=1.5),
            ) as client:
                t0 = time.perf_counter()
                resp = await client.head(probe_url)
                if resp.status_code == 405:
                    resp = await client.get(probe_url)
                lat_ms = (time.perf_counter() - t0) * 1000.0
                if resp.status_code in _BAD_PROXY_STATUSES or lat_ms > max_lat:
                    return None
                return lat_ms
        except Exception:
            return None

    async def run_check_cycle(self) -> Dict[str, Any]:
        """Выполняет один цикл проверки существующих и новых кандидатов с ранней остановкой."""
        if not self.checker_enabled:
            return self.get_status()

        async with self._refresh_lock:
            if not self.checker_enabled:
                return self.get_status()
            t0 = time.perf_counter()
            self._cleanup_quarantine()
            target_size = max(1, int(getattr(settings, "PROXY_POOL_TARGET_SIZE", 8) or 8))
            concurrency = max(1, int(getattr(settings, "PROXY_POOL_CHECK_CONCURRENCY", 8) or 8))
            max_lat = float(getattr(settings, "PROXY_POOL_MAX_LATENCY_MS", 800) or 800)
            base_url = str(getattr(settings, "API_BASE_URL", "https://oldprison-prod.luckygem.online") or "").rstrip("/")
            probe_url = f"{base_url}/"
            sem = asyncio.Semaphore(concurrency)
            now_iso = datetime.now(timezone.utc).isoformat()

            async def _bounded_probe(p_url: str) -> Optional[float]:
                async with sem:
                    if not self.checker_enabled:
                        return None
                    return await self._probe_candidate(p_url, probe_url)

            # 1) Перепроверяем текущие активные прокси
            existing_urls = list(self._active_proxies.keys())
            if existing_urls:
                lat_results = await asyncio.gather(
                    *[_bounded_probe(u) for u in existing_urls],
                    return_exceptions=True,
                )
                for p_url, lat in zip(existing_urls, lat_results):
                    if isinstance(lat, (int, float)) and 0.0 < float(lat) <= max_lat:
                        ent = self._active_proxies.get(p_url)
                        if ent is not None:
                            ent.latency_ms = float(lat)
                            ent.last_checked_at = now_iso
                            ent.last_ok_mono = time.monotonic()
                    else:
                        self._active_proxies.pop(p_url, None)
                        self._put_quarantine(p_url)
                        await self._evict_transport(p_url)

            # 2) Добираем недостающие слоты с ранней остановкой при достижении target_size
            if self.checker_enabled and len(self._active_proxies) < target_size:
                candidates = await self._fetch_candidates()
                pending_tasks: List[asyncio.Task] = []

                async def _probe_pair(p_url: str, cc: str) -> Tuple[str, str, Optional[float]]:
                    if p_url in self._active_proxies:
                        return p_url, cc, None
                    lat = await _bounded_probe(p_url)
                    return p_url, cc, lat

                for p_url, cc in candidates:
                    if p_url not in self._active_proxies:
                        pending_tasks.append(asyncio.create_task(_probe_pair(p_url, cc)))

                try:
                    for fut in asyncio.as_completed(pending_tasks):
                        if not self.checker_enabled:
                            break
                        try:
                            p_url, cc, lat = await fut
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            continue
                        if isinstance(lat, (int, float)) and 0.0 < float(lat) <= max_lat:
                            if len(self._active_proxies) < target_size:
                                self._active_proxies[p_url] = ProxyEntry(
                                    proxy_url=p_url,
                                    country=cc,
                                    latency_ms=float(lat),
                                    last_checked_at=now_iso,
                                    last_ok_mono=time.monotonic(),
                                )
                            if len(self._active_proxies) >= target_size:
                                break
                        else:
                            self._put_quarantine(p_url)
                finally:
                    for t in pending_tasks:
                        if not t.done():
                            t.cancel()
                    if pending_tasks:
                        await asyncio.gather(*pending_tasks, return_exceptions=True)

            self.last_check_at = now_iso
            self.last_check_mono = time.monotonic()
            self.last_check_duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return self.get_status()

    def is_redirect_active(self) -> bool:
        return bool(self.checker_enabled and self.redirect_enabled and len(self._active_proxies) > 0)

    def acquire_proxy(self) -> Optional[str]:
        if not self.is_redirect_active():
            return None
        entries = sorted(self._active_proxies.values(), key=lambda e: (e.latency_ms, e.fail_count))
        if not entries:
            return None
        top_n = entries[: min(len(entries), 4)]
        chosen = top_n[self._rr_index % len(top_n)]
        self._rr_index = (self._rr_index + 1) % 1_000_000
        self.routed_requests_total += 1
        return chosen.proxy_url

    def report_success(self, proxy_url: str, latency_ms: Optional[float] = None) -> None:
        ent = self._active_proxies.get(proxy_url)
        if ent is None:
            return
        ent.ok_count += 1
        ent.last_ok_mono = time.monotonic()
        if latency_ms is not None and latency_ms > 0:
            ent.latency_ms = round((ent.latency_ms * 0.7) + (float(latency_ms) * 0.3), 1) if ent.latency_ms > 0 else round(float(latency_ms), 1)

    async def report_failure(self, proxy_url: str, reason: str = "") -> None:
        ent = self._active_proxies.pop(proxy_url, None)
        if ent is not None:
            ent.fail_count += 1
        if "429" in str(reason):
            self.proxy_429_total += 1
        self._put_quarantine(proxy_url)
        await self._evict_transport(proxy_url)

    def record_direct_fallback(self) -> None:
        self.fallback_to_direct_total += 1

    def get_status(self) -> Dict[str, Any]:
        self._cleanup_quarantine()
        target_size = max(1, int(getattr(settings, "PROXY_POOL_TARGET_SIZE", 8) or 8))
        interval = max(5.0, float(getattr(settings, "PROXY_POOL_CHECK_INTERVAL_SEC", 180.0) or 180.0))
        active_list = sorted(self._active_proxies.values(), key=lambda e: e.latency_ms)
        active_cnt = len(active_list)
        if not self.checker_enabled:
            state = "off"
        elif self.redirect_enabled and active_cnt > 0:
            state = "active"
        elif active_cnt > 0:
            state = "ready"
        else:
            state = "warming"

        avg_lat = round(sum(e.latency_ms for e in active_list) / active_cnt, 1) if active_cnt > 0 else 0.0
        next_in = 0.0
        if self.checker_enabled and self.last_check_mono > 0.0:
            next_in = round(max(0.0, interval - (time.monotonic() - self.last_check_mono)), 1)

        return {
            "checker_enabled": bool(self.checker_enabled),
            "redirect_enabled": bool(self.redirect_enabled),
            "state": state,
            "active_count": active_cnt,
            "target_size": target_size,
            "quarantined_count": len(self._quarantine),
            "avg_latency_ms": avg_lat,
            "last_check_at": self.last_check_at,
            "last_check_duration_ms": self.last_check_duration_ms,
            "next_check_in_sec": next_in,
            "routed_requests_total": self.routed_requests_total,
            "fallback_to_direct_total": self.fallback_to_direct_total,
            "proxy_429_total": self.proxy_429_total,
            "countries": list(getattr(settings, "PROXY_POOL_COUNTRIES", ("DE", "NL", "FI")) or ()),
            "proxies": [e.to_dict() for e in active_list],
        }


proxy_pool_manager = ProxyPoolManager()
