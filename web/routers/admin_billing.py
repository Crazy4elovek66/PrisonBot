"""Админ-API управления подписками и платежами (/api/v1/admin/billing/*)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core.database import get_engine, log_admin_action
from services.billing import (
    admin_grant_subscription,
    admin_revoke_subscription,
    admin_set_subscription_expiry,
    get_admin_billing_overview,
    list_admin_payments,
    list_admin_subscriptions,
)
from web.auth import get_admin_actor, require_admin

logger = logging.getLogger(__name__)

admin_billing_router = APIRouter(
    prefix="/api/v1/admin/billing",
    tags=["admin-billing"],
    dependencies=[Depends(require_admin)],
)


class GrantSubscriptionPayload(BaseModel):
    telegram_id: int = Field(..., gt=0)
    days: int = Field(..., ge=1, le=3650)
    plan_code: str = Field(default="manual", max_length=64)
    reason: str = Field(default="", max_length=300)


class SetExpiryPayload(BaseModel):
    telegram_id: int = Field(..., gt=0)
    expires_at: str = Field(..., min_length=4, max_length=64)
    plan_code: str = Field(default="manual", max_length=64)
    reason: str = Field(default="", max_length=300)


class RevokeSubscriptionPayload(BaseModel):
    telegram_id: int = Field(..., gt=0)
    reason: str = Field(default="", max_length=300)


def _resolve_engine() -> Any:
    try:
        from bot.handlers import bot_context
        eng = getattr(bot_context, "db_engine", None)
        if eng is not None:
            return eng
    except Exception:
        pass
    return get_engine()


def _parse_iso_datetime(raw: str) -> datetime:
    txt = str(raw or "").strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        raise HTTPException(status_code=422, detail="Неверный формат даты expires_at (ожидается ISO-8601)")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@admin_billing_router.get("/overview")
async def get_billing_overview() -> Dict[str, Any]:
    eng = _resolve_engine()
    return await get_admin_billing_overview(engine=eng)


@admin_billing_router.get("/subscriptions")
async def get_billing_subscriptions(
    search: str = Query(default="", max_length=120),
    status: str = Query(default="all", max_length=32),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    eng = _resolve_engine()
    return await list_admin_subscriptions(
        search=search,
        status_filter=status,
        limit=limit,
        offset=offset,
        engine=eng,
    )


@admin_billing_router.get("/payments")
async def get_billing_payments(
    status: str = Query(default="all", max_length=32),
    mode: str = Query(default="all", max_length=16),
    telegram_id: Optional[int] = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    eng = _resolve_engine()
    return await list_admin_payments(
        status_filter=status,
        mode_filter=mode,
        telegram_id=telegram_id,
        limit=limit,
        offset=offset,
        engine=eng,
    )


@admin_billing_router.post("/subscriptions/grant")
async def post_grant_subscription(
    payload: GrantSubscriptionPayload,
    request: Request,
) -> Dict[str, Any]:
    eng = _resolve_engine()
    actor = await get_admin_actor(request)
    sub = await admin_grant_subscription(
        telegram_id=payload.telegram_id,
        days=payload.days,
        plan_code=payload.plan_code,
        reason=payload.reason,
        admin_id=actor,
        engine=eng,
    )
    try:
        await log_admin_action(
            actor=actor,
            action="billing_grant",
            target=f"tg:{payload.telegram_id}",
            details={
                "days": payload.days,
                "plan_code": sub.get("plan_code"),
                "expires_at": sub.get("expires_at"),
                "reason": payload.reason,
            },
            engine=eng,
        )
    except Exception:
        pass
    return {"ok": True, "subscription": sub}


@admin_billing_router.post("/subscriptions/set-expiry")
async def post_set_subscription_expiry(
    payload: SetExpiryPayload,
    request: Request,
) -> Dict[str, Any]:
    eng = _resolve_engine()
    actor = await get_admin_actor(request)
    exp_dt = _parse_iso_datetime(payload.expires_at)
    sub = await admin_set_subscription_expiry(
        telegram_id=payload.telegram_id,
        expires_at=exp_dt,
        plan_code=payload.plan_code,
        reason=payload.reason,
        admin_id=actor,
        engine=eng,
    )
    try:
        await log_admin_action(
            actor=actor,
            action="billing_set_expiry",
            target=f"tg:{payload.telegram_id}",
            details={
                "plan_code": sub.get("plan_code"),
                "expires_at": sub.get("expires_at"),
                "status": sub.get("status"),
                "reason": payload.reason,
            },
            engine=eng,
        )
    except Exception:
        pass
    return {"ok": True, "subscription": sub}


@admin_billing_router.post("/subscriptions/revoke")
async def post_revoke_subscription(
    payload: RevokeSubscriptionPayload,
    request: Request,
) -> Dict[str, Any]:
    eng = _resolve_engine()
    actor = await get_admin_actor(request)
    res = await admin_revoke_subscription(
        telegram_id=payload.telegram_id,
        reason=payload.reason,
        admin_id=actor,
        engine=eng,
    )
    try:
        await log_admin_action(
            actor=actor,
            action="billing_revoke",
            target=f"tg:{payload.telegram_id}",
            details={
                "revoked": res.get("revoked"),
                "paused_accounts": res.get("paused_accounts"),
                "reason": payload.reason,
            },
            engine=eng,
        )
    except Exception:
        pass
    return {"ok": True, **res}
