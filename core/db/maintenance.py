import asyncio
from datetime import datetime, timedelta
import os
from typing import Any, Dict, Optional
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from core.db.engine import get_engine, get_session, is_postgres_url
from core.models import ActionLog, PlayerSnapshot


def _measure_sqlite_files_mb(db_path: str) -> float:
    """Суммирует физический размер файлов SQLite (.db + -wal + -shm) в МБ."""
    total_bytes = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = f"{db_path}{suffix}"
        if os.path.exists(candidate):
            try:
                total_bytes += os.path.getsize(candidate)
            except OSError:
                pass
    return round(total_bytes / (1024.0 * 1024.0), 2)


async def measure_db_size_mb(engine: Optional[AsyncEngine] = None) -> float:
    """Возвращает размер БД в МБ (pg_database_size для PostgreSQL или размер файлов для SQLite)."""
    target_engine = engine or get_engine()
    url_str = str(getattr(target_engine, "url", "") or "")
    if is_postgres_url(url_str):
        try:
            async with target_engine.connect() as conn:
                res = await conn.execute(text("SELECT pg_database_size(current_database())"))
                size_bytes = int(res.scalar() or 0)
                return round(size_bytes / (1024.0 * 1024.0), 2)
        except Exception:
            return 0.0
    db_path = getattr(getattr(target_engine, "url", None), "database", None) if target_engine is not None else None
    if not db_path or str(db_path).strip() == ":memory:":
        return 0.0
    return _measure_sqlite_files_mb(str(db_path))


async def compact_database(engine: Optional[AsyncEngine] = None) -> Dict[str, Any]:
    """
    Безопасно сжимает и обслуживает БД:
    - PostgreSQL: VACUUM (ANALYZE) под AUTOCOMMIT.
    - SQLite (legacy bridge): PRAGMA wal_checkpoint(TRUNCATE) + VACUUM.
    """
    target_engine = engine or get_engine()
    url_str = str(getattr(target_engine, "url", "") or "")
    if is_postgres_url(url_str):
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

    db_path = getattr(getattr(target_engine, "url", None), "database", None) if target_engine is not None else None
    if not db_path or str(db_path).strip() == ":memory:":
        return {
            "vacuum_performed": False,
            "reason": "in_memory",
            "size_before_mb": 0.0,
            "size_after_mb": 0.0,
            "freed_mb": 0.0,
            "engine": "sqlite",
        }

    size_before = _measure_sqlite_files_mb(str(db_path))
    vacuum_performed = False
    warning: Optional[str] = None

    async with target_engine.connect() as raw_conn:
        conn = await raw_conn.execution_options(isolation_level="AUTOCOMMIT")
        try:
            await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        except Exception as e:
            warning = f"wal_checkpoint: {e}"

        last_err: Optional[Exception] = None
        for attempt in range(3):
            try:
                await conn.execute(text("VACUUM"))
                vacuum_performed = True
                last_err = None
                break
            except OperationalError as oe:
                last_err = oe
                if "locked" in str(oe).lower() and attempt < 2:
                    await asyncio.sleep(0.5)
                    continue
                break
            except Exception as e:
                last_err = e
                break

        if last_err is not None:
            warning = str(last_err)

        if vacuum_performed:
            try:
                await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
            except Exception:
                pass

    size_after = _measure_sqlite_files_mb(str(db_path))
    freed_mb = round(max(0.0, size_before - size_after), 2)
    result: Dict[str, Any] = {
        "vacuum_performed": vacuum_performed,
        "size_before_mb": size_before,
        "size_after_mb": size_after,
        "freed_mb": freed_mb,
    }
    if warning:
        result["warning"] = warning
    return result


async def prune_old_records(
    engine: Optional[AsyncEngine] = None,
    snapshot_days: int = 30,
    action_log_days: int = 14,
    batch_size: int = 1000,
    full_res_hours: int = 48,
) -> Dict[str, int]:
    """
    Многоуровневая оптимизация и ретенция таблиц БД:
    - PlayerSnapshot:
      * очищает тяжелый raw_payload у всех исторических строк (кроме последней по аккаунту);
      * <= 48ч: сохраняет 100% снимков;
      * 48ч..30д: почасовой даунсэмплинг (1 последний снимок в час на аккаунт);
      * > 30д: удаляет устаревшие снимки (всегда сохраняя самый последний снимок аккаунта).
    - ActionLog: хранит минимум 7 дней (по умолчанию 14 дней), удаляет только более старые записи.
    """
    now_utc = datetime.utcnow()
    full_res_cutoff = now_utc - timedelta(hours=max(1, int(full_res_hours)))
    max_age_cutoff = now_utc - timedelta(days=max(3, int(snapshot_days)))
    log_cutoff = now_utc - timedelta(days=max(7, int(action_log_days)))

    raw_cleared = 0
    downsampled = 0
    deleted_old = 0
    deleted_logs = 0

    # 1. Находим самый свежий снимок (по created_at, id) на каждый аккаунт и очищаем raw_payload у остальных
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

    for idx in range(0, len(ids_to_downsample), batch_size):
        chunk = ids_to_downsample[idx : idx + batch_size]
        async with get_session(engine) as session:
            res = await session.execute(delete(PlayerSnapshot).where(PlayerSnapshot.id.in_(chunk)))
            await session.commit()
            downsampled += int(res.rowcount or len(chunk))

    # 3. Удаление снимков старше max_age_cutoff (кроме самого последнего снимка каждого аккаунта)
    while True:
        async with get_session(engine) as session:
            stmt = select(PlayerSnapshot.id).where(PlayerSnapshot.created_at < max_age_cutoff)
            if protected_ids:
                stmt = stmt.where(PlayerSnapshot.id.notin_(list(protected_ids)))
            ids = (await session.execute(stmt.limit(batch_size))).scalars().all()
            if not ids:
                break
            res = await session.execute(delete(PlayerSnapshot).where(PlayerSnapshot.id.in_(ids)))
            await session.commit()
            deleted_old += int(res.rowcount or len(ids))
            if len(ids) < batch_size:
                break

    # 4. Бережная очистка ActionLog (>= 7 дней)
    while True:
        async with get_session(engine) as session:
            ids = (
                await session.execute(
                    select(ActionLog.id)
                    .where(ActionLog.created_at < log_cutoff)
                    .limit(batch_size)
                )
            ).scalars().all()
            if not ids:
                break
            res = await session.execute(delete(ActionLog).where(ActionLog.id.in_(ids)))
            await session.commit()
            deleted_logs += int(res.rowcount or len(ids))
            if len(ids) < batch_size:
                break

    return {
        "snapshots": downsampled + deleted_old,
        "snapshots_raw_cleared": raw_cleared,
        "snapshots_downsampled": downsampled,
        "snapshots_deleted_old": deleted_old,
        "action_logs": deleted_logs,
    }
