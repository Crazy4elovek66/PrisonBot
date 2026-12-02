from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import re
from typing import Any, AsyncGenerator, Dict, Optional
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy import text, event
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
)

logger = logging.getLogger(__name__)
_sqlite_legacy_warned = False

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


def is_sqlite_url(db_url: str) -> bool:
    low = str(db_url or "").strip().lower()
    return low.startswith("sqlite")


def normalize_db_url(db_url: str) -> str:
    """
    Нормализует URL БД:
    - postgres:// и postgresql:// -> postgresql+asyncpg://
    - относительные пути SQLite -> <PROJECT_ROOT>/storage/prison_bot.db
    """
    raw = str(db_url or "").strip()
    if not raw:
        return raw
    if raw.startswith("postgres://"):
        return "postgresql+asyncpg://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://"):
        return "postgresql+asyncpg://" + raw[len("postgresql://"):]
    if raw.startswith("postgresql+"):
        return raw
    if ":memory:" in raw:
        return raw

    match = re.match(r"^(sqlite(?:\+[a-z0-9_]+)?):///(.+)$", raw)
    if not match:
        return raw

    scheme, raw_path = match.group(1), match.group(2)
    # Уже абсолютный путь (Unix /... или Windows C:/... или C:\...)
    if raw_path.startswith("/") or re.match(r"^[A-Za-z]:[/\\]", raw_path):
        resolved = Path(raw_path)
    else:
        clean_rel = raw_path.lstrip("./\\")
        if clean_rel == "prison_bot.db":
            resolved = PROJECT_ROOT / "storage" / "prison_bot.db"
        else:
            resolved = (PROJECT_ROOT / clean_rel).resolve()

    resolved.parent.mkdir(parents=True, exist_ok=True)
    return f"{scheme}:///{resolved.as_posix()}"


def _set_sqlite_pragmas(dbapi_connection, connection_record):
    """Оптимизация производительности SQLite: WAL, быстрые тайм-ауты, кэш 16MB и хранение temp в RAM."""
    try:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.execute("PRAGMA cache_size=-16000;")
        cursor.execute("PRAGMA temp_store=MEMORY;")
        cursor.close()
    except Exception:
        pass


def reset_engine_cache() -> None:
    """Сбрасывает кэшированные глобальные объекты _engine и _session_factory."""
    global _engine, _session_factory
    _engine = None
    _session_factory = None


def get_engine(
    db_url: Optional[str] = None,
    *,
    use_null_pool: Optional[bool] = None,
    connect_args: Optional[Dict[str, Any]] = None,
) -> AsyncEngine:
    global _engine, _sqlite_legacy_warned
    if _engine is None or db_url is not None or use_null_pool is not None or connect_args is not None:
        url = normalize_db_url(db_url or settings.DB_URL)
        kwargs: Dict[str, Any] = {"echo": False, "future": True}
        if connect_args is not None:
            kwargs["connect_args"] = connect_args

        if is_postgres_url(url):
            should_null = use_null_pool if use_null_pool is not None else bool(os.environ.get("PYTEST_CURRENT_TEST"))
            if should_null:
                kwargs["poolclass"] = NullPool
            else:
                kwargs["pool_size"] = int(getattr(settings, "DB_POOL_SIZE", 10))
                kwargs["max_overflow"] = int(getattr(settings, "DB_MAX_OVERFLOW", 20))
                kwargs["pool_pre_ping"] = True
                kwargs["pool_recycle"] = int(getattr(settings, "DB_POOL_RECYCLE_SEC", 1800))
        elif is_sqlite_url(url) and not _sqlite_legacy_warned and not os.environ.get("PYTEST_CURRENT_TEST"):
            _sqlite_legacy_warned = True
            logger.warning(
                "Используется legacy SQLite (%s). Для перехода на PostgreSQL 18 запустите scripts/migrate_sqlite_to_postgres.py",
                url,
            )

        engine = create_async_engine(url, **kwargs)
        if is_sqlite_url(url):
            event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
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


async def init_db(engine: Optional[AsyncEngine] = None) -> None:
    eng = engine or get_engine()

    # Configure WAL mode and performance PRAGMAs for file-based SQLite
    url_str = str(eng.url)
    if is_sqlite_url(url_str) and ":memory:" not in url_str:
        async with eng.connect() as conn:
            await conn.execute(text("PRAGMA journal_mode=WAL;"))
            await conn.execute(text("PRAGMA synchronous=NORMAL;"))
            await conn.execute(text("PRAGMA busy_timeout=5000;"))
            await conn.execute(text("PRAGMA cache_size=-16000;"))
            await conn.execute(text("PRAGMA temp_store=MEMORY;"))

    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_accounts)
        await conn.run_sync(_migrate_bot_configs)
        await conn.run_sync(_migrate_notifications)
        await conn.run_sync(_migrate_tracked_candidates)
        await conn.run_sync(_migrate_sent_friend_requests)
        await conn.run_sync(_migrate_boss_presets)
        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS daily_resource_snapshots (
                    day_msk TEXT PRIMARY KEY,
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
                    captured_at TEXT NOT NULL
                );
                """
            )
        )
        existing_snapshot_cols = await conn.run_sync(_get_columns, "daily_resource_snapshots")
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
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tracked_candidates_acc_obshak_seen ON tracked_candidates (account_id, obshak_type, last_seen_at);"))
        await conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS monthly_tasks_schedule (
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
                    PRIMARY KEY (year_month, day_num)
                );
                """
            )
        )


@asynccontextmanager
async def get_session(engine: Optional[AsyncEngine] = None) -> AsyncGenerator[AsyncSession, None]:
    factory = get_session_factory(engine)
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
