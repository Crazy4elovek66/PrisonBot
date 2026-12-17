from contextlib import asynccontextmanager
import asyncio
import logging
import os
from pathlib import Path
import time
from typing import Any, AsyncGenerator, Dict, Optional
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy import text
from sqlalchemy.exc import TimeoutError as SATimeoutError
from sqlalchemy.pool import NullPool
from core.config import settings
from core.models import Base
from core.db.migrations import (
    _get_columns,
    _is_pg,
    _migrate_accounts,
    _migrate_bot_configs,
    _migrate_notifications,
    _migrate_tracked_candidates,
    _migrate_sent_friend_requests,
    _migrate_boss_presets,
    _migrate_cleanup_obsolete_boss_targets,
    _migrate_cleanup_garbage_status_texts,
    _migrate_performance_indexes,
    _migrate_daily_boss_combos,
)

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None

_DAILY_EXTRA_MIGRATION_KEYS = (
    "match_red",
    "match_green",
    "match_blue",
    "wheel_tickets",
    "poker_chips",
    "weapon_poison",
    "weapon_gunshot",
    "weapon_knife",
)


def is_postgres_url(db_url: str) -> bool:
    low = str(db_url or "").strip().lower()
    return low.startswith(("postgresql+asyncpg://", "postgresql://", "postgres://"))


def normalize_db_url(db_url: str) -> str:
    """Нормализует PostgreSQL URL к postgresql+asyncpg://. Не-PostgreSQL URL отклоняются."""
    raw = str(db_url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql+asyncpg://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://"):
        return "postgresql+asyncpg://" + raw[len("postgresql://"):]
    if raw.startswith("postgresql+asyncpg://"):
        return raw
    raise ValueError("Only PostgreSQL (postgresql+asyncpg://) is supported")


def reset_engine_cache() -> None:
    """Сбрасывает кэшированные глобальные объекты _engine и _session_factory."""
    global _engine, _session_factory
    _engine = None
    _session_factory = None


def _build_pg_connect_args(url: str, connect_args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Формирует connect_args с серверными таймаутами только для PostgreSQL."""
    is_pg = is_postgres_url(url)
    default_ca: Dict[str, Any] = {}
    if is_pg:
        stmt_ms = int(getattr(settings, "DB_STATEMENT_TIMEOUT_MS", 15000) or 15000)
        default_ca["command_timeout"] = max(5.0, float(stmt_ms) / 1000.0 + 5.0)
        default_ca["server_settings"] = {
            "idle_in_transaction_session_timeout": str(int(getattr(settings, "DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", 15000))),
            "statement_timeout": str(stmt_ms),
            "lock_timeout": str(int(getattr(settings, "DB_LOCK_TIMEOUT_MS", 5000))),
        }
    if connect_args is None:
        return default_ca
    merged_ca = dict(default_ca)
    merged_ca.update(connect_args)
    if is_pg and isinstance(connect_args.get("server_settings"), dict):
        merged_ss = dict(default_ca.get("server_settings") or {})
        merged_ss.update(connect_args["server_settings"])
        merged_ca["server_settings"] = merged_ss
    return merged_ca


def get_engine(
    db_url: Optional[str] = None,
    *,
    use_null_pool: Optional[bool] = None,
    connect_args: Optional[Dict[str, Any]] = None,
) -> AsyncEngine:
    global _engine
    if _engine is None or db_url is not None or use_null_pool is not None or connect_args is not None:
        url = normalize_db_url(db_url or settings.DB_URL)
        kwargs: Dict[str, Any] = {"echo": False, "future": True}
        resolved_ca = _build_pg_connect_args(url, connect_args)
        if resolved_ca:
            kwargs["connect_args"] = resolved_ca

        should_null = use_null_pool if use_null_pool is not None else bool(os.environ.get("PYTEST_CURRENT_TEST"))
        if should_null:
            kwargs["poolclass"] = NullPool
        else:
            kwargs["pool_size"] = int(getattr(settings, "DB_POOL_SIZE", 10))
            kwargs["max_overflow"] = int(getattr(settings, "DB_MAX_OVERFLOW", 10))
            kwargs["pool_pre_ping"] = bool(getattr(settings, "DB_POOL_PRE_PING", True))
            kwargs["pool_recycle"] = int(getattr(settings, "DB_POOL_RECYCLE", getattr(settings, "DB_POOL_RECYCLE_SEC", 1800)))
            kwargs["pool_timeout"] = int(getattr(settings, "DB_POOL_TIMEOUT", getattr(settings, "DB_POOL_TIMEOUT_SEC", 30)))
            kwargs["pool_reset_on_return"] = "rollback"

        engine = create_async_engine(url, **kwargs)
        if db_url is None and use_null_pool is None and connect_args is None:
            _engine = engine
        return engine
    return _engine


def get_session_factory(engine: Optional[AsyncEngine] = None) -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None or engine is not None:
        eng = engine or get_engine()
        factory = async_sessionmaker(
            bind=eng,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        if engine is None:
            _session_factory = factory
        return factory
    return _session_factory


_FAST_TEST_SCHEMA_ENGINES: set[int] = set()


async def init_db(engine: Optional[AsyncEngine] = None) -> None:
    if engine is not None and id(engine) in _FAST_TEST_SCHEMA_ENGINES:
        _FAST_TEST_SCHEMA_ENGINES.discard(id(engine))
        return
    eng = engine or get_engine()

    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_accounts)
        await conn.run_sync(_migrate_bot_configs)
        await conn.run_sync(_migrate_notifications)
        await conn.run_sync(_migrate_tracked_candidates)
        await conn.run_sync(_migrate_sent_friend_requests)
        await conn.run_sync(_migrate_boss_presets)
        await conn.run_sync(_migrate_cleanup_obsolete_boss_targets)
        await conn.run_sync(_migrate_cleanup_garbage_status_texts)
        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS daily_resource_snapshots (
                    account_id INTEGER NOT NULL DEFAULT 1,
                    day_msk TEXT NOT NULL,
                    cigarettes BIGINT NOT NULL,
                    sugar BIGINT NOT NULL,
                    rubles BIGINT NOT NULL,
                    paper BIGINT NOT NULL,
                    soap BIGINT NOT NULL,
                    stew BIGINT NOT NULL DEFAULT 0,
                    match_red BIGINT DEFAULT NULL,
                    match_green BIGINT DEFAULT NULL,
                    match_blue BIGINT DEFAULT NULL,
                    wheel_tickets BIGINT DEFAULT NULL,
                    poker_chips BIGINT DEFAULT NULL,
                    weapon_poison BIGINT DEFAULT NULL,
                    weapon_gunshot BIGINT DEFAULT NULL,
                    weapon_knife BIGINT DEFAULT NULL,
                    captured_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, day_msk)
                );
                """
            )
        )
        existing_snapshot_cols = await conn.run_sync(_get_columns, "daily_resource_snapshots")
        if "account_id" not in existing_snapshot_cols:
            await conn.execute(text("ALTER TABLE daily_resource_snapshots ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1"))
            await conn.execute(text("ALTER TABLE daily_resource_snapshots DROP CONSTRAINT IF EXISTS daily_resource_snapshots_pkey"))
            await conn.execute(text("ALTER TABLE daily_resource_snapshots ADD PRIMARY KEY (account_id, day_msk)"))
        if "stew" not in existing_snapshot_cols:
            await conn.execute(text("ALTER TABLE daily_resource_snapshots ADD COLUMN stew BIGINT NOT NULL DEFAULT 0"))
        for extra_col in _DAILY_EXTRA_MIGRATION_KEYS:
            if extra_col not in existing_snapshot_cols:
                await conn.execute(text(f"ALTER TABLE daily_resource_snapshots ADD COLUMN {extra_col} BIGINT DEFAULT NULL"))

        existing_bot_cols = await conn.run_sync(_get_columns, "bot_configs")
        if "tg_fartovy_goat_bonus" not in existing_bot_cols:
            await conn.execute(text("ALTER TABLE bot_configs ADD COLUMN tg_fartovy_goat_bonus BOOLEAN NOT NULL DEFAULT TRUE"))
        if "fartovy_goat_bonus_notified" not in existing_bot_cols:
            await conn.execute(text("ALTER TABLE bot_configs ADD COLUMN fartovy_goat_bonus_notified BOOLEAN NOT NULL DEFAULT FALSE"))

        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_player_snapshots_acc_created ON player_snapshots (account_id, created_at);"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_action_logs_acc_created ON action_logs (account_id, created_at);"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tracked_candidates_obshak_seen ON tracked_candidates (obshak_type, last_seen_at);"))
        await conn.run_sync(_migrate_performance_indexes)
        await conn.run_sync(_migrate_daily_boss_combos)
        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS monthly_tasks_schedule (
                    account_id INTEGER NOT NULL DEFAULT 1,
                    year_month TEXT NOT NULL,
                    day_num INTEGER NOT NULL,
                    date_iso TEXT NOT NULL,
                    task_key TEXT DEFAULT '',
                    task_title TEXT DEFAULT '',
                    task_description TEXT DEFAULT '',
                    target_value INTEGER DEFAULT 0,
                    progress_value INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'upcoming',
                    source TEXT DEFAULT 'api',
                    updated_at DOUBLE PRECISION NOT NULL,
                    PRIMARY KEY (account_id, year_month, day_num)
                );
                """
            )
        )
        existing_monthly_cols = await conn.run_sync(_get_columns, "monthly_tasks_schedule")
        if "account_id" not in existing_monthly_cols:
            await conn.execute(text("ALTER TABLE monthly_tasks_schedule ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1"))
            await conn.execute(text("ALTER TABLE monthly_tasks_schedule DROP CONSTRAINT IF EXISTS monthly_tasks_schedule_pkey"))
            await conn.execute(text("ALTER TABLE monthly_tasks_schedule ADD PRIMARY KEY (account_id, year_month, day_num)"))


_LAST_POOL_WARN_MONO: float = 0.0


def get_db_pool_stats(engine: Optional[AsyncEngine] = None) -> Dict[str, Any]:
    """Возвращает текущую статистику использования пула соединений SQLAlchemy."""
    eng = engine or _engine
    default_pool_size = int(getattr(settings, "DB_POOL_SIZE", 10))
    default_max_overflow = int(getattr(settings, "DB_MAX_OVERFLOW", 10))
    if eng is None:
        return {
            "pool_size": 0,
            "checked_in": 0,
            "checked_out": 0,
            "overflow": 0,
            "max_overflow": default_max_overflow,
            "max_capacity": default_pool_size + default_max_overflow,
            "usage_pct": 0.0,
            "pool_class": "uninitialized",
        }
    sync_eng = getattr(eng, "sync_engine", eng)
    pool = getattr(sync_eng, "pool", None)
    if pool is None:
        return {
            "pool_size": 0,
            "checked_in": 0,
            "checked_out": 0,
            "overflow": 0,
            "max_overflow": 0,
            "max_capacity": 0,
            "usage_pct": 0.0,
            "pool_class": "none",
        }
    pool_cls = type(pool).__name__
    if isinstance(pool, NullPool) or not hasattr(pool, "size"):
        return {
            "pool_size": 0,
            "checked_in": 0,
            "checked_out": 0,
            "overflow": 0,
            "max_overflow": 0,
            "max_capacity": 0,
            "usage_pct": 0.0,
            "pool_class": pool_cls,
        }
    try:
        pool_size = int(pool.size())
        checked_in = int(pool.checkedin())
        checked_out = int(pool.checkedout())
        overflow = int(pool.overflow())
        max_overflow = int(getattr(pool, "_max_overflow", default_max_overflow))
        max_capacity = max(0, pool_size + max(0, max_overflow))
        usage_pct = round((checked_out / max_capacity) * 100.0, 1) if max_capacity > 0 else 0.0
        return {
            "pool_size": pool_size,
            "checked_in": checked_in,
            "checked_out": checked_out,
            "overflow": overflow,
            "max_overflow": max_overflow,
            "max_capacity": max_capacity,
            "usage_pct": usage_pct,
            "pool_class": pool_cls,
        }
    except Exception:
        return {
            "pool_size": 0,
            "checked_in": 0,
            "checked_out": 0,
            "overflow": 0,
            "max_overflow": default_max_overflow,
            "max_capacity": default_pool_size + default_max_overflow,
            "usage_pct": 0.0,
            "pool_class": pool_cls,
        }


def _maybe_log_pool_pressure(engine: Optional[AsyncEngine] = None, *, is_timeout: bool = False) -> None:
    global _LAST_POOL_WARN_MONO
    stats = get_db_pool_stats(engine)
    max_cap = int(stats.get("max_capacity") or 0)
    if max_cap <= 0 and not is_timeout:
        return
    usage_pct = float(stats.get("usage_pct") or 0.0)
    if is_timeout:
        logger.warning(
            "DB pool TimeoutError: checked_out=%s overflow=%s pool_size=%s max_capacity=%s (%.1f%%)",
            stats.get("checked_out"),
            stats.get("overflow"),
            stats.get("pool_size"),
            max_cap,
            usage_pct,
        )
        return
    if usage_pct >= 80.0:
        now_m = time.monotonic()
        if (now_m - _LAST_POOL_WARN_MONO) >= 10.0:
            _LAST_POOL_WARN_MONO = now_m
            logger.warning(
                "DB pool high load (>=80%%): checked_out=%s overflow=%s pool_size=%s max_capacity=%s (%.1f%%)",
                stats.get("checked_out"),
                stats.get("overflow"),
                stats.get("pool_size"),
                max_cap,
                usage_pct,
            )


_POISONED_ERR_MARKERS = (
    "another operation",
    "cannot switch to state",
    "connection was closed",
    "closed in the middle",
    "connection does not exist",
)


def _is_poisoned_asyncpg_error(exc: BaseException) -> bool:
    if isinstance(exc, asyncio.CancelledError):
        return True
    for obj in (exc, getattr(exc, "orig", None)):
        if obj is None:
            continue
        cls_name = type(obj).__name__
        if cls_name in (
            "InternalClientError",
            "ConnectionDoesNotExistError",
            "InterfaceError",
            "ConnectionResetError",
        ):
            return True
        msg = str(obj).lower()
        if any(m in msg for m in _POISONED_ERR_MARKERS):
            return True
    return False


async def _invalidate_session_connection_safe(session: Any) -> None:
    """Принудительно инвалидирует подлежащее TCP-соединение без открытия нового."""
    try:
        sync_sess = getattr(session, "sync_session", None)
        if sync_sess is not None:
            tx = sync_sess.get_transaction()
            if tx is not None:
                conns = getattr(tx, "_connections", None)
                if isinstance(conns, dict):
                    for item in list(conns.values()):
                        conn_obj = item[0] if isinstance(item, (tuple, list)) else item
                        inv = getattr(conn_obj, "invalidate", None)
                        if callable(inv):
                            inv()
                    return
        # Fallback for mock or active connection
        in_tx = getattr(session, "in_transaction", None)
        if callable(in_tx) and in_tx():
            conn = await session.connection()
            inv = getattr(conn, "invalidate", None)
            if callable(inv):
                await inv() if asyncio.iscoroutinefunction(inv) else inv()
    except Exception:
        pass


@asynccontextmanager
async def get_session(engine: Optional[AsyncEngine] = None) -> AsyncGenerator[AsyncSession, None]:
    eng = engine or get_engine()
    _maybe_log_pool_pressure(eng)
    factory = get_session_factory(eng)
    try:
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except BaseException as exc:
                if _is_poisoned_asyncpg_error(exc):
                    await _invalidate_session_connection_safe(session)
                else:
                    try:
                        await session.rollback()
                    except Exception:
                        await _invalidate_session_connection_safe(session)
                raise
            finally:
                try:
                    await session.close()
                except Exception:
                    pass
    except SATimeoutError:
        _maybe_log_pool_pressure(eng, is_timeout=True)
        raise
