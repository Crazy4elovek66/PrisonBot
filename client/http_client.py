import asyncio
import email.utils
import importlib.util
import logging
import re
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List, Tuple
import httpx
from core.config import settings
from core.server_health import ServerHealthMonitor, GameMaintenanceError, classify_server_failure, server_health_monitor
from client.auth_provider import AuthProvider
from client.proxy_coordinator import classify_endpoint_group, get_proxy_coordinator

logger = logging.getLogger(__name__)


class GameClientClosedError(RuntimeError):
    """Исключение при обращении к HTTP-клиенту после его штатного закрытия."""

_game_server_offset_sec: float = 0.0
_has_game_server_clock: bool = False
_HTTP_TRAFFIC_BUCKETS: Dict[int, Dict[Tuple[str, str], Dict[str, int]]] = {}
_TRAFFIC_NUM_SEG_RE = re.compile(r"/\d+(?=/|$)")


def _normalize_traffic_endpoint(raw_url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(str(raw_url or ""))
        path = parsed.path or str(raw_url or "")
    except Exception:
        path = str(raw_url or "").split("?", 1)[0]
    return _TRAFFIC_NUM_SEG_RE.sub("/{id}", path) or "/"


def record_http_traffic(method: str, url: str, status_code: int, now_ts: Optional[float] = None) -> None:
    """Фиксирует HTTP-запрос в поминутном скользящем 24ч окне для Раздела 11 слепка без спама в journald."""
    ts = float(now_ts) if now_ts is not None else time.time()
    minute_key = int(ts // 60)
    cutoff_key = minute_key - 1500
    if len(_HTTP_TRAFFIC_BUCKETS) > 1560:
        for old_k in [k for k in _HTTP_TRAFFIC_BUCKETS if k < cutoff_key]:
            _HTTP_TRAFFIC_BUCKETS.pop(old_k, None)
    m_up = str(method or "GET").upper()
    ep = _normalize_traffic_endpoint(url)
    code = int(status_code or 0)
    m_buckets = _HTTP_TRAFFIC_BUCKETS.setdefault(minute_key, {})
    b = m_buckets.setdefault((m_up, ep), {"method": m_up, "endpoint": ep, "total": 0, "c2xx": 0, "c4xx": 0, "c5xx": 0, "c429": 0})
    b["total"] += 1
    if 200 <= code < 300:
        b["c2xx"] += 1
    elif 400 <= code < 500:
        b["c4xx"] += 1
        if code == 429:
            b["c429"] += 1
    elif 500 <= code < 600:
        b["c5xx"] += 1


def get_http_traffic_summary_24h(since_utc: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Возвращает агрегированную сводку HTTP-запросов за последние 24ч (или с since_utc)."""
    cutoff_ts = since_utc.timestamp() if since_utc is not None else (time.time() - 86400.0)
    min_key = int(cutoff_ts // 60)
    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for m_key, m_buckets in list(_HTTP_TRAFFIC_BUCKETS.items()):
        if m_key < min_key:
            continue
        for k, row in m_buckets.items():
            dst = merged.setdefault(
                k,
                {"method": row["method"], "endpoint": row["endpoint"], "total": 0, "c2xx": 0, "c4xx": 0, "c5xx": 0, "c429": 0},
            )
            dst["total"] += int(row["total"])
            dst["c2xx"] += int(row["c2xx"])
            dst["c4xx"] += int(row["c4xx"])
            dst["c5xx"] += int(row["c5xx"])
            dst["c429"] += int(row["c429"])
    return sorted(merged.values(), key=lambda x: (-x["total"], x["endpoint"]))


def update_game_server_clock(date_header: Optional[str], local_now_ts: Optional[float] = None) -> Optional[float]:
    """Вычисляет и сглаженно обновляет смещение часов игрового сервера по HTTP-заголовку Date."""
    global _game_server_offset_sec, _has_game_server_clock
    if not date_header or not isinstance(date_header, str):
        return None
    try:
        dt = email.utils.parsedate_to_datetime(date_header.strip())
        if dt is None:
            return None
        if dt.tzinfo is None:
            from datetime import timezone
            dt = dt.replace(tzinfo=timezone.utc)
        server_ts = dt.timestamp()
    except Exception:
        return None

    ref_local = float(local_now_ts) if local_now_ts is not None else time.time()
    delta = server_ts - ref_local
    if abs(delta) >= 86400.0:
        return None

    if not _has_game_server_clock or abs(delta - _game_server_offset_sec) > 2.0:
        _game_server_offset_sec = delta
        _has_game_server_clock = True
    else:
        _game_server_offset_sec = _game_server_offset_sec * 0.7 + delta * 0.3
    return _game_server_offset_sec


def get_game_server_offset_sec() -> float:
    return _game_server_offset_sec


def get_game_now_ts() -> float:
    """Возвращает текущее UTC epoch время в секундах с учетом смещения игрового сервера."""
    return time.time() + _game_server_offset_sec


class _AsyncTokenBucket:
    """Мягкий async Token Bucket rate-smoother для сглаживания всплесков запросов."""

    def __init__(self, rate_per_sec: float = 6.0, capacity: float = 10.0) -> None:
        self.rate_per_sec = max(0.5, float(rate_per_sec))
        self.capacity = max(1.0, float(capacity))
        self._tokens = self.capacity
        self._last_ts = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            wait_sec = 0.0
            async with self._lock:
                now = time.monotonic()
                elapsed = max(0.0, now - self._last_ts)
                self._last_ts = now
                self._tokens = min(self.capacity, self._tokens + elapsed * self.rate_per_sec)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait_sec = min((1.0 - self._tokens) / self.rate_per_sec, 2.0)
            await asyncio.sleep(max(0.001, wait_sec))


def _clone_httpx_response(resp: httpx.Response) -> httpx.Response:
    """Создает независимую копию httpx.Response без заголовка content-encoding (тело уже распаковано)."""
    clean_headers = [
        (k, v)
        for k, v in resp.headers.raw
        if k.lower() not in (b"content-encoding", b"content-length")
    ]
    return httpx.Response(
        status_code=resp.status_code,
        headers=clean_headers,
        content=resp.content,
        request=resp.request,
    )


class _BorrowedTransport(httpx.AsyncBaseTransport):
    """Легкая обертка над общим транспортом: выход из AsyncClient не закрывает пул координатора."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


class GameHttpClient:
    """
    Асинхронный HTTP-клиент для взаимодействия с API Old Prison.
    - Автоматическая подстановка актуального JWT Bearer токена.
    - Обработка 401 Unauthorized с вызовом refresh/relogin и повтором запроса.
    - Экспоненциальный retry при сетевых сбоях (TransportError) и 5xx ошибках.
    """

    def __init__(
        self,
        auth_provider: AuthProvider,
        base_url: Optional[str] = None,
        custom_client: Optional[httpx.AsyncClient] = None,
        health_monitor: Optional[ServerHealthMonitor] = None,
        enable_rate_limiter: Optional[bool] = None,
        rate_per_sec: float = 6.0,
        burst_capacity: float = 10.0,
        proxy_url: Optional[str] = None,
    ):
        self.auth_provider = auth_provider
        self.base_url = base_url or settings.API_BASE_URL
        self._custom_client = custom_client
        self._client: Optional[httpx.AsyncClient] = custom_client
        self.proxy_url: Optional[str] = str(proxy_url).strip() if proxy_url else None
        self.proxy_coordinator = get_proxy_coordinator(self.proxy_url)
        self.proxy_key: str = self.proxy_coordinator.proxy_key
        self.health_monitor: Optional[ServerHealthMonitor] = (
            health_monitor if health_monitor is not None else server_health_monitor
        )
        self._sem = asyncio.Semaphore(5)
        self.rate_limit_until_ts: float = 0.0
        self._consecutive_429: int = 0
        self._ewma_ping_ms: Optional[float] = None
        self._last_ping_ms: Optional[float] = None
        self._last_ping_ts: float = 0.0
        if enable_rate_limiter is None:
            enable_rate_limiter = custom_client is None
        self._rate_limiter: Optional[_AsyncTokenBucket] = (
            _AsyncTokenBucket(rate_per_sec=rate_per_sec, capacity=burst_capacity)
            if enable_rate_limiter
            else None
        )
        self._inflight_gets: Dict[str, asyncio.Future] = {}
        self._closed: bool = False
        self._client_lock = asyncio.Lock()

    @property
    def is_closed(self) -> bool:
        return self._closed

    def get_ping_stats(self) -> Dict[str, Any]:
        """Возвращает реальную статистику задержки до игрового сервера (EWMA + последний замер)."""
        now = time.time()
        return {
            "ewma_ping_ms": int(round(self._ewma_ping_ms)) if self._ewma_ping_ms is not None else None,
            "last_ping_ms": int(round(self._last_ping_ms)) if self._last_ping_ms is not None else None,
            "last_ping_ts": self._last_ping_ts,
            "age_sec": round(max(0.0, now - self._last_ping_ts), 1) if self._last_ping_ts > 0 else None,
        }

    def _record_ping_sample(self, rtt_ms: float) -> None:
        val = max(1.0, float(rtt_ms))
        self._last_ping_ms = val
        self._last_ping_ts = time.time()
        if self._ewma_ping_ms is None:
            self._ewma_ping_ms = val
        else:
            self._ewma_ping_ms = self._ewma_ping_ms * 0.7 + val * 0.3

    def _should_use_proxy_pool(self, url: str, ep_group: str, direct_only: bool) -> bool:
        """Проверяет, можно ли безопасно направить фоновый запрос через ProxyPool."""
        if self.proxy_url or direct_only:
            return False
        low_url = str(url or "").lower()
        if ep_group == "auth" or "/api/auth/" in low_url:
            return False
        if ep_group == "boss":
            return False
        try:
            from core.proxy_pool import proxy_pool_manager
            if not proxy_pool_manager.is_redirect_active():
                return False
        except Exception:
            return False
        try:
            from core.state_hub import state_hub
            acc_id = int(getattr(self.auth_provider, "account_id", 1) or 1)
            if state_hub.has_active_subscribers(acc_id):
                return False
        except Exception:
            pass
        return ep_group in ("player_init", "raids", "routine", "social", "other")

    async def _send_via_dynamic_proxy(
        self,
        dynamic_proxy: str,
        *,
        method: str,
        url: str,
        headers: Dict[str, str],
        endpoint_group: str = "other",
        **kwargs: Any,
    ) -> Optional[httpx.Response]:
        """Отправляет запрос через прокси из пула с изолированным CookieJar и fail-open в direct при сбое."""
        from core.proxy_pool import proxy_pool_manager

        coord = get_proxy_coordinator(dynamic_proxy)
        transport = coord.get_transport()
        await coord.acquire(
            endpoint_group=endpoint_group,
            use_rate_limiter=(self._rate_limiter is not None),
        )
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                transport=_BorrowedTransport(transport),
                base_url=self.base_url,
                headers=settings.default_headers,
                timeout=httpx.Timeout(connect=2.5, read=4.0, write=4.0, pool=2.5),
                follow_redirects=False,
            ) as dyn_client:
                resp = await dyn_client.request(
                    method=method,
                    url=url,
                    headers=headers,
                    **kwargs,
                )
            rtt_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code == 429:
                coord.record_429(resp.headers.get("Retry-After"), endpoint_group=endpoint_group)
                await proxy_pool_manager.report_failure(
                    dynamic_proxy,
                    reason="http_429",
                    is_rate_limit=True,
                )
                proxy_pool_manager.record_direct_fallback()
                return None
            if resp.status_code in (407, 502, 503, 504):
                await proxy_pool_manager.report_failure(
                    dynamic_proxy,
                    reason=f"http_{resp.status_code}",
                    is_rate_limit=False,
                )
                proxy_pool_manager.record_direct_fallback()
                return None
            if resp.status_code < 500:
                coord.record_success(endpoint_group=endpoint_group)
            proxy_pool_manager.report_success(dynamic_proxy, latency_ms=rtt_ms)
            return resp
        except Exception as exc:
            await proxy_pool_manager.report_failure(
                dynamic_proxy,
                reason=type(exc).__name__,
                is_rate_limit=False,
            )
            proxy_pool_manager.record_direct_fallback()
            return None

    async def _get_client(self) -> httpx.AsyncClient:
        async with self._client_lock:
            if self._closed:
                raise GameClientClosedError("HTTP-клиент аккаунта остановлен.")
            if self._client is None or (self._client.is_closed and self._custom_client is None):
                use_http2 = importlib.util.find_spec("h2") is not None
                kwargs: Dict[str, Any] = {
                    "base_url": self.base_url,
                    "http2": use_http2,
                    "headers": settings.default_headers,
                    "transport": self.proxy_coordinator.get_transport(),
                    "timeout": httpx.Timeout(10.0, connect=3.0),
                }
                self._client = httpx.AsyncClient(**kwargs)
            return self._client

    def __repr__(self) -> str:
        return f"GameHttpClient(base_url={self.base_url!r}, has_proxy={bool(self.proxy_url)})"

    async def aclose(self) -> None:
        self._closed = True
        async with self._client_lock:
            if self._client and not self._client.is_closed and self._client != self._custom_client:
                await self._client.aclose()

    def _build_singleflight_key(
        self,
        method: str,
        url: str,
        headers: Optional[Dict[str, str]],
        bypass_maintenance_gate: bool,
        kwargs: Dict[str, Any],
    ) -> Optional[str]:
        if method.upper() != "GET" or bypass_maintenance_gate:
            return None
        if headers:
            default_keys = set(settings.default_headers.keys()) | {"Authorization"}
            for k in headers:
                if k not in default_keys:
                    return None
        params = kwargs.get("params")
        if params is None:
            sorted_params = ""
        elif isinstance(params, dict):
            sorted_params = urllib.parse.urlencode(sorted((str(k), str(v)) for k, v in params.items()))
        else:
            sorted_params = str(params)
        return f"GET:{url}:{sorted_params}"

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        max_retries: int = 3,
        bypass_maintenance_gate: bool = False,
        allow_retry_on_ambiguous: bool = True,
        bypass_health_reporting: bool = False,
        **kwargs,
    ) -> httpx.Response:
        """
        Выполняет HTTP-запрос с автоматической авторизацией, ретраями, Singleflight для GET и авто-обновлением токена.
        При активном режиме техработ мгновенно бросает GameMaintenanceError без выхода в сеть.
        """
        if (
            self.health_monitor is not None
            and self.health_monitor.is_maintenance
            and not bypass_maintenance_gate
        ):
            raise GameMaintenanceError("Игровые сервера на технических работах")

        sf_key = self._build_singleflight_key(method, url, headers, bypass_maintenance_gate, kwargs)
        if sf_key is not None:
            existing_fut = self._inflight_gets.get(sf_key)
            if existing_fut is not None:
                resp = await existing_fut
                return _clone_httpx_response(resp)

            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            self._inflight_gets[sf_key] = fut
            try:
                resp = await self._execute_request(
                    method,
                    url,
                    headers=headers,
                    max_retries=max_retries,
                    bypass_maintenance_gate=bypass_maintenance_gate,
                    allow_retry_on_ambiguous=allow_retry_on_ambiguous,
                    bypass_health_reporting=bypass_health_reporting,
                    **kwargs,
                )
                if not fut.done():
                    fut.set_result(resp)
                return resp
            except BaseException as exc:
                if not fut.done():
                    fut.set_exception(exc)
                    fut.exception()
                raise
            finally:
                self._inflight_gets.pop(sf_key, None)

        return await self._execute_request(
            method,
            url,
            headers=headers,
            max_retries=max_retries,
            bypass_maintenance_gate=bypass_maintenance_gate,
            allow_retry_on_ambiguous=allow_retry_on_ambiguous,
            bypass_health_reporting=bypass_health_reporting,
            **kwargs,
        )

    async def _execute_request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        max_retries: int = 3,
        bypass_maintenance_gate: bool = False,
        allow_retry_on_ambiguous: bool = True,
        bypass_health_reporting: bool = False,
        **kwargs,
    ) -> httpx.Response:
        client = await self._get_client()

        # 1. Получаем действующий access_token
        token = await self.auth_provider.get_valid_token()
        req_headers = dict(headers or {})
        req_headers["Authorization"] = f"Bearer {token}"

        # Объединяем с базовыми заголовками
        for k, v in settings.default_headers.items():
            if k not in req_headers:
                req_headers[k] = v

        direct_only = bool(kwargs.pop("direct_only", False))
        quiet_statuses = kwargs.pop("quiet_statuses", None)
        if quiet_statuses is not None:
            quiet_set = {int(s) for s in quiet_statuses}
        else:
            quiet_set = set()
        attempt = 0
        backoff = 1.0
        protocol_retried = False
        closed_retried = False
        auth_retried = False

        while True:
            if self._closed:
                raise GameClientClosedError("HTTP-клиент аккаунта остановлен.")

            ep_group = classify_endpoint_group(str(url))

            try:
                response: Optional[httpx.Response] = None
                attempt += 1
                if self._should_use_proxy_pool(str(url), ep_group, direct_only):
                    from core.proxy_pool import proxy_pool_manager
                    dyn_proxy = proxy_pool_manager.acquire_proxy()
                    if dyn_proxy:
                        response = await self._send_via_dynamic_proxy(
                            dyn_proxy,
                            method=method,
                            url=url,
                            headers=req_headers,
                            endpoint_group=ep_group,
                            **kwargs,
                        )
                if response is None:
                    if not bypass_maintenance_gate:
                        await self.proxy_coordinator.acquire(
                            endpoint_group=ep_group,
                            use_rate_limiter=(self._rate_limiter is not None),
                        )
                        now_rl = time.time()
                        if now_rl < self.rate_limit_until_ts:
                            wait_rl = min(self.rate_limit_until_ts - now_rl, 10.0)
                            if wait_rl > 0:
                                await asyncio.sleep(wait_rl)
                    if self._rate_limiter is not None and not bypass_maintenance_gate:
                        await self._rate_limiter.acquire()
                    client = await self._get_client()
                    t0 = time.perf_counter()
                    async with self._sem:
                        response = await client.request(
                            method=method,
                            url=url,
                            headers=req_headers,
                            **kwargs,
                        )
                    rtt_ms = (time.perf_counter() - t0) * 1000.0
                    if response.status_code < 500:
                        self._record_ping_sample(rtt_ms)
                record_http_traffic(method, str(url), response.status_code)
                update_game_server_clock(response.headers.get("Date"))

                # Обработка 401 Unauthorized (истек токен во время запроса)
                if response.status_code == 401 and not auth_retried:
                    auth_retried = True
                    logger.warning(f"Получен 401 Unauthorized для {url}. Принудительное обновление токена...")
                    try:
                        new_token = await self.auth_provider.refresh_or_relogin(force=True, failed_token=token)
                    except TypeError:
                        new_token = await self.auth_provider.refresh_or_relogin(force=True)
                    token = new_token
                    req_headers["Authorization"] = f"Bearer {new_token}"
                    attempt = max(0, attempt - 1)
                    continue

                # Глобальный 429 Too Many Requests backoff (синхронно на proxy_key)
                if response.status_code == 429:
                    self._consecutive_429 += 1
                    wait_429 = self.proxy_coordinator.record_429(
                        response.headers.get("Retry-After"),
                        endpoint_group=ep_group,
                    )
                    self.rate_limit_until_ts = max(self.rate_limit_until_ts, time.time() + wait_429)
                    logger.warning(f"API 429 на {url} (proxy={self.proxy_key}, пауза {wait_429:.1f}с): {response.text}")
                    if attempt <= min(max_retries, 2) and "/api/boss/buy-keys" not in str(url):
                        continue
                    return response

                # HTML 403 Forbidden от WAF: мягкий backoff 15-30с без сброса авторизации и без шторма ретраев
                if response.status_code == 403:
                    ctype_403 = str(response.headers.get("content-type", "") or "").lower()
                    body_head = (response.text or "")[:120].lstrip().lower()
                    if "html" in ctype_403 or body_head.startswith(("<html", "<!doctype")):
                        waf_wait = self.proxy_coordinator.record_waf_403(endpoint_group=ep_group)
                        logger.warning(
                            "WAF HTML 403 Forbidden на %s (proxy=%s, group=%s, пауза %.1fс)",
                            url,
                            self.proxy_key,
                            ep_group,
                            waf_wait,
                        )
                        return response

                if response.status_code < 500:
                    self._consecutive_429 = 0
                    self.proxy_coordinator.record_success(endpoint_group=ep_group)

                # Логирование 4xx ошибок клиента
                if 400 <= response.status_code < 500:
                    if response.status_code in quiet_set:
                        logger.debug(f"API {response.status_code} на {url}: {response.text}")
                    else:
                        logger.warning(f"API {response.status_code} на {url}: {response.text}")

                # Проверка ответа на технические работы / 5xx / HTML-заглушку
                if self.health_monitor is not None and not bypass_health_reporting:
                    ctype = response.headers.get("content-type", "")
                    body_snippet = ""
                    if response.status_code >= 500 or "html" in ctype.lower() or "maintenance" in ctype.lower():
                        body_snippet = response.text[:1200]
                    is_outage, _, _ = classify_server_failure(
                        status_code=response.status_code,
                        content_type=ctype,
                        body_text=body_snippet,
                    )
                    if is_outage:
                        in_maint = await self.health_monitor.record_failure(
                            status_code=response.status_code,
                            content_type=ctype,
                            body_text=body_snippet,
                            proxy_key=self.proxy_key,
                            endpoint_group=ep_group,
                        )
                        if in_maint and not bypass_maintenance_gate:
                            raise GameMaintenanceError(self.health_monitor.to_dict().get("reason") or "Технические работы")
                    elif response.status_code < 500:
                        await self.health_monitor.record_success(
                            proxy_key=self.proxy_key,
                            endpoint_group=ep_group,
                        )

                # Ретраи при серверных ошибках 5xx
                if response.status_code >= 500 and attempt <= max_retries and allow_retry_on_ambiguous:
                    logger.warning(
                        f"Сервер вернул HTTP {response.status_code} для {url}. "
                        f"Попытка {attempt}/{max_retries} через {backoff}с..."
                    )
                    await asyncio.sleep(backoff)
                    backoff *= 2.0
                    continue

                return response

            except GameMaintenanceError:
                raise
            except GameClientClosedError:
                raise
            except RuntimeError as e:
                if "client has been closed" not in str(e).lower():
                    raise
                if self._closed:
                    raise GameClientClosedError("HTTP-клиент аккаунта остановлен.") from e
                if not closed_retried and self._custom_client is None:
                    closed_retried = True
                    async with self._client_lock:
                        if self._client is not None and self._client.is_closed:
                            self._client = None
                    client = await self._get_client()
                    logger.debug(
                        "Пересоздан закрытый HTTP-клиент для %s, безопасный ретрай",
                        url,
                    )
                    attempt = max(0, attempt - 1)
                    continue
                raise GameClientClosedError("HTTP-клиент был закрыт во время выполнения запроса.") from e
            except httpx.TransportError as e:
                if isinstance(e, (httpx.LocalProtocolError, httpx.RemoteProtocolError)):
                    if self._closed:
                        raise GameClientClosedError("HTTP-клиент аккаунта остановлен.") from e
                    if self._custom_client is None:
                        async with self._client_lock:
                            if self._closed:
                                raise GameClientClosedError("HTTP-клиент аккаунта остановлен.") from e
                            if self._client is not None:
                                try:
                                    await self._client.aclose()
                                except Exception:
                                    pass
                                self._client = None
                    if not protocol_retried and allow_retry_on_ambiguous and max_retries > 0:
                        protocol_retried = True
                        if self._custom_client is None:
                            await self._get_client()
                        logger.debug(
                            "Сброс HTTP-клиента после %s для %s, безопасный ретрай",
                            type(e).__name__,
                            url,
                        )
                        attempt = max(0, attempt - 1)
                        continue
                    raise
                if self.health_monitor is not None and not bypass_health_reporting:
                    in_maint = await self.health_monitor.record_failure(
                        exc=e,
                        proxy_key=self.proxy_key,
                        endpoint_group=ep_group,
                    )
                    if in_maint and not bypass_maintenance_gate:
                        raise GameMaintenanceError(self.health_monitor.to_dict().get("reason") or str(e)) from e
                if attempt <= max_retries and allow_retry_on_ambiguous:
                    logger.warning(
                        f"Сетевой сбой при обращении к {url} ({e}). "
                        f"Попытка {attempt}/{max_retries} через {backoff}с..."
                    )
                    await asyncio.sleep(backoff)
                    backoff *= 2.0
                else:
                    logger.error(f"Превышено максимальное число попыток ({max_retries}) для {url}.")
                    raise

    async def get(self, url: str, **kwargs) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs) -> httpx.Response:
        kwargs.setdefault("allow_retry_on_ambiguous", False)
        return await self.request("POST", url, **kwargs)
