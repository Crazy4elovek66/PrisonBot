"""Хелперы для изолированного запуска автотестов на PostgreSQL 18."""

from __future__ import annotations

import asyncio
import os
from typing import Dict, Iterable, List, Optional, Set
import urllib.parse
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from core.db.engine import _FAST_TEST_SCHEMA_ENGINES, get_session, init_db, normalize_db_url, reset_engine_cache
from core.models import Account

DEFAULT_TEST_DB_URL = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot_test"
_TEST_PG_SCHEMAS: Dict[int, str] = {}
_CREATED_RUN_SCHEMAS: Set[str] = set()
_ENSURED_WORKER_DBS: Set[str] = set()
_WORKER_SCHEMA_NAME = "s_worker"
_WORKER_SCHEMA_READY: bool = False
_WORKER_TABLES_CACHE: List[str] = []


def assert_safe_test_db_url(db_url: str) -> str:
    """Предохранитель: запрещает тестовые CREATE/DROP операции на не-тестовой БД."""
    normalized = normalize_db_url(db_url)
    parsed = urllib.parse.urlparse(normalized)
    db_name = (parsed.path or "").lstrip("/").split("/")[0].lower()
    allow_flag = str(os.environ.get("PRISONBOT_ALLOW_TEST_DB_CLEANUP", "")).strip() == "1"
    is_test_name = any(marker in db_name for marker in ("test", "pytest", "ci"))
    if not is_test_name and not allow_flag:
        raise RuntimeError(
            f"Refusing to run test DB cleanup/schema operations on non-test database: {db_name!r}. "
            "Use a database name containing 'test'/'pytest'/'ci' or set PRISONBOT_ALLOW_TEST_DB_CLEANUP=1."
        )
    return normalized


def get_test_db_url() -> str:
    raw = os.environ.get("TEST_DB_URL") or DEFAULT_TEST_DB_URL
    normalized = assert_safe_test_db_url(raw)
    worker = os.environ.get("PYTEST_XDIST_WORKER", "").strip()
    if worker:
        parsed = urllib.parse.urlsplit(normalized)
        base_db = (parsed.path or "/prisonbot_test").lstrip("/").split("/")[0] or "prisonbot_test"
        if not base_db.endswith(f"_{worker}"):
            worker_db = f"{base_db}_{worker}"
            normalized = urllib.parse.urlunsplit(
                (parsed.scheme, parsed.netloc, f"/{worker_db}", parsed.query, parsed.fragment)
            )
    return assert_safe_test_db_url(normalized)


async def _ensure_worker_database_exists(url: str) -> None:
    if url in _ENSURED_WORKER_DBS:
        return
    parsed = urllib.parse.urlsplit(url)
    db_name = (parsed.path or "").lstrip("/").split("/")[0]
    if not db_name:
        return
    maint_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/postgres", parsed.query, parsed.fragment))
    maint_eng = create_async_engine(maint_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with maint_eng.connect() as conn:
            exists = (
                await conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": db_name})
            ).scalar_one_or_none()
            if not exists:
                safe_db = db_name.replace('"', '""')
                try:
                    await conn.execute(text(f'CREATE DATABASE "{safe_db}"'))
                except Exception as exc:
                    if "already exists" not in str(exc).lower() and "duplicate" not in str(exc).lower():
                        raise
        _ENSURED_WORKER_DBS.add(url)
    finally:
        await maint_eng.dispose()


async def create_test_pg_engine(
    schema: Optional[str] = None,
    *,
    isolated_schema: bool = False,
) -> AsyncEngine:
    """Создает изолированный AsyncEngine: fast worker-схема + TRUNCATE по умолчанию или отдельная схема при isolated_schema=True."""
    global _WORKER_SCHEMA_READY, _WORKER_TABLES_CACHE

    url = get_test_db_url()
    await _ensure_worker_database_exists(url)

    if schema is not None or isolated_schema:
        target_schema = schema or f"t_{uuid.uuid4().hex[:10]}"
        admin_eng = create_async_engine(url, poolclass=NullPool)
        try:
            async with admin_eng.begin() as conn:
                await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{target_schema}"'))
        finally:
            await admin_eng.dispose()

        eng = create_async_engine(
            url,
            poolclass=NullPool,
            connect_args={"server_settings": {"search_path": target_schema}},
        )
        _TEST_PG_SCHEMAS[id(eng)] = target_schema
        _CREATED_RUN_SCHEMAS.add(target_schema)
        return eng

    eng = create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={"server_settings": {"search_path": _WORKER_SCHEMA_NAME}},
    )
    if not _WORKER_SCHEMA_READY:
        async with eng.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{_WORKER_SCHEMA_NAME}"'))
        await init_db(eng)
        async with eng.connect() as conn:
            rows = (
                await conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = :sch ORDER BY tablename"),
                    {"sch": _WORKER_SCHEMA_NAME},
                )
            ).scalars().all()
        _WORKER_TABLES_CACHE = [str(r) for r in rows]
        if _WORKER_TABLES_CACHE:
            tables_sql = ", ".join(f'"{_WORKER_SCHEMA_NAME}"."{t}"' for t in _WORKER_TABLES_CACHE)
            async with eng.begin() as conn:
                await conn.execute(text(f"TRUNCATE TABLE {tables_sql} RESTART IDENTITY CASCADE"))
        _WORKER_SCHEMA_READY = True
    else:
        if _WORKER_TABLES_CACHE:
            tables_sql = ", ".join(f'"{_WORKER_SCHEMA_NAME}"."{t}"' for t in _WORKER_TABLES_CACHE)
            async with eng.begin() as conn:
                await conn.execute(text(f"TRUNCATE TABLE {tables_sql} RESTART IDENTITY CASCADE"))
    _FAST_TEST_SCHEMA_ENGINES.add(id(eng))
    return eng


async def _drop_schema_with_retry(
    admin_engine: AsyncEngine,
    schema_name: str,
    retries: int = 5,
) -> None:
    """Удаляет схему с retry при deadlock detected (40P01) / lock-ошибках и очищает зависшие коннекты в *_test БД."""
    safe_schema = str(schema_name).replace('"', '""')
    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            async with admin_engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{safe_schema}" CASCADE'))
            return
        except Exception as exc:
            msg = str(exc).lower()
            is_lock_err = (
                "deadlock detected" in msg
                or "40p01" in msg
                or "lock timeout" in msg
                or "lock_not_available" in msg
                or "55p03" in msg
                or "objectinuseerror" in msg
                or "being accessed by other users" in msg
            )
            if not is_lock_err or attempt == retries:
                raise
            last_exc = exc
            # Завершаем чужие зависшие бэкенды строго внутри тестовой БД (*_test)
            try:
                async with admin_engine.begin() as term_conn:
                    await term_conn.execute(
                        text(
                            "SELECT pg_terminate_backend(pid) "
                            "FROM pg_stat_activity "
                            "WHERE datname = current_database() "
                            "  AND current_database() LIKE '%test%' "
                            "  AND pid <> pg_backend_pid()"
                        )
                    )
            except Exception:
                pass
            await asyncio.sleep(0.15 * attempt)
    if last_exc:
        raise last_exc


async def dispose_test_pg_engine(eng: Optional[AsyncEngine]) -> None:
    """Закрывает движок, сбрасывает глобальный кэш движка и устойчиво удаляет временную схему PostgreSQL."""
    if eng is None:
        return
    schema = _TEST_PG_SCHEMAS.pop(id(eng), None)
    _FAST_TEST_SCHEMA_ENGINES.discard(id(eng))
    try:
        await eng.dispose()
    finally:
        reset_engine_cache()
        await asyncio.sleep(0)
        if schema:
            admin_eng = create_async_engine(get_test_db_url(), poolclass=NullPool)
            try:
                await _drop_schema_with_retry(admin_eng, schema)
            finally:
                _CREATED_RUN_SCHEMAS.discard(schema)
                await admin_eng.dispose()


async def ensure_test_account(
    eng: AsyncEngine,
    account_id: int = 1,
    *,
    phone: Optional[str] = None,
    nickname: str = "TestPlayer",
) -> int:
    """Гарантирует наличие Account(id=account_id) в PostgreSQL для соблюдения ForeignKey."""
    acc_id = int(account_id)
    async with get_session(eng) as session:
        res = await session.execute(select(Account).where(Account.id == acc_id))
        existing = res.scalar_one_or_none()
        if existing is None:
            session.add(
                Account(
                    id=acc_id,
                    phone=phone or f"tg:test_{acc_id}",
                    nickname=nickname,
                    role="superadmin" if acc_id == 1 else "user",
                    status="active",
                    tier="admin" if acc_id == 1 else "free",
                    priority_score=1000 if acc_id == 1 else 0,
                    is_active=True,
                )
            )
            await session.flush()
            await session.execute(
                text(
                    "SELECT setval(pg_get_serial_sequence('accounts', 'id'), "
                    "COALESCE((SELECT MAX(id) FROM accounts), 1), true)"
                )
            )
    return acc_id


async def cleanup_stale_test_schemas(
    schemas_to_clean: Optional[Iterable[str]] = None,
    *,
    db_url: Optional[str] = None,
) -> int:
    """Удаляет только временные схемы t_*, созданные текущим запуском, без затрагивания public и чужих процессов."""
    url = assert_safe_test_db_url(db_url) if db_url else get_test_db_url()
    target_schemas = sorted(
        {str(s) for s in (schemas_to_clean if schemas_to_clean is not None else _CREATED_RUN_SCHEMAS) if str(s).startswith("t_")}
    )
    if not target_schemas:
        return 0
    admin_eng = create_async_engine(url, poolclass=NullPool)
    dropped = 0
    try:
        for sch in target_schemas:
            await _drop_schema_with_retry(admin_eng, sch)
            _CREATED_RUN_SCHEMAS.discard(sch)
            dropped += 1
    finally:
        await admin_eng.dispose()
    return dropped
