import base64
import hmac
import hashlib
import json
import logging
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from fastapi import Header, HTTPException, Query, Request, status
from core.config import settings

logger = logging.getLogger(__name__)

_LIVE_TICKETS: Dict[str, Tuple[float, int, bool]] = {}


@dataclass
class AuthPrincipal:
    actor_type: str
    is_superadmin: bool
    tg_id: Optional[int] = None
    tg_username: Optional[str] = None
    account_id: Optional[int] = None
    account_status: str = "active"
    role: str = "user"
    tier: str = "free"
    is_demo: bool = False
    demo_expires_at: Optional[str] = None


DEMO_READONLY_DETAIL = "Демо-режим (только просмотр): изменение настроек и запуск действий отключены."
_DEMO_POST_WHITELIST_SUFFIXES = ("/api/v1/live/ticket", "/api/v1/auth/telegram")
_DEMO_BLOCKED_GET_MARKERS = ("/api/v1/admin", "/admin/", "/api/v1/logs")


def is_demo_mutation_allowed(method: str, path: str) -> bool:
    m = str(method or "GET").upper()
    if m in ("GET", "HEAD", "OPTIONS"):
        return True
    norm_path = str(path or "").rstrip("/")
    return any(norm_path.endswith(sfx) for sfx in _DEMO_POST_WHITELIST_SUFFIXES)


def is_demo_sensitive_get_blocked(path: str) -> bool:
    norm_path = str(path or "").lower()
    if norm_path.endswith("/admin"):
        return True
    return any(marker in norm_path for marker in _DEMO_BLOCKED_GET_MARKERS)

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

    def clear(self) -> None:
        self.clear_all()


admin_login_rate_limiter = _AdminLoginRateLimiter(max_attempts=5, window_sec=300.0)


class _ApiSlidingWindowRateLimiter:
    """In-memory sliding-window rate limiter с TTL-очисткой бакетов без утечек памяти."""

    def __init__(self, max_requests: int = 60, window_sec: float = 60.0, max_buckets: int = 4096) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_sec = max(1.0, float(window_sec))
        self.max_buckets = max(64, int(max_buckets))
        self._hits: Dict[str, List[float]] = {}
        self._last_gc: float = 0.0

    def _gc_if_needed(self, now: float) -> None:
        if len(self._hits) < self.max_buckets and (now - self._last_gc) < 60.0:
            return
        self._last_gc = now
        cutoff = now - self.window_sec
        for k in [key for key, ts_list in self._hits.items() if not ts_list or ts_list[-1] <= cutoff]:
            self._hits.pop(k, None)
        while len(self._hits) > self.max_buckets:
            oldest_key = next(iter(self._hits))
            self._hits.pop(oldest_key, None)

    def check_and_record(self, key: str, *, limit: Optional[int] = None) -> tuple[bool, int]:
        now = time.monotonic()
        self._gc_if_needed(now)
        eff_limit = max(1, int(limit if limit is not None else self.max_requests))
        cutoff = now - self.window_sec
        items = [t for t in self._hits.get(key, []) if t > cutoff]
        if len(items) >= eff_limit:
            self._hits[key] = items
            retry_after = max(1, int(self.window_sec - (now - items[0])))
            return False, retry_after
        items.append(now)
        self._hits[key] = items
        return True, 0

    def clear_all(self) -> None:
        self._hits.clear()

    def clear(self) -> None:
        self.clear_all()

    def reset(self) -> None:
        self.clear_all()


onboarding_rate_limiter = _ApiSlidingWindowRateLimiter(max_requests=15, window_sec=60.0)
api_post_rate_limiter = _ApiSlidingWindowRateLimiter(max_requests=60, window_sec=60.0)


def get_rate_limit_bucket_key(
    request: Request,
    *,
    category: str,
    base_limit: int,
) -> tuple[str, int]:
    """
    Формирует изолированный ключ бакета rate-limiter:
    - админ (валидная cookie или X-Admin-Token) -> отдельный контур с повышенным лимитом;
    - авторизованный Telegram Mini App пользователь (валидный X-Telegram-Init-Data) -> по tg_id;
    - неавторизованный запрос -> по реальному клиентскому IP (с учетом Nginx X-Real-IP / X-Forwarded-For).
    """
    ip = get_client_ip(request)
    cookie_val = request.cookies.get(ADMIN_SESSION_COOKIE_NAME)
    if cookie_val and verify_admin_session_cookie(cookie_val):
        admin_lim = max(int(base_limit), int(getattr(settings, "API_ADMIN_RATE_LIMIT_PER_MIN", 300) or 300))
        return f"{category}:admin:{ip}", admin_lim

    tok_hdr = request.headers.get("x-admin-token")
    if tok_hdr and is_admin_token_allowed() and settings.WEB_ADMIN_TOKEN and hmac.compare_digest(tok_hdr, settings.WEB_ADMIN_TOKEN):
        admin_lim = max(int(base_limit), int(getattr(settings, "API_ADMIN_RATE_LIMIT_PER_MIN", 300) or 300))
        return f"{category}:admin:{ip}", admin_lim

    init_hdr = (request.headers.get("x-telegram-init-data") or "").strip()
    if init_hdr and getattr(settings, "TG_BOT_TOKEN", ""):
        verified = _verify_init_data_hmac_and_date(init_hdr, settings.TG_BOT_TOKEN)
        if verified is not None:
            params, _ = verified
            try:
                user_data = json.loads(params.get("user") or "{}")
                tg_id = int(user_data.get("id") or 0)
            except Exception:
                tg_id = 0
            if tg_id > 0:
                return f"{category}:tg:{tg_id}", int(base_limit)

    return f"{category}:ip:{ip}", int(base_limit)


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
    explicit = (
        str(getattr(settings, "WEB_COOKIE_SECRET", "") or "").strip()
        or str(getattr(settings, "ADMIN_COOKIE_SECRET", "") or "").strip()
    )
    if explicit:
        if not getattr(settings, "DEBUG", False) and not getattr(settings, "ALLOW_INSECURE_DEFAULT_TOKEN", False):
            enc_key = str(getattr(settings, "SECRETS_ENCRYPTION_KEY", "") or "").strip()
            if explicit in ("local", "prison_local_admin") or (enc_key and explicit == enc_key):
                raise ValueError("WEB_COOKIE_SECRET must not be default or equal SECRETS_ENCRYPTION_KEY")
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


def _unpack_live_ticket(entry: Any) -> Tuple[float, int, bool, bool, Optional[int]]:
    if isinstance(entry, (tuple, list)):
        exp = float(entry[0])
        acc_id = int(entry[1]) if len(entry) > 1 else 1
        is_sup = bool(entry[2]) if len(entry) > 2 else True
        is_demo = bool(entry[3]) if len(entry) > 3 else False
        tg_id = int(entry[4]) if (len(entry) > 4 and entry[4] is not None) else None
        return exp, acc_id, is_sup, is_demo, tg_id
    return float(entry), 1, True, False, None


def issue_live_ticket(
    ttl_sec: float = 60.0,
    *,
    account_id: int = 1,
    is_superadmin: bool = True,
    is_demo: bool = False,
    tg_id: Optional[int] = None,
) -> str:
    """Выпускает одноразовый короткоживущий тикет для SSE /api/v1/live/stream (без утечки токена в URL)."""
    now = time.monotonic()
    expired = [k for k, v in _LIVE_TICKETS.items() if _unpack_live_ticket(v)[0] < now]
    for k in expired:
        _LIVE_TICKETS.pop(k, None)
    if len(_LIVE_TICKETS) >= 1000:
        remove_count = max(1, len(_LIVE_TICKETS) // 5)
        oldest_keys = [
            k for k, _ in sorted(_LIVE_TICKETS.items(), key=lambda kv: _unpack_live_ticket(kv[1])[0])[:remove_count]
        ]
        for k in oldest_keys:
            _LIVE_TICKETS.pop(k, None)
    ticket = secrets.token_urlsafe(24)
    _LIVE_TICKETS[ticket] = (
        now + max(5.0, float(ttl_sec)),
        int(account_id),
        bool(is_superadmin),
        bool(is_demo),
        int(tg_id) if tg_id is not None else None,
    )
    return ticket


def consume_live_ticket_info(ticket: Optional[str]) -> Optional[Dict[str, Any]]:
    if not ticket:
        return None
    now = time.monotonic()
    expired = [k for k, v in _LIVE_TICKETS.items() if _unpack_live_ticket(v)[0] < now]
    for k in expired:
        _LIVE_TICKETS.pop(k, None)
    entry = _LIVE_TICKETS.pop(ticket, None)
    if entry is None:
        return None
    exp, acc_id, is_sup, is_demo, tg_id = _unpack_live_ticket(entry)
    if exp < now:
        return None
    return {
        "account_id": int(acc_id),
        "is_superadmin": bool(is_sup),
        "is_demo": bool(is_demo),
        "tg_id": tg_id,
    }


def consume_live_ticket(ticket: Optional[str]) -> bool:
    return consume_live_ticket_info(ticket) is not None


def revoke_live_tickets_for_account(account_id: int) -> int:
    """Удаляет все неиспользованные SSE-тикеты указанного аккаунта (например при его удалении)."""
    target_id = int(account_id)
    to_del = [k for k, v in _LIVE_TICKETS.items() if _unpack_live_ticket(v)[1] == target_id]
    for k in to_del:
        _LIVE_TICKETS.pop(k, None)
    return len(to_del)


def _extract_tg_id_hint(params: Dict[str, str]) -> Optional[int]:
    try:
        user_raw = params.get("user")
        if not user_raw:
            return None
        user_data = json.loads(user_raw)
        if isinstance(user_data, dict) and user_data.get("id") is not None:
            uid = int(user_data["id"])
            return uid if uid > 0 else None
    except Exception:
        return None
    return None


def _log_auth_failure(
    request: Optional[Request],
    status_code: int,
    reason: str,
    *,
    tg_id: Optional[int] = None,
    auth_date_age_sec: Optional[int] = None,
) -> None:
    path = str(getattr(getattr(request, "url", None), "path", "") or "-")
    ua = ""
    if request is not None:
        ua = str(request.headers.get("user-agent") or "")[:120]
    logger.warning(
        "WebApp auth rejected: path=%s status=%s reason=%s tg_id=%s auth_date_age_sec=%s ua=%r",
        path,
        int(status_code),
        reason,
        tg_id if tg_id is not None else "-",
        auth_date_age_sec if auth_date_age_sec is not None else "-",
        ua,
    )


def _verify_init_data_hmac_and_date_with_reason(
    init_data: str,
    bot_token: str,
    *,
    max_age_sec: Optional[int] = None,
    now_ts: Optional[int] = None,
) -> Tuple[Optional[Tuple[Dict[str, str], int]], str, Optional[int], Optional[int]]:
    if not init_data or not bot_token:
        return None, "missing_init_data", None, None
    try:
        parsed = urllib.parse.parse_qsl(init_data, keep_blank_values=True)
        params = dict(parsed)
        tg_id_hint = _extract_tg_id_hint(params)
        received_hash = params.pop("hash", None)
        if not received_hash:
            return None, "missing_hash", tg_id_hint, None

        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated_hash, received_hash):
            return None, "bad_hmac", tg_id_hint, None

        auth_date_raw = params.get("auth_date")
        if not auth_date_raw:
            return None, "missing_auth_date", tg_id_hint, None
        try:
            auth_date = int(auth_date_raw)
        except (TypeError, ValueError):
            return None, "bad_auth_date", tg_id_hint, None

        effective_now = int(now_ts if now_ts is not None else time.time())
        age_sec = effective_now - auth_date
        effective_max_age = int(
            max_age_sec if max_age_sec is not None else getattr(settings, "TG_INIT_DATA_MAX_AGE_SEC", 86400)
        )
        if auth_date > effective_now + 120:
            return None, "future_auth_date", tg_id_hint, age_sec
        if effective_max_age > 0 and age_sec > effective_max_age:
            return None, "expired_auth_date", tg_id_hint, age_sec
        return (params, auth_date), "ok", tg_id_hint, age_sec
    except Exception:
        return None, "malformed_init_data", None, None


def _verify_init_data_hmac_and_date(
    init_data: str,
    bot_token: str,
    *,
    max_age_sec: Optional[int] = None,
    now_ts: Optional[int] = None,
) -> Optional[Tuple[Dict[str, str], int]]:
    verified, _, _, _ = _verify_init_data_hmac_and_date_with_reason(
        init_data,
        bot_token,
        max_age_sec=max_age_sec,
        now_ts=now_ts,
    )
    return verified


def parse_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_sec: Optional[int] = None,
    now_ts: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Проверяет HMAC-SHA256 и свежесть auth_date, возвращает данные Telegram-пользователя."""
    verified = _verify_init_data_hmac_and_date(
        init_data,
        bot_token,
        max_age_sec=max_age_sec,
        now_ts=now_ts,
    )
    if verified is None:
        return None
    params, auth_date = verified
    user_raw = params.get("user")
    if not user_raw:
        return None
    try:
        user_data = json.loads(user_raw)
        if not isinstance(user_data, dict):
            return None
        user_id = int(user_data["id"])
        if user_id <= 0:
            return None
        return {
            "user": user_data,
            "user_id": user_id,
            "auth_date": auth_date,
            "params": params,
        }
    except Exception:
        return None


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
    verified = _verify_init_data_hmac_and_date(
        init_data,
        bot_token,
        max_age_sec=max_age_sec,
        now_ts=now_ts,
    )
    if verified is None:
        return False
    params, _ = verified
    try:
        user_raw = params.get("user")
        if user_raw:
            user_data = json.loads(user_raw)
            user_id = user_data.get("id")
            if admin_id > 0 and user_id != admin_id:
                return False
        return True
    except Exception:
        return False


async def _lookup_account_by_tg_id_safe(tg_id: int):
    try:
        from sqlalchemy import select
        from bot.handlers import bot_context
        from core.database import get_engine, get_session
        from core.models import Account

        eng = getattr(bot_context, "db_engine", None) or get_engine()
        async with get_session(eng) as session:
            res = await session.execute(select(Account).where(Account.owner_tg_id == int(tg_id)))
            acc = res.scalar_one_or_none()
            if acc is not None:
                session.expunge(acc)
            return acc
    except Exception:
        return None


async def _is_multiuser_mode_active() -> bool:
    """Возвращает True, если задан ADMIN_TG_ID или у Account #1 привязан owner_tg_id."""
    if int(getattr(settings, "ADMIN_TG_ID", 0) or 0) > 0:
        return True
    try:
        from sqlalchemy import select
        from bot.handlers import bot_context
        from core.database import get_engine, get_session
        from core.models import Account

        eng = getattr(bot_context, "db_engine", None) or get_engine()
        async with get_session(eng) as session:
            res = await session.execute(select(Account.owner_tg_id).where(Account.id == 1))
            owner = res.scalar_one_or_none()
            return owner is not None
    except Exception:
        return False


async def resolve_auth_principal(
    request: Request = None,
    x_telegram_init_data: Optional[str] = None,
    x_admin_token: Optional[str] = None,
) -> Optional[AuthPrincipal]:
    """Определяет текущего актора (superadmin, зарегистрированный пользователь или гость)."""
    req_obj = request if isinstance(request, Request) else None
    tok_hdr = x_admin_token if isinstance(x_admin_token, str) else (req_obj.headers.get("X-Admin-Token") if req_obj is not None else None)
    init_hdr = x_telegram_init_data if isinstance(x_telegram_init_data, str) else (req_obj.headers.get("X-Telegram-Init-Data") if req_obj is not None else None)

    if tok_hdr:
        if is_admin_token_allowed() and settings.WEB_ADMIN_TOKEN and hmac.compare_digest(tok_hdr, settings.WEB_ADMIN_TOKEN):
            return AuthPrincipal(
                actor_type="admin_token",
                is_superadmin=True,
                account_id=1,
                account_status="active",
                role="superadmin",
                tier="admin",
            )
        if not init_hdr:
            return None

    if init_hdr:
        parsed = parse_telegram_init_data(init_hdr, settings.TG_BOT_TOKEN)
        if parsed is None:
            return None
        user_id = int(parsed["user_id"])
        tg_username = str((parsed.get("user") or {}).get("username") or "").strip() or None
        admin_tg_id = int(getattr(settings, "ADMIN_TG_ID", 0) or 0)
        if admin_tg_id > 0 and user_id == admin_tg_id:
            try:
                from core.db.accounts_repo import touch_webapp_open
                await touch_webapp_open(1, throttle_sec=60.0)
            except Exception:
                pass
            return AuthPrincipal(
                actor_type="tg_superadmin",
                is_superadmin=True,
                tg_id=user_id,
                tg_username=tg_username,
                account_id=1,
                account_status="active",
                role="superadmin",
                tier="admin",
            )
        acc = await _lookup_account_by_tg_id_safe(user_id)
        if acc is not None:
            try:
                from core.db.accounts_repo import touch_webapp_open
                await touch_webapp_open(int(acc.id), throttle_sec=60.0)
            except Exception:
                pass
            return AuthPrincipal(
                actor_type="tg_user",
                is_superadmin=(acc.role == "superadmin"),
                tg_id=user_id,
                tg_username=tg_username or getattr(acc, "owner_username", None),
                account_id=int(acc.id),
                account_status=str(acc.status or "active"),
                role=str(acc.role or "user"),
                tier=str(acc.tier or "free"),
            )
        try:
            from core.demo_access import get_active_demo_grant, resolve_effective_donor_id
            demo_grant = await get_active_demo_grant(user_id)
        except Exception:
            demo_grant = None
        if demo_grant is not None:
            donor_id = resolve_effective_donor_id(demo_grant)
            exp_iso = demo_grant.expires_at.isoformat() if demo_grant.expires_at else None
            return AuthPrincipal(
                actor_type="tg_demo",
                is_superadmin=False,
                tg_id=user_id,
                tg_username=tg_username,
                account_id=donor_id,
                account_status="active",
                role="demo",
                tier="demo",
                is_demo=True,
                demo_expires_at=exp_iso,
            )
        return AuthPrincipal(
            actor_type="tg_unregistered",
            is_superadmin=False,
            tg_id=user_id,
            tg_username=tg_username,
            account_id=None,
            account_status="unregistered",
            role="guest",
            tier="free",
        )

    if req_obj is not None:
        cookie_val = req_obj.cookies.get(ADMIN_SESSION_COOKIE_NAME)
        if verify_admin_session_cookie(cookie_val):
            return AuthPrincipal(
                actor_type="admin_cookie",
                is_superadmin=True,
                account_id=1,
                account_status="active",
                role="superadmin",
                tier="admin",
            )

    return None


async def verify_admin(
    request: Request = None,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> bool:
    """
    FastAPI зависимость авторизации:
    - Проверяет заголовок X-Admin-Token
    - ИЛИ проверяет заголовок X-Telegram-Init-Data (для Telegram Mini App, включая зарегистрированных пользователей)
    """
    req_obj = request if isinstance(request, Request) else None
    effective_admin_token = x_admin_token if isinstance(x_admin_token, str) else (req_obj.headers.get("X-Admin-Token") if req_obj is not None else None)
    effective_init_data = x_telegram_init_data if isinstance(x_telegram_init_data, str) else (req_obj.headers.get("X-Telegram-Init-Data") if req_obj is not None else None)

    # 1. Проверка токена браузера (если разрешен и совпадает с WEB_ADMIN_TOKEN)
    if effective_admin_token:
        if not is_admin_token_allowed():
            logger.error("Admin token rejected: WEB_ADMIN_TOKEN is default/empty while DEBUG=False")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Admin access disabled with insecure default token",
            )
        if settings.WEB_ADMIN_TOKEN and hmac.compare_digest(effective_admin_token, settings.WEB_ADMIN_TOKEN):
            if req_obj is not None:
                req_obj.state.principal = AuthPrincipal(
                    actor_type="admin_token",
                    is_superadmin=True,
                    account_id=1,
                    account_status="active",
                    role="superadmin",
                    tier="admin",
                )
            return True

    # 2. Проверка Telegram WebApp initData
    if effective_init_data:
        principal = getattr(req_obj.state, "principal", None) if req_obj is not None else None
        if principal is None:
            principal = await resolve_auth_principal(
                request=req_obj,
                x_telegram_init_data=effective_init_data,
                x_admin_token=None,
            )
        if principal is None:
            _, reason, tg_id_hint, age_sec = _verify_init_data_hmac_and_date_with_reason(
                effective_init_data, settings.TG_BOT_TOKEN
            )
            if reason in ("expired_auth_date", "future_auth_date"):
                _log_auth_failure(
                    req_obj,
                    status.HTTP_401_UNAUTHORIZED,
                    reason,
                    tg_id=tg_id_hint,
                    auth_date_age_sec=age_sec,
                )
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=f"Unauthorized: {reason}",
                )
            _log_auth_failure(
                req_obj,
                status.HTTP_403_FORBIDDEN,
                reason if reason != "ok" else "bad_hmac",
                tg_id=tg_id_hint,
                auth_date_age_sec=age_sec,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Invalid Telegram WebApp signature or unauthorized user",
            )
        if principal.is_superadmin:
            if req_obj is not None:
                req_obj.state.principal = principal
            return True
        if principal.account_id is None:
            if int(getattr(settings, "ADMIN_TG_ID", 0) or 0) > 0:
                _log_auth_failure(req_obj, status.HTTP_403_FORBIDDEN, "account_not_found", tg_id=principal.tg_id)
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Forbidden: Invalid Telegram WebApp signature or unauthorized user",
                )
            _log_auth_failure(req_obj, status.HTTP_401_UNAUTHORIZED, "account_not_found", tg_id=principal.tg_id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: account_deleted_or_unregistered",
            )
        if principal.account_status == "waitlisted":
            _log_auth_failure(req_obj, status.HTTP_403_FORBIDDEN, "account_status_blocked", tg_id=principal.tg_id)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: account_waitlisted",
            )
        if principal.account_status == "suspended":
            _log_auth_failure(req_obj, status.HTTP_403_FORBIDDEN, "account_status_blocked", tg_id=principal.tg_id)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: account_suspended",
            )
        if principal.account_status in ("active", "pending_auth", "paused"):
            if req_obj is not None:
                req_obj.state.principal = principal
            return True
        _log_auth_failure(req_obj, status.HTTP_403_FORBIDDEN, "account_status_blocked", tg_id=principal.tg_id)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Account access restricted",
        )

    if effective_admin_token:
        _log_auth_failure(req_obj, status.HTTP_401_UNAUTHORIZED, "invalid_admin_token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid admin token",
        )

    _log_auth_failure(req_obj, status.HTTP_401_UNAUTHORIZED, "missing_init_data")
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized: Authentication required (X-Telegram-Init-Data or X-Admin-Token)",
    )


def _verify_cookie_origin(request: Request) -> bool:
    """Проверяет совпадение Origin/Referer с Host для cookie-аутентифицированных мутирующих запросов."""
    if request.method.upper() not in ("POST", "PUT", "DELETE", "PATCH"):
        return True
    origin = (request.headers.get("origin") or "").strip()
    referer = (request.headers.get("referer") or "").strip()
    candidate = origin or referer
    if not candidate:
        return True
    host_hdr = (
        (request.headers.get("x-forwarded-host") or request.headers.get("host") or "")
        .split(",")[0]
        .strip()
        .lower()
    )
    if not host_hdr:
        return True
    parsed = urllib.parse.urlsplit(candidate)
    cand_host = (parsed.netloc or "").strip().lower()
    if not cand_host:
        return False
    return cand_host == host_hdr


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
            if _verify_cookie_origin(request):
                return "cookie_admin"
            logger.warning("Rejected cookie_admin auth due to Origin/Referer mismatch")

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
    req_obj = request if isinstance(request, Request) else None
    if ticket is not None:
        info = consume_live_ticket_info(ticket)
        if info is not None:
            if req_obj is not None:
                req_obj.state.sse_ticket_info = info
                req_obj.state.principal = AuthPrincipal(
                    actor_type="sse_ticket",
                    is_superadmin=bool(info["is_superadmin"]),
                    account_id=int(info["account_id"]),
                    account_status="active",
                    role="superadmin" if info["is_superadmin"] else "user",
                    tier="admin" if info["is_superadmin"] else "free",
                    is_demo=bool(info.get("is_demo", False)),
                    tg_id=info.get("tg_id"),
                )
                if not info["is_superadmin"]:
                    raw_acc = req_obj.query_params.get("account_id")
                    if raw_acc is not None and str(raw_acc).strip() != "":
                        try:
                            req_acc = int(raw_acc)
                        except (TypeError, ValueError):
                            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid account_id")
                        if req_acc != int(info["account_id"]):
                            raise HTTPException(
                                status_code=status.HTTP_403_FORBIDDEN,
                                detail="Forbidden: Cross-tenant SSE stream access denied",
                            )
            return True
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid or expired SSE ticket",
        )
    if req_obj is not None:
        cookie_val = req_obj.cookies.get(ADMIN_SESSION_COOKIE_NAME)
        if verify_admin_session_cookie(cookie_val):
            req_obj.state.principal = AuthPrincipal(
                actor_type="admin_cookie",
                is_superadmin=True,
                account_id=1,
                account_status="active",
                role="superadmin",
                tier="admin",
            )
            return True
    return await verify_admin(
        request=req_obj,
        x_telegram_init_data=x_telegram_init_data,
        x_admin_token=x_admin_token,
    )
