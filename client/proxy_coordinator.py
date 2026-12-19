"""Общий координатор HTTP-транспорта, per-IP rate limiter и синхронный 429 Retry-After по proxy_url."""

from __future__ import annotations

import asyncio
import email.utils
import importlib.util
import logging
import random
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Dict, Optional

import httpx

logger = logging.getLogger(__name__)


def normalize_proxy_url(proxy_url: Optional[str]) -> str:
    """Нормализует proxy_url; для прямого подключения возвращает 'direct'."""
    raw = str(proxy_url or "").strip()
    if not raw:
        return "direct"
    try:
        parsed = urllib.parse.urlsplit(raw)
        if not parsed.scheme or not parsed.netloc:
            return raw
        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower() if "@" not in parsed.netloc else (
            parsed.netloc.rsplit("@", 1)[0] + "@" + parsed.netloc.rsplit("@", 1)[1].lower()
        )
        return urllib.parse.urlunsplit((scheme, netloc, parsed.path.rstrip("/"), "", ""))
    except Exception:
        return raw


def classify_endpoint_group(url: str) -> str:
    """Определяет группу эндпоинта для изоляции rate-limit и health-мониторинга."""
    raw = str(url or "").lower()
    try:
        path = urllib.parse.urlsplit(raw).path or raw
    except Exception:
        path = raw.split("?", 1)[0]
    if "/api/auth/" in path:
        return "auth"
    if "/api/player/init" in path:
        return "player_init"
    if "/api/boss" in path:
        return "boss"
    if "/api/prison" in path or "/api/master" in path or "/api/player/prison" in path:
        return "prison"
    if "/api/dungeon" in path or "/api/raid" in path:
        return "raids"
    if "/api/combo" in path:
        return "combo"
    if (
        "/api/friendship" in path
        or "/api/social" in path
        or "/api/guild" in path
        or "/api/interaction" in path
        or "/api/player/view" in path
    ):
        return "social"
    if (
        "/api/business" in path
        or "/api/toilet" in path
        or "/api/beard" in path
        or "/api/podogrev" in path
        or "/api/monthly" in path
        or "/api/gifts" in path
    ):
        return "routine"
    return "other"


class _AsyncTokenBucket:
    """Асинхронный token-bucket ограничитель запросов на единый egress IP/proxy."""

    def __init__(self, rate_per_sec: float = 10.0, capacity: float = 20.0) -> None:
        self.rate = max(0.1, float(rate_per_sec))
        self.capacity = max(1.0, float(capacity))
        self.tokens = self.capacity
        self.last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            wait_time = 0.0
            async with self._lock:
                now = time.monotonic()
                elapsed = max(0.0, now - self.last_refill)
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
                self.last_refill = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait_time = (1.0 - self.tokens) / self.rate
            await asyncio.sleep(max(0.01, wait_time))


class _NonClosingTransportProxy(httpx.AsyncBaseTransport):
    """Прокси-обертка над общим AsyncHTTPTransport: закрытие клиента аккаунта не закрывает общий пул."""

    def __init__(self, inner: httpx.AsyncHTTPTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


def _parse_retry_after_seconds(retry_after_raw: Optional[str], now_ts: float) -> float:
    if not retry_after_raw:
        return 0.0
    txt = str(retry_after_raw).strip()
    if not txt:
        return 0.0
    try:
        return max(0.0, float(txt))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, dt.timestamp() - now_ts)
    except Exception:
        return 0.0


class ProxyTransportCoordinator:
    """Единый координатор пула соединений, per-IP rate-limiter и 429 Retry-After на proxy_key."""

    def __init__(self, proxy_url: Optional[str] = None) -> None:
        self.proxy_key: str = normalize_proxy_url(proxy_url)
        self.proxy_url: Optional[str] = str(proxy_url).strip() if (proxy_url and self.proxy_key != "direct") else None
        self.rate_limiter = _AsyncTokenBucket(rate_per_sec=12.0, capacity=24.0)
        self.heavy_limiter = _AsyncTokenBucket(rate_per_sec=2.5, capacity=5.0)
        self.cooldown_until_ts: float = 0.0
        self.endpoint_cooldowns: Dict[str, float] = {}
        self.consecutive_429_by_group: Dict[str, int] = {}
        self._transport: Optional[httpx.AsyncHTTPTransport] = None
        self._transport_lock = asyncio.Lock()

    @property
    def consecutive_429(self) -> int:
        return max(self.consecutive_429_by_group.values(), default=0)

    def get_transport(self) -> _NonClosingTransportProxy:
        if self._transport is None:
            use_http2 = importlib.util.find_spec("h2") is not None
            is_direct = self.proxy_key == "direct"
            kwargs = {
                "http2": use_http2,
                "verify": True,
                "limits": httpx.Limits(
                    max_connections=100 if is_direct else 30,
                    max_keepalive_connections=40 if is_direct else 15,
                    keepalive_expiry=20.0,
                ),
            }
            if self.proxy_url:
                kwargs["proxy"] = self.proxy_url
            self._transport = httpx.AsyncHTTPTransport(**kwargs)
        return _NonClosingTransportProxy(self._transport)

    async def reset_transport(self) -> None:
        async with self._transport_lock:
            if self._transport is not None:
                try:
                    await self._transport.aclose()
                except Exception:
                    pass
                self._transport = None

    async def wait_if_cooldown(self, endpoint_group: str = "other", max_slice_sec: float = 15.0) -> float:
        total_waited = 0.0
        jitter_applied = False
        while True:
            now = time.time()
            until = max(self.cooldown_until_ts, self.endpoint_cooldowns.get(endpoint_group, 0.0))
            if until <= now:
                break
            rem = until - now
            slice_wait = min(rem, max_slice_sec)
            if not jitter_applied:
                slice_wait += random.uniform(0.15, 1.5)
                jitter_applied = True
            await asyncio.sleep(slice_wait)
            total_waited += slice_wait
            if total_waited >= 65.0:
                break
        return total_waited

    async def acquire(
        self,
        endpoint_group: str = "other",
        *,
        use_rate_limiter: bool = True,
        bypass_cooldown: bool = False,
    ) -> None:
        if not bypass_cooldown:
            await self.wait_if_cooldown(endpoint_group=endpoint_group)
        if use_rate_limiter:
            await self.rate_limiter.acquire()
            if endpoint_group in ("auth", "player_init"):
                await self.heavy_limiter.acquire()

    def record_429(
        self,
        retry_after_header: Optional[str] = None,
        *,
        endpoint_group: str = "other",
        now_ts: Optional[float] = None,
    ) -> float:
        now = float(now_ts) if now_ts is not None else time.time()
        grp = str(endpoint_group or "other")
        grp_cnt = self.consecutive_429_by_group.get(grp, 0) + 1
        self.consecutive_429_by_group[grp] = grp_cnt
        parsed_ra = _parse_retry_after_seconds(retry_after_header, now)
        wait_sec = parsed_ra
        if wait_sec <= 0.0:
            base = min(60.0, 2.0 * (2 ** min(grp_cnt - 1, 5)))
            wait_sec = min(60.0, base + random.uniform(0.1, 0.5))
        wait_sec = max(0.5, min(wait_sec, 60.0))
        target_until = now + wait_sec
        self.endpoint_cooldowns[grp] = max(self.endpoint_cooldowns.get(grp, 0.0), target_until)
        # Глобальный cooldown ставим только при явном Retry-After (чтобы не замораживать несвязанные группы)
        if parsed_ra > 0.0:
            self.cooldown_until_ts = max(self.cooldown_until_ts, target_until)
        return wait_sec

    def record_waf_403(
        self,
        *,
        endpoint_group: str = "other",
        now_ts: Optional[float] = None,
    ) -> float:
        """Мягкий backoff 15-30с с джиттером при HTML 403 Forbidden от WAF."""
        now = float(now_ts) if now_ts is not None else time.time()
        grp = str(endpoint_group or "other")
        wait_sec = random.uniform(15.0, 30.0)
        target_until = now + wait_sec
        self.endpoint_cooldowns[grp] = max(self.endpoint_cooldowns.get(grp, 0.0), target_until)
        return wait_sec

    def record_success(self, endpoint_group: str = "other") -> None:
        self.consecutive_429_by_group[str(endpoint_group or "other")] = 0

    async def aclose(self) -> None:
        await self.reset_transport()


_PROXY_COORDINATORS: Dict[str, ProxyTransportCoordinator] = {}
_MAX_COORDINATORS = 256
_BG_CLOSE_TASKS: set[asyncio.Task] = set()


def _schedule_coord_close(coord: ProxyTransportCoordinator) -> None:
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(coord.aclose())
        _BG_CLOSE_TASKS.add(task)
        task.add_done_callback(_BG_CLOSE_TASKS.discard)
    except RuntimeError:
        pass


def get_proxy_coordinator(proxy_url: Optional[str] = None) -> ProxyTransportCoordinator:
    key = normalize_proxy_url(proxy_url)
    coord = _PROXY_COORDINATORS.get(key)
    if coord is None:
        if len(_PROXY_COORDINATORS) >= _MAX_COORDINATORS:
            evict_key = next((k for k in _PROXY_COORDINATORS if k != "direct"), None)
            if evict_key is not None:
                evicted = _PROXY_COORDINATORS.pop(evict_key, None)
                if evicted is not None:
                    _schedule_coord_close(evicted)
        coord = ProxyTransportCoordinator(proxy_url=proxy_url if key != "direct" else None)
        _PROXY_COORDINATORS[key] = coord
    return coord


async def evict_proxy(proxy_url: str) -> None:
    """Закрывает и удаляет динамический транспорт пула, не затрагивая direct."""
    key = normalize_proxy_url(proxy_url)
    if not key or key == "direct":
        return
    coord = _PROXY_COORDINATORS.pop(key, None)
    if coord is not None:
        await coord.aclose()


async def close_all_proxy_coordinators() -> None:
    for coord in list(_PROXY_COORDINATORS.values()):
        await coord.aclose()
    _PROXY_COORDINATORS.clear()
