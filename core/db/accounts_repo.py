"""Репозиторий управления многопользовательскими аккаунтами, слотами и листом ожидания."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from core.config import settings
from core.db.engine import get_engine, get_session
from core.models import Account, Base, BotConfig

logger = logging.getLogger(__name__)
TIER_PRIORITY_MAP: Dict[str, int] = {
    "free": 0,
    "paid": 100,
    "vip": 500,
    "admin": 1000,
}

ACTIVE_SLOT_STATUSES = ("active",)
PENDING_AUTH_TTL_SECONDS = 3600
_registration_lock = asyncio.Lock()
_webapp_open_throttle_mono: Dict[int, float] = {}


def has_valid_session(sess: Optional[Any]) -> bool:
    """Возвращает True, если у записи SessionData есть непустой токен или init_data."""
    if sess is None:
        return False
    return bool(
        str(getattr(sess, "access_token", "") or "").strip()
        or str(getattr(sess, "refresh_token", "") or "").strip()
        or str(getattr(sess, "init_data", "") or "").strip()
    )


async def get_account_classification_stats(
    engine: Optional[AsyncEngine] = None,
    registry: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Канонический подсчет групп аккаунтов (исключая status in ('deleted', 'deleting')):
    - registered_accounts: все не удаленные аккаунты
    - authorized_accounts: не удаленные аккаунты с валидной SessionData
    - active_accounts: активные с валидной сессией, без паузы
    - paused_accounts: на паузе (BotConfig.is_paused или status == 'paused' или subscription_paused_at)
    - pending_auth_accounts: строго Account.status == 'pending_auth'
    - waitlisted_accounts: строго Account.status == 'waitlisted'
    - suspended_accounts: строго Account.status == 'suspended'
    """
    from sqlalchemy import and_, or_
    from core.models import SessionData

    eng = _resolve_engine(engine)
    registered_accounts = 0
    authorized_ids: set[int] = set()
    active_accounts = 0
    paused_accounts = 0
    pending_auth_accounts = 0
    waitlisted_accounts = 0
    suspended_accounts = 0

    async with get_session(eng) as session:
        reg_stmt = select(Account.id, Account.status).where(Account.status.notin_(("deleted", "deleting")))
        reg_rows = (await session.execute(reg_stmt)).all()
        reg_ids = {int(aid) for aid, _st in reg_rows if aid is not None}
        registered_accounts = len(reg_ids)
        for _aid, st in reg_rows:
            st_l = str(st or "").strip().lower()
            if st_l == "pending_auth":
                pending_auth_accounts += 1
            elif st_l == "waitlisted":
                waitlisted_accounts += 1
            elif st_l == "suspended":
                suspended_accounts += 1

        auth_stmt = (
            select(Account.id)
            .join(SessionData, SessionData.account_id == Account.id)
            .where(
                Account.status.notin_(("deleted", "deleting")),
                or_(
                    and_(SessionData.access_token.isnot(None), SessionData.access_token != ""),
                    and_(SessionData.refresh_token.isnot(None), SessionData.refresh_token != ""),
                    and_(SessionData.init_data.isnot(None), SessionData.init_data != ""),
                ),
            )
        )
        authorized_ids = {int(aid) for aid in (await session.execute(auth_stmt)).scalars().all() if aid is not None}

        paused_cfg_ids = {
            int(aid)
            for aid in (
                await session.execute(select(BotConfig.account_id).where(BotConfig.is_paused.is_(True)))
            ).scalars().all()
            if aid is not None
        }
        sub_paused_ids = {
            int(aid)
            for aid in (
                await session.execute(
                    select(Account.id).where(
                        Account.status.notin_(("deleted", "deleting")),
                        or_(Account.status == "paused", Account.subscription_paused_at.is_not(None)),
                    )
                )
            ).scalars().all()
            if aid is not None
        }
        active_db_ids = {
            int(aid)
            for aid in (
                await session.execute(
                    select(Account.id).where(
                        Account.is_active.is_(True),
                        Account.status == "active",
                        Account.subscription_paused_at.is_(None),
                    )
                )
            ).scalars().all()
            if aid is not None
        }

        eff_active_ids = (active_db_ids & authorized_ids) - paused_cfg_ids
        active_accounts = len(eff_active_ids)
        paused_accounts = len((paused_cfg_ids | sub_paused_ids) & reg_ids)

    authorized_accounts = len(authorized_ids)
    return {
        "registered_accounts": registered_accounts,
        "authorized_accounts": authorized_accounts,
        "pending_auth_accounts": pending_auth_accounts,
        "waitlisted_accounts": waitlisted_accounts,
        "suspended_accounts": suspended_accounts,
        "paused_accounts": paused_accounts,
        "active_accounts": active_accounts,
        "authorized_ids": authorized_ids,
    }


def _resolve_engine(engine: Optional[AsyncEngine] = None) -> AsyncEngine:
    return engine or get_engine()


def _clean_username(username: Optional[str]) -> Optional[str]:
    if not username:
        return None
    cleaned = str(username).strip().lstrip("@")
    return cleaned[:100] if cleaned else None


def _clean_nickname(nickname: Optional[str]) -> Optional[str]:
    if not nickname:
        return None
    cleaned = str(nickname).strip()
    return cleaned[:100] if cleaned else None


async def _ensure_bot_config_in_session(session: AsyncSession, account_id: int) -> None:
    res = await session.execute(select(BotConfig).where(BotConfig.account_id == account_id))
    if res.scalar_one_or_none() is None:
        session.add(BotConfig(account_id=account_id))


async def get_platform_setting(
    key: str,
    default: Optional[str] = None,
    *,
    engine: Optional[AsyncEngine] = None,
) -> Optional[str]:
    """Читает глобальную настройку платформы из platform_settings."""
    from core.models import PlatformSetting

    eng = engine or get_engine()
    try:
        async with get_session(eng) as session:
            val = (
                await session.execute(select(PlatformSetting.value).where(PlatformSetting.key == str(key)))
            ).scalar_one_or_none()
            return val if val is not None else default
    except Exception:
        return default


async def set_platform_setting(
    key: str,
    value: str,
    *,
    engine: Optional[AsyncEngine] = None,
) -> None:
    """Атомарно сохраняет глобальную настройку платформы (PostgreSQL ON CONFLICT DO UPDATE)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from core.models import PlatformSetting

    eng = engine or get_engine()
    now_utc = datetime.now(timezone.utc)
    async with get_session(eng) as session:
        stmt = (
            pg_insert(PlatformSetting)
            .values(key=str(key), value=str(value), updated_at=now_utc)
            .on_conflict_do_update(
                index_elements=["key"],
                set_={"value": str(value), "updated_at": now_utc},
            )
        )
        await session.execute(stmt)
        await session.commit()


async def get_max_slots(engine: Optional[AsyncEngine] = None) -> int:
    """Возвращает лимит слотов (приоритет у PostgreSQL platform_settings над settings.MAX_ACTIVE_USER_SLOTS)."""
    raw = await get_platform_setting("max_slots", engine=engine)
    if raw is not None:
        try:
            val = max(0, int(raw))
            settings.MAX_ACTIVE_USER_SLOTS = val
            return val
        except (TypeError, ValueError):
            pass
    return max(0, int(getattr(settings, "MAX_ACTIVE_USER_SLOTS", 10)))


async def set_max_slots(value: int, engine: Optional[AsyncEngine] = None) -> int:
    """Персистентно сохраняет лимит слотов в PostgreSQL и синхронизирует settings.MAX_ACTIVE_USER_SLOTS."""
    val = max(0, int(value))
    await set_platform_setting("max_slots", str(val), engine=engine)
    settings.MAX_ACTIVE_USER_SLOTS = val
    return val


async def load_platform_settings_into_runtime(engine: Optional[AsyncEngine] = None) -> Dict[str, Any]:
    """Загружает персистентные настройки (max_slots, registration_mode) из БД в рантайм при старте."""
    max_s = await get_max_slots(engine=engine)
    reg_mode = await get_platform_setting("registration_mode", engine=engine)
    if reg_mode and str(reg_mode).strip().lower() in ("open", "waitlist_only", "closed"):
        settings.REGISTRATION_MODE = str(reg_mode).strip().lower()
    return {
        "max_slots": max_s,
        "registration_mode": str(getattr(settings, "REGISTRATION_MODE", "open")),
    }


async def _compute_slots_in_session(
    session: AsyncSession,
    *,
    max_active_slots: Optional[int] = None,
    registration_mode: Optional[str] = None,
) -> Dict[str, Any]:
    db_max_slots: Optional[int] = None
    db_reg_mode: Optional[str] = None
    if max_active_slots is None or registration_mode is None:
        try:
            from core.models import PlatformSetting
            ps_rows = (
                await session.execute(
                    select(PlatformSetting.key, PlatformSetting.value).where(
                        PlatformSetting.key.in_(["max_slots", "registration_mode"])
                    )
                )
            ).all()
            for pk, pv in ps_rows:
                if pk == "max_slots" and pv is not None:
                    db_max_slots = max(0, int(pv))
                    settings.MAX_ACTIVE_USER_SLOTS = db_max_slots
                elif pk == "registration_mode" and pv:
                    m = str(pv).strip().lower()
                    if m in ("open", "waitlist_only", "closed"):
                        db_reg_mode = m
                        settings.REGISTRATION_MODE = m
        except Exception:
            pass

    effective_max = max(
        0,
        int(
            max_active_slots
            if max_active_slots is not None
            else (db_max_slots if db_max_slots is not None else getattr(settings, "MAX_ACTIVE_USER_SLOTS", 10))
        ),
    )
    mode = str(
        registration_mode
        if registration_mode is not None
        else (db_reg_mode if db_reg_mode is not None else (getattr(settings, "REGISTRATION_MODE", "open") or "open"))
    ).strip().lower()

    from core.models import SessionData

    res = await session.execute(select(Account.id, Account.role, Account.status, Account.tier))
    rows = res.all()

    sess_rows = (await session.execute(select(SessionData))).scalars().all()
    valid_session_ids = {int(s.account_id) for s in sess_rows if has_valid_session(s)}

    ttl_sec = int(getattr(settings, "PENDING_AUTH_SLOT_TTL_SECONDS", PENDING_AUTH_TTL_SECONDS) or 0)
    now_naive = datetime.utcnow()
    pending_rows = (
        await session.execute(
            select(Account.id, Account.waitlist_notified_at, Account.terms_accepted_at, Account.created_at).where(
                Account.status == "pending_auth"
            )
        )
    ).all()
    active_pending_ids: set[int] = set()
    for p_id, p_notified, p_terms, p_created in pending_rows:
        pid = int(p_id)
        if pid in valid_session_ids or ttl_sec <= 0:
            active_pending_ids.add(pid)
            continue
        candidates_dt = [
            _to_naive_utc(dt) for dt in (p_notified, p_terms, p_created) if dt is not None
        ]
        if not candidates_dt:
            active_pending_ids.add(pid)
            continue
        ref_dt = _to_naive_utc(p_notified) if p_notified is not None else max(candidates_dt)
        if ref_dt is not None and (now_naive - ref_dt).total_seconds() < float(ttl_sec):
            active_pending_ids.add(pid)

    active_user_slots = 0
    occupied_free_slots = 0
    occupied_paid_slots = 0
    waitlist_count = 0
    total_registered_users = 0

    for acc_id, role, status, tier in rows:
        if status in ("deleted", "deleting"):
            continue
        total_registered_users += 1
        if status == "waitlisted":
            waitlist_count += 1
        occupies_slot = (
            status == "active"
            or (status == "pending_auth" and int(acc_id) in active_pending_ids)
        )
        if role != "superadmin" and occupies_slot:
            active_user_slots += 1
            if tier in ("paid", "vip"):
                occupied_paid_slots += 1
            else:
                occupied_free_slots += 1

    free_slots_left = max(0, effective_max - active_user_slots)
    return {
        "max_active_slots": effective_max,
        "active_user_slots": active_user_slots,
        "occupied_free_slots": occupied_free_slots,
        "occupied_paid_slots": occupied_paid_slots,
        "free_slots_left": free_slots_left,
        "waitlist_count": waitlist_count,
        "total_registered_users": total_registered_users,
        "registration_mode": mode,
    }


async def _get_waitlist_position_in_session(session: AsyncSession, account_id: int) -> Optional[int]:
    res = await session.execute(
        select(Account.id)
        .where(Account.status == "waitlisted")
        .order_by(Account.priority_score.desc(), Account.waitlist_joined_at.asc(), Account.id.asc())
    )
    ids = [row[0] for row in res.all()]
    try:
        return ids.index(account_id) + 1
    except ValueError:
        return None


async def ensure_primary_admin_account(
    engine: Optional[AsyncEngine] = None,
    *,
    admin_tg_id: Optional[int] = None,
) -> Account:
    """Привязывает account_id=1 к ADMIN_TG_ID и гарантирует права superadmin."""
    eng = _resolve_engine(engine)
    effective_admin_id = int(
        admin_tg_id if admin_tg_id is not None else (getattr(settings, "ADMIN_TG_ID", 0) or 0)
    )
    async with get_session(eng) as session:
        res = await session.execute(select(Account).where(Account.id == 1))
        acc = res.scalar_one_or_none()
        if acc is None and effective_admin_id > 0:
            res_tg = await session.execute(select(Account).where(Account.owner_tg_id == effective_admin_id))
            acc = res_tg.scalar_one_or_none()
        if acc is None:
            phone_val = f"tg:{effective_admin_id}" if effective_admin_id > 0 else "owner_admin"
            acc = Account(
                id=1,
                phone=phone_val,
                owner_tg_id=effective_admin_id if effective_admin_id > 0 else None,
                role="superadmin",
                status="active",
                tier="admin",
                priority_score=TIER_PRIORITY_MAP["admin"],
                is_active=True,
            )
            session.add(acc)
            await session.flush()
            if getattr(getattr(eng, "dialect", None), "name", "") == "postgresql":
                await session.execute(
                    text(
                        "SELECT setval(pg_get_serial_sequence('accounts', 'id'), "
                        "COALESCE((SELECT MAX(id) FROM accounts), 1), true)"
                    )
                )
        else:
            acc.role = "superadmin"
            acc.status = "active"
            acc.tier = "admin"
            acc.priority_score = TIER_PRIORITY_MAP["admin"]
            acc.is_active = True
            if effective_admin_id > 0 and acc.owner_tg_id != effective_admin_id:
                acc.owner_tg_id = effective_admin_id
        await _ensure_bot_config_in_session(session, acc.id)
        await session.flush()
        await session.refresh(acc)
        session.expunge(acc)
        return acc


async def get_account_by_id(account_id: int, engine: Optional[AsyncEngine] = None) -> Optional[Account]:
    eng = _resolve_engine(engine)
    async with get_session(eng) as session:
        res = await session.execute(select(Account).where(Account.id == int(account_id)))
        acc = res.scalar_one_or_none()
        if acc is not None:
            session.expunge(acc)
        return acc


async def get_account_by_tg_id(tg_id: int, engine: Optional[AsyncEngine] = None) -> Optional[Account]:
    eng = _resolve_engine(engine)
    async with get_session(eng) as session:
        res = await session.execute(select(Account).where(Account.owner_tg_id == int(tg_id)))
        acc = res.scalar_one_or_none()
        if acc is not None:
            session.expunge(acc)
        return acc


async def list_accounts(
    engine: Optional[AsyncEngine] = None,
    *,
    status: Optional[str] = None,
    role: Optional[str] = None,
) -> List[Account]:
    eng = _resolve_engine(engine)
    async with get_session(eng) as session:
        stmt = select(Account).order_by(Account.id.asc())
        if status is not None:
            stmt = stmt.where(Account.status == status)
        if role is not None:
            stmt = stmt.where(Account.role == role)
        res = await session.execute(stmt)
        items = list(res.scalars().all())
        for item in items:
            session.expunge(item)
        return items


async def get_slot_capacity_stats(
    engine: Optional[AsyncEngine] = None,
    *,
    max_active_slots: Optional[int] = None,
    registration_mode: Optional[str] = None,
    cleanup_stale: bool = False,
) -> Dict[str, Any]:
    eng = _resolve_engine(engine)
    async with get_session(eng) as session:
        if cleanup_stale:
            removed = await _cleanup_stale_pending_auth_in_session(
                session,
                ttl_seconds=int(getattr(settings, "PENDING_AUTH_SLOT_TTL_SECONDS", PENDING_AUTH_TTL_SECONDS) or 0),
                admin_tg_id=int(getattr(settings, "ADMIN_TG_ID", 0) or 0),
            )
            if removed:
                await session.commit()
        return await _compute_slots_in_session(
            session,
            max_active_slots=max_active_slots,
            registration_mode=registration_mode,
        )


async def touch_webapp_open(
    account_id: int,
    opened_at: Optional[datetime] = None,
    *,
    force: bool = False,
    throttle_sec: float = 60.0,
    engine: Optional[AsyncEngine] = None,
) -> bool:
    """Фиксирует время последнего открытия WebApp с per-account throttle (безотказно, не роняет запрос)."""
    try:
        aid = int(account_id or 0)
    except (TypeError, ValueError):
        return False
    if aid <= 0:
        return False

    now_mono = time.monotonic()
    if not force and throttle_sec > 0:
        prev_mono = _webapp_open_throttle_mono.get(aid)
        if prev_mono is not None and (now_mono - prev_mono) < float(throttle_sec):
            return False

    dt_utc = opened_at if isinstance(opened_at, datetime) else datetime.now(timezone.utc)
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    else:
        dt_utc = dt_utc.astimezone(timezone.utc)

    try:
        eng = _resolve_engine(engine)
        async with get_session(eng) as session:
            await session.execute(
                update(Account)
                .where(Account.id == aid)
                .values(last_webapp_open_at=dt_utc)
            )
            await session.commit()
        _webapp_open_throttle_mono[aid] = now_mono
        return True
    except Exception as exc:
        logger.debug("touch_webapp_open skipped for account_id=%s: %s", aid, exc)
        return False


async def get_waitlist_position(account_id: int, engine: Optional[AsyncEngine] = None) -> Optional[int]:
    eng = _resolve_engine(engine)
    async with get_session(eng) as session:
        return await _get_waitlist_position_in_session(session, int(account_id))


async def register_or_get_telegram_user(
    tg_id: int,
    username: Optional[str] = None,
    nickname: Optional[str] = None,
    *,
    engine: Optional[AsyncEngine] = None,
    max_active_slots: Optional[int] = None,
    registration_mode: Optional[str] = None,
    waitlist_enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    """Идемпотентная саморегистрация Telegram-пользователя с учетом лимита слотов и листа ожидания."""
    eng = _resolve_engine(engine)
    uid = int(tg_id)
    clean_uname = _clean_username(username)
    clean_nick = _clean_nickname(nickname)
    admin_tg_id = int(getattr(settings, "ADMIN_TG_ID", 0) or 0)
    eff_waitlist = (
        bool(waitlist_enabled)
        if waitlist_enabled is not None
        else bool(getattr(settings, "WAITLIST_ENABLED", True))
    )

    async with _registration_lock:
        if admin_tg_id > 0 and uid == admin_tg_id:
            acc = await ensure_primary_admin_account(eng, admin_tg_id=admin_tg_id)
            if clean_uname or clean_nick:
                async with get_session(eng) as session:
                    res = await session.execute(select(Account).where(Account.id == acc.id))
                    db_acc = res.scalar_one()
                    if clean_uname:
                        db_acc.owner_username = clean_uname
                    if clean_nick and not db_acc.nickname:
                        db_acc.nickname = clean_nick
                    await session.flush()
                    await session.refresh(db_acc)
                    session.expunge(db_acc)
                    acc = db_acc
            slots = await get_slot_capacity_stats(
                eng,
                max_active_slots=max_active_slots,
                registration_mode=registration_mode,
            )
            return {
                "account": acc,
                "account_id": acc.id,
                "created": False,
                "status": acc.status,
                "role": acc.role,
                "tier": acc.tier,
                "priority_score": acc.priority_score,
                "waitlist_position": None,
                "registration_closed": False,
                "slots": slots,
            }

        async with get_session(eng) as session:
            res = await session.execute(select(Account).where(Account.owner_tg_id == uid))
            existing = res.scalar_one_or_none()
            if existing is not None:
                if clean_uname:
                    existing.owner_username = clean_uname
                if clean_nick and not existing.nickname:
                    existing.nickname = clean_nick
                await session.flush()
                waitlist_pos = (
                    await _get_waitlist_position_in_session(session, existing.id)
                    if existing.status == "waitlisted"
                    else None
                )
                slots = await _compute_slots_in_session(
                    session,
                    max_active_slots=max_active_slots,
                    registration_mode=registration_mode,
                )
                await session.refresh(existing)
                session.expunge(existing)
                return {
                    "account": existing,
                    "account_id": existing.id,
                    "created": False,
                    "status": existing.status,
                    "role": existing.role,
                    "tier": existing.tier,
                    "priority_score": existing.priority_score,
                    "waitlist_position": waitlist_pos,
                    "registration_closed": False,
                    "slots": slots,
                }

            slots = await _compute_slots_in_session(
                session,
                max_active_slots=max_active_slots,
                registration_mode=registration_mode,
            )
            if slots["registration_mode"] in ("closed", "invite_only"):
                return {
                    "account": None,
                    "account_id": None,
                    "created": False,
                    "status": "closed",
                    "role": "guest",
                    "tier": "free",
                    "priority_score": 0,
                    "waitlist_position": None,
                    "registration_closed": True,
                    "slots": slots,
                }

            now_dt = datetime.utcnow()
            if slots["free_slots_left"] <= 0:
                removed_on_demand = await _cleanup_stale_pending_auth_in_session(
                    session,
                    ttl_seconds=int(getattr(settings, "PENDING_AUTH_SLOT_TTL_SECONDS", 3600) or 0),
                    admin_tg_id=int(getattr(settings, "ADMIN_TG_ID", 0) or 0),
                    now=now_dt,
                )
                if removed_on_demand:
                    slots = await _compute_slots_in_session(
                        session,
                        max_active_slots=max_active_slots,
                        registration_mode=registration_mode,
                    )
            if slots["free_slots_left"] > 0 and slots["registration_mode"] != "waitlist_only":
                acc = Account(
                    owner_tg_id=uid,
                    owner_username=clean_uname,
                    nickname=clean_nick,
                    phone=f"tg:{uid}",
                    is_active=True,
                    role="user",
                    status="pending_auth",
                    tier="free",
                    priority_score=TIER_PRIORITY_MAP["free"],
                )
                session.add(acc)
                await session.flush()
                await _ensure_bot_config_in_session(session, acc.id)
                await session.flush()
                slots_after = await _compute_slots_in_session(
                    session,
                    max_active_slots=max_active_slots,
                    registration_mode=registration_mode,
                )
                await session.refresh(acc)
                session.expunge(acc)
                return {
                    "account": acc,
                    "account_id": acc.id,
                    "created": True,
                    "status": acc.status,
                    "role": acc.role,
                    "tier": acc.tier,
                    "priority_score": acc.priority_score,
                    "waitlist_position": None,
                    "registration_closed": False,
                    "slots": slots_after,
                }

            if not eff_waitlist:
                return {
                    "account": None,
                    "account_id": None,
                    "created": False,
                    "status": "closed",
                    "role": "guest",
                    "tier": "free",
                    "priority_score": 0,
                    "waitlist_position": None,
                    "registration_closed": True,
                    "slots": slots,
                }

            acc = Account(
                owner_tg_id=uid,
                owner_username=clean_uname,
                nickname=clean_nick,
                phone=f"tg:{uid}",
                is_active=False,
                role="user",
                status="waitlisted",
                tier="free",
                priority_score=TIER_PRIORITY_MAP["free"],
                waitlist_joined_at=now_dt,
            )
            session.add(acc)
            await session.flush()
            if getattr(getattr(eng, "dialect", None), "name", "") == "postgresql":
                await session.execute(
                    text(
                        "SELECT setval(pg_get_serial_sequence('accounts', 'id'), "
                        "COALESCE((SELECT MAX(id) FROM accounts), 1), true)"
                    )
                )
            await _ensure_bot_config_in_session(session, acc.id)
            await session.flush()
            waitlist_pos = await _get_waitlist_position_in_session(session, acc.id)
            slots_after = await _compute_slots_in_session(
                session,
                max_active_slots=max_active_slots,
                registration_mode=registration_mode,
            )
            await session.refresh(acc)
            session.expunge(acc)
            return {
                "account": acc,
                "account_id": acc.id,
                "created": True,
                "status": acc.status,
                "role": acc.role,
                "tier": acc.tier,
                "priority_score": acc.priority_score,
                "waitlist_position": waitlist_pos,
                "registration_closed": False,
                "slots": slots_after,
            }


async def promote_next_from_waitlist(
    engine: Optional[AsyncEngine] = None,
    *,
    max_active_slots: Optional[int] = None,
) -> Optional[Account]:
    """Продвигает самого приоритетного игрока из листа ожидания в pending_auth при наличии свободного слота."""
    eng = _resolve_engine(engine)
    async with _registration_lock:
        async with get_session(eng) as session:
            slots = await _compute_slots_in_session(session, max_active_slots=max_active_slots)
            if slots["free_slots_left"] <= 0:
                return None

            res = await session.execute(
                select(Account)
                .where(Account.status == "waitlisted")
                .order_by(Account.priority_score.desc(), Account.waitlist_joined_at.asc(), Account.id.asc())
                .limit(1)
            )
            candidate = res.scalar_one_or_none()
            if candidate is None:
                return None

            candidate.status = "pending_auth"
            candidate.is_active = True
            candidate.waitlist_notified_at = datetime.utcnow()
            await session.flush()
            await session.refresh(candidate)
            session.expunge(candidate)
            return candidate


async def notify_waitlist_promoted_user(
    account: Any,
    *,
    bot: Optional[Any] = None,
) -> bool:
    """Отправляет уведомление в Telegram пользователю, продвинутому из waitlist в pending_auth."""
    tg_id = int(getattr(account, "owner_tg_id", 0) or 0)
    if tg_id <= 0:
        return False

    msg_text = (
        "Для вас освободился слот в Общак Боте! Откройте приложение и подключите "
        "игровой аккаунт в течение 1 часа, иначе слот автоматически перейдет "
        "следующему пользователю в очереди."
    )
    pub_url = str(getattr(settings, "WEBAPP_PUBLIC_URL", "") or "").strip()
    has_webapp = pub_url.startswith("http")

    eff_bot = bot
    if eff_bot is None:
        try:
            from bot.handlers import bot_context
            eff_bot = getattr(bot_context, "bot", None)
        except Exception:
            eff_bot = None
    if eff_bot is None:
        try:
            from core.runtime_registry import runtime_registry
            for cand_id in (1, int(getattr(account, "id", 1) or 1)):
                rt = runtime_registry.get(cand_id)
                notifier = getattr(rt, "notifier", None) if rt is not None else None
                if notifier is not None and getattr(notifier, "bot", None) is not None:
                    eff_bot = notifier.bot
                    break
        except Exception:
            eff_bot = None

    if eff_bot is not None:
        try:
            reply_markup = None
            if has_webapp:
                from bot.handlers import build_welcome_keyboard
                reply_markup = build_welcome_keyboard(pub_url)
            await eff_bot.send_message(
                chat_id=tg_id,
                text=msg_text,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            return True
        except Exception as exc:
            logger.warning(
                "Не удалось отправить уведомление о слоте через bot (account_id=%s, tg_id=%s): %s",
                getattr(account, "id", None),
                tg_id,
                exc,
            )
            return False

    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False

    token = str(getattr(settings, "PUBLIC_BOT_TOKEN", "") or getattr(settings, "TG_BOT_TOKEN", "") or "").strip()
    if not token:
        return False

    payload: Dict[str, Any] = {
        "chat_id": tg_id,
        "text": msg_text,
        "parse_mode": "HTML",
    }
    if has_webapp:
        payload["reply_markup"] = {
            "inline_keyboard": [[{"text": "Открыть Общак", "web_app": {"url": pub_url}}]]
        }

    try:
        import httpx
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=payload,
            )
            if resp.status_code == 200:
                return True
            logger.warning(
                "Telegram API вернул %s при оповещении о слоте (tg_id=%s): %s",
                resp.status_code,
                tg_id,
                resp.text[:200],
            )
    except Exception as exc:
        logger.warning("Ошибка HTTP-уведомления о слоте (tg_id=%s): %s", tg_id, exc)
    return False


async def promote_available_waitlist_slots(
    engine: Optional[AsyncEngine] = None,
    *,
    max_active_slots: Optional[int] = None,
    notify: bool = True,
    bot: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Продвигает всех доступных пользователей из waitlist под свободные слоты и оповещает в Telegram."""
    eng = _resolve_engine(engine)
    slots_snap = await get_slot_capacity_stats(engine=eng, cleanup_stale=False)
    free_left = max(0, int(slots_snap.get("free_slots_left") or 0))
    promoted_items: List[Dict[str, Any]] = []
    for _ in range(free_left):
        promoted = await promote_next_from_waitlist(engine=eng, max_active_slots=max_active_slots)
        if promoted is None:
            break
        notified = await notify_waitlist_promoted_user(promoted, bot=bot) if notify else False
        logger.info(
            "[WAITLIST_PROMOTE] account_id=%s tg_id=%s notified=%s",
            promoted.id,
            promoted.owner_tg_id,
            notified,
        )
        promoted_items.append(
            {
                "id": int(promoted.id),
                "owner_tg_id": promoted.owner_tg_id,
                "owner_username": promoted.owner_username,
                "status": str(promoted.status),
                "tier": str(promoted.tier or "free"),
                "notified": bool(notified),
            }
        )
    return promoted_items


async def upgrade_account_tier_and_priority(
    account_id: int,
    *,
    tier: str,
    priority_score: Optional[int] = None,
    expires_at: Optional[datetime] = None,
    engine: Optional[AsyncEngine] = None,
) -> Optional[Account]:
    """Обновляет тариф, числовой приоритет и срок действия аккаунта."""
    eng = _resolve_engine(engine)
    clean_tier = str(tier).strip().lower()
    eff_priority = (
        int(priority_score)
        if priority_score is not None
        else TIER_PRIORITY_MAP.get(clean_tier, 0)
    )
    async with get_session(eng) as session:
        res = await session.execute(select(Account).where(Account.id == int(account_id)))
        acc = res.scalar_one_or_none()
        if acc is None:
            return None
        acc.tier = clean_tier
        acc.priority_score = eff_priority
        if expires_at is not None:
            acc.expires_at = expires_at
        await session.flush()
        await session.refresh(acc)
        session.expunge(acc)
        return acc


async def update_account_status(
    account_id: int,
    status: str,
    *,
    engine: Optional[AsyncEngine] = None,
) -> Optional[Account]:
    """Безопасная смена статуса аккаунта."""
    eng = _resolve_engine(engine)
    clean_status = str(status).strip().lower()
    async with get_session(eng) as session:
        res = await session.execute(select(Account).where(Account.id == int(account_id)))
        acc = res.scalar_one_or_none()
        if acc is None:
            return None
        acc.status = clean_status
        acc.is_active = clean_status in ("active", "pending_auth")
        if clean_status == "waitlisted" and acc.waitlist_joined_at is None:
            acc.waitlist_joined_at = datetime.utcnow()
        await session.flush()
        await session.refresh(acc)
        session.expunge(acc)
        return acc


async def _delete_account_in_session(
    session: AsyncSession,
    acc_id: int,
    *,
    expected_status: Optional[str] = None,
) -> int:
    """Каскадно удаляет все дочерние записи и саму строку Account в рамках открытой сессии."""
    if expected_status is not None:
        chk = await session.execute(
            select(Account.status).where(Account.id == acc_id).with_for_update()
        )
        cur_status = chk.scalar_one_or_none()
        if cur_status != expected_status:
            return 0

    deleted_rows = 0
    for raw_tbl in ("daily_resource_snapshots", "monthly_tasks_schedule"):
        r_raw = await session.execute(
            text(f"DELETE FROM {raw_tbl} WHERE account_id = :aid"),
            {"aid": acc_id},
        )
        deleted_rows += int(r_raw.rowcount or 0)

    for tbl in reversed(Base.metadata.sorted_tables):
        if tbl.name != "accounts" and "account_id" in tbl.c:
            r_orm = await session.execute(tbl.delete().where(tbl.c.account_id == acc_id))
            deleted_rows += int(r_orm.rowcount or 0)

    del_stmt = Account.__table__.delete().where(Account.__table__.c.id == acc_id)
    if expected_status is not None:
        del_stmt = del_stmt.where(Account.__table__.c.status == expected_status)
    r_acc = await session.execute(del_stmt)
    deleted_rows += int(r_acc.rowcount or 0)
    return deleted_rows


def _to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _cleanup_account_local_artifacts(
    acc_id: int,
    *,
    session_name: Optional[str] = None,
    runtime_registry: Optional[Any] = None,
    state_hub: Optional[Any] = None,
) -> None:
    """Удаляет осиротевшие локальные файлы Telethon-сессии и очищает состояние в памяти."""
    if state_hub is not None and hasattr(state_hub, "invalidate_account"):
        try:
            state_hub.invalidate_account(acc_id)
        except Exception:
            pass

    if runtime_registry is not None and hasattr(runtime_registry, "unregister"):
        try:
            runtime_registry.unregister(acc_id)
        except Exception:
            pass

    try:
        from core.db.engine import PROJECT_ROOT
        candidates = [
            PROJECT_ROOT / "storage" / "sessions" / f"acc_{acc_id}",
            Path(f"storage/sessions/acc_{acc_id}"),
        ]
        if session_name and str(session_name).strip():
            candidates.append(Path(str(session_name).strip()))
        seen: set[str] = set()
        for base in candidates:
            for suffix in ("", ".session", ".session-journal", ".session-wal", ".session-shm"):
                p = Path(f"{base}{suffix}") if suffix else base
                p_str = str(p)
                if p_str in seen:
                    continue
                seen.add(p_str)
                if p.is_file():
                    try:
                        p.unlink()
                    except Exception:
                        pass
    except Exception:
        pass


async def _cleanup_stale_pending_auth_in_session(
    session: AsyncSession,
    *,
    ttl_seconds: int,
    admin_tg_id: int = 0,
    runtime_registry: Optional[Any] = None,
    state_hub: Optional[Any] = None,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Удаляет просроченные pending_auth аккаунты без валидной сессии внутри переданной сессии."""
    from core.models import SessionData

    if int(ttl_seconds or 0) <= 0:
        return []

    now_naive = _to_naive_utc(now) or datetime.utcnow()
    cand_rows = list(
        (
            await session.execute(
                select(Account)
                .where(Account.status == "pending_auth")
                .order_by(Account.id.asc())
                .with_for_update(skip_locked=True)
            )
        ).scalars().all()
    )
    if not cand_rows:
        return []

    cand_ids = [int(a.id) for a in cand_rows]
    sess_rows = list(
        (
            await session.execute(
                select(SessionData).where(SessionData.account_id.in_(cand_ids))
            )
        ).scalars().all()
    )
    sess_by_acc = {int(s.account_id): s for s in sess_rows}

    eff_hub = state_hub
    if eff_hub is None:
        try:
            from core.state_hub import state_hub as _global_hub
            eff_hub = _global_hub
        except Exception:
            eff_hub = None

    removed: List[Dict[str, Any]] = []
    for acc in cand_rows:
        acc_id = int(acc.id)
        if (
            acc_id == 1
            or str(getattr(acc, "role", "") or "").strip().lower() == "superadmin"
            or str(getattr(acc, "tier", "") or "").strip().lower() == "admin"
        ):
            continue
        if admin_tg_id > 0 and acc.owner_tg_id is not None and int(acc.owner_tg_id) == int(admin_tg_id):
            continue
        raw_game_uid = getattr(acc, "game_user_id", None)
        if raw_game_uid is not None and str(raw_game_uid).strip() != "":
            continue
        if has_valid_session(sess_by_acc.get(acc_id)):
            continue
        if runtime_registry is not None:
            try:
                rt = runtime_registry.get(acc_id, fallback_default=False)
                if rt is not None:
                    is_actually_started = bool(
                        getattr(rt, "is_started", False)
                        or (
                            getattr(rt, "auth_provider", None) is not None
                            and getattr(rt, "routine_worker", None) is not None
                        )
                    )
                    if is_actually_started:
                        continue
            except Exception:
                pass

        notified_dt = _to_naive_utc(getattr(acc, "waitlist_notified_at", None))
        created_dt = _to_naive_utc(getattr(acc, "created_at", None))
        terms_dt = _to_naive_utc(getattr(acc, "terms_accepted_at", None))
        if notified_dt is not None:
            ref_time = notified_dt
        elif created_dt is not None or terms_dt is not None:
            ref_time = max(created_dt or terms_dt, terms_dt or created_dt)
        else:
            continue
        age_sec = (now_naive - ref_time).total_seconds()
        if age_sec < float(ttl_seconds):
            continue

        tg_id_val = acc.owner_tg_id
        uname_val = acc.owner_username
        sess_name_val = getattr(acc, "session_name", None)
        acc.status = "deleting"
        await session.flush()
        deleted_cnt = await _delete_account_in_session(session, acc_id, expected_status="deleting")
        if deleted_cnt <= 0:
            continue
        logger.info(
            "[SLOT_CLEANUP] Removed stale pending_auth account_id=%s tg_id=%s username=%s age_sec=%s",
            acc_id,
            tg_id_val,
            uname_val or "-",
            int(age_sec),
        )
        removed.append(
            {
                "id": acc_id,
                "owner_tg_id": tg_id_val,
                "username": uname_val,
                "session_name": sess_name_val,
            }
        )

    return removed


async def _finalize_removed_account_artifacts(
    removed_items: List[Dict[str, Any]],
    *,
    runtime_registry: Optional[Any] = None,
    state_hub: Optional[Any] = None,
) -> None:
    """Закрывает Telethon-клиенты и удаляет локальные файлы сессий строго ПОСЛЕ commit БД."""
    if not removed_items:
        return
    eff_hub = state_hub
    if eff_hub is None:
        try:
            from core.state_hub import state_hub as _global_hub
            eff_hub = _global_hub
        except Exception:
            eff_hub = None
    for item in removed_items:
        acc_id = int(item["id"])
        sess_name_val = item.get("session_name")
        try:
            from core.onboarding import telegram_onboarding_manager
            await telegram_onboarding_manager.close_account_flow(acc_id)
        except Exception:
            pass
        try:
            from telegram.session_manager import disconnect_clients_for_session
            if sess_name_val:
                await disconnect_clients_for_session(str(sess_name_val))
            await disconnect_clients_for_session(f"acc_{acc_id}")
        except Exception:
            pass
        _cleanup_account_local_artifacts(
            acc_id,
            session_name=sess_name_val,
            runtime_registry=runtime_registry,
            state_hub=eff_hub,
        )


async def cleanup_stale_pending_auth_accounts(
    engine: Optional[AsyncEngine] = None,
    *,
    ttl_seconds: Optional[int] = None,
    admin_tg_id: Optional[int] = None,
    runtime_registry: Optional[Any] = None,
    state_hub: Optional[Any] = None,
    now: Optional[datetime] = None,
    bot: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """
    Удаляет просроченные аккаунты в статусе `pending_auth` без игровой сессии.
    Защищает суперадмина, ADMIN_TG_ID, активные рантаймы и любые аккаунты с валидной SessionData.
    """
    eff_ttl = (
        int(ttl_seconds)
        if ttl_seconds is not None
        else int(getattr(settings, "PENDING_AUTH_SLOT_TTL_SECONDS", PENDING_AUTH_TTL_SECONDS) or 0)
    )
    if eff_ttl <= 0:
        return []

    eff_admin_tg_id = (
        int(admin_tg_id)
        if admin_tg_id is not None
        else int(getattr(settings, "ADMIN_TG_ID", 0) or 0)
    )
    if runtime_registry is None:
        try:
            from core.runtime_registry import runtime_registry as _global_registry
            runtime_registry = _global_registry
        except Exception:
            runtime_registry = None

    eng = _resolve_engine(engine)
    try:
        async with get_session(eng) as session:
            removed = await _cleanup_stale_pending_auth_in_session(
                session,
                ttl_seconds=eff_ttl,
                admin_tg_id=eff_admin_tg_id,
                runtime_registry=runtime_registry,
                state_hub=state_hub,
                now=now,
            )
            if removed:
                await session.commit()
        if removed:
            await _finalize_removed_account_artifacts(
                removed,
                runtime_registry=runtime_registry,
                state_hub=state_hub,
            )
        if removed:
            promoted_items = await promote_available_waitlist_slots(engine=eng, notify=True, bot=bot)
            logger.info(
                "[SLOT_CLEANUP] Cleanup finished: removed=%s promoted_from_waitlist=%s",
                len(removed),
                len(promoted_items),
            )
        return removed
    except Exception as exc:
        logger.exception("[SLOT_CLEANUP] Критическая ошибка автоочистки pending_auth: %s", exc)
        raise


async def delete_account_completely(
    account_id: int,
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    """Каскадно удаляет аккаунт и все его дочерние/raw записи в PostgreSQL (с защитой суперадмина)."""
    eng = _resolve_engine(engine)
    acc_id = int(account_id)
    async with get_session(eng) as session:
        res = await session.execute(select(Account).where(Account.id == acc_id))
        acc = res.scalar_one_or_none()
        if acc is None:
            return {"deleted": False, "reason": "not_found"}
        if acc.id == 1 or str(acc.role or "").strip().lower() == "superadmin":
            raise ValueError("Cannot delete superadmin account")

        snapshot = {
            "id": acc.id,
            "owner_tg_id": acc.owner_tg_id,
            "owner_username": acc.owner_username,
            "nickname": acc.nickname,
            "status": acc.status,
            "session_name": acc.session_name,
        }

        deleted_rows = await _delete_account_in_session(session, acc_id)
        await session.commit()

        return {
            "deleted": True,
            "account_id": acc_id,
            "snapshot": snapshot,
            "deleted_rows": deleted_rows,
        }
