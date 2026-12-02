"""Хелперы для изолированного запуска автотестов на PostgreSQL 18."""

from __future__ import annotations

import asyncio
import os
from typing import Dict, Optional
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from core.db.engine import get_session, normalize_db_url, reset_engine_cache
from core.models import Account

DEFAULT_TEST_DB_URL = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot_test"
_TEST_PG_SCHEMAS: Dict[int, str] = {}


def get_test_db_url() -> str:
    raw = os.environ.get("TEST_DB_URL") or DEFAULT_TEST_DB_URL
    return normalize_db_url(raw)


async def create_test_pg_engine(schema: Optional[str] = None) -> AsyncEngine:
    """Создает изолированную схему t_<hex10> в prisonbot_test и возвращает AsyncEngine с NullPool."""
    url = get_test_db_url()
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


async def cleanup_stale_test_schemas() -> int:
    """Удаляет зависшие временные тестовые схемы t_* в prisonbot_test и очищает public от таблиц."""
    url = get_test_db_url()
    admin_eng = create_async_engine(url, poolclass=NullPool)
    dropped = 0
    try:
        async with admin_eng.connect() as conn:
            res = await conn.execute(
                text("SELECT schema_name FROM information_schema.schemata")
            )
            schemas = [str(r[0]) for r in res.fetchall() if str(r[0]).startswith("t_")]
        for sch in schemas:
            await _drop_schema_with_retry(admin_eng, sch)
            dropped += 1
        async with admin_eng.connect() as conn:
            tbl_res = await conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
            public_tables = [str(r[0]) for r in tbl_res.fetchall()]
        if public_tables:
            async with admin_eng.begin() as conn:
                for tbl in public_tables:
                    safe_tbl = tbl.replace('"', '""')
                    await conn.execute(text(f'DROP TABLE IF EXISTS public."{safe_tbl}" CASCADE'))
    finally:
        await admin_eng.dispose()
    return dropped
