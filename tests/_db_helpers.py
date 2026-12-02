"""Хелперы для изолированного запуска автотестов на PostgreSQL 18."""

from __future__ import annotations

import os
from typing import Dict, Optional
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from core.db.engine import get_session, normalize_db_url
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


async def dispose_test_pg_engine(eng: Optional[AsyncEngine]) -> None:
    """Закрывает движок и удаляет временную тестовую схему PostgreSQL."""
    if eng is None:
        return
    schema = _TEST_PG_SCHEMAS.pop(id(eng), None)
    try:
        await eng.dispose()
    finally:
        if schema:
            admin_eng = create_async_engine(get_test_db_url(), poolclass=NullPool)
            try:
                async with admin_eng.begin() as conn:
                    await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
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
            async with admin_eng.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{sch}" CASCADE'))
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
