import hmac
import hashlib
import json
import secrets
import time
import urllib.parse
from typing import Dict, Optional
from fastapi import Header, HTTPException, Query, status
from core.config import settings

_LIVE_TICKETS: Dict[str, float] = {}


def issue_live_ticket(ttl_sec: float = 60.0) -> str:
    """Выпускает одноразовый короткоживущий тикет для SSE /api/v1/live/stream (без утечки токена в URL)."""
    now = time.monotonic()
    expired = [k for k, exp in _LIVE_TICKETS.items() if exp < now]
    for k in expired:
        _LIVE_TICKETS.pop(k, None)
    if len(_LIVE_TICKETS) > 1000:
        _LIVE_TICKETS.clear()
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


def validate_telegram_init_data(init_data: str, bot_token: str, admin_id: int) -> bool:
    """
    Валидация подписи initData из Telegram Mini App по официальному алгоритму HMAC-SHA256:
    1. Извлекается hash.
    2. Все остальные параметры сортируются по алфавиту и соединяются через \n.
    3. Вычисляется secret_key = HMAC_SHA256(b"WebAppData", bot_token).
    4. Вычисляется HMAC_SHA256(secret_key, data_check_string) и сравнивается с hash.
    5. Проверяется соответствие user.id == admin_id.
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
    query_init_data: Optional[str] = Query(None, alias="init_data"),
    query_admin_token: Optional[str] = Query(None, alias="token"),
) -> bool:
    """
    FastAPI зависимость авторизации:
    - Проверяет заголовок X-Admin-Token или query ?token= (для SSE EventSource)
    - ИЛИ проверяет заголовок X-Telegram-Init-Data / query ?init_data= (для Telegram Mini App)
    """
    effective_admin_token = x_admin_token or query_admin_token
    effective_init_data = x_telegram_init_data or query_init_data

    # 1. Проверка токена браузера (если совпадает с WEB_ADMIN_TOKEN)
    if effective_admin_token and settings.WEB_ADMIN_TOKEN and hmac.compare_digest(effective_admin_token, settings.WEB_ADMIN_TOKEN):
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


async def is_admin_request(
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
    query_init_data: Optional[str] = Query(None, alias="init_data"),
    query_admin_token: Optional[str] = Query(None, alias="token"),
) -> bool:
    """
    Определяет, обладает ли текущий запрос правами администратора:
    - валидный WEB_ADMIN_TOKEN, ИЛИ
    - валидный Telegram initData, где user.id == settings.ADMIN_TG_ID (> 0).
    """
    effective_admin_token = x_admin_token or query_admin_token
    effective_init_data = x_telegram_init_data or query_init_data

    if effective_admin_token and settings.WEB_ADMIN_TOKEN and hmac.compare_digest(effective_admin_token, settings.WEB_ADMIN_TOKEN):
        return True

    if effective_init_data and settings.ADMIN_TG_ID > 0:
        if validate_telegram_init_data(effective_init_data, settings.TG_BOT_TOKEN, settings.ADMIN_TG_ID):
            return True

    return False


async def require_admin(
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
    query_init_data: Optional[str] = Query(None, alias="init_data"),
    query_admin_token: Optional[str] = Query(None, alias="token"),
) -> bool:
    """FastAPI-зависимость строгой проверки админ-прав (возвращает 403 Forbidden для не-админов)."""
    if await is_admin_request(
        x_telegram_init_data=x_telegram_init_data,
        x_admin_token=x_admin_token,
        query_init_data=query_init_data,
        query_admin_token=query_admin_token,
    ):
        return True
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Forbidden: Admin privileges required",
    )


async def verify_live_stream_auth(
    ticket: Optional[str] = Query(None, alias="ticket"),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
    query_init_data: Optional[str] = Query(None, alias="init_data"),
    query_admin_token: Optional[str] = Query(None, alias="token"),
) -> bool:
    """Авторизация для SSE /live/stream: одноразовый ?ticket=... или стандартный verify_admin."""
    if ticket is not None:
        if consume_live_ticket(ticket):
            return True
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid or expired SSE ticket",
        )
    return await verify_admin(
        x_telegram_init_data=x_telegram_init_data,
        x_admin_token=x_admin_token,
        query_init_data=query_init_data,
        query_admin_token=query_admin_token,
    )
