from contextlib import asynccontextmanager
from pathlib import Path
import re
from typing import AsyncGenerator, Optional
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy import text, event
from core.config import settings
from core.models import Base
from core.db.migrations import (
    _migrate_accounts,
    _migrate_bot_configs,
    _migrate_notifications,
    _migrate_tracked_candidates,
    _migrate_sent_friend_requests,
    _migrate_boss_presets,
)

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


def normalize_db_url(db_url: str) -> str:
    """
    Приводит относительный путь SQLite БД к единому абсолютному пути внутри <PROJECT_ROOT>/storage/prison_bot.db.
    In-memory и уже абсолютные пути оставляет без изменений.
    """
    if not db_url or ":memory:" in db_url:
        return db_url

    match = re.match(r"^(sqlite(?:\+[a-z0-9_]+)?):///(.+)$", db_url)
    if not match:
        return db_url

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


def get_engine(db_url: Optional[str] = None) -> AsyncEngine:
    global _engine
    if _engine is None or db_url is not None:
        url = normalize_db_url(db_url or settings.DB_URL)
        engine = create_async_engine(
            url,
            echo=False,
            future=True,
        )
        if "sqlite" in url:
            event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
        if db_url is None:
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
    if "sqlite" in str(eng.url) and ":memory:" not in str(eng.url):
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
                    cigarettes INTEGER NOT NULL,
                    sugar INTEGER NOT NULL,
                    rubles INTEGER NOT NULL,
                    paper INTEGER NOT NULL,
                    soap INTEGER NOT NULL,
                    stew INTEGER NOT NULL DEFAULT 0,
                    match_red INTEGER DEFAULT NULL,
                    match_green INTEGER DEFAULT NULL,
                    match_blue INTEGER DEFAULT NULL,
                    wheel_tickets INTEGER DEFAULT NULL,
                    poker_chips INTEGER DEFAULT NULL,
                    weapon_poison INTEGER DEFAULT NULL,
                    weapon_gunshot INTEGER DEFAULT NULL,
                    weapon_knife INTEGER DEFAULT NULL,
                    captured_at TEXT NOT NULL
                );
                """
            )
        )
        res_cols = await conn.execute(text("PRAGMA table_info(daily_resource_snapshots)"))
        existing_snapshot_cols = {row[1] for row in res_cols.fetchall()}
        if "stew" not in existing_snapshot_cols:
            await conn.execute(text("ALTER TABLE daily_resource_snapshots ADD COLUMN stew INTEGER NOT NULL DEFAULT 0"))
        for extra_col in _DAILY_EXTRA_MIGRATION_KEYS:
            if extra_col not in existing_snapshot_cols:
                await conn.execute(text(f"ALTER TABLE daily_resource_snapshots ADD COLUMN {extra_col} INTEGER DEFAULT NULL"))
        res_bot_cols = await conn.execute(text("PRAGMA table_info(bot_configs)"))
        existing_bot_cols = {row[1] for row in res_bot_cols.fetchall()}
        if "tg_fartovy_goat_bonus" not in existing_bot_cols:
            await conn.execute(text("ALTER TABLE bot_configs ADD COLUMN tg_fartovy_goat_bonus BOOLEAN NOT NULL DEFAULT 1"))
        if "fartovy_goat_bonus_notified" not in existing_bot_cols:
            await conn.execute(text("ALTER TABLE bot_configs ADD COLUMN fartovy_goat_bonus_notified BOOLEAN NOT NULL DEFAULT 0"))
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
                    updated_at REAL NOT NULL,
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
