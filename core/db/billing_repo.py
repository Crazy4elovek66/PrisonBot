"""Атомарный репозиторий платежей (payments) и подписок (subscriptions) в PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.engine import get_engine, get_session
from core.models import Payment, Subscription

logger = logging.getLogger(__name__)


def _resolve_engine(engine: Optional[AsyncEngine] = None) -> AsyncEngine:
    return engine or get_engine()


def _to_aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _sanitize_provider_payload(payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    clean: Dict[str, Any] = {}
    for k, v in payload.items():
        key = str(k or "").strip()
        if not key:
            continue
        low = key.lower()
        if "password" in low or "secret" in low or "token" in low:
            continue
        clean[key] = str(v) if v is not None else ""
    return clean


async def create_pending_payment(
    *,
    telegram_id: int,
    plan_code: str,
    duration_days: int,
    amount_rub: Decimal,
    is_test: bool,
    source: str = "miniapp",
    provider: str = "robokassa",
    engine: Optional[AsyncEngine] = None,
) -> Payment:
    """Создает заказ на оплату в статусе pending и возвращает объект с присвоенным id (InvId)."""
    eng = _resolve_engine(engine)
    now_utc = datetime.now(timezone.utc)
    async with get_session(eng) as session:
        payment = Payment(
            telegram_id=int(telegram_id),
            plan_code=str(plan_code),
            duration_days=int(duration_days),
            amount_rub=Decimal(str(amount_rub)).quantize(Decimal("0.01")),
            currency="RUB",
            provider=str(provider),
            status="pending",
            is_test=bool(is_test),
            source=str(source),
            provider_payload={},
            created_at=now_utc,
            updated_at=now_utc,
            paid_at=None,
        )
        session.add(payment)
        await session.commit()
        await session.refresh(payment)
        session.expunge(payment)
        return payment


async def get_payment_by_id(
    inv_id: int,
    engine: Optional[AsyncEngine] = None,
) -> Optional[Payment]:
    eng = _resolve_engine(engine)
    async with get_session(eng) as session:
        res = await session.execute(select(Payment).where(Payment.id == int(inv_id)))
        payment = res.scalar_one_or_none()
        if payment is not None:
            session.expunge(payment)
        return payment


async def get_subscription_by_telegram_id(
    telegram_id: int,
    engine: Optional[AsyncEngine] = None,
) -> Optional[Subscription]:
    eng = _resolve_engine(engine)
    async with get_session(eng) as session:
        res = await session.execute(
            select(Subscription).where(Subscription.telegram_id == int(telegram_id))
        )
        sub = res.scalar_one_or_none()
        if sub is not None:
            session.expunge(sub)
        return sub


async def confirm_payment_and_extend_subscription(
    *,
    inv_id: int,
    received_out_sum: Decimal,
    provider_payload: Optional[Dict[str, Any]] = None,
    engine: Optional[AsyncEngine] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Атомарно подтверждает оплату заказа и продлевает подписку в одной транзакции (SELECT ... FOR UPDATE).
    Возвращает словарь с ключом `result`: 'paid' | 'already_paid' | 'not_found' | 'invalid_state' | 'amount_mismatch'.
    """
    eng = _resolve_engine(engine)
    eff_now = _to_aware_utc(now_utc) or datetime.now(timezone.utc)
    clean_payload = _sanitize_provider_payload(provider_payload)

    async with get_session(eng) as session:
        pay_res = await session.execute(
            select(Payment)
            .where(Payment.id == int(inv_id))
            .with_for_update()
        )
        payment = pay_res.scalar_one_or_none()
        if payment is None:
            return {"result": "not_found"}

        if str(payment.status) == "paid":
            return {
                "result": "already_paid",
                "payment_id": int(payment.id),
                "telegram_id": int(payment.telegram_id),
                "plan_code": str(payment.plan_code),
                "is_test": bool(payment.is_test),
            }

        if str(payment.status) != "pending":
            return {
                "result": "invalid_state",
                "payment_id": int(payment.id),
                "status": str(payment.status),
            }

        expected_amount = Decimal(str(payment.amount_rub)).quantize(Decimal("0.01"))
        try:
            got_amount = Decimal(str(received_out_sum)).quantize(Decimal("0.01"))
        except Exception:
            return {
                "result": "amount_mismatch",
                "payment_id": int(payment.id),
                "expected": str(expected_amount),
                "received": str(received_out_sum),
            }

        if got_amount != expected_amount:
            return {
                "result": "amount_mismatch",
                "payment_id": int(payment.id),
                "expected": str(expected_amount),
                "received": str(got_amount),
            }

        payment.status = "paid"
        payment.paid_at = eff_now
        payment.updated_at = eff_now
        payment.provider_payload = clean_payload

        sub_res = await session.execute(
            select(Subscription)
            .where(Subscription.telegram_id == int(payment.telegram_id))
            .with_for_update()
        )
        existing_sub = sub_res.scalar_one_or_none()
        if existing_sub is not None:
            cur_exp = _to_aware_utc(existing_sub.expires_at)
            base_dt = cur_exp if (cur_exp is not None and cur_exp > eff_now) else eff_now
            new_expires_at = base_dt + timedelta(days=int(payment.duration_days))
            existing_sub.plan_code = str(payment.plan_code)
            existing_sub.status = "active"
            existing_sub.expires_at = new_expires_at
            existing_sub.last_payment_id = int(payment.id)
            existing_sub.updated_at = eff_now
        else:
            new_expires_at = eff_now + timedelta(days=int(payment.duration_days))
            session.add(
                Subscription(
                    telegram_id=int(payment.telegram_id),
                    plan_code=str(payment.plan_code),
                    status="active",
                    started_at=eff_now,
                    expires_at=new_expires_at,
                    last_payment_id=int(payment.id),
                    updated_at=eff_now,
                )
            )

        await session.commit()
        return {
            "result": "paid",
            "payment_id": int(payment.id),
            "telegram_id": int(payment.telegram_id),
            "plan_code": str(payment.plan_code),
            "duration_days": int(payment.duration_days),
            "amount_rub": f"{expected_amount:.2f}",
            "is_test": bool(payment.is_test),
            "expires_at": new_expires_at.isoformat(),
        }
