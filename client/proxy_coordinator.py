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
            kwargs = {
                "http2": use_http2,
                "verify": True,
                "limits": httpx.Limits(
                    max_connections=30,
                    max_keepalive_connections=15,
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
        now = time.time()
        until = max(self.cooldown_until_ts, self.endpoint_cooldowns.get(endpoint_group, 0.0))
        if until > now:
            wait_sec = min(until - now, max_slice_sec)
            if wait_sec > 0:
                await asyncio.sleep(wait_sec)
                return wait_sec
        return 0.0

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
        wait_sec = _parse_retry_after_seconds(retry_after_header, now)
        if wait_sec <= 0.0:
            base = min(60.0, 2.0 * (2 ** min(grp_cnt - 1, 5)))
            wait_sec = min(60.0, base + random.uniform(0.1, 0.5))
        wait_sec = max(0.5, min(wait_sec, 60.0))
        target_until = now + wait_sec
        self.cooldown_until_ts = max(self.cooldown_until_ts, target_until)
        self.endpoint_cooldowns[grp] = max(self.endpoint_cooldowns.get(grp, 0.0), target_until)
        return wait_sec

    def record_success(self, endpoint_group: str = "other") -> None:
        self.consecutive_429_by_group[str(endpoint_group or "other")] = 0

    async def aclose(self) -> None:
        await self.reset_transport()


_PROXY_COORDINATORS: Dict[str, ProxyTransportCoordinator] = {}
_MAX_COORDINATORS = 256


def get_proxy_coordinator(proxy_url: Optional[str] = None) -> ProxyTransportCoordinator:
    key = normalize_proxy_url(proxy_url)
    coord = _PROXY_COORDINATORS.get(key)
    if coord is None:
        if len(_PROXY_COORDINATORS) >= _MAX_COORDINATORS:
            oldest_key = next(iter(_PROXY_COORDINATORS))
            if oldest_key != "direct":
                _PROXY_COORDINATORS.pop(oldest_key, None)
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
