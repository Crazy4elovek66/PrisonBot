from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

from sqlalchemy import or_, select

from core.config import settings
from core.db.engine import get_engine, get_session
from core.models import DemoAccessGrant


def _resolve_engine(engine: Optional[Any] = None) -> Any:
    if engine is not None:
        return engine
    try:
        from bot.handlers import bot_context
        ctx_eng = getattr(bot_context, "db_engine", None)
        if ctx_eng is not None:
            return ctx_eng
    except Exception:
        pass
    return get_engine()


def _normalize_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def resolve_effective_donor_id(grant: Optional[DemoAccessGrant]) -> int:
    donor = getattr(grant, "donor_account_id", None) if grant is not None else None
    if donor is not None and int(donor) >= 1:
        return int(donor)
    return max(1, int(getattr(settings, "DEMO_DEFAULT_ACCOUNT_ID", 30) or 30))


async def grant_demo_access(
    telegram_id: int,
    ttl_hours: Optional[int] = None,
    donor_account_id: Optional[int] = None,
    note: Optional[str] = None,
    created_by: Optional[int] = None,
    engine: Optional[Any] = None,
) -> DemoAccessGrant:
    """Создает или обновляет (upsert) запись гостевого Read-Only демо-доступа."""
    eng = _resolve_engine(engine)
    tg_id = int(telegram_id)
    eff_ttl = (
        int(getattr(settings, "DEMO_ACCESS_DEFAULT_TTL_HOURS", 24))
        if ttl_hours is None
        else max(0, int(ttl_hours))
    )
    now_utc = datetime.now(timezone.utc)
    expires_at = None if eff_ttl <= 0 else (now_utc + timedelta(hours=eff_ttl))
    clean_note = str(note).strip()[:255] if note is not None and str(note).strip() else None
    donor_val = int(donor_account_id) if donor_account_id is not None and int(donor_account_id) >= 1 else None

    async with get_session(eng) as session:
        existing = (
            await session.execute(select(DemoAccessGrant).where(DemoAccessGrant.telegram_id == tg_id))
        ).scalar_one_or_none()
        if existing is None:
            row = DemoAccessGrant(
                telegram_id=tg_id,
                donor_account_id=donor_val,
                is_active=True,
                expires_at=expires_at,
                note=clean_note,
                created_by=int(created_by) if created_by is not None else None,
                created_at=now_utc,
                updated_at=now_utc,
            )
            session.add(row)
        else:
            row = existing
            row.is_active = True
            row.expires_at = expires_at
            if donor_account_id is not None:
                row.donor_account_id = donor_val
            if note is not None:
                row.note = clean_note
            if created_by is not None:
                row.created_by = int(created_by)
            row.updated_at = now_utc

        await session.commit()
        await session.refresh(row)
        session.expunge(row)
        return row


async def revoke_demo_access(
    telegram_id: int,
    engine: Optional[Any] = None,
) -> bool:
    """Мгновенно отзывает гостевой демо-доступ (is_active=False)."""
    eng = _resolve_engine(engine)
    tg_id = int(telegram_id)
    now_utc = datetime.now(timezone.utc)
    async with get_session(eng) as session:
        row = (
            await session.execute(select(DemoAccessGrant).where(DemoAccessGrant.telegram_id == tg_id))
        ).scalar_one_or_none()
        if row is None or not row.is_active:
            return False
        row.is_active = False
        row.updated_at = now_utc
        await session.commit()
        return True


async def get_active_demo_grant(
    telegram_id: int,
    engine: Optional[Any] = None,
) -> Optional[DemoAccessGrant]:
    """Возвращает активный (не истекший) демо-грант для telegram_id или None."""
    eng = _resolve_engine(engine)
    tg_id = int(telegram_id)
    now_utc = datetime.now(timezone.utc)
    async with get_session(eng) as session:
        row = (
            await session.execute(
                select(DemoAccessGrant).where(
                    DemoAccessGrant.telegram_id == tg_id,
                    DemoAccessGrant.is_active == True,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        exp = _normalize_utc(row.expires_at)
        if exp is not None and exp <= now_utc:
            return None
        session.expunge(row)
        return row


async def list_active_demo_grants(engine: Optional[Any] = None) -> List[DemoAccessGrant]:
    """Возвращает список всех активных и не истекших демо-доступов."""
    eng = _resolve_engine(engine)
    now_utc = datetime.now(timezone.utc)
    async with get_session(eng) as session:
        rows = (
            await session.execute(
                select(DemoAccessGrant)
                .where(
                    DemoAccessGrant.is_active == True,
                    or_(
                        DemoAccessGrant.expires_at.is_(None),
                        DemoAccessGrant.expires_at > now_utc,
                    ),
                )
                .order_by(DemoAccessGrant.created_at.desc())
            )
        ).scalars().all()
        for r in rows:
            session.expunge(r)
        return list(rows)
