"""Атомарный репозиторий платежей (payments) и подписок (subscriptions) в PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.engine import get_engine, get_session
from core.models import Account, Payment, Subscription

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
    expected_is_test: Optional[bool] = None,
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

        if expected_is_test is not None and bool(payment.is_test) != bool(expected_is_test):
            return {
                "result": "mode_mismatch",
                "payment_id": int(payment.id),
                "expected_is_test": bool(expected_is_test),
                "payment_is_test": bool(payment.is_test),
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

        # Атомарно гарантируем наличие строки подписки через ON CONFLICT DO NOTHING, затем блокируем FOR UPDATE
        await session.execute(
            pg_insert(Subscription)
            .values(
                telegram_id=int(payment.telegram_id),
                plan_code=str(payment.plan_code),
                status="pending",
                started_at=eff_now,
                expires_at=eff_now,
                last_payment_id=None,
                updated_at=eff_now,
            )
            .on_conflict_do_nothing(index_elements=["telegram_id"])
        )
        sub_res = await session.execute(
            select(Subscription)
            .where(Subscription.telegram_id == int(payment.telegram_id))
            .with_for_update()
        )
        existing_sub = sub_res.scalar_one()
        cur_exp = _to_aware_utc(existing_sub.expires_at)
        base_dt = (
            cur_exp
            if (str(existing_sub.status or "").lower() == "active" and cur_exp is not None and cur_exp > eff_now)
            else eff_now
        )
        new_expires_at = base_dt + timedelta(days=int(payment.duration_days))
        if str(existing_sub.status or "").lower() != "active":
            existing_sub.started_at = eff_now
        existing_sub.plan_code = str(payment.plan_code)
        existing_sub.status = "active"
        existing_sub.expires_at = new_expires_at
        existing_sub.last_payment_id = int(payment.id)
        existing_sub.updated_at = eff_now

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


def _compute_sub_view_status(
    sub: Optional[Subscription],
    eff_now: datetime,
) -> tuple[str, int, Optional[str]]:
    """Вычисляет (status_view, days_left, expires_at_iso) для админ-таблицы."""
    if sub is None or sub.expires_at is None:
        return "none", 0, None
    exp = _to_aware_utc(sub.expires_at)
    assert exp is not None
    raw_status = str(sub.status or "").strip().lower()
    if raw_status == "canceled":
        return "canceled", 0, exp.isoformat()
    if raw_status == "active" and exp > eff_now:
        sec_left = max(0.0, (exp - eff_now).total_seconds())
        days_left = int((sec_left + 86399) // 86400)
        if days_left <= 3:
            return "expiring", days_left, exp.isoformat()
        return "active", days_left, exp.isoformat()
    return "expired", 0, exp.isoformat()


async def get_billing_summary(
    *,
    engine: Optional[AsyncEngine] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Возвращает агрегированные KPI-метрики по подпискам и платежам (боевые отдельно от тестовых)."""
    eng = _resolve_engine(engine)
    eff_now = _to_aware_utc(now_utc) or datetime.now(timezone.utc)
    expiring_cutoff = eff_now + timedelta(days=3)

    async with get_session(eng) as session:
        subs = (await session.execute(select(Subscription))).scalars().all()
        active_count = 0
        expiring_3d_count = 0
        expired_or_canceled_count = 0
        for sub in subs:
            exp = _to_aware_utc(sub.expires_at)
            st = str(sub.status or "").strip().lower()
            if st == "active" and exp is not None and exp > eff_now:
                active_count += 1
                if exp <= expiring_cutoff:
                    expiring_3d_count += 1
            else:
                expired_or_canceled_count += 1

        live_paid_res = await session.execute(
            select(
                func.count(Payment.id),
                func.coalesce(func.sum(Payment.amount_rub), 0),
            ).where(Payment.status == "paid", Payment.is_test.is_(False))
        )
        live_paid_count, live_rev_raw = live_paid_res.one()
        live_revenue_dec = Decimal(str(live_rev_raw or 0)).quantize(Decimal("0.01"))

        test_paid_count = (
            await session.execute(
                select(func.count(Payment.id)).where(
                    Payment.status == "paid",
                    Payment.is_test.is_(True),
                )
            )
        ).scalar_one()

        pending_count = (
            await session.execute(
                select(func.count(Payment.id)).where(Payment.status == "pending")
            )
        ).scalar_one()

    return {
        "active_count": int(active_count),
        "expiring_3d_count": int(expiring_3d_count),
        "expired_or_canceled_count": int(expired_or_canceled_count),
        "live_paid_count": int(live_paid_count or 0),
        "live_revenue_rub": f"{live_revenue_dec:.2f}",
        "test_paid_count": int(test_paid_count or 0),
        "pending_count": int(pending_count or 0),
    }


async def list_subscriptions_admin(
    *,
    search: str = "",
    status_filter: str = "all",
    limit: int = 100,
    offset: int = 0,
    engine: Optional[AsyncEngine] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Объединяет аккаунты и подписки по telegram_id с поиском, фильтрацией и пагинацией."""
    eng = _resolve_engine(engine)
    eff_now = _to_aware_utc(now_utc) or datetime.now(timezone.utc)
    q = str(search or "").strip().lower()
    st_filter = str(status_filter or "all").strip().lower()
    eff_limit = max(1, min(500, int(limit or 100)))
    eff_offset = max(0, int(offset or 0))

    async with get_session(eng) as session:
        accounts = (
            await session.execute(
                select(Account).where(Account.owner_tg_id.is_not(None), Account.owner_tg_id > 0)
            )
        ).scalars().all()
        subs = (await session.execute(select(Subscription))).scalars().all()

    by_tg: Dict[int, Dict[str, Any]] = {}
    for acc in accounts:
        tg_id = int(acc.owner_tg_id)
        entry = by_tg.get(tg_id)
        if entry is None:
            entry = {
                "telegram_id": tg_id,
                "username": getattr(acc, "owner_username", None) or "",
                "nickname": getattr(acc, "nickname", None) or "",
                "accounts_count": 0,
                "account_statuses": [],
                "sub": None,
            }
            by_tg[tg_id] = entry
        entry["accounts_count"] += 1
        if not entry["username"] and getattr(acc, "owner_username", None):
            entry["username"] = str(acc.owner_username)
        if not entry["nickname"] and getattr(acc, "nickname", None):
            entry["nickname"] = str(acc.nickname)
        entry["account_statuses"].append(str(getattr(acc, "status", "") or "active"))

    for sub in subs:
        tg_id = int(sub.telegram_id)
        entry = by_tg.get(tg_id)
        if entry is None:
            entry = {
                "telegram_id": tg_id,
                "username": "",
                "nickname": "",
                "accounts_count": 0,
                "account_statuses": [],
                "sub": sub,
            }
            by_tg[tg_id] = entry
        else:
            entry["sub"] = sub

    rows: List[Dict[str, Any]] = []
    for tg_id, entry in by_tg.items():
        sub = entry["sub"]
        view_status, days_left, exp_iso = _compute_sub_view_status(sub, eff_now)

        if st_filter and st_filter != "all":
            if st_filter == "active" and view_status not in ("active", "expiring"):
                continue
            elif st_filter == "expiring" and view_status != "expiring":
                continue
            elif st_filter == "expired" and view_status not in ("expired", "canceled"):
                continue
            elif st_filter == "none" and view_status != "none":
                continue
            elif st_filter not in ("active", "expiring", "expired", "none") and view_status != st_filter:
                continue

        if q:
            haystack = f"{tg_id} {entry['username']} {entry['nickname']}".lower()
            if q not in haystack:
                continue

        started_iso = _to_aware_utc(sub.started_at).isoformat() if (sub and sub.started_at) else None
        updated_iso = _to_aware_utc(sub.updated_at).isoformat() if (sub and sub.updated_at) else None
        rows.append(
            {
                "telegram_id": tg_id,
                "username": entry["username"] or None,
                "nickname": entry["nickname"] or None,
                "accounts_count": int(entry["accounts_count"]),
                "account_statuses": entry["account_statuses"],
                "status": view_status,
                "raw_status": str(sub.status) if sub is not None else "none",
                "plan_code": str(sub.plan_code) if sub is not None else None,
                "started_at": started_iso,
                "expires_at": exp_iso,
                "days_left": int(days_left),
                "last_payment_id": int(sub.last_payment_id) if (sub and sub.last_payment_id is not None) else None,
                "updated_at": updated_iso,
            }
        )

    order_rank = {"expiring": 0, "active": 1, "expired": 2, "canceled": 3, "none": 4}
    rows.sort(
        key=lambda r: (
            order_rank.get(r["status"], 9),
            -(r["days_left"] or 0),
            r["telegram_id"],
        )
    )
    total = len(rows)
    return {
        "items": rows[eff_offset : eff_offset + eff_limit],
        "total": total,
        "limit": eff_limit,
        "offset": eff_offset,
    }


async def list_payments_admin(
    *,
    status_filter: str = "all",
    mode_filter: str = "all",
    telegram_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    """Возвращает историю платежей для админ-панели с фильтрацией по статусу, режиму и telegram_id."""
    eng = _resolve_engine(engine)
    st_filter = str(status_filter or "all").strip().lower()
    m_filter = str(mode_filter or "all").strip().lower()
    eff_limit = max(1, min(200, int(limit or 50)))
    eff_offset = max(0, int(offset or 0))

    stmt = select(Payment)
    count_stmt = select(func.count(Payment.id))

    if st_filter and st_filter != "all":
        stmt = stmt.where(Payment.status == st_filter)
        count_stmt = count_stmt.where(Payment.status == st_filter)
    if m_filter == "live":
        stmt = stmt.where(Payment.is_test.is_(False))
        count_stmt = count_stmt.where(Payment.is_test.is_(False))
    elif m_filter == "test":
        stmt = stmt.where(Payment.is_test.is_(True))
        count_stmt = count_stmt.where(Payment.is_test.is_(True))
    if telegram_id is not None and int(telegram_id) > 0:
        stmt = stmt.where(Payment.telegram_id == int(telegram_id))
        count_stmt = count_stmt.where(Payment.telegram_id == int(telegram_id))

    stmt = stmt.order_by(Payment.created_at.desc(), Payment.id.desc()).offset(eff_offset).limit(eff_limit)

    async with get_session(eng) as session:
        total = int((await session.execute(count_stmt)).scalar_one() or 0)
        rows = (await session.execute(stmt)).scalars().all()

    items: List[Dict[str, Any]] = []
    for p in rows:
        amt = Decimal(str(p.amount_rub or 0)).quantize(Decimal("0.01"))
        created_iso = _to_aware_utc(p.created_at).isoformat() if p.created_at else None
        paid_iso = _to_aware_utc(p.paid_at).isoformat() if p.paid_at else None
        items.append(
            {
                "id": int(p.id),
                "telegram_id": int(p.telegram_id),
                "plan_code": str(p.plan_code),
                "duration_days": int(p.duration_days),
                "amount_rub": f"{amt:.2f}",
                "currency": str(p.currency or "RUB"),
                "provider": str(p.provider or "robokassa"),
                "status": str(p.status),
                "is_test": bool(p.is_test),
                "source": str(p.source or "miniapp"),
                "created_at": created_iso,
                "paid_at": paid_iso,
            }
        )

    return {
        "items": items,
        "total": total,
        "limit": eff_limit,
        "offset": eff_offset,
    }


async def grant_or_extend_subscription(
    *,
    telegram_id: int,
    days: int,
    plan_code: str = "manual",
    engine: Optional[AsyncEngine] = None,
    now_utc: Optional[datetime] = None,
) -> Subscription:
    """Атомарно выдает или продлевает подписку на N дней (stacking к expires_at если активна)."""
    eng = _resolve_engine(engine)
    eff_now = _to_aware_utc(now_utc) or datetime.now(timezone.utc)
    tg_id = int(telegram_id)
    delta_days = int(days)
    eff_plan = str(plan_code or "manual").strip().lower() or "manual"

    async with get_session(eng) as session:
        await session.execute(
            pg_insert(Subscription)
            .values(
                telegram_id=tg_id,
                plan_code=eff_plan,
                status="pending",
                started_at=eff_now,
                expires_at=eff_now,
                last_payment_id=None,
                updated_at=eff_now,
            )
            .on_conflict_do_nothing(index_elements=["telegram_id"])
        )
        sub_res = await session.execute(
            select(Subscription)
            .where(Subscription.telegram_id == tg_id)
            .with_for_update()
        )
        existing = sub_res.scalar_one()
        cur_exp = _to_aware_utc(existing.expires_at)
        if str(existing.status or "").lower() == "active" and cur_exp is not None and cur_exp > eff_now:
            new_expires_at = cur_exp + timedelta(days=delta_days)
        else:
            new_expires_at = eff_now + timedelta(days=delta_days)
            existing.started_at = eff_now
        existing.status = "active"
        existing.plan_code = eff_plan
        existing.expires_at = new_expires_at
        existing.updated_at = eff_now
        sub = existing
        await session.commit()
        await session.refresh(sub)
        session.expunge(sub)
        return sub


async def set_subscription_expiry(
    *,
    telegram_id: int,
    expires_at: datetime,
    plan_code: str = "manual",
    engine: Optional[AsyncEngine] = None,
    now_utc: Optional[datetime] = None,
) -> Subscription:
    """Атомарно устанавливает точную UTC-дату окончания подписки (active если > now, иначе expired)."""
    eng = _resolve_engine(engine)
    eff_now = _to_aware_utc(now_utc) or datetime.now(timezone.utc)
    eff_exp = _to_aware_utc(expires_at)
    assert eff_exp is not None
    tg_id = int(telegram_id)
    eff_plan = str(plan_code or "manual").strip().lower() or "manual"
    new_status = "active" if eff_exp > eff_now else "expired"

    async with get_session(eng) as session:
        await session.execute(
            pg_insert(Subscription)
            .values(
                telegram_id=tg_id,
                plan_code=eff_plan,
                status=new_status,
                started_at=eff_now,
                expires_at=eff_exp,
                last_payment_id=None,
                updated_at=eff_now,
            )
            .on_conflict_do_nothing(index_elements=["telegram_id"])
        )
        sub_res = await session.execute(
            select(Subscription)
            .where(Subscription.telegram_id == tg_id)
            .with_for_update()
        )
        existing = sub_res.scalar_one()
        existing.plan_code = eff_plan
        existing.status = new_status
        existing.expires_at = eff_exp
        existing.updated_at = eff_now
        sub = existing
        await session.commit()
        await session.refresh(sub)
        session.expunge(sub)
        return sub


async def revoke_subscription(
    *,
    telegram_id: int,
    engine: Optional[AsyncEngine] = None,
    now_utc: Optional[datetime] = None,
) -> Optional[Subscription]:
    """Атомарно аннулирует подписку (status='canceled', expires_at=now). Если записи не было - возвращает None."""
    eng = _resolve_engine(engine)
    eff_now = _to_aware_utc(now_utc) or datetime.now(timezone.utc)
    tg_id = int(telegram_id)

    async with get_session(eng) as session:
        sub_res = await session.execute(
            select(Subscription)
            .where(Subscription.telegram_id == tg_id)
            .with_for_update()
        )
        existing = sub_res.scalar_one_or_none()
        if existing is None:
            return None
        existing.status = "canceled"
        existing.expires_at = eff_now
        existing.updated_at = eff_now
        await session.commit()
        await session.refresh(existing)
        session.expunge(existing)
        return existing
