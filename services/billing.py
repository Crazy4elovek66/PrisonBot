"""Платежный сервис Robokassa (SHA-256), единый каталог тарифов и управление подписками."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import logging
import os
from typing import Any, Dict, List, Mapping, Optional, Tuple
import urllib.parse

from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import BILLING_PLANS, settings
from core.db.billing_repo import (
    confirm_payment_and_extend_subscription,
    create_pending_payment,
    get_billing_summary,
    get_subscription_by_telegram_id,
    grant_or_extend_subscription,
    list_payments_admin,
    list_subscriptions_admin,
    revoke_subscription,
    set_subscription_expiry,
)
from core.feature_flags import get_effective_stage, load_feature_flags_config

logger = logging.getLogger(__name__)


class RobokassaConfigError(RuntimeError):
    """Ошибка конфигурации учетных данных Robokassa."""


class UnknownBillingPlanError(ValueError):
    """Запрошен несуществующий код тарифа."""


BILLING_PLANS_BY_CODE: Dict[str, Dict[str, Any]] = {
    str(plan["code"]): dict(plan) for plan in BILLING_PLANS
}


def get_billing_plan(plan_code: str) -> Dict[str, Any]:
    key = str(plan_code or "").strip().lower()
    plan = BILLING_PLANS_BY_CODE.get(key)
    if plan is None:
        raise UnknownBillingPlanError(f"Неизвестный тариф: {plan_code}")
    return dict(plan)


def list_public_billing_plans() -> List[Dict[str, Any]]:
    """Возвращает тарифную сетку для API Mini App."""
    out: List[Dict[str, Any]] = []
    for p in BILLING_PLANS:
        out.append(
            {
                "code": str(p["code"]),
                "title": str(p["title"]),
                "months": int(p["months"]),
                "duration_days": int(p["days"]),
                "price_rub": int(p["price_rub"]),
                "per_month_rub": int(p["per_month_rub"]),
                "savings_rub": int(p.get("savings_rub") or 0),
                "savings_pct": int(p.get("discount_pct") or 0),
                "badge": str(p.get("badge") or ""),
            }
        )
    return out


def get_robokassa_credentials(cfg: Any = None) -> Tuple[str, str, str, bool]:
    """Возвращает (merchant_login, password_1, password_2, is_test) согласно ROBOKASSA_IS_TEST."""
    s = cfg if cfg is not None else settings
    merchant_login = str(getattr(s, "ROBOKASSA_MERCHANT_LOGIN", "") or "").strip()
    is_test = bool(getattr(s, "ROBOKASSA_IS_TEST", True))
    if is_test:
        password_1 = str(getattr(s, "ROBOKASSA_TEST_PASSWORD_1", "") or "").strip()
        password_2 = str(getattr(s, "ROBOKASSA_TEST_PASSWORD_2", "") or "").strip()
    else:
        password_1 = str(getattr(s, "ROBOKASSA_PASSWORD_1", "") or "").strip()
        password_2 = str(getattr(s, "ROBOKASSA_PASSWORD_2", "") or "").strip()
    if not merchant_login or not password_1 or not password_2:
        mode_lbl = "test" if is_test else "live"
        raise RobokassaConfigError(f"Robokassa credentials are not configured for mode={mode_lbl}")
    return merchant_login, password_1, password_2, is_test


def extract_shp_params(params: Mapping[str, Any]) -> Dict[str, str]:
    """Извлекает параметры с префиксом Shp_ (без учета регистра префикса, сохраняя имя ключа)."""
    shp: Dict[str, str] = {}
    for k, v in params.items():
        key = str(k or "").strip()
        if key.lower().startswith("shp_"):
            shp[key] = "" if v is None else str(v)
    return shp


def build_robokassa_signature_v1(
    *,
    merchant_login: str,
    out_sum_str: str,
    inv_id: int,
    password_1: str,
    shp_params: Optional[Mapping[str, str]] = None,
) -> str:
    """Формирует SHA-256 подпись платежной ссылки Robokassa (Password #1)."""
    parts = [str(merchant_login), str(out_sum_str), str(int(inv_id)), str(password_1)]
    if shp_params:
        for k in sorted(shp_params.keys()):
            parts.append(f"{k}={shp_params[k]}")
    return hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()


def verify_robokassa_result_signature(
    *,
    raw_out_sum: str,
    raw_inv_id: str,
    received_signature: str,
    password_2: str,
    shp_params: Optional[Mapping[str, str]] = None,
) -> bool:
    """Проверяет SHA-256 подпись вебхука ResultURL (Password #2) по сырому OutSum."""
    if not raw_out_sum or not raw_inv_id or not received_signature or not password_2:
        return False
    parts = [str(raw_out_sum), str(raw_inv_id), str(password_2)]
    if shp_params:
        for k in sorted(shp_params.keys()):
            parts.append(f"{k}={shp_params[k]}")
    expected = hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest().lower()
    return hmac.compare_digest(expected, str(received_signature).strip().lower())


def build_robokassa_payment_url(
    *,
    inv_id: int,
    amount_rub: Decimal,
    description: str,
    shp_params: Optional[Mapping[str, str]] = None,
    cfg: Any = None,
) -> Tuple[str, bool]:
    """Собирает готовую URL-ссылку оплаты Robokassa и возвращает (url, is_test)."""
    s = cfg if cfg is not None else settings
    merchant_login, password_1, _password_2, is_test = get_robokassa_credentials(s)
    base_url = str(
        getattr(s, "ROBOKASSA_PAYMENT_URL", "https://auth.robokassa.ru/Merchant/Index.aspx")
        or "https://auth.robokassa.ru/Merchant/Index.aspx"
    ).strip()
    out_sum_str = f"{Decimal(str(amount_rub)):.2f}"
    norm_shp = {str(k): str(v) for k, v in (shp_params or {}).items()}
    sig = build_robokassa_signature_v1(
        merchant_login=merchant_login,
        out_sum_str=out_sum_str,
        inv_id=int(inv_id),
        password_1=password_1,
        shp_params=norm_shp,
    )
    query: Dict[str, str] = {
        "MerchantLogin": merchant_login,
        "OutSum": out_sum_str,
        "InvId": str(int(inv_id)),
        "Description": str(description),
        "SignatureValue": sig,
        "Culture": "ru",
        "Encoding": "utf-8",
    }
    if is_test:
        query["IsTest"] = "1"
    for k in sorted(norm_shp.keys()):
        query[k] = norm_shp[k]
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}{urllib.parse.urlencode(query)}", is_test


async def create_checkout(
    *,
    telegram_id: int,
    plan_code: str,
    source: str = "miniapp",
    engine: Optional[AsyncEngine] = None,
    cfg: Any = None,
) -> Dict[str, Any]:
    """Создает pending-заказ в БД и возвращает платежную ссылку Robokassa."""
    plan = get_billing_plan(plan_code)
    _login, _p1, _p2, is_test = get_robokassa_credentials(cfg)
    amount_dec = Decimal(str(plan["price_rub"])).quantize(Decimal("0.01"))
    payment = await create_pending_payment(
        telegram_id=int(telegram_id),
        plan_code=str(plan["code"]),
        duration_days=int(plan["days"]),
        amount_rub=amount_dec,
        is_test=is_test,
        source=source,
        engine=engine,
    )
    shp = {
        "Shp_plan": str(plan["code"]),
        "Shp_tg_id": str(int(telegram_id)),
    }
    description = f"Подписка Общак Бот - {plan['title']}"
    payment_url, _ = build_robokassa_payment_url(
        inv_id=int(payment.id),
        amount_rub=amount_dec,
        description=description,
        shp_params=shp,
        cfg=cfg,
    )
    logger.info(
        "[BILLING] Checkout created: inv_id=%s telegram_id=%s plan=%s amount=%s is_test=%s source=%s",
        int(payment.id),
        int(telegram_id),
        str(plan["code"]),
        f"{amount_dec:.2f}",
        is_test,
        source,
    )
    return {
        "inv_id": int(payment.id),
        "plan_code": str(plan["code"]),
        "amount_rub": f"{amount_dec:.2f}",
        "is_test": is_test,
        "payment_url": payment_url,
    }


async def get_subscription_status_dict(
    telegram_id: int,
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    """Возвращает нормализованный статус подписки для /api/billing/status."""
    sub = await get_subscription_by_telegram_id(int(telegram_id), engine=engine)
    if sub is None or sub.expires_at is None:
        return {
            "is_active": False,
            "status": "none",
            "plan_code": None,
            "expires_at": None,
            "days_left": 0,
        }
    now_utc = datetime.now(timezone.utc)
    exp = sub.expires_at if sub.expires_at.tzinfo else sub.expires_at.replace(tzinfo=timezone.utc)
    is_active = str(sub.status) == "active" and exp > now_utc
    seconds_left = max(0.0, (exp - now_utc).total_seconds())
    days_left = int((seconds_left + 86399) // 86400) if is_active else 0
    return {
        "is_active": is_active,
        "status": "active" if is_active else ("expired" if str(sub.status) == "active" else str(sub.status)),
        "plan_code": str(sub.plan_code),
        "expires_at": exp.isoformat(),
        "days_left": days_left,
    }


async def notify_subscription_extended(
    *,
    telegram_id: int,
    plan_code: str,
    expires_at_iso: str,
    bot: Optional[Any] = None,
) -> bool:
    """Опционально отправляет пользователю уведомление о продлении подписки (никогда не бросает исключение)."""
    tg_id = int(telegram_id or 0)
    if tg_id <= 0:
        return False
    plan = BILLING_PLANS_BY_CODE.get(str(plan_code))
    title = plan["title"] if plan else str(plan_code)
    exp_short = str(expires_at_iso or "")[:10]
    msg = (
        f"Оплата подтверждена! Подписка «Общак Бот» ({title}) активирована "
        f"и действует до {exp_short}."
    )
    eff_bot = bot
    if eff_bot is None:
        try:
            from bot.handlers import bot_context
            eff_bot = getattr(bot_context, "bot", None)
        except Exception:
            eff_bot = None
    if eff_bot is not None:
        try:
            await eff_bot.send_message(chat_id=tg_id, text=msg)
            return True
        except Exception as exc:
            logger.warning("Не удалось отправить уведомление о подписке tg_id=%s: %s", tg_id, exc)
            return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return False


async def process_robokassa_result(
    params: Mapping[str, Any],
    *,
    engine: Optional[AsyncEngine] = None,
    cfg: Any = None,
    bot: Optional[Any] = None,
) -> Dict[str, Any]:
    """Валидирует вебхук ResultURL Robokassa и атомарно подтверждает платеж."""
    _login, _p1, password_2, _is_test = get_robokassa_credentials(cfg)

    def _get_ci(name: str) -> str:
        target = name.lower()
        for k, v in params.items():
            if str(k or "").strip().lower() == target:
                return "" if v is None else str(v)
        return ""

    raw_out_sum = _get_ci("OutSum").strip()
    raw_inv_id = _get_ci("InvId").strip()
    received_sig = _get_ci("SignatureValue").strip()
    if not raw_out_sum or not raw_inv_id or not received_sig:
        return {"ok": False, "reason": "missing_params", "status_code": 400}

    try:
        inv_id = int(raw_inv_id)
    except ValueError:
        return {"ok": False, "reason": "invalid_inv_id", "status_code": 400}
    if inv_id <= 0:
        return {"ok": False, "reason": "invalid_inv_id", "status_code": 400}

    shp_params = extract_shp_params(params)
    if not verify_robokassa_result_signature(
        raw_out_sum=raw_out_sum,
        raw_inv_id=raw_inv_id,
        received_signature=received_sig,
        password_2=password_2,
        shp_params=shp_params,
    ):
        logger.warning("[BILLING] Invalid Robokassa signature for InvId=%s", inv_id)
        return {"ok": False, "reason": "bad_sign", "status_code": 400}

    try:
        received_dec = Decimal(raw_out_sum)
    except (InvalidOperation, ValueError):
        return {"ok": False, "reason": "invalid_out_sum", "status_code": 400}

    safe_payload: Dict[str, Any] = {
        "OutSum": raw_out_sum,
        "InvId": raw_inv_id,
        **shp_params,
    }
    tx_res = await confirm_payment_and_extend_subscription(
        inv_id=inv_id,
        received_out_sum=received_dec,
        provider_payload=safe_payload,
        engine=engine,
    )
    status = tx_res.get("result")
    if status == "paid":
        logger.info(
            "[BILLING] Payment confirmed: inv_id=%s telegram_id=%s plan=%s amount=%s is_test=%s expires_at=%s",
            inv_id,
            tx_res.get("telegram_id"),
            tx_res.get("plan_code"),
            tx_res.get("amount_rub"),
            tx_res.get("is_test"),
            tx_res.get("expires_at"),
        )
        try:
            from core.subscription_enforcer import clear_paid_subscription_pause
            await clear_paid_subscription_pause(int(tx_res["telegram_id"]), db_engine=engine)
        except Exception as exc:
            logger.warning("[BILLING] clear_paid_subscription_pause failed for InvId=%s: %s", inv_id, exc)
        try:
            await notify_subscription_extended(
                telegram_id=int(tx_res["telegram_id"]),
                plan_code=str(tx_res["plan_code"]),
                expires_at_iso=str(tx_res["expires_at"]),
                bot=bot,
            )
        except Exception as exc:
            logger.warning("[BILLING] notify_subscription_extended failed for InvId=%s: %s", inv_id, exc)
        return {"ok": True, "inv_id": inv_id, "result": "paid", "status_code": 200}
    if status == "already_paid":
        logger.info(
            "[BILLING] Duplicate ResultURL ignored (already paid): inv_id=%s telegram_id=%s",
            inv_id,
            tx_res.get("telegram_id"),
        )
        return {"ok": True, "inv_id": inv_id, "result": "already_paid", "status_code": 200}
    if status == "not_found":
        logger.warning(
            "[BILLING] Payment confirmation rejected: reason=%s inv_id=%s out_sum=%s",
            "not_found",
            inv_id,
            raw_out_sum,
        )
        return {"ok": False, "reason": "not_found", "status_code": 404}
    if status == "amount_mismatch":
        logger.warning(
            "[BILLING] Payment confirmation rejected: reason=%s inv_id=%s out_sum=%s",
            "amount_mismatch",
            inv_id,
            raw_out_sum,
        )
        return {"ok": False, "reason": "amount_mismatch", "status_code": 400}
    logger.warning(
        "[BILLING] Payment confirmation rejected: reason=%s inv_id=%s out_sum=%s",
        str(status or "invalid_state"),
        inv_id,
        raw_out_sum,
    )
    return {"ok": False, "reason": str(status or "invalid_state"), "status_code": 400}


def _serialize_subscription(sub: Any) -> Dict[str, Any]:
    if sub is None:
        return {
            "telegram_id": None,
            "plan_code": None,
            "status": "none",
            "is_active": False,
            "expires_at": None,
            "days_left": 0,
        }
    now_utc = datetime.now(timezone.utc)
    exp = sub.expires_at
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    raw_st = str(sub.status or "").strip().lower()
    is_active = raw_st == "active" and exp is not None and exp > now_utc
    days_left = 0
    if is_active and exp is not None:
        sec_left = max(0.0, (exp - now_utc).total_seconds())
        days_left = int((sec_left + 86399) // 86400)
    return {
        "telegram_id": int(sub.telegram_id),
        "plan_code": str(sub.plan_code),
        "status": raw_st,
        "is_active": is_active,
        "started_at": sub.started_at.isoformat() if sub.started_at else None,
        "expires_at": exp.isoformat() if exp else None,
        "days_left": days_left,
        "last_payment_id": int(sub.last_payment_id) if sub.last_payment_id is not None else None,
        "updated_at": sub.updated_at.isoformat() if sub.updated_at else None,
    }


async def has_active_subscription_access(
    telegram_id: Optional[int],
    *,
    tg_username: Optional[str] = None,
    engine: Optional[AsyncEngine] = None,
) -> Tuple[bool, str]:
    """Тонкая обертка над check_user_subscription_allowed для использования из сервисов."""
    from core.subscription_enforcer import check_user_subscription_allowed
    return await check_user_subscription_allowed(
        telegram_id,
        tg_username=tg_username,
        engine=engine,
    )


async def get_admin_billing_overview(
    *,
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    """KPI-сводка биллинга + текущие режимы флагов и шлюза для админ-панели."""
    await load_feature_flags_config(engine)
    summary = await get_billing_summary(engine=engine)
    return {
        **summary,
        "robokassa_is_test": bool(getattr(settings, "ROBOKASSA_IS_TEST", True)),
        "flags": {
            "subscriptions_billing": get_effective_stage("subscriptions_billing"),
            "subscriptions_enforcement": get_effective_stage("subscriptions_enforcement"),
        },
    }


async def list_admin_subscriptions(
    *,
    search: str = "",
    status_filter: str = "all",
    limit: int = 100,
    offset: int = 0,
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    return await list_subscriptions_admin(
        search=search,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
        engine=engine,
    )


async def list_admin_payments(
    *,
    status_filter: str = "all",
    mode_filter: str = "all",
    telegram_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    return await list_payments_admin(
        status_filter=status_filter,
        mode_filter=mode_filter,
        telegram_id=telegram_id,
        limit=limit,
        offset=offset,
        engine=engine,
    )


async def admin_grant_subscription(
    *,
    telegram_id: int,
    days: int,
    plan_code: str = "manual",
    reason: str = "",
    admin_id: str = "admin",
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    sub = await grant_or_extend_subscription(
        telegram_id=int(telegram_id),
        days=int(days),
        plan_code=str(plan_code or "manual"),
        engine=engine,
    )
    from core.subscription_enforcer import clear_paid_subscription_pause
    cleared = await clear_paid_subscription_pause(int(telegram_id), db_engine=engine)
    data = _serialize_subscription(sub)
    logger.info(
        "[BILLING_ADMIN] admin_id=%s action=grant telegram_id=%s delta_days=%s plan_code=%s expires_at=%s cleared_pauses=%s reason=%s",
        admin_id,
        int(telegram_id),
        int(days),
        data["plan_code"],
        data["expires_at"],
        cleared,
        str(reason or "").strip()[:200],
    )
    return data


async def admin_set_subscription_expiry(
    *,
    telegram_id: int,
    expires_at: datetime,
    plan_code: str = "manual",
    reason: str = "",
    admin_id: str = "admin",
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    sub = await set_subscription_expiry(
        telegram_id=int(telegram_id),
        expires_at=expires_at,
        plan_code=str(plan_code or "manual"),
        engine=engine,
    )
    data = _serialize_subscription(sub)
    if data.get("is_active"):
        from core.subscription_enforcer import clear_paid_subscription_pause
        await clear_paid_subscription_pause(int(telegram_id), db_engine=engine)
    logger.info(
        "[BILLING_ADMIN] admin_id=%s action=set_expiry telegram_id=%s plan_code=%s expires_at=%s status=%s reason=%s",
        admin_id,
        int(telegram_id),
        data["plan_code"],
        data["expires_at"],
        data["status"],
        str(reason or "").strip()[:200],
    )
    return data


async def admin_revoke_subscription(
    *,
    telegram_id: int,
    reason: str = "",
    admin_id: str = "admin",
    engine: Optional[AsyncEngine] = None,
    lifecycle_manager: Optional[Any] = None,
) -> Dict[str, Any]:
    tg_id = int(telegram_id)
    sub = await revoke_subscription(telegram_id=tg_id, engine=engine)
    paused_accounts = 0

    from core.subscription_enforcer import (
        check_user_subscription_allowed,
        pause_account_for_paid_subscription,
    )
    allowed, _check_reason = await check_user_subscription_allowed(tg_id, engine=engine)
    if not allowed:
        from core.db.engine import get_engine, get_session
        from core.models import Account
        from sqlalchemy import select
        eng = engine or get_engine()
        async with get_session(eng) as session:
            active_accs = (
                await session.execute(
                    select(Account.id).where(
                        Account.owner_tg_id == tg_id,
                        Account.status == "active",
                    )
                )
            ).all()
        for (acc_id,) in active_accs:
            if await pause_account_for_paid_subscription(
                int(acc_id),
                tg_id,
                db_engine=eng,
                lifecycle_manager=lifecycle_manager,
            ):
                paused_accounts += 1

    data = _serialize_subscription(sub)
    logger.info(
        "[BILLING_ADMIN] admin_id=%s action=revoke telegram_id=%s existed=%s paused_accounts=%s reason=%s",
        admin_id,
        tg_id,
        sub is not None,
        paused_accounts,
        str(reason or "").strip()[:200],
    )
    return {
        "revoked": sub is not None,
        "paused_accounts": paused_accounts,
        "subscription": data,
    }
