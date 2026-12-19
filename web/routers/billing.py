"""HTTP-маршруты биллинга Robokassa: вебхук ResultURL и API Mini App."""

from __future__ import annotations

import logging
from typing import Any, Dict
import urllib.parse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from core.config import settings
from core.database import get_engine
from core.feature_flags import is_feature_enabled, load_feature_flags_config
from services.billing import (
    RobokassaConfigError,
    UnknownBillingPlanError,
    create_checkout,
    get_subscription_status_dict,
    list_public_billing_plans,
    process_robokassa_result,
)
from web.auth import resolve_auth_principal

logger = logging.getLogger(__name__)
billing_router = APIRouter(tags=["billing"])


class CheckoutRequest(BaseModel):
    plan_code: str


def _resolve_billing_engine() -> Any:
    try:
        from bot.handlers import bot_context
        eng = getattr(bot_context, "db_engine", None)
        if eng is not None:
            return eng
    except Exception:
        pass
    return get_engine()


@billing_router.post("/obwak/billing/result")
async def post_robokassa_result(request: Request):
    """Идемпотентный вебхук ResultURL от Robokassa (подпись SHA-256 на Password #2)."""
    params: Dict[str, Any] = dict(request.query_params)
    content_type = str(request.headers.get("content-type") or "").lower()
    if "application/x-www-form-urlencoded" in content_type or not content_type:
        try:
            raw_body = (await request.body()).decode("utf-8", errors="ignore")
            if raw_body:
                for k, v in urllib.parse.parse_qsl(raw_body, keep_blank_values=True):
                    params[str(k)] = str(v)
        except Exception:
            pass
    elif "multipart/form-data" in content_type:
        try:
            form = await request.form()
            for k, v in form.multi_items():
                params[str(k)] = str(v)
        except Exception:
            pass

    eng = _resolve_billing_engine()
    try:
        res = await process_robokassa_result(params, engine=eng)
    except RobokassaConfigError as exc:
        logger.error("[BILLING] Robokassa webhook config error: %s", exc)
        return PlainTextResponse("config error", status_code=500)

    if res.get("ok"):
        return PlainTextResponse(f"OK{res['inv_id']}", status_code=200)
    status_code = int(res.get("status_code") or 400)
    reason = str(res.get("reason") or "bad sign")
    body = "not found" if status_code == 404 else ("bad sign" if "sign" in reason or "amount" in reason else reason)
    return PlainTextResponse(body, status_code=status_code)


@billing_router.get("/api/billing/status")
async def get_billing_status(request: Request) -> Dict[str, Any]:
    """Возвращает статус подписки и доступные тарифы для авторизованного пользователя Mini App."""
    principal = await resolve_auth_principal(request=request)
    if principal is None:
        raise HTTPException(status_code=401, detail="Требуется авторизация")

    eng = _resolve_billing_engine()
    await load_feature_flags_config(eng)
    billing_enabled = bool(
        principal.is_superadmin
        or is_feature_enabled(
            "subscriptions_billing",
            tg_username=principal.tg_username,
            tg_id=principal.tg_id,
        )
    )
    enforcement_enabled = bool(
        is_feature_enabled(
            "subscriptions_enforcement",
            tg_username=principal.tg_username,
            tg_id=principal.tg_id,
        )
    )
    tg_id = int(principal.tg_id or 0)
    sub_status = (
        await get_subscription_status_dict(tg_id, engine=eng)
        if tg_id > 0
        else {
            "is_active": False,
            "status": "none",
            "plan_code": None,
            "expires_at": None,
            "days_left": 0,
        }
    )
    return {
        "billing_enabled": billing_enabled,
        "enforcement_enabled": enforcement_enabled,
        "is_test": bool(getattr(settings, "ROBOKASSA_IS_TEST", True)),
        "subscription": sub_status,
        "plans": list_public_billing_plans(),
    }


@billing_router.post("/api/billing/checkout")
async def post_billing_checkout(payload: CheckoutRequest, request: Request) -> Dict[str, Any]:
    """Создает pending-заказ и возвращает ссылку на оплату Robokassa."""
    principal = await resolve_auth_principal(request=request)
    if principal is None:
        raise HTTPException(status_code=401, detail="Требуется авторизация")

    eng = _resolve_billing_engine()
    await load_feature_flags_config(eng)
    billing_enabled = bool(
        principal.is_superadmin
        or is_feature_enabled(
            "subscriptions_billing",
            tg_username=principal.tg_username,
            tg_id=principal.tg_id,
        )
    )
    if not billing_enabled:
        raise HTTPException(status_code=403, detail="Оплата подписки пока недоступна")

    tg_id = int(principal.tg_id or 0)
    if tg_id <= 0:
        raise HTTPException(status_code=400, detail="Для оформления оплаты требуется Telegram-аккаунт")

    try:
        return await create_checkout(
            telegram_id=tg_id,
            plan_code=payload.plan_code,
            source="miniapp",
            engine=eng,
        )
    except UnknownBillingPlanError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RobokassaConfigError as exc:
        logger.error("[BILLING] Robokassa checkout config error: %s", exc)
        raise HTTPException(status_code=503, detail="Платежный шлюз временно не настроен")
