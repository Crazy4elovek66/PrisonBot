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
import urllib.parse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import settings
from core.database import get_engine, get_session
from core.models import GlobalSetting

logger = logging.getLogger(__name__)

PROXY_POOL_SETTING_KEY = "proxy_pool_config"
PROXY_POOL_STATE_KEY = "proxy_pool_state"
_PROXY_LINE_RE = re.compile(
    r"^(http|socks5)://([A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?):(\d{1,5})$",
    re.IGNORECASE,
)
_BARE_HOST_PORT_RE = re.compile(
    r"^([A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?):(\d{1,5})(?::([A-Za-z]{2}))?$",
    re.IGNORECASE,
)
_BAD_PROXY_STATUSES = {407, 502, 503, 504}
_QUARANTINE_MAXSIZE = 1000


@dataclass
class ProxyEntry:
    proxy_url: str
    country: str = ""
    protocol: str = "http"
    latency_ms: float = 0.0
    ok_count: int = 0
    fail_count: int = 0
    last_checked_at: Optional[str] = None
    last_ok_ts: float = 0.0
    degraded_streak: int = 0
    runtime_fail_streak: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proxy": self.proxy_url,
            "country": self.country,
            "protocol": self.protocol,
            "latency_ms": round(self.latency_ms, 1),
            "ok_count": self.ok_count,
            "fail_count": self.fail_count,
            "last_checked_at": self.last_checked_at,
            "last_ok_ts": self.last_ok_ts,
        }


def parse_proxy_lines(
    raw_text: str,
    *,
    country: str = "",
    default_scheme: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Парсит строки http://host:port, socks5://host:port, host:port и host:port:CC, отбрасывая socks4 и невалидные."""
    results: List[Tuple[str, str]] = []
    seen: set[str] = set()
    eff_default_scheme = str(default_scheme or "").strip().lower()
    if eff_default_scheme not in ("http", "socks5"):
        eff_default_scheme = ""

    for raw_line in str(raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "@" in line:
            continue

        line_country = str(country or "").strip().upper()
        m = _PROXY_LINE_RE.match(line)
        if m:
            scheme, host, port_s = m.group(1).lower(), m.group(2), m.group(3)
        elif eff_default_scheme:
            bm = _BARE_HOST_PORT_RE.match(line)
            if not bm:
                continue
            scheme = eff_default_scheme
            host, port_s = bm.group(1), bm.group(2)
            if bm.group(3):
                line_country = bm.group(3).upper()
        else:
            continue

        try:
            port = int(port_s)
        except ValueError:
            continue
        if port < 1 or port > 65535 or ".." in host:
            continue
        norm_url = f"{scheme}://{host.lower()}:{port}"
        if norm_url not in seen:
            seen.add(norm_url)
            results.append((norm_url, line_country))
    return results


def _raw_github_to_jsdelivr(url: str) -> Optional[str]:
    prefix = "https://raw.githubusercontent.com/"
    raw = str(url or "").strip()
    if not raw.startswith(prefix):
        return None
    parts = raw[len(prefix):].split("/", 3)
    if len(parts) < 4:
        return None
    owner, repo, branch, path = parts
    return f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}"


def _extract_proxy_host(proxy_url: str) -> str:
    try:
        return str(urllib.parse.urlsplit(str(proxy_url or "").strip()).hostname or "").lower()
    except Exception:
        return ""


def _interleave_protocols(items: List[Tuple[str, str]], limit: int) -> List[Tuple[str, str]]:
    socks5_items = [x for x in items if x[0].startswith("socks5://")]
    http_items = [x for x in items if not x[0].startswith("socks5://")]
    random.shuffle(socks5_items)
    random.shuffle(http_items)
    out: List[Tuple[str, str]] = []
    idx = 0
    while len(out) < limit and (idx < len(socks5_items) or idx < len(http_items)):
        if idx < len(socks5_items) and len(out) < limit:
            out.append(socks5_items[idx])
        if idx < len(http_items) and len(out) < limit:
            out.append(http_items[idx])
        idx += 1
    return out


class ProxyPoolManager:
    """Управляет жизненным циклом, персистентностью, двухэтапным чекером, карантином и выбором прокси."""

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
        self.last_cycle_stats: Dict[str, Any] = {
            "sources_total": 0,
            "sampled": 0,
            "tcp_ok": 0,
            "https_ok": 0,
            "rechecked_ok": 0,
            "rechecked_total": 0,
            "duration_ms": 0.0,
        }
        self._source_cache_ts: float = 0.0
        self._source_cache_items: List[Tuple[str, str]] = []
        self._source_priority_urls: set[str] = set()
        self._custom_probe_fn: Optional[Callable[[str, str], Awaitable[Optional[float]]]] = None
        self._custom_tcp_probe_fn: Optional[Callable[[str], Awaitable[Optional[float]]]] = None
        self._custom_fetch_fn: Optional[Callable[[], Awaitable[List[Tuple[str, str]]]]] = None
        self._bg_tasks: set[asyncio.Task] = set()

    def _cleanup_quarantine(self, now_ts: Optional[float] = None) -> None:
        now = float(now_ts) if now_ts is not None else time.time()
        expired = [k for k, exp in self._quarantine.items() if exp <= now]
        for k in expired:
            self._quarantine.pop(k, None)

    def _is_quarantined(self, proxy_url: str, now_ts: Optional[float] = None) -> bool:
        now = float(now_ts) if now_ts is not None else time.time()
        exp = self._quarantine.get(proxy_url)
        if exp is None:
            return False
        if exp <= now:
            self._quarantine.pop(proxy_url, None)
            return False
        return True

    def _soft_quarantine_ttl(self) -> float:
        return max(5.0, float(getattr(settings, "PROXY_POOL_SOFT_QUARANTINE_SEC", 240.0) or 240.0))

    def _put_quarantine(self, proxy_url: str, *, ttl_sec: Optional[float] = None) -> None:
        now = time.time()
        self._cleanup_quarantine(now)
        if len(self._quarantine) >= _QUARANTINE_MAXSIZE and proxy_url not in self._quarantine:
            oldest = min(self._quarantine.items(), key=lambda kv: kv[1])[0]
            self._quarantine.pop(oldest, None)
        if ttl_sec is not None:
            q_sec = max(5.0, float(ttl_sec))
        else:
            q_sec = max(5.0, float(getattr(settings, "PROXY_POOL_QUARANTINE_SEC", 1800.0) or 1800.0))
        self._quarantine[proxy_url] = now + q_sec

    def _find_active_by_host(self, host: str) -> Optional[Tuple[str, ProxyEntry]]:
        if not host:
            return None
        for url, ent in self._active_proxies.items():
            if _extract_proxy_host(url) == host:
                return url, ent
        return None

    async def _evict_transport(self, proxy_url: str) -> None:
        try:
            from client.proxy_coordinator import evict_proxy
            await evict_proxy(proxy_url)
        except Exception as exc:
            logger.debug("ProxyPool evict_proxy(%s) skipped: %s", proxy_url, exc)

    async def _upsert_global_setting(self, eng: AsyncEngine, key: str, payload: str) -> None:
        async with get_session(eng) as session:
            row = (
                await session.execute(select(GlobalSetting).where(GlobalSetting.key == key))
            ).scalar_one_or_none()
            if row is None:
                row = GlobalSetting(key=key, value_json=payload, updated_at=datetime.utcnow())
                session.add(row)
            else:
                row.value_json = payload
                row.updated_at = datetime.utcnow()
            await session.commit()

    async def save_state_to_db(self, db_engine: Optional[AsyncEngine] = None) -> None:
        """Сохраняет активный пул, неистекший карантин и счетчики в GlobalSetting."""
        eng = db_engine or get_engine()
        now = time.time()
        self._cleanup_quarantine(now)
        fresh_quarantine = dict(
            sorted(
                ((k, v) for k, v in self._quarantine.items() if v > now),
                key=lambda kv: -kv[1],
            )[:_QUARANTINE_MAXSIZE]
        )
        state_payload = json.dumps(
            {
                "proxies": [
                    e.to_dict()
                    for e in sorted(self._active_proxies.values(), key=lambda x: x.latency_ms)
                ],
                "quarantine": fresh_quarantine,
                "last_check_at": self.last_check_at,
                "last_check_duration_ms": self.last_check_duration_ms,
                "last_cycle_stats": dict(self.last_cycle_stats),
                "routed_requests_total": self.routed_requests_total,
                "fallback_to_direct_total": self.fallback_to_direct_total,
                "proxy_429_total": self.proxy_429_total,
            },
            ensure_ascii=False,
        )
        await self._upsert_global_setting(eng, PROXY_POOL_STATE_KEY, state_payload)

    async def load_from_db(self, db_engine: Optional[AsyncEngine] = None, *, engine: Optional[AsyncEngine] = None) -> Dict[str, Any]:
        """Загружает тумблеры и сохраненное состояние пула/карантина из PostgreSQL."""
        eng = db_engine or engine or get_engine()
        checker = False
        redirect = False
        max_lat = float(getattr(settings, "PROXY_POOL_MAX_LATENCY_MS", 350) or 350)
        now = time.time()

        try:
            async with get_session(eng) as session:
                rows = (
                    await session.execute(
                        select(GlobalSetting).where(
                            GlobalSetting.key.in_((PROXY_POOL_SETTING_KEY, PROXY_POOL_STATE_KEY))
                        )
                    )
                ).scalars().all()
                by_key = {r.key: r.value_json for r in rows if r and r.value_json}

            if PROXY_POOL_SETTING_KEY in by_key:
                cfg_data = json.loads(by_key[PROXY_POOL_SETTING_KEY])
                if isinstance(cfg_data, dict):
                    checker = bool(cfg_data.get("checker_enabled", False))
                    redirect = bool(cfg_data.get("redirect_enabled", False)) if checker else False

            if PROXY_POOL_STATE_KEY in by_key:
                st_data = json.loads(by_key[PROXY_POOL_STATE_KEY])
                if isinstance(st_data, dict):
                    raw_q = st_data.get("quarantine") or {}
                    if isinstance(raw_q, dict):
                        restored_q = {
                            str(k): float(v)
                            for k, v in raw_q.items()
                            if isinstance(v, (int, float)) and float(v) > now
                        }
                        self._quarantine = dict(
                            sorted(restored_q.items(), key=lambda kv: -kv[1])[:_QUARANTINE_MAXSIZE]
                        )

                    self.last_check_at = st_data.get("last_check_at")
                    self.last_check_duration_ms = float(st_data.get("last_check_duration_ms") or 0.0)
                    raw_cycle = st_data.get("last_cycle_stats")
                    if isinstance(raw_cycle, dict):
                        self.last_cycle_stats = {
                            "sources_total": int(raw_cycle.get("sources_total") or 0),
                            "sampled": int(raw_cycle.get("sampled") or 0),
                            "tcp_ok": int(raw_cycle.get("tcp_ok") or 0),
                            "https_ok": int(raw_cycle.get("https_ok") or 0),
                            "rechecked_ok": int(raw_cycle.get("rechecked_ok") or 0),
                            "rechecked_total": int(raw_cycle.get("rechecked_total") or 0),
                            "duration_ms": float(raw_cycle.get("duration_ms") or 0.0),
                        }
                    self.routed_requests_total = int(st_data.get("routed_requests_total") or 0)
                    self.fallback_to_direct_total = int(st_data.get("fallback_to_direct_total") or 0)
                    self.proxy_429_total = int(st_data.get("proxy_429_total") or 0)

                    self._active_proxies.clear()
                    for item in st_data.get("proxies") or []:
                        if not isinstance(item, dict):
                            continue
                        p_url = str(item.get("proxy") or "").strip()
                        lat = float(item.get("latency_ms") or 0.0)
                        if not p_url or self._is_quarantined(p_url, now) or lat <= 0.0 or lat > max_lat:
                            continue
                        proto = str(item.get("protocol") or ("socks5" if p_url.startswith("socks5://") else "http"))
                        host = _extract_proxy_host(p_url)
                        existing = self._find_active_by_host(host)
                        if existing is not None:
                            ex_url, ex_ent = existing
                            if lat >= ex_ent.latency_ms:
                                continue
                            self._active_proxies.pop(ex_url, None)
                        self._active_proxies[p_url] = ProxyEntry(
                            proxy_url=p_url,
                            country=str(item.get("country") or ""),
                            protocol=proto,
                            latency_ms=lat,
                            ok_count=int(item.get("ok_count") or 0),
                            fail_count=int(item.get("fail_count") or 0),
                            last_checked_at=item.get("last_checked_at"),
                            last_ok_ts=float(item.get("last_ok_ts") or 0.0),
                        )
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
        await self._upsert_global_setting(eng, PROXY_POOL_SETTING_KEY, payload)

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
                self._cleanup_quarantine()
                for p_url in active_urls:
                    await self._evict_transport(p_url)
        return self.get_status()

    async def stop_checker(self) -> None:
        """Полная остановка чекера с очисткой активного пула в памяти (ручное выключение)."""
        await self.configure(checker_enabled=False, redirect_enabled=False)

    async def shutdown(self, db_engine: Optional[AsyncEngine] = None) -> None:
        """Штатное завершение сервиса при деплое/рестарте: сначала остановка цикла, затем сохранение пула в БД."""
        async with self._lifecycle_lock:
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

            if self._bg_tasks:
                bg_list = list(self._bg_tasks)
                for bt in bg_list:
                    if not bt.done():
                        bt.cancel()
                await asyncio.gather(*bg_list, return_exceptions=True)
                self._bg_tasks.clear()

            try:
                await self.save_state_to_db(db_engine=db_engine)
            except Exception as exc:
                logger.debug("ProxyPool save_state_to_db on shutdown skipped: %s", exc)

            active_urls = list(self._active_proxies.keys())
            for p_url in active_urls:
                await self._evict_transport(p_url)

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

    def _select_prioritized_candidates(
        self,
        items: List[Tuple[str, str]],
        sample_limit: int,
    ) -> List[Tuple[str, str]]:
        active_hosts = {_extract_proxy_host(u) for u in self._active_proxies.keys()}
        active_hosts.discard("")
        eligible = [
            x for x in items
            if x[0] not in self._active_proxies
            and not self._is_quarantined(x[0])
            and _extract_proxy_host(x[0]) not in active_hosts
        ]
        if not eligible:
            return []
        if not self._source_priority_urls:
            return _interleave_protocols(eligible, sample_limit)

        prio = [x for x in eligible if x[0] in self._source_priority_urls]
        other = [x for x in eligible if x[0] not in self._source_priority_urls]
        picked = _interleave_protocols(prio, sample_limit)
        if len(picked) < sample_limit and other:
            picked.extend(_interleave_protocols(other, sample_limit - len(picked)))
        return picked[:sample_limit]

    async def _fetch_candidates(self) -> List[Tuple[str, str]]:
        sample_limit = max(1, int(getattr(settings, "PROXY_POOL_CANDIDATE_SAMPLE", 240) or 240))
        if self._custom_fetch_fn is not None:
            raw_list = await self._custom_fetch_fn()
            active_hosts = {_extract_proxy_host(u) for u in self._active_proxies.keys()}
            active_hosts.discard("")
            candidates: List[Tuple[str, str]] = []
            seen: set[str] = set()
            for p_url, cc in raw_list:
                if (
                    p_url not in seen
                    and p_url not in self._active_proxies
                    and not self._is_quarantined(p_url)
                    and _extract_proxy_host(p_url) not in active_hosts
                ):
                    seen.add(p_url)
                    candidates.append((p_url, cc))
            return candidates[:sample_limit]

        raw_cache_ttl = getattr(settings, "PROXY_POOL_SOURCE_CACHE_SEC", None)
        cache_ttl = max(0.0, float(raw_cache_ttl if raw_cache_ttl is not None else 1800.0))
        if cache_ttl == 600.0:
            cache_ttl = 1800.0
        now_m = time.monotonic()
        if self._source_cache_items and (now_m - self._source_cache_ts) < cache_ttl:
            selected = self._select_prioritized_candidates(self._source_cache_items, sample_limit)
            if selected:
                return selected

        countries = tuple(
            getattr(settings, "PROXY_POOL_COUNTRIES", ("DE", "NL", "FI", "PL", "CZ", "FR", "GB", "SE", "EE", "LV", "LT", "AT", "CH"))
            or ("DE", "NL", "FI")
        )
        custom_sources = tuple(getattr(settings, "PROXY_POOL_SOURCES", ()) or ())
        feed_sources = tuple(getattr(settings, "PROXY_POOL_FEED_SOURCES", ()) or ())
        collected: List[Tuple[str, str]] = []
        seen_urls: set[str] = set()
        prio_urls: set[str] = set()

        async with httpx.AsyncClient(verify=True, timeout=httpx.Timeout(5.0)) as client:
            async def _fetch_with_fallback(
                urls: Tuple[str, ...],
                *,
                country: str = "",
                default_scheme: Optional[str] = None,
                is_prio: bool = False,
            ) -> Tuple[bool, List[Tuple[str, str]]]:
                for u in urls:
                    if not u:
                        continue
                    try:
                        resp = await client.get(u)
                        if resp.status_code == 200 and resp.text:
                            return is_prio, parse_proxy_lines(
                                resp.text,
                                country=country,
                                default_scheme=default_scheme,
                            )
                    except Exception:
                        continue
                return is_prio, []

            async def _fetch_custom(src_url: str) -> Tuple[bool, List[Tuple[str, str]]]:
                alt = _raw_github_to_jsdelivr(str(src_url))
                return await _fetch_with_fallback((str(src_url), alt or ""), is_prio=True)

            async def _fetch_country(cc: str) -> Tuple[bool, List[Tuple[str, str]]]:
                cc_up = str(cc).strip().upper()
                if not cc_up:
                    return True, []
                urls = (
                    f"https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/countries/{cc_up}/data.txt",
                    f"https://cdn.jsdelivr.net/gh/proxifly/free-proxy-list@main/proxies/countries/{cc_up}/data.txt",
                )
                return await _fetch_with_fallback(urls, country=cc_up, is_prio=True)

            async def _fetch_feed(feed_item: Any) -> Tuple[bool, List[Tuple[str, str]]]:
                if isinstance(feed_item, (list, tuple)):
                    f_url = str(feed_item[0])
                    f_scheme = feed_item[1] if len(feed_item) > 1 else None
                    f_prio = bool(feed_item[2]) if len(feed_item) > 2 else False
                else:
                    f_url = str(feed_item)
                    f_scheme = None
                    f_prio = False
                alt = _raw_github_to_jsdelivr(f_url)
                return await _fetch_with_fallback(
                    (f_url, alt or ""),
                    default_scheme=f_scheme,
                    is_prio=f_prio,
                )

            tasks = (
                [_fetch_custom(u) for u in custom_sources]
                + [_fetch_country(c) for c in countries]
                + [_fetch_feed(f) for f in feed_sources]
            )
            batches = await asyncio.gather(*tasks, return_exceptions=True)
            for batch in batches:
                if not isinstance(batch, tuple) or len(batch) != 2:
                    continue
                is_prio, rows = batch
                if not isinstance(rows, list):
                    continue
                for p_url, cc in rows:
                    if p_url not in seen_urls:
                        seen_urls.add(p_url)
                        collected.append((p_url, cc))
                        if is_prio:
                            prio_urls.add(p_url)

        self._source_cache_items = collected
        self._source_priority_urls = prio_urls
        self._source_cache_ts = time.monotonic()
        return self._select_prioritized_candidates(collected, sample_limit)

    async def _tcp_prefilter_candidate(self, proxy_url: str) -> Optional[float]:
        if self._custom_tcp_probe_fn is not None:
            return await self._custom_tcp_probe_fn(proxy_url)

        max_lat = float(getattr(settings, "PROXY_POOL_MAX_LATENCY_MS", 350) or 350)
        tcp_timeout = max(0.05, float(getattr(settings, "PROXY_POOL_TCP_TIMEOUT_SEC", 0.38) or 0.38))
        parsed = urllib.parse.urlsplit(proxy_url)
        host = parsed.hostname
        port = parsed.port
        if not host or not port:
            return None

        writer: Optional[asyncio.StreamWriter] = None
        t0 = time.perf_counter()
        try:
            _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=tcp_timeout)
            tcp_ms = (time.perf_counter() - t0) * 1000.0
            if tcp_ms > max_lat:
                return None
            return tcp_ms
        except Exception:
            return None
        finally:
            if writer is not None:
                try:
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), timeout=0.2)
                except Exception:
                    pass

    async def _probe_candidate(self, proxy_url: str, probe_url: str) -> Optional[float]:
        if self._custom_probe_fn is not None:
            return await self._custom_probe_fn(proxy_url, probe_url)

        max_lat = float(getattr(settings, "PROXY_POOL_MAX_LATENCY_MS", 350) or 350)
        try:
            async with httpx.AsyncClient(
                proxy=proxy_url,
                verify=True,
                timeout=httpx.Timeout(connect=1.0, read=1.5, write=1.0, pool=1.0),
            ) as client:
                # Шаг 2а: прогрев TLS/туннеля, проверка валидности и определение рабочего метода
                probe_method = "HEAD"
                r1 = await client.head(probe_url)
                if r1.status_code == 405:
                    probe_method = "GET"
                    r1 = await client.get(probe_url)
                if r1.status_code in _BAD_PROXY_STATUSES:
                    return None

                # Шаг 2б: замер теплого RTT по keep-alive соединению (ровно 1 запрос)
                t0 = time.perf_counter()
                r2 = await (client.get(probe_url) if probe_method == "GET" else client.head(probe_url))
                warm_ms = (time.perf_counter() - t0) * 1000.0
                if r2.status_code in _BAD_PROXY_STATUSES or warm_ms > max_lat:
                    return None
                return warm_ms
        except Exception:
            return None

    async def run_check_cycle(self) -> Dict[str, Any]:
        """Двухэтапный цикл проверки: мягкая перепроверка активных + TCP pre-filter -> warm HTTPS (<= 350 мс)."""
        if not self.checker_enabled:
            return self.get_status()

        async with self._refresh_lock:
            if not self.checker_enabled:
                return self.get_status()
            t0 = time.perf_counter()
            self._cleanup_quarantine()
            target_size = max(1, int(getattr(settings, "PROXY_POOL_TARGET_SIZE", 8) or 8))
            tcp_conc = max(1, int(getattr(settings, "PROXY_POOL_TCP_CONCURRENCY", 50) or 50))
            https_conc = max(1, int(getattr(settings, "PROXY_POOL_CHECK_CONCURRENCY", 12) or 12))
            max_lat = float(getattr(settings, "PROXY_POOL_MAX_LATENCY_MS", 350) or 350)
            base_url = str(getattr(settings, "API_BASE_URL", "https://oldprison-prod.luckygem.online") or "").rstrip("/")
            probe_url = f"{base_url}/"
            tcp_sem = asyncio.Semaphore(tcp_conc)
            https_sem = asyncio.Semaphore(https_conc)
            now_iso = datetime.now(timezone.utc).isoformat()
            now_unix = time.time()

            async def _bounded_https(p_url: str) -> Optional[float]:
                async with https_sem:
                    if not self.checker_enabled:
                        return None
                    return await self._probe_candidate(p_url, probe_url)

            async def _recheck_with_retry(p_url: str) -> Optional[float]:
                lat1 = await _bounded_https(p_url)
                if isinstance(lat1, (int, float)) and 0.0 < float(lat1) <= max_lat:
                    return float(lat1)
                if not self.checker_enabled:
                    return None
                await asyncio.sleep(0.2)
                lat2 = await _bounded_https(p_url)
                if isinstance(lat2, (int, float)) and 0.0 < float(lat2) <= max_lat:
                    return float(lat2)
                return None

            # 1) Перепроверяем текущие активные прокси (с 1 коротким ретраем и мягким карантином)
            existing_urls = list(self._active_proxies.keys())
            rechecked_total = len(existing_urls)
            rechecked_ok = 0
            if existing_urls:
                lat_results = await asyncio.gather(
                    *[_recheck_with_retry(u) for u in existing_urls],
                    return_exceptions=True,
                )
                for p_url, lat in zip(existing_urls, lat_results):
                    if isinstance(lat, (int, float)) and 0.0 < float(lat) <= max_lat:
                        rechecked_ok += 1
                        ent = self._active_proxies.get(p_url)
                        if ent is not None:
                            ent.latency_ms = float(lat)
                            ent.last_checked_at = now_iso
                            ent.last_ok_ts = now_unix
                            ent.degraded_streak = 0
                    else:
                        self._active_proxies.pop(p_url, None)
                        self._put_quarantine(p_url, ttl_sec=self._soft_quarantine_ttl())
                        await self._evict_transport(p_url)

            # 2) Добираем недостающие слоты через Этап 1 (TCP pre-filter) -> Этап 2 (warm HTTPS <= 350 мс)
            sampled_count = 0
            tcp_ok_count = 0
            https_ok_count = 0
            if self.checker_enabled and len(self._active_proxies) < target_size:
                candidates = await self._fetch_candidates()
                tcp_targets = [(u, cc) for u, cc in candidates if u not in self._active_proxies]
                sampled_count = len(tcp_targets)

                async def _bounded_tcp(p_url: str, cc: str) -> Tuple[str, str, Optional[float]]:
                    async with tcp_sem:
                        if not self.checker_enabled:
                            return p_url, cc, None
                        tcp_ms = await self._tcp_prefilter_candidate(p_url)
                        return p_url, cc, tcp_ms

                tcp_results = await asyncio.gather(
                    *[_bounded_tcp(u, cc) for u, cc in tcp_targets],
                    return_exceptions=True,
                )
                stage1_ok: List[Tuple[str, str, float]] = []
                for item in tcp_results:
                    if not isinstance(item, tuple):
                        continue
                    p_url, cc, tcp_ms = item
                    if isinstance(tcp_ms, (int, float)) and 0.0 < float(tcp_ms) <= max_lat:
                        stage1_ok.append((p_url, cc, float(tcp_ms)))
                    else:
                        self._put_quarantine(p_url)

                tcp_ok_count = len(stage1_ok)
                stage1_ok.sort(key=lambda x: x[2])

                stage1_queue: asyncio.Queue[Tuple[str, str]] = asyncio.Queue()
                for p_url, cc, _tcp_ms in stage1_ok:
                    if p_url not in self._active_proxies:
                        stage1_queue.put_nowait((p_url, cc))

                worker_cnt = max(1, min(https_conc, stage1_queue.qsize())) if not stage1_queue.empty() else 0
                stop_stage2 = False

                async def _stage2_worker() -> None:
                    nonlocal https_ok_count, stop_stage2
                    while not stop_stage2 and self.checker_enabled:
                        try:
                            p_url, cc = stage1_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            return
                        try:
                            lat = await _bounded_https(p_url)
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            lat = None
                        if stop_stage2 or not self.checker_enabled:
                            return
                        if isinstance(lat, (int, float)) and 0.0 < float(lat) <= max_lat:
                            https_ok_count += 1
                            lat_f = float(lat)
                            host = _extract_proxy_host(p_url)
                            existing = self._find_active_by_host(host)
                            if existing is not None:
                                ex_url, ex_ent = existing
                                if lat_f < ex_ent.latency_ms:
                                    self._active_proxies.pop(ex_url, None)
                                    await self._evict_transport(ex_url)
                                else:
                                    continue
                            if len(self._active_proxies) < target_size:
                                proto = "socks5" if p_url.startswith("socks5://") else "http"
                                self._active_proxies[p_url] = ProxyEntry(
                                    proxy_url=p_url,
                                    country=cc,
                                    protocol=proto,
                                    latency_ms=lat_f,
                                    last_checked_at=now_iso,
                                    last_ok_ts=now_unix,
                                )
                            if len(self._active_proxies) >= target_size:
                                stop_stage2 = True
                                return
                        else:
                            self._put_quarantine(p_url)

                workers = [asyncio.create_task(_stage2_worker()) for _ in range(worker_cnt)]
                try:
                    if workers:
                        await asyncio.gather(*workers, return_exceptions=True)
                finally:
                    for w in workers:
                        if not w.done():
                            w.cancel()
                    if workers:
                        await asyncio.gather(*workers, return_exceptions=True)

            self.last_check_at = now_iso
            self.last_check_mono = time.monotonic()
            self.last_check_duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.last_cycle_stats = {
                "sources_total": len(self._source_cache_items) or sampled_count,
                "sampled": sampled_count,
                "tcp_ok": tcp_ok_count,
                "https_ok": https_ok_count,
                "rechecked_ok": rechecked_ok,
                "rechecked_total": rechecked_total,
                "duration_ms": self.last_check_duration_ms,
            }
            try:
                await self.save_state_to_db()
            except Exception as exc:
                logger.debug("ProxyPool save_state_to_db skipped: %s", exc)
            return self.get_status()

    def is_redirect_active(self) -> bool:
        return bool(self.checker_enabled and self.redirect_enabled and len(self._active_proxies) > 0)

    def acquire_proxy(self) -> Optional[str]:
        if not self.is_redirect_active():
            return None
        entries = sorted(
            self._active_proxies.values(),
            key=lambda e: (
                e.latency_ms * (1.0 + 0.5 * (e.fail_count / max(1, e.ok_count + e.fail_count))),
                e.fail_count,
            ),
        )
        if not entries:
            return None
        best_lat = max(1.0, float(entries[0].latency_ms or 1.0))
        fast_cap = max(best_lat * 2.5, 150.0)
        fast_entries = [e for e in entries if e.latency_ms <= fast_cap]
        pool_slice = fast_entries if fast_entries else entries[: min(5, len(entries))]
        chosen = pool_slice[self._rr_index % len(pool_slice)]
        self._rr_index = (self._rr_index + 1) % 1_000_000
        self.routed_requests_total += 1
        return chosen.proxy_url

    def report_success(self, proxy_url: str, latency_ms: Optional[float] = None) -> None:
        ent = self._active_proxies.get(proxy_url)
        if ent is None:
            return
        ent.ok_count += 1
        ent.last_ok_ts = time.time()
        ent.runtime_fail_streak = 0
        max_lat = float(getattr(settings, "PROXY_POOL_MAX_LATENCY_MS", 350) or 350)
        degrade_limit = max(
            float(getattr(settings, "PROXY_POOL_RUNTIME_DEGRADE_MS", 525.0) or 525.0),
            max_lat * 1.5,
        )
        if latency_ms is not None and latency_ms > 0:
            lat_f = float(latency_ms)
            ent.latency_ms = round((ent.latency_ms * 0.7) + (lat_f * 0.3), 1) if ent.latency_ms > 0 else round(lat_f, 1)
            if lat_f > degrade_limit or ent.latency_ms > degrade_limit:
                ent.degraded_streak += 1
                if ent.latency_ms > degrade_limit or ent.degraded_streak >= 3:
                    self._active_proxies.pop(proxy_url, None)
                    self._put_quarantine(proxy_url, ttl_sec=self._soft_quarantine_ttl())
                    try:
                        t = asyncio.get_running_loop().create_task(self._evict_transport(proxy_url))
                        self._bg_tasks.add(t)
                        t.add_done_callback(self._bg_tasks.discard)
                    except RuntimeError:
                        pass
            else:
                ent.degraded_streak = 0

    async def report_failure(self, proxy_url: str, reason: str = "", *, is_rate_limit: bool = False) -> None:
        reason_str = str(reason or "")
        is_429 = bool(is_rate_limit or "429" in reason_str)
        is_hard = reason_str in ("http_407", "http_502", "http_503", "http_504")
        if is_429:
            self.proxy_429_total += 1
            ent = self._active_proxies.pop(proxy_url, None)
            if ent is not None:
                ent.fail_count += 1
            self._put_quarantine(proxy_url, ttl_sec=self._soft_quarantine_ttl())
            await self._evict_transport(proxy_url)
            return
        if is_hard:
            ent = self._active_proxies.pop(proxy_url, None)
            if ent is not None:
                ent.fail_count += 1
            self._put_quarantine(proxy_url)
            await self._evict_transport(proxy_url)
            return

        ent = self._active_proxies.get(proxy_url)
        fail_thresh = max(1, int(getattr(settings, "PROXY_POOL_RUNTIME_FAIL_THRESHOLD", 2) or 2))
        if ent is not None:
            ent.fail_count += 1
            ent.runtime_fail_streak += 1
            if ent.runtime_fail_streak >= fail_thresh:
                self._active_proxies.pop(proxy_url, None)
                self._put_quarantine(proxy_url, ttl_sec=self._soft_quarantine_ttl())
                await self._evict_transport(proxy_url)
        else:
            self._put_quarantine(proxy_url, ttl_sec=self._soft_quarantine_ttl())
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
            "last_cycle_stats": dict(self.last_cycle_stats),
            "next_check_in_sec": next_in,
            "routed_requests_total": self.routed_requests_total,
            "fallback_to_direct_total": self.fallback_to_direct_total,
            "proxy_429_total": self.proxy_429_total,
            "countries": list(getattr(settings, "PROXY_POOL_COUNTRIES", ("DE", "NL", "FI")) or ()),
            "proxies": [e.to_dict() for e in active_list],
        }


proxy_pool_manager = ProxyPoolManager()
