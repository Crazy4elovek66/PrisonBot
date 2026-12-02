"""Роутер профиля пользователя, саморегистрации, слотов и листа ожидания."""

from __future__ import annotations

import hmac
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException, Request, status

from bot.handlers import bot_context
from core.config import settings
from core.database import (
    ensure_primary_admin_account,
    get_account_by_id,
    get_account_by_tg_id,
    get_engine,
    get_slot_capacity_stats,
    get_waitlist_position,
    register_or_get_telegram_user,
)
from web.auth import (
    AuthPrincipal,
    is_admin_token_allowed,
    parse_telegram_init_data,
    resolve_auth_principal,
)

public_subrouter = APIRouter(tags=["account"])


def _resolve_db_engine():
    return getattr(bot_context, "db_engine", None) or get_engine()


async def _require_account_caller(
    request: Request,
    x_telegram_init_data: Optional[str],
    x_admin_token: Optional[str],
) -> AuthPrincipal:
    if x_admin_token:
        if not is_admin_token_allowed():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Admin access disabled with insecure default token",
            )
        if settings.WEB_ADMIN_TOKEN and hmac.compare_digest(x_admin_token, settings.WEB_ADMIN_TOKEN):
            principal = await resolve_auth_principal(request=request, x_admin_token=x_admin_token)
            if principal is not None:
                return principal
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized: Invalid admin token")

    if x_telegram_init_data:
        principal = await resolve_auth_principal(request=request, x_telegram_init_data=x_telegram_init_data)
        if principal is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Invalid Telegram WebApp signature",
            )
        return principal

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized: Authentication required (X-Telegram-Init-Data or X-Admin-Token)",
    )


@public_subrouter.get("/account/me")
async def get_account_me(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Возвращает профиль доступа текущего Telegram-пользователя или суперадмина и сводку слотов."""
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()

    acc = None
    if principal.tg_id is not None:
        acc = await get_account_by_tg_id(principal.tg_id, engine=eng)
    if acc is None and principal.account_id is not None:
        acc = await get_account_by_id(principal.account_id, engine=eng)

    waitlist_pos = None
    if acc is not None and acc.status == "waitlisted":
        waitlist_pos = await get_waitlist_position(acc.id, engine=eng)

    slots = await get_slot_capacity_stats(engine=eng)
    return {
        "ok": True,
        "registered": acc is not None,
        "account_id": acc.id if acc is not None else principal.account_id,
        "tg_id": principal.tg_id,
        "role": acc.role if acc is not None else principal.role,
        "status": acc.status if acc is not None else principal.account_status,
        "tier": acc.tier if acc is not None else principal.tier,
        "priority_score": int(acc.priority_score) if acc is not None else 0,
        "waitlist_position": waitlist_pos,
        "is_superadmin": bool(principal.is_superadmin),
        "slots": slots,
    }


@public_subrouter.post("/account/register")
async def post_account_register(
    request: Request,
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Открытая саморегистрация из Telegram Mini App (выделяет слот или ставит в лист ожидания)."""
    principal = await _require_account_caller(request, x_telegram_init_data, x_admin_token)
    eng = _resolve_db_engine()

    if principal.actor_type == "admin_token" and principal.tg_id is None:
        acc = await ensure_primary_admin_account(engine=eng)
        slots = await get_slot_capacity_stats(engine=eng)
        return {
            "ok": True,
            "registered": True,
            "created": False,
            "account_id": acc.id,
            "tg_id": acc.owner_tg_id,
            "role": acc.role,
            "status": acc.status,
            "tier": acc.tier,
            "priority_score": int(acc.priority_score),
            "waitlist_position": None,
            "registration_closed": False,
            "is_superadmin": True,
            "slots": slots,
        }

    username: Optional[str] = None
    nickname: Optional[str] = None
    if x_telegram_init_data:
        parsed = parse_telegram_init_data(x_telegram_init_data, settings.TG_BOT_TOKEN)
        if parsed and isinstance(parsed.get("user"), dict):
            user_obj = parsed["user"]
            username = user_obj.get("username")
            first_name = str(user_obj.get("first_name") or "").strip()
            last_name = str(user_obj.get("last_name") or "").strip()
            nickname = " ".join(p for p in (first_name, last_name) if p) or None

    res = await register_or_get_telegram_user(
        tg_id=int(principal.tg_id),
        username=username,
        nickname=nickname,
        engine=eng,
    )
    acc = res["account"]
    return {
        "ok": not res["registration_closed"],
        "registered": acc is not None,
        "created": bool(res["created"]),
        "account_id": res["account_id"],
        "tg_id": principal.tg_id,
        "role": res["role"],
        "status": res["status"],
        "tier": res["tier"],
        "priority_score": int(res["priority_score"]),
        "waitlist_position": res["waitlist_position"],
        "registration_closed": bool(res["registration_closed"]),
        "is_superadmin": bool(res["role"] == "superadmin"),
        "slots": res["slots"],
    }
