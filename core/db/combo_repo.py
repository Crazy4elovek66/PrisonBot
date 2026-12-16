"""Репозиторий суточных комбо боссов и кворум-отчетов (PostgreSQL 18.7, фильтрация строго по дате МСК)."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.engine import get_session
from core.models import AutoComboSettings, ComboExecution, DailyBossCombo, DailyComboReport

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


def compute_combo_hash(sequence: List[Any]) -> str:
    """Вычисляет детерминированный SHA-256 хэш последовательности ударов комбо."""
    norm = [str(s).strip() for s in (sequence or []) if str(s).strip()]
    if not norm:
        return ""
    raw = json.dumps(norm, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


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
    broken_dt = getattr(row, "broken_at", None)
    combo_hash_val = getattr(row, "combo_hash", None) or (compute_combo_hash(seq) if seq else None)
    return {
        "id": row.id,
        "day_msk": row.day_msk,
        "boss_id": int(row.boss_id),
        "boss_name": row.boss_name or "",
        "combo_mode": row.combo_mode,
        "sequence": seq,
        "is_solved": len(seq) > 0,
        "combo_hash": combo_hash_val,
        "broken_at_step": getattr(row, "broken_at_step", None),
        "broken_at": broken_dt.isoformat() if broken_dt else None,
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
    """Удаляет устаревшие комбо и репорты за прошлые сутки (day_msk < today_msk), сохраняя комбо активных боев."""
    target_day = today_msk or current_msk_date()
    async with get_session(engine) as session:
        active_exec_rows = (
            await session.execute(
                select(ComboExecution.date_msk, ComboExecution.boss_id, ComboExecution.combo_mode).where(
                    ComboExecution.status.in_(["in_progress", "paused_waiting_fix"]),
                    ComboExecution.date_msk < target_day,
                )
            )
        ).all()
        protected_keys = {(str(r[0]), int(r[1]), str(r[2])) for r in active_exec_rows}

        if protected_keys:
            old_combos = (
                await session.execute(
                    select(DailyBossCombo).where(DailyBossCombo.day_msk < target_day)
                )
            ).scalars().all()
            del_ids = [
                int(c.id)
                for c in old_combos
                if (str(c.day_msk), int(c.boss_id), str(c.combo_mode)) not in protected_keys
            ]
            if del_ids:
                res1 = await session.execute(delete(DailyBossCombo).where(DailyBossCombo.id.in_(del_ids)))
                c1 = int(res1.rowcount or 0)
            else:
                c1 = 0
        else:
            res1 = await session.execute(delete(DailyBossCombo).where(DailyBossCombo.day_msk < target_day))
            c1 = int(res1.rowcount or 0)

        res2 = await session.execute(delete(DailyComboReport).where(DailyComboReport.day_msk < target_day))
        await session.commit()
        return c1 + int(res2.rowcount or 0)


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
            new_hash = compute_combo_hash(seq_clean) if seq_clean else None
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
                combo_hash=new_hash,
                broken_at_step=None,
                broken_at=None,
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
            new_hash = compute_combo_hash(seq_clean)
            old_hash = getattr(existing, "combo_hash", None) or ""
            if getattr(existing, "created_at", None) is None:
                existing.created_at = first_added_at or now_utc
            existing.sequence_json = json.dumps(seq_clean, ensure_ascii=False)
            if new_hash and new_hash != old_hash:
                existing.combo_hash = new_hash
                existing.broken_at_step = None
                existing.broken_at = None
            elif new_hash and not old_hash:
                existing.combo_hash = new_hash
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


def _normalize_auto_combo_targets(raw_targets: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_targets, list):
        return []
    merged: Dict[int, Dict[str, int]] = {}
    for item in raw_targets:
        if not isinstance(item, dict):
            continue
        try:
            bid = int(item.get("boss_id") if item.get("boss_id") is not None else item.get("bossId"))
        except (TypeError, ValueError):
            continue
        if bid <= 0:
            continue
        q_raw = item.get("quotas") if isinstance(item.get("quotas"), dict) else {}
        q_norm = {
            "pacansky": max(0, int(q_raw.get("pacansky") or 0)),
            "blotnoy": max(0, int(q_raw.get("blotnoy") or 0)),
            "avtoritetny": max(0, int(q_raw.get("avtoritetny") or 0)),
        }
        if bid not in merged:
            merged[bid] = q_norm
        else:
            for m in ("pacansky", "blotnoy", "avtoritetny"):
                merged[bid][m] += q_norm[m]
    return [{"boss_id": bid, "quotas": qs} for bid, qs in merged.items()]


def _auto_settings_to_dict(row: Optional[AutoComboSettings], account_id: int) -> Dict[str, Any]:
    if row is None:
        return {
            "account_id": int(account_id),
            "enabled": False,
            "max_rubles_per_combo": None,
            "allow_auto_buy_weapons": True,
            "allow_auto_buy_keys": False,
            "targets": [],
            "updated_at": None,
        }
    try:
        targets = _normalize_auto_combo_targets(json.loads(row.targets_json or "[]"))
    except Exception:
        targets = []
    return {
        "account_id": int(row.account_id),
        "enabled": bool(row.enabled),
        "max_rubles_per_combo": int(row.max_rubles_per_combo) if row.max_rubles_per_combo is not None else None,
        "allow_auto_buy_weapons": bool(row.allow_auto_buy_weapons),
        "allow_auto_buy_keys": bool(row.allow_auto_buy_keys),
        "targets": targets,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def get_auto_combo_settings(engine: AsyncEngine, account_id: int) -> Dict[str, Any]:
    """Возвращает per-account настройки Авто-комбо."""
    async with get_session(engine) as session:
        row = await session.get(AutoComboSettings, int(account_id))
        return _auto_settings_to_dict(row, account_id)


async def save_auto_combo_settings(
    engine: AsyncEngine,
    account_id: int,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Сохраняет per-account настройки Авто-комбо."""
    now_utc = datetime.now(timezone.utc)
    enabled = bool(payload.get("enabled", False))
    raw_max_rub = payload.get("max_rubles_per_combo")
    max_rub: Optional[int] = None
    if raw_max_rub is not None and str(raw_max_rub).strip() != "":
        max_rub = max(0, int(raw_max_rub))
    allow_weapons = bool(payload.get("allow_auto_buy_weapons", True))
    allow_keys = bool(payload.get("allow_auto_buy_keys", False))
    targets = _normalize_auto_combo_targets(payload.get("targets") or [])

    async with get_session(engine) as session:
        row = await session.get(AutoComboSettings, int(account_id))
        if row is None:
            row = AutoComboSettings(
                account_id=int(account_id),
                enabled=enabled,
                max_rubles_per_combo=max_rub,
                allow_auto_buy_weapons=allow_weapons,
                allow_auto_buy_keys=allow_keys,
                targets_json=json.dumps(targets, ensure_ascii=False),
                updated_at=now_utc,
            )
            session.add(row)
        else:
            row.enabled = enabled
            row.max_rubles_per_combo = max_rub
            row.allow_auto_buy_weapons = allow_weapons
            row.allow_auto_buy_keys = allow_keys
            row.targets_json = json.dumps(targets, ensure_ascii=False)
            row.updated_at = now_utc
        await session.commit()
        await session.refresh(row)
        return _auto_settings_to_dict(row, account_id)


def _execution_to_dict(row: ComboExecution) -> Dict[str, Any]:
    try:
        applied = json.loads(row.applied_steps_json or "[]")
        if not isinstance(applied, list):
            applied = []
    except Exception:
        applied = []
    return {
        "id": row.id,
        "account_id": int(row.account_id),
        "session_id": str(row.session_id),
        "date_msk": row.date_msk,
        "boss_id": int(row.boss_id),
        "boss_mode": row.boss_mode,
        "combo_mode": row.combo_mode,
        "combo_hash": row.combo_hash or "",
        "status": row.status,
        "current_step": int(row.current_step or 0),
        "applied_steps": applied,
        "error_reason": row.error_reason,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def get_today_combo_counts(
    engine: AsyncEngine,
    account_id: int,
    date_msk: Optional[str] = None,
) -> Dict[Tuple[int, str], int]:
    """Подсчет закрытых (done) сегодня комбо по (boss_id, combo_mode) для аккаунта."""
    target_day = date_msk or current_msk_date()
    async with get_session(engine) as session:
        stmt = (
            select(ComboExecution.boss_id, ComboExecution.combo_mode, func.count(ComboExecution.id))
            .where(
                ComboExecution.account_id == int(account_id),
                ComboExecution.date_msk == target_day,
                ComboExecution.status == "done",
            )
            .group_by(ComboExecution.boss_id, ComboExecution.combo_mode)
        )
        rows = (await session.execute(stmt)).all()
        return {(int(bid), str(cmode).lower()): int(cnt) for bid, cmode, cnt in rows}


async def get_execution_by_session(
    engine: AsyncEngine,
    account_id: int,
    session_id: str,
) -> Optional[Dict[str, Any]]:
    """Возвращает пошаговую запись combo_executions по (account_id, session_id)."""
    if not session_id:
        return None
    async with get_session(engine) as session:
        stmt = select(ComboExecution).where(
            ComboExecution.account_id == int(account_id),
            ComboExecution.session_id == str(session_id),
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        return _execution_to_dict(row) if row is not None else None


async def upsert_execution(
    engine: AsyncEngine,
    *,
    account_id: int,
    session_id: str,
    date_msk: Optional[str] = None,
    boss_id: Optional[int] = None,
    boss_mode: Optional[str] = None,
    combo_mode: Optional[str] = None,
    combo_hash: Optional[str] = None,
    status: Optional[str] = None,
    current_step: Optional[int] = None,
    applied_steps: Optional[List[str]] = None,
    error_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Создает или обновляет пошаговую запись исполнения комбо для (account_id, session_id)."""
    now_utc = datetime.now(timezone.utc)
    target_day = date_msk or current_msk_date()
    async with get_session(engine) as session:
        stmt = select(ComboExecution).where(
            ComboExecution.account_id == int(account_id),
            ComboExecution.session_id == str(session_id),
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is None:
            row = ComboExecution(
                account_id=int(account_id),
                session_id=str(session_id),
                date_msk=target_day,
                boss_id=int(boss_id or 0),
                boss_mode=str(boss_mode or "avtoritetny"),
                combo_mode=str(combo_mode or "avtoritetny"),
                combo_hash=str(combo_hash or ""),
                status=str(status or "in_progress"),
                current_step=int(current_step or 0),
                applied_steps_json=json.dumps(list(applied_steps or []), ensure_ascii=False),
                error_reason=error_reason,
                created_at=now_utc,
                updated_at=now_utc,
            )
            session.add(row)
        else:
            if boss_id is not None:
                row.boss_id = int(boss_id)
            if boss_mode is not None:
                row.boss_mode = str(boss_mode)
            if combo_mode is not None:
                row.combo_mode = str(combo_mode)
            if combo_hash is not None:
                row.combo_hash = str(combo_hash)
            if status is not None:
                row.status = str(status)
            if current_step is not None:
                row.current_step = int(current_step)
            if applied_steps is not None:
                row.applied_steps_json = json.dumps(list(applied_steps), ensure_ascii=False)
            if error_reason is not None:
                row.error_reason = error_reason
            row.updated_at = now_utc
        await session.commit()
        await session.refresh(row)
        return _execution_to_dict(row)


async def mark_combo_broken(
    engine: AsyncEngine,
    *,
    boss_id: int,
    combo_mode: str,
    day_msk: Optional[str] = None,
    combo_hash: str,
    step_index: int,
) -> bool:
    """Коллективный предохранитель: помечает комбинацию с данным combo_hash как бракованную на шаге step_index."""
    target_day = day_msk or current_msk_date()
    mode_norm = str(combo_mode or "").strip().lower()
    now_utc = datetime.now(timezone.utc)
    async with get_session(engine) as session:
        stmt = select(DailyBossCombo).where(
            DailyBossCombo.day_msk == target_day,
            DailyBossCombo.boss_id == int(boss_id),
            DailyBossCombo.combo_mode == mode_norm,
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return False
        cur_hash = row.combo_hash or compute_combo_hash(json.loads(row.sequence_json or "[]"))
        if combo_hash and cur_hash and cur_hash != combo_hash:
            return False
        row.combo_hash = cur_hash or combo_hash
        if row.broken_at_step is None or int(step_index) < int(row.broken_at_step):
            row.broken_at_step = int(step_index)
        row.broken_at = now_utc
        row.updated_at = now_utc
        await session.commit()
        return True


def compute_reserved_wins_from_data(
    settings_dict: Dict[str, Any],
    counts_map: Dict[Tuple[int, str], int],
) -> Dict[int, int]:
    """Чистый расчет забронированных побед на боссов из настроек Авто-комбо и выполненных сегодня комбо."""
    if not settings_dict or not settings_dict.get("enabled"):
        return {}
    reserved: Dict[int, int] = {}
    for tgt in settings_dict.get("targets") or []:
        try:
            bid = int(tgt.get("boss_id") or 0)
        except (TypeError, ValueError):
            continue
        if bid <= 0:
            continue
        quotas = tgt.get("quotas") or {}
        rem_total = 0
        for cmode in ("pacansky", "blotnoy", "avtoritetny"):
            q_val = max(0, int(quotas.get(cmode) or 0))
            done_val = max(0, int(counts_map.get((bid, cmode), 0)))
            rem_total += max(0, q_val - done_val)
        if rem_total > 0:
            reserved[bid] = rem_total
    return reserved


async def compute_boss_reserved_wins(
    engine: AsyncEngine,
    account_id: int,
    date_msk: Optional[str] = None,
) -> Dict[int, int]:
    """Возвращает словарь {boss_id: reserved_wins} для незакрытых суточных квот Авто-комбо."""
    settings_dict = await get_auto_combo_settings(engine, account_id)
    if not settings_dict.get("enabled"):
        return {}
    counts_map = await get_today_combo_counts(engine, account_id, date_msk=date_msk)
    return compute_reserved_wins_from_data(settings_dict, counts_map)


async def purge_old_combo_executions(
    engine: AsyncEngine,
    *,
    retention_days: int = 14,
) -> int:
    """Удаляет устаревшие записи исполнений Авто-комбо и суточных комбо старше retention_days (МСК)."""
    cutoff_day = (datetime.now(MSK_TZ) - timedelta(days=max(3, int(retention_days)))).strftime("%Y-%m-%d")
    deleted = 0
    async with get_session(engine) as session:
        r_exec = await session.execute(delete(ComboExecution).where(ComboExecution.date_msk < cutoff_day))
        r_rep = await session.execute(delete(DailyComboReport).where(DailyComboReport.day_msk < cutoff_day))
        r_day = await session.execute(delete(DailyBossCombo).where(DailyBossCombo.day_msk < cutoff_day))
        await session.commit()
        deleted = int(r_exec.rowcount or 0) + int(r_rep.rowcount or 0) + int(r_day.rowcount or 0)
    return deleted
