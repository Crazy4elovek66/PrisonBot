import base64
import hmac
import hashlib
import json
import logging
import secrets
import time
import urllib.parse
from typing import Dict, List, Optional
from fastapi import Header, HTTPException, Query, Request, status
from core.config import settings

logger = logging.getLogger(__name__)

_LIVE_TICKETS: Dict[str, float] = {}

ADMIN_SESSION_COOKIE_NAME = "prisonbot_admin_session"
ADMIN_SESSION_TTL_SEC = 7 * 86400


class _AdminLoginRateLimiter:
    """In-memory анти-брутфорс ограничитель попыток входа в /admin по IP."""

    def __init__(self, max_attempts: int = 5, window_sec: float = 300.0) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_sec = max(10.0, float(window_sec))
        self._failures: Dict[str, List[float]] = {}

    def _prune(self, ip: str, now: float) -> List[float]:
        cutoff = now - self.window_sec
        items = [t for t in self._failures.get(ip, []) if t > cutoff]
        if items:
            self._failures[ip] = items
        else:
            self._failures.pop(ip, None)
        return items

    def check_allowed(self, ip: str) -> tuple[bool, int]:
        now = time.monotonic()
        items = self._prune(ip, now)
        if len(items) >= self.max_attempts:
            oldest = items[0]
            retry_after = max(1, int(self.window_sec - (now - oldest)))
            return False, retry_after
        return True, 0

    def record_failure(self, ip: str) -> tuple[bool, int]:
        now = time.monotonic()
        items = self._prune(ip, now)
        items.append(now)
        self._failures[ip] = items
        if len(items) >= self.max_attempts:
            oldest = items[0]
            retry_after = max(1, int(self.window_sec - (now - oldest)))
            return False, retry_after
        return True, 0

    def reset(self, ip: str) -> None:
        self._failures.pop(ip, None)

    def clear_all(self) -> None:
        self._failures.clear()


admin_login_rate_limiter = _AdminLoginRateLimiter(max_attempts=5, window_sec=300.0)


def is_trusted_proxy_ip(peer_ip: Optional[str]) -> bool:
    """Checks whether peer_ip belongs to TRUSTED_PROXIES (normalizing ::ffff: IPv4-mapped IPv6)."""
    ip = str(peer_ip or "").strip()
    if not ip:
        return False
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    trusted_raw = getattr(settings, "TRUSTED_PROXIES", "") or ""
    trusted = set()
    for x in trusted_raw.split(","):
        t = x.strip()
        if not t:
            continue
        if t.startswith("::ffff:"):
            t = t[7:]
        trusted.add(t)
    return ip in trusted


def get_client_ip(request: Optional[Request]) -> str:
    if request is None:
        return "unknown"
    peer_ip = str(request.client.host).strip() if (request.client and request.client.host) else ""
    if not peer_ip:
        return "unknown"
    if peer_ip.startswith("::ffff:"):
        peer_ip = peer_ip[7:]

    if not is_trusted_proxy_ip(peer_ip):
        return peer_ip

    x_real_ip = (request.headers.get("x-real-ip") or "").strip()
    if x_real_ip and not is_trusted_proxy_ip(x_real_ip):
        return x_real_ip[7:] if x_real_ip.startswith("::ffff:") else x_real_ip

    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        for ip in reversed(parts):
            norm = ip[7:] if ip.startswith("::ffff:") else ip
            if not is_trusted_proxy_ip(norm):
                return norm
        if parts:
            return parts[0]

    return peer_ip


def is_admin_token_allowed() -> bool:
    """Fail-closed check: blocks default/empty WEB_ADMIN_TOKEN when DEBUG=False."""
    if getattr(settings, "DEBUG", False) or getattr(settings, "ALLOW_INSECURE_DEFAULT_TOKEN", False):
        return True
    token = str(getattr(settings, "WEB_ADMIN_TOKEN", "") or "").strip()
    return bool(token) and token != "prison_local_admin"


def _admin_cookie_secret() -> bytes:
    explicit = str(getattr(settings, "ADMIN_COOKIE_SECRET", "") or "").strip()
    if explicit:
        return explicit.encode("utf-8")
    token = str(getattr(settings, "WEB_ADMIN_TOKEN", "") or "").strip()
    return hmac.new(b"prisonbot-admin-cookie-v2", token.encode("utf-8"), hashlib.sha256).digest()


def create_admin_session_cookie(ttl_sec: int = ADMIN_SESSION_TTL_SEC) -> str:
    """Генерирует подписанную HMAC-SHA256 админ-сессию для HttpOnly cookie."""
    if not is_admin_token_allowed():
        raise ValueError("WEB_ADMIN_TOKEN is insecure or not configured")
    token = str(settings.WEB_ADMIN_TOKEN or "").strip()
    if not token:
        raise ValueError("WEB_ADMIN_TOKEN is not configured")
    now = int(time.time())
    payload = {
        "role": "admin",
        "iat": now,
        "exp": now + max(60, int(ttl_sec)),
        "nonce": secrets.token_hex(8),
    }
    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64_payload = base64.urlsafe_b64encode(raw_json).decode("ascii").rstrip("=")
    sig = hmac.new(_admin_cookie_secret(), b64_payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64_payload}.{sig}"


def verify_admin_session_cookie(cookie_val: Optional[str]) -> Optional[Dict[str, object]]:
    """Проверяет подпись и срок действия cookie prisonbot_admin_session."""
    if not is_admin_token_allowed():
        return None
    token = str(settings.WEB_ADMIN_TOKEN or "").strip()
    if not token or not cookie_val or "." not in cookie_val:
        return None
    try:
        b64_payload, received_sig = cookie_val.split(".", 1)
        expected_sig = hmac.new(_admin_cookie_secret(), b64_payload.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_sig, received_sig):
            return None
        padded = b64_payload + "=" * ((4 - len(b64_payload) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if payload.get("role") != "admin":
            return None
        exp = int(payload.get("exp") or 0)
        if exp <= int(time.time()):
            return None
        return payload
    except Exception:
        return None


def issue_live_ticket(ttl_sec: float = 60.0) -> str:
    """Выпускает одноразовый короткоживущий тикет для SSE /api/v1/live/stream (без утечки токена в URL)."""
    now = time.monotonic()
    expired = [k for k, exp in _LIVE_TICKETS.items() if exp < now]
    for k in expired:
        _LIVE_TICKETS.pop(k, None)
    if len(_LIVE_TICKETS) >= 1000:
        remove_count = max(1, len(_LIVE_TICKETS) // 5)
        oldest_keys = [k for k, _ in sorted(_LIVE_TICKETS.items(), key=lambda kv: kv[1])[:remove_count]]
        for k in oldest_keys:
            _LIVE_TICKETS.pop(k, None)
    ticket = secrets.token_urlsafe(24)
    _LIVE_TICKETS[ticket] = now + max(5.0, float(ttl_sec))
    return ticket


def consume_live_ticket(ticket: Optional[str]) -> bool:
    if not ticket:
        return False
    now = time.monotonic()
    expired = [k for k, exp in _LIVE_TICKETS.items() if exp < now]
    for k in expired:
        _LIVE_TICKETS.pop(k, None)
    exp = _LIVE_TICKETS.pop(ticket, None)
    return exp is not None and exp >= now


def validate_telegram_init_data(
    init_data: str,
    bot_token: str,
    admin_id: int,
    *,
    max_age_sec: Optional[int] = None,
    now_ts: Optional[int] = None,
) -> bool:
    """
    Валидация подписи initData из Telegram Mini App по официальному алгоритму HMAC-SHA256:
    1. Извлекается hash.
    2. Все остальные параметры сортируются по алфавиту и соединяются через \n.
    3. Вычисляется secret_key = HMAC_SHA256(b"WebAppData", bot_token).
    4. Вычисляется HMAC_SHA256(secret_key, data_check_string) и сравнивается с hash.
    5. Проверяется свежесть auth_date (защита от бессрочного replay).
    6. Проверяется соответствие user.id == admin_id.
    """
    if not init_data or not bot_token:
        return False

    try:
        parsed = urllib.parse.parse_qsl(init_data, keep_blank_values=True)
        params = dict(parsed)
        received_hash = params.pop("hash", None)
        if not received_hash:
            return False

        # Формирование строки проверки
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))

        # Вычисление секретного ключа и хеша
        secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

        if not hmac.compare_digest(calculated_hash, received_hash):
            return False

        # Проверка auth_date (защита от replay и дат из будущего)
        auth_date_raw = params.get("auth_date")
        if not auth_date_raw:
            return False
        try:
            auth_date = int(auth_date_raw)
        except (TypeError, ValueError):
            return False

        effective_now = int(now_ts if now_ts is not None else time.time())
        effective_max_age = int(
            max_age_sec if max_age_sec is not None else getattr(settings, "TG_INIT_DATA_MAX_AGE_SEC", 86400)
        )
        if auth_date > effective_now + 60:
            return False
        if effective_max_age > 0 and (effective_now - auth_date) > effective_max_age:
            return False

        # Проверка ID пользователя
        user_raw = params.get("user")
        if user_raw:
            user_data = json.loads(user_raw)
            user_id = user_data.get("id")
            if admin_id > 0 and user_id != admin_id:
                return False

        return True
    except Exception:
        return False


async def verify_admin(
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> bool:
    """
    FastAPI зависимость авторизации:
    - Проверяет заголовок X-Admin-Token
    - ИЛИ проверяет заголовок X-Telegram-Init-Data (для Telegram Mini App)
    """
    effective_admin_token = x_admin_token
    effective_init_data = x_telegram_init_data

    # 1. Проверка токена браузера (если разрешен и совпадает с WEB_ADMIN_TOKEN)
    if effective_admin_token:
        if not is_admin_token_allowed():
            logger.error("Admin token rejected: WEB_ADMIN_TOKEN is default/empty while DEBUG=False")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Admin access disabled with insecure default token",
            )
        if settings.WEB_ADMIN_TOKEN and hmac.compare_digest(effective_admin_token, settings.WEB_ADMIN_TOKEN):
            return True

    # 2. Проверка Telegram WebApp initData
    if effective_init_data:
        if validate_telegram_init_data(effective_init_data, settings.TG_BOT_TOKEN, settings.ADMIN_TG_ID):
            return True
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Invalid Telegram WebApp signature or unauthorized user",
        )

    if effective_admin_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid admin token",
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized: Authentication required (X-Telegram-Init-Data or X-Admin-Token)",
    )


async def get_admin_actor(
    request: Request = None,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Optional[str]:
    """
    Возвращает идентификатор актора-администратора или None, если запрос не от админа:
    1. Валидная HttpOnly cookie prisonbot_admin_session -> "cookie_admin"
    2. Валидный X-Admin-Token -> "token_admin"
    3. Валидный X-Telegram-Init-Data при ADMIN_TG_ID > 0 -> f"tg_admin:{ADMIN_TG_ID}"
    """
    if request is not None:
        cookie_val = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
        if verify_admin_session_cookie(cookie_val):
            return "cookie_admin"

    tok_hdr = x_admin_token if isinstance(x_admin_token, str) else (request.headers.get("X-Admin-Token") if request is not None else None)
    init_hdr = x_telegram_init_data if isinstance(x_telegram_init_data, str) else (request.headers.get("X-Telegram-Init-Data") if request is not None else None)

    if tok_hdr and is_admin_token_allowed() and settings.WEB_ADMIN_TOKEN and hmac.compare_digest(tok_hdr, settings.WEB_ADMIN_TOKEN):
        return "token_admin"

    if init_hdr and settings.ADMIN_TG_ID > 0:
        if validate_telegram_init_data(init_hdr, settings.TG_BOT_TOKEN, settings.ADMIN_TG_ID):
            return f"tg_admin:{settings.ADMIN_TG_ID}"

    return None


async def is_admin_request(
    request: Request = None,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> bool:
    """Определяет, обладает ли текущий запрос правами администратора."""
    actor = await get_admin_actor(
        request=request,
        x_telegram_init_data=x_telegram_init_data,
        x_admin_token=x_admin_token,
    )
    return actor is not None


async def require_admin(
    request: Request = None,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> bool:
    """FastAPI-зависимость строгой проверки админ-прав (возвращает 403 Forbidden для не-админов)."""
    if await is_admin_request(
        request=request,
        x_telegram_init_data=x_telegram_init_data,
        x_admin_token=x_admin_token,
    ):
        return True
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Forbidden: Admin privileges required",
    )


async def verify_live_stream_auth(
    request: Request = None,
    ticket: Optional[str] = Query(None, alias="ticket"),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> bool:
    """Авторизация для SSE /live/stream: одноразовый ?ticket=..., заголовки или валидная админ-cookie."""
    if ticket is not None:
        if consume_live_ticket(ticket):
            return True
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid or expired SSE ticket",
        )
    if request is not None:
        cookie_val = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
        if verify_admin_session_cookie(cookie_val):
            return True
    return await verify_admin(
        x_telegram_init_data=x_telegram_init_data,
        x_admin_token=x_admin_token,
    )
