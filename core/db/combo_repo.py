"""Репозиторий суточных комбо боссов и кворум-отчетов (PostgreSQL 18.7, фильтрация строго по дате МСК)."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.engine import get_session
from core.models import DailyBossCombo, DailyComboReport

logger = logging.getLogger(__name__)
MSK_TZ = timezone(timedelta(hours=3))


def current_msk_date() -> str:
    """Возвращает текущую дату по МСК в формате YYYY-MM-DD."""
    return datetime.now(MSK_TZ).strftime("%Y-%m-%d")


def seconds_until_msk_midnight() -> int:
    """Количество секунд до ближайшей полуночи 00:00 МСК."""
    now = datetime.now(MSK_TZ)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(0, int((tomorrow - now).total_seconds()))


def _format_dt_msk_hm(dt_val: Optional[datetime]) -> Optional[str]:
    if dt_val is None:
        return None
    if dt_val.tzinfo is None:
        dt_val = dt_val.replace(tzinfo=timezone.utc)
    return dt_val.astimezone(MSK_TZ).strftime("%H:%M")


def _row_to_dict(row: DailyBossCombo) -> Dict[str, Any]:
    try:
        seq = json.loads(row.sequence_json or "[]")
        if not isinstance(seq, list):
            seq = []
    except Exception:
        seq = []
    try:
        rewards = json.loads(row.rewards_json or "{}")
        if not isinstance(rewards, dict):
            rewards = {}
    except Exception:
        rewards = {}
    try:
        breakdown = json.loads(row.cost_breakdown_json or "{}")
        if not isinstance(breakdown, dict):
            breakdown = {}
    except Exception:
        breakdown = {}

    v_status = getattr(row, "verification_status", None) or ("solved_live" if row.source == "solved_live" else "unverified")
    created_dt = getattr(row, "created_at", None)
    updated_dt = getattr(row, "updated_at", None)
    return {
        "id": row.id,
        "day_msk": row.day_msk,
        "boss_id": int(row.boss_id),
        "boss_name": row.boss_name or "",
        "combo_mode": row.combo_mode,
        "sequence": seq,
        "is_solved": len(seq) > 0,
        "rewards": rewards,
        "cost_rubles": int(row.cost_rubles or 0),
        "cost_breakdown": breakdown,
        "source": row.source or "pending",
        "solver_name": row.solver_name,
        "verification_status": v_status,
        "confirmations_count": int(getattr(row, "confirmations_count", 0) or 0),
        "conflict_variants_count": int(getattr(row, "conflict_variants_count", 0) or 0),
        "created_at": created_dt.isoformat() if created_dt else None,
        "updated_at": updated_dt.isoformat() if updated_dt else None,
        "added_at_msk": _format_dt_msk_hm(created_dt or updated_dt) if len(seq) > 0 else None,
        "updated_at_msk": _format_dt_msk_hm(updated_dt) if len(seq) > 0 else None,
    }


async def purge_old_daily_combos(engine: AsyncEngine, today_msk: Optional[str] = None) -> int:
    """Удаляет устаревшие комбо и репорты за прошлые сутки (day_msk < today_msk)."""
    target_day = today_msk or current_msk_date()
    async with get_session(engine) as session:
        res1 = await session.execute(delete(DailyBossCombo).where(DailyBossCombo.day_msk < target_day))
        res2 = await session.execute(delete(DailyComboReport).where(DailyComboReport.day_msk < target_day))
        await session.commit()
        return int(res1.rowcount or 0) + int(res2.rowcount or 0)


async def get_daily_combos(
    engine: AsyncEngine,
    day_msk: Optional[str] = None,
    *,
    boss_id: Optional[int] = None,
    combo_mode: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Возвращает актуальные комбо строго за указанную (или сегодняшнюю МСК) дату."""
    target_day = day_msk or current_msk_date()
    async with get_session(engine) as session:
        stmt = select(DailyBossCombo).where(DailyBossCombo.day_msk == target_day)
        if boss_id is not None:
            stmt = stmt.where(DailyBossCombo.boss_id == int(boss_id))
        if combo_mode:
            stmt = stmt.where(DailyBossCombo.combo_mode == str(combo_mode).strip().lower())
        stmt = stmt.order_by(DailyBossCombo.boss_id.asc(), DailyBossCombo.combo_mode.asc())
        rows = (await session.execute(stmt)).scalars().all()
        return [_row_to_dict(r) for r in rows]


async def upsert_daily_combo(
    engine: AsyncEngine,
    *,
    day_msk: str,
    boss_id: int,
    boss_name: str,
    combo_mode: str,
    sequence: List[str],
    rewards: Dict[str, Any],
    cost_rubles: int,
    cost_breakdown: Dict[str, Any],
    source: str = "pending",
    solver_name: Optional[str] = None,
    verification_status: Optional[str] = None,
    confirmations_count: Optional[int] = None,
    conflict_variants_count: Optional[int] = None,
    allow_overwrite_by_consensus: bool = False,
    first_added_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Идемпотентный upsert записи суточного комбо (solved_live заблокирован от перезаписи чатом)."""
    mode_norm = str(combo_mode or "").strip().lower()
    now_utc = datetime.now(timezone.utc)
    seq_clean = [str(s) for s in (sequence or []) if str(s).strip()]

    v_status = verification_status
    if not v_status:
        if source == "solved_live":
            v_status = "solved_live"
        elif seq_clean:
            v_status = "unverified"
        else:
            v_status = "unverified"

    async with get_session(engine) as session:
        stmt = select(DailyBossCombo).where(
            DailyBossCombo.day_msk == day_msk,
            DailyBossCombo.boss_id == int(boss_id),
            DailyBossCombo.combo_mode == mode_norm,
        )
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing is None:
            row = DailyBossCombo(
                day_msk=day_msk,
                boss_id=int(boss_id),
                boss_name=boss_name or "",
                combo_mode=mode_norm,
                sequence_json=json.dumps(seq_clean, ensure_ascii=False),
                rewards_json=json.dumps(rewards or {}, ensure_ascii=False),
                cost_rubles=int(cost_rubles or 0),
                cost_breakdown_json=json.dumps(cost_breakdown or {}, ensure_ascii=False),
                source=source or ("solved_live" if seq_clean else "pending"),
                solver_name=solver_name,
                verification_status=v_status,
                confirmations_count=int(confirmations_count if confirmations_count is not None else (1 if seq_clean else 0)),
                conflict_variants_count=int(conflict_variants_count or 0),
                created_at=(first_added_at or now_utc) if seq_clean else None,
                updated_at=now_utc,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _row_to_dict(row)

        if boss_name:
            existing.boss_name = boss_name
        if rewards:
            existing.rewards_json = json.dumps(rewards, ensure_ascii=False)

        # Живой бой имеет наивысший приоритет и защищен от перезаписи сообщениями из чата
        is_locked_live = (existing.source == "solved_live" or existing.verification_status == "solved_live")
        if is_locked_live and source != "solved_live":
            existing.updated_at = now_utc
            await session.commit()
            await session.refresh(existing)
            return _row_to_dict(existing)

        if seq_clean and (not is_locked_live or source == "solved_live" or allow_overwrite_by_consensus):
            if getattr(existing, "created_at", None) is None:
                existing.created_at = first_added_at or now_utc
            existing.sequence_json = json.dumps(seq_clean, ensure_ascii=False)
            existing.cost_rubles = int(cost_rubles or 0)
            existing.cost_breakdown_json = json.dumps(cost_breakdown or {}, ensure_ascii=False)
            existing.source = source or "solved_live"
            existing.verification_status = "solved_live" if source == "solved_live" else v_status
            if confirmations_count is not None:
                existing.confirmations_count = int(confirmations_count)
            if conflict_variants_count is not None:
                existing.conflict_variants_count = int(conflict_variants_count)
            if solver_name:
                existing.solver_name = solver_name

        existing.updated_at = now_utc
        await session.commit()
        await session.refresh(existing)
        return _row_to_dict(existing)


async def record_combo_report(
    engine: AsyncEngine,
    *,
    day_msk: str,
    boss_id: int,
    combo_mode: str,
    sender_id: int,
    sender_name: Optional[str],
    message_id: Optional[int],
    sequence: List[str],
    reported_at: Optional[datetime] = None,
) -> bool:
    """
    Сохраняет или обновляет голос конкретного Telegram-пользователя (1 автор = 1 голос).
    Возвращает True, если голос новый или изменился.
    """
    mode_norm = str(combo_mode or "").strip().lower()
    seq_clean = [str(s) for s in (sequence or []) if str(s).strip()]
    if not seq_clean:
        return False
    seq_json = json.dumps(seq_clean, ensure_ascii=False)
    seq_hash = hashlib.sha256(seq_json.encode("utf-8")).hexdigest()
    rep_dt = reported_at or datetime.now(timezone.utc)

    async with get_session(engine) as session:
        stmt = select(DailyComboReport).where(
            DailyComboReport.day_msk == day_msk,
            DailyComboReport.boss_id == int(boss_id),
            DailyComboReport.combo_mode == mode_norm,
            DailyComboReport.sender_id == int(sender_id),
        )
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing is None:
            session.add(
                DailyComboReport(
                    day_msk=day_msk,
                    boss_id=int(boss_id),
                    combo_mode=mode_norm,
                    sender_id=int(sender_id),
                    sender_name=(sender_name or "")[:128] or None,
                    message_id=int(message_id) if message_id is not None else None,
                    sequence_hash=seq_hash,
                    sequence_json=seq_json,
                    reported_at=rep_dt,
                )
            )
            await session.commit()
            return True

        changed = (existing.sequence_hash != seq_hash) or (
            message_id is not None and existing.message_id != int(message_id)
        )
        existing.sequence_hash = seq_hash
        existing.sequence_json = seq_json
        if sender_name:
            existing.sender_name = sender_name[:128]
        if message_id is not None:
            existing.message_id = int(message_id)
        existing.reported_at = rep_dt
        await session.commit()
        return changed


async def recompute_combo_consensus(
    engine: AsyncEngine,
    *,
    day_msk: str,
    boss_id: int,
    combo_mode: str,
    boss_name: str = "",
    rewards: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Пересчитывает активное комбо из голосов в daily_combo_reports по правилам кворума:
    - solved_live заблокирован от перезаписи;
    - 1 голос -> verification_status='unverified', confirmations_count=1;
    - >=2 голосов и строгий лидер -> verification_status='verified', confirmations_count=N;
    - ничья между разными вариантами -> verification_status='conflict', conflict_variants_count=K.
    """
    mode_norm = str(combo_mode or "").strip().lower()
    async with get_session(engine) as session:
        existing = (
            await session.execute(
                select(DailyBossCombo).where(
                    DailyBossCombo.day_msk == day_msk,
                    DailyBossCombo.boss_id == int(boss_id),
                    DailyBossCombo.combo_mode == mode_norm,
                )
            )
        ).scalar_one_or_none()
        if existing is not None and (
            existing.source == "solved_live" or existing.verification_status == "solved_live"
        ):
            return _row_to_dict(existing)

        reports = (
            await session.execute(
                select(DailyComboReport).where(
                    DailyComboReport.day_msk == day_msk,
                    DailyComboReport.boss_id == int(boss_id),
                    DailyComboReport.combo_mode == mode_norm,
                )
            )
        ).scalars().all()

    if not reports:
        return None

    variants: Dict[str, Dict[str, Any]] = {}
    for rep in reports:
        h = rep.sequence_hash
        rep_ts = rep.reported_at.timestamp() if rep.reported_at else 0.0
        if h not in variants:
            try:
                seq = json.loads(rep.sequence_json or "[]")
            except Exception:
                seq = []
            variants[h] = {
                "sequence": seq,
                "count": 0,
                "latest_ts": rep_ts,
                "latest_sender": rep.sender_name,
            }
        v = variants[h]
        v["count"] += 1
        if rep_ts >= v["latest_ts"]:
            v["latest_ts"] = rep_ts
            if rep.sender_name:
                v["latest_sender"] = rep.sender_name

    ranked = sorted(variants.values(), key=lambda x: (x["count"], x["latest_ts"]), reverse=True)
    top = ranked[0]
    top_count = int(top["count"])
    has_tie = len(ranked) > 1 and int(ranked[1]["count"]) == top_count

    if has_tie:
        v_status = "conflict"
        conflict_cnt = len(ranked)
    elif top_count >= 2:
        v_status = "verified"
        conflict_cnt = max(0, len(ranked) - 1)
    else:
        v_status = "unverified"
        conflict_cnt = max(0, len(ranked) - 1)

    from client.api.combo import calculate_combo_cost_rubles
    cost_info = calculate_combo_cost_rubles(top["sequence"])
    rep_dates = [r.reported_at for r in reports if getattr(r, "reported_at", None) is not None]
    earliest_reported_at = min(rep_dates) if rep_dates else None

    return await upsert_daily_combo(
        engine,
        day_msk=day_msk,
        boss_id=int(boss_id),
        boss_name=boss_name,
        combo_mode=mode_norm,
        sequence=top["sequence"],
        rewards=rewards or {},
        cost_rubles=cost_info["total_rubles"],
        cost_breakdown=cost_info["breakdown"],
        source="community",
        solver_name=top.get("latest_sender"),
        verification_status=v_status,
        confirmations_count=top_count,
        conflict_variants_count=conflict_cnt,
        allow_overwrite_by_consensus=True,
        first_added_at=earliest_reported_at,
    )
