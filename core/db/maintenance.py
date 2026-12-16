import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import settings
from core.db.engine import get_engine, get_session
from core.models import ActionLog, PlayerSnapshot, SystemMetricsHistory, TrackedCandidate


async def measure_db_size_mb(engine: Optional[AsyncEngine] = None) -> float:
    """Возвращает размер БД PostgreSQL в МБ (pg_database_size)."""
    target_engine = engine or get_engine()
    try:
        async with target_engine.connect() as conn:
            res = await conn.execute(text("SELECT pg_database_size(current_database())"))
            size_bytes = int(res.scalar() or 0)
            return round(size_bytes / (1024.0 * 1024.0), 2)
    except Exception:
        return 0.0


async def compact_database(engine: Optional[AsyncEngine] = None) -> Dict[str, Any]:
    """Выполняет безопасное обслуживание PostgreSQL: VACUUM (ANALYZE) под AUTOCOMMIT."""
    target_engine = engine or get_engine()
    size_before = await measure_db_size_mb(target_engine)
    vacuum_performed = False
    warning: Optional[str] = None
    try:
        async with target_engine.connect() as raw_conn:
            conn = await raw_conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text("VACUUM (ANALYZE)"))
            vacuum_performed = True
    except Exception as e:
        warning = str(e)
    size_after = await measure_db_size_mb(target_engine)
    saved = round(max(0.0, size_before - size_after), 2)
    result: Dict[str, Any] = {
        "vacuum_performed": vacuum_performed,
        "size_before_mb": size_before,
        "size_after_mb": size_after,
        "freed_mb": saved,
        "before_mb": size_before,
        "after_mb": size_after,
        "saved_mb": saved,
        "engine": "postgresql",
    }
    if warning:
        result["warning"] = warning
    return result


async def prune_old_records(
    engine: Optional[AsyncEngine] = None,
    snapshot_days: int = 30,
    action_log_days: int = 14,
    batch_size: Optional[int] = None,
    full_res_hours: int = 48,
    stale_candidate_days: int = 90,
) -> Dict[str, int]:
    """
    Многоуровневая оптимизация и ретенция таблиц БД:
    - PlayerSnapshot:
      * очищает тяжелый raw_payload у всех исторических строк (кроме последней по аккаунту)
        и нормализует исторический JSON 'null' -> SQL NULL батчами;
      * <= 48ч: сохраняет 100% снимков;
      * 48ч..30д: почасовой даунсэмплинг (1 последний снимок в час на аккаунт);
      * > 30д: удаляет устаревшие снимки (всегда сохраняя самый последний снимок аккаунта).
    - ActionLog: хранит минимум 7 дней (по умолчанию 14 дней), удаляет батчами только более старые записи.
    """
    eff_batch = max(1, int(batch_size if batch_size is not None else getattr(settings, "MAINTENANCE_DELETE_BATCH_SIZE", 1000) or 1000))
    now_utc = datetime.utcnow()
    full_res_cutoff = now_utc - timedelta(hours=max(1, int(full_res_hours)))
    max_age_cutoff = now_utc - timedelta(days=max(3, int(snapshot_days)))
    log_cutoff = now_utc - timedelta(days=max(7, int(action_log_days)))

    raw_cleared = 0
    json_null_cleared = 0
    downsampled = 0
    deleted_old = 0
    deleted_logs = 0

    # 1a. Батчевая нормализация исторических строк с JSON 'null' -> SQL NULL (включая последний снимок)
    while True:
        async with get_session(engine) as session:
            null_ids = (
                await session.execute(
                    text(
                        "SELECT id FROM player_snapshots "
                        "WHERE raw_payload IS NOT NULL AND raw_payload::text = 'null' "
                        "LIMIT :lim"
                    ),
                    {"lim": eff_batch},
                )
            ).scalars().all()
            if not null_ids:
                break
            upd_null = await session.execute(
                update(PlayerSnapshot)
                .where(PlayerSnapshot.id.in_(list(null_ids)))
                .values(raw_payload=None)
            )
            await session.commit()
            json_null_cleared += int(upd_null.rowcount or len(null_ids))
            if len(null_ids) < eff_batch:
                break
        await asyncio.sleep(0.05)

    # 1b. Находим самый свежий снимок (по created_at, id) на каждый аккаунт и очищаем raw_payload у остальных
    latest_id_by_acc: Dict[int, int] = {}
    async with get_session(engine) as session:
        acc_rows = (
            await session.execute(
                select(PlayerSnapshot.account_id).distinct()
            )
        ).scalars().all()
        for acc_id in acc_rows:
            if acc_id is None:
                continue
            latest_id = (
                await session.execute(
                    select(PlayerSnapshot.id)
                    .where(PlayerSnapshot.account_id == int(acc_id))
                    .order_by(PlayerSnapshot.created_at.desc(), PlayerSnapshot.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_id is not None:
                latest_id_by_acc[int(acc_id)] = int(latest_id)
                upd_res = await session.execute(
                    update(PlayerSnapshot)
                    .where(
                        PlayerSnapshot.account_id == int(acc_id),
                        PlayerSnapshot.id != int(latest_id),
                        PlayerSnapshot.raw_payload.is_not(None),
                    )
                    .values(raw_payload=None)
                )
                raw_cleared += int(upd_res.rowcount or 0)
        await session.commit()

    protected_ids = set(latest_id_by_acc.values())

    # 2. Почасовой даунсэмплинг в окне [max_age_cutoff, full_res_cutoff)
    ids_to_downsample: list = []
    async with get_session(engine) as session:
        window_rows = (
            await session.execute(
                select(PlayerSnapshot.id, PlayerSnapshot.account_id, PlayerSnapshot.created_at)
                .where(
                    PlayerSnapshot.created_at >= max_age_cutoff,
                    PlayerSnapshot.created_at < full_res_cutoff,
                )
                .order_by(
                    PlayerSnapshot.account_id.asc(),
                    PlayerSnapshot.created_at.asc(),
                    PlayerSnapshot.id.asc(),
                )
            )
        ).all()

        last_in_bucket: Dict[tuple, int] = {}
        for snap_id, acc_id, c_at in window_rows:
            if c_at is None:
                continue
            bucket = (int(acc_id), c_at.strftime("%Y-%m-%d %H"))
            prev_id = last_in_bucket.get(bucket)
            if prev_id is not None and prev_id not in protected_ids:
                ids_to_downsample.append(prev_id)
            last_in_bucket[bucket] = int(snap_id)

    for idx in range(0, len(ids_to_downsample), eff_batch):
        chunk = ids_to_downsample[idx : idx + eff_batch]
        async with get_session(engine) as session:
            res = await session.execute(delete(PlayerSnapshot).where(PlayerSnapshot.id.in_(chunk)))
            await session.commit()
            downsampled += int(res.rowcount or len(chunk))
        await asyncio.sleep(0.05)

    # 3. Удаление снимков старше max_age_cutoff (кроме самого последнего снимка каждого аккаунта)
    while True:
        async with get_session(engine) as session:
            stmt = select(PlayerSnapshot.id).where(PlayerSnapshot.created_at < max_age_cutoff)
            if protected_ids:
                stmt = stmt.where(PlayerSnapshot.id.notin_(list(protected_ids)))
            ids = (await session.execute(stmt.limit(eff_batch))).scalars().all()
            if not ids:
                break
            res = await session.execute(delete(PlayerSnapshot).where(PlayerSnapshot.id.in_(ids)))
            await session.commit()
            deleted_old += int(res.rowcount or len(ids))
            if len(ids) < eff_batch:
                break
        await asyncio.sleep(0.05)

    # 4. Бережная очистка ActionLog (>= 7 дней)
    while True:
        async with get_session(engine) as session:
            ids = (
                await session.execute(
                    select(ActionLog.id)
                    .where(ActionLog.created_at < log_cutoff)
                    .limit(eff_batch)
                )
            ).scalars().all()
            if not ids:
                break
            res = await session.execute(delete(ActionLog).where(ActionLog.id.in_(ids)))
            await session.commit()
            deleted_logs += int(res.rowcount or len(ids))
            if len(ids) < eff_batch:
                break
        await asyncio.sleep(0.05)

    # 5. Очистка заброшенных кандидатов старше stale_candidate_days (по умолчанию 90 дней)
    candidate_cutoff = now_utc - timedelta(days=max(1, int(stale_candidate_days)))
    deleted_candidates = 0
    while True:
        async with get_session(engine) as session:
            c_ids = (
                await session.execute(
                    select(TrackedCandidate.id)
                    .where(
                        or_(
                            TrackedCandidate.last_seen_at < candidate_cutoff,
                            and_(
                                TrackedCandidate.last_seen_at.is_(None),
                                TrackedCandidate.first_seen_at < candidate_cutoff,
                            ),
                        )
                    )
                    .limit(eff_batch)
                )
            ).scalars().all()
            if not c_ids:
                break
            res = await session.execute(delete(TrackedCandidate).where(TrackedCandidate.id.in_(c_ids)))
            await session.commit()
            deleted_candidates += int(res.rowcount or len(c_ids))
            if len(c_ids) < eff_batch:
                break
        await asyncio.sleep(0.05)

    # 6. Очистка истории системных метрик старше 48 часов (батчами)
    metrics_cutoff = datetime.now(timezone.utc) - timedelta(hours=48) if "timezone" in globals() else now_utc - timedelta(hours=48)
    deleted_metrics = 0
    try:
        while True:
            async with get_session(engine) as session:
                m_ids = (
                    await session.execute(
                        select(SystemMetricsHistory.id)
                        .where(SystemMetricsHistory.recorded_at < metrics_cutoff)
                        .limit(eff_batch)
                    )
                ).scalars().all()
                if not m_ids:
                    break
                m_res = await session.execute(
                    delete(SystemMetricsHistory).where(SystemMetricsHistory.id.in_(m_ids))
                )
                await session.commit()
                deleted_metrics += int(m_res.rowcount or len(m_ids))
                if len(m_ids) < eff_batch:
                    break
            await asyncio.sleep(0.05)
    except Exception:
        pass

    deleted_combo_rows = 0
    try:
        from core.db.combo_repo import purge_old_combo_executions
        deleted_combo_rows = await purge_old_combo_executions(engine, retention_days=14)
    except Exception:
        pass

    return {
        "snapshots": downsampled + deleted_old,
        "snapshots_raw_cleared": raw_cleared,
        "snapshots_json_null_cleared": json_null_cleared,
        "snapshots_downsampled": downsampled,
        "snapshots_deleted_old": deleted_old,
        "action_logs": deleted_logs,
        "stale_candidates_deleted": deleted_candidates,
        "system_metrics_deleted": deleted_metrics,
        "combo_records_deleted": deleted_combo_rows,
    }
