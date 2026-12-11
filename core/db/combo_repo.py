"""Репозиторий суточных комбо боссов (PostgreSQL 18.7, фильтрация строго по дате МСК)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.engine import get_session
from core.models import DailyBossCombo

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
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def purge_old_daily_combos(engine: AsyncEngine, today_msk: Optional[str] = None) -> int:
    """Удаляет устаревшие комбо за прошлые сутки (day_msk < today_msk)."""
    target_day = today_msk or current_msk_date()
    async with get_session(engine) as session:
        stmt = delete(DailyBossCombo).where(DailyBossCombo.day_msk < target_day)
        res = await session.execute(stmt)
        await session.commit()
        return int(res.rowcount or 0)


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
) -> Dict[str, Any]:
    """Идемпотентный upsert записи суточного комбо (не затирает разгаданную серию пустой)."""
    mode_norm = str(combo_mode or "").strip().lower()
    now_utc = datetime.now(timezone.utc)
    seq_clean = [str(s) for s in (sequence or []) if str(s).strip()]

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
        # Не затираем уже разгаданную последовательность пустой
        if seq_clean:
            existing.sequence_json = json.dumps(seq_clean, ensure_ascii=False)
            existing.cost_rubles = int(cost_rubles or 0)
            existing.cost_breakdown_json = json.dumps(cost_breakdown or {}, ensure_ascii=False)
            existing.source = source or "solved_live"
            if solver_name:
                existing.solver_name = solver_name
        existing.updated_at = now_utc
        await session.commit()
        await session.refresh(existing)
        return _row_to_dict(existing)
