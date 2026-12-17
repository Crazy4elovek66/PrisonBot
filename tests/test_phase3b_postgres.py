"""Целевые тесты Фазы 3Б: PostgreSQL 18 (asyncpg), пулы, миграции, типы и перенос SQLite -> PG."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import AsyncAdaptedQueuePool, NullPool

from core.database import (
    compact_database,
    ensure_daily_resource_baseline,
    get_daily_resource_baseline,
    get_engine,
    get_session,
    init_db,
    is_postgres_url,
    measure_db_size_mb,
    normalize_db_url,
    upsert_monthly_tasks,
)
from core.models import Account, BossPreset, BotConfig, Notification, PlayerSnapshot, SessionData
from scripts.migrate_sqlite_to_postgres import migrate_sqlite_to_postgres
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account, get_test_db_url


@pytest.mark.asyncio
async def test_phase3b_postgres_engine_pools_and_version():
    assert normalize_db_url("postgres://u:p@h:5432/db") == "postgresql+asyncpg://u:p@h:5432/db"
    assert normalize_db_url("postgresql://u:p@h:5432/db") == "postgresql+asyncpg://u:p@h:5432/db"
    assert is_postgres_url("postgresql+asyncpg://u:p@h:5432/db") is True

    test_url = get_test_db_url()
    eng_null = get_engine(test_url)
    try:
        assert isinstance(eng_null.pool, NullPool)
        async with eng_null.connect() as conn:
            ver_num = int((await conn.execute(text("SELECT current_setting('server_version_num')"))).scalar())
            assert ver_num >= 160000
    finally:
        await eng_null.dispose()

    eng_pooled = get_engine(test_url, use_null_pool=False)
    try:
        assert isinstance(eng_pooled.pool, AsyncAdaptedQueuePool)
    finally:
        await eng_pooled.dispose()


@pytest.mark.asyncio
async def test_phase3b_idempotent_legacy_schema_migration_on_postgres():
    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    """
                    CREATE TABLE accounts (
                        id SERIAL PRIMARY KEY,
                        game_user_id BIGINT,
                        nickname VARCHAR(100),
                        phone VARCHAR(50) NOT NULL UNIQUE,
                        is_active BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
            )
            await conn.execute(
                text("INSERT INTO accounts (id, nickname, phone, is_active) VALUES (1, 'Owner', '+79990000001', TRUE);")
            )
            await conn.execute(text("SELECT setval(pg_get_serial_sequence('accounts', 'id'), 1, true);"))
            await conn.execute(
                text(
                    """
                    CREATE TABLE bot_configs (
                        id SERIAL PRIMARY KEY,
                        account_id INTEGER NOT NULL UNIQUE REFERENCES accounts(id) ON DELETE CASCADE,
                        is_paused BOOLEAN NOT NULL DEFAULT FALSE,
                        auto_prison BOOLEAN NOT NULL DEFAULT TRUE,
                        auto_masters BOOLEAN NOT NULL DEFAULT TRUE
                    );
                    """
                )
            )
            await conn.execute(text("INSERT INTO bot_configs (account_id) VALUES (1);"))
            await conn.execute(
                text(
                    """
                    CREATE TABLE notifications (
                        id SERIAL PRIMARY KEY,
                        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                        category VARCHAR(50) NOT NULL,
                        title VARCHAR(255) NOT NULL,
                        subtitle VARCHAR(255),
                        rewards JSON NOT NULL DEFAULT '[]',
                        drops JSON NOT NULL DEFAULT '[]',
                        is_read BOOLEAN NOT NULL DEFAULT FALSE,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
            )
            await conn.execute(
                text(
                    """
                    CREATE TABLE daily_resource_snapshots (
                        day_msk TEXT PRIMARY KEY,
                        cigarettes BIGINT NOT NULL,
                        sugar BIGINT NOT NULL,
                        rubles BIGINT NOT NULL,
                        paper BIGINT NOT NULL,
                        soap BIGINT NOT NULL,
                        captured_at TEXT NOT NULL
                    );
                    """
                )
            )

        await init_db(eng)
        await init_db(eng)

        async with eng.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        """
                        SELECT table_name, column_name, data_type
                        FROM information_schema.columns
                        WHERE table_schema = current_schema()
                          AND table_name IN ('accounts', 'bot_configs', 'notifications', 'daily_resource_snapshots')
                        """
                    )
                )
            ).all()
        col_types = {(r[0], r[1]): r[2] for r in rows}
        assert col_types[("accounts", "owner_tg_id")] == "bigint"
        assert "timestamp" in col_types[("accounts", "waitlist_joined_at")]
        assert col_types[("bot_configs", "tg_fartovy_goat_bonus")] == "boolean"
        assert col_types[("daily_resource_snapshots", "stew")] == "bigint"
        assert ("notifications", "event_key") in col_types
        assert ("notifications", "meta_json") in col_types
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3b_postgres_bigint_double_fk_and_vacuum():
    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        await ensure_test_account(eng, 1)

        # 1. BIGINT в daily_resource_snapshots (> 3_000_000_000) + ON CONFLICT DO NOTHING
        big_res = {
            "cigarettes": 5_000_000_000,
            "sugar": 4_200_000_000,
            "rubles": 3_500_000_000,
            "paper": 100,
            "soap": 50,
            "stew": 10,
        }
        await ensure_daily_resource_baseline("2026-12-02", big_res, engine=eng, account_id=1)
        await ensure_daily_resource_baseline(
            "2026-12-02", {**big_res, "cigarettes": 9_999_999_999}, engine=eng, account_id=1
        )
        baseline = await get_daily_resource_baseline("2026-12-02", engine=eng)
        assert baseline is not None
        assert baseline["cigarettes"] == 5_000_000_000

        # 2. DOUBLE PRECISION в monthly_tasks_schedule + ON CONFLICT DO UPDATE
        saved = await upsert_monthly_tasks(
            "2026-12",
            [{"day_num": 1, "task_key": "k1", "title": "День 1", "target": 10, "progress": 3, "status": "active"}],
            engine=eng,
        )
        assert saved == 1
        updated = await upsert_monthly_tasks(
            "2026-12",
            [{"day_num": 1, "task_key": "k1", "title": "", "target": 0, "progress": 7, "status": "done"}],
            engine=eng,
        )
        assert updated == 1

        # 3. ForeignKey строго проверяется в PostgreSQL
        with pytest.raises(IntegrityError):
            async with get_session(eng) as session:
                session.add(PlayerSnapshot(account_id=999999, level=1))

        # 4. measure_db_size_mb и compact_database (VACUUM ANALYZE)
        size_mb = await measure_db_size_mb(eng)
        assert size_mb > 0.0
        comp = await compact_database(eng)
        assert comp["vacuum_performed"] is True
        assert comp["engine"] == "postgresql"
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3b_e2e_migrate_sqlite_to_postgres(tmp_path):
    legacy_db = tmp_path / "legacy.db"
    con = sqlite3.connect(str(legacy_db))
    try:
        con.executescript(
            """
            CREATE TABLE accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_user_id INTEGER,
                nickname TEXT,
                phone TEXT NOT NULL UNIQUE,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL UNIQUE,
                access_token TEXT,
                refresh_token TEXT,
                access_exp INTEGER NOT NULL DEFAULT 0,
                init_data TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE bot_configs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL UNIQUE,
                is_paused INTEGER NOT NULL DEFAULT 0,
                boss_targets TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE player_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                level INTEGER NOT NULL DEFAULT 0,
                raw_payload TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                rewards TEXT NOT NULL DEFAULT '[]',
                drops TEXT NOT NULL DEFAULT '[]',
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE boss_presets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                items TEXT NOT NULL DEFAULT '[]',
                daily_enabled INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE daily_resource_snapshots (
                day_msk TEXT PRIMARY KEY,
                cigarettes INTEGER NOT NULL,
                sugar INTEGER NOT NULL,
                rubles INTEGER NOT NULL,
                paper INTEGER NOT NULL,
                soap INTEGER NOT NULL,
                stew INTEGER NOT NULL DEFAULT 0,
                captured_at TEXT NOT NULL
            );
            CREATE TABLE monthly_tasks_schedule (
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
        now_iso = "2026-12-01T12:00:00Z"
        con.execute(
            "INSERT INTO accounts (id, nickname, phone, is_active, created_at) VALUES (1, 'Admin', '+79990000001', 1, ?)",
            (now_iso,),
        )
        con.execute(
            "INSERT INTO accounts (id, nickname, phone, is_active, created_at) VALUES (5, 'Player5', '+79990000005', 1, ?)",
            (now_iso,),
        )
        con.execute(
            "INSERT INTO sessions (id, account_id, access_token, access_exp, updated_at) VALUES (1, 1, 'tok1', 9999999999, ?)",
            (now_iso,),
        )
        con.execute(
            "INSERT INTO bot_configs (id, account_id, is_paused, boss_targets) VALUES (1, 1, 1, ?)",
            (json.dumps([{"bossId": 1, "mode": "odin"}]),),
        )
        con.execute(
            "INSERT INTO player_snapshots (id, account_id, level, raw_payload, created_at) VALUES (10, 5, 42, ?, ?)",
            (json.dumps({"ok": True}), now_iso),
        )
        con.execute(
            "INSERT INTO notifications (id, account_id, category, title, rewards, drops, is_read, created_at) VALUES (3, 1, 'bosses', 'Win', '[]', '[]', 1, ?)",
            (now_iso,),
        )
        con.execute(
            "INSERT INTO boss_presets (id, account_id, name, items, daily_enabled, created_at, updated_at) VALUES (2, 1, 'Daily', '[]', 1, ?, ?)",
            (now_iso, now_iso),
        )
        con.execute(
            "INSERT INTO daily_resource_snapshots (day_msk, cigarettes, sugar, rubles, paper, soap, stew, captured_at) VALUES ('2026-12-01', 5000000000, 100, 50, 20, 5, 2, ?)",
            (now_iso,),
        )
        con.execute(
            "INSERT INTO monthly_tasks_schedule (year_month, day_num, date_iso, task_key, task_title, target_value, progress_value, status, source, updated_at) VALUES ('2026-12', 1, '2026-12-01', 'k', 'Task', 10, 5, 'active', 'api', 1796170000.125)"
        )
        con.commit()
    finally:
        con.close()

    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        res1 = await migrate_sqlite_to_postgres(
            str(legacy_db),
            get_test_db_url(),
            truncate_target=False,
            pg_engine=eng,
        )
        assert res1["all_matched"] is True

        # Повторный запуск с truncate_target=True идемпотентен
        res2 = await migrate_sqlite_to_postgres(
            str(legacy_db),
            get_test_db_url(),
            truncate_target=True,
            pg_engine=eng,
        )
        assert res2["all_matched"] is True

        async with get_session(eng) as session:
            acc5 = (await session.execute(select(Account).where(Account.id == 5))).scalar_one()
            assert acc5.nickname == "Player5"
            assert isinstance(acc5.created_at, datetime)
            assert acc5.created_at.tzinfo is None
            cfg1 = (await session.execute(select(BotConfig).where(BotConfig.account_id == 1))).scalar_one()
            assert cfg1.is_paused is True
            assert isinstance(cfg1.boss_targets, list)

            # Sequence синхронизирована -> новая запись получает id >= 6
            acc_new = Account(phone="+79990000006", nickname="NextPlayer")
            session.add(acc_new)
            await session.flush()
            assert acc_new.id >= 6
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_drop_schema_with_retry_recovers_from_deadlock(monkeypatch):
    """Проверяет retry-логику _drop_schema_with_retry при deadlock detected на первых попытках."""
    from contextlib import asynccontextmanager
    from tests._db_helpers import _drop_schema_with_retry

    executed_sqls: list[str] = []
    drop_attempts = {"count": 0}
    sleep_delays: list[float] = []

    class _FakeConn:
        async def execute(self, stmt):
            sql_str = str(stmt)
            executed_sqls.append(sql_str)
            if "DROP SCHEMA IF EXISTS" in sql_str:
                drop_attempts["count"] += 1
                if drop_attempts["count"] <= 2:
                    raise RuntimeError("deadlock detected (40P01)")

    class _FakeAdminEngine:
        @asynccontextmanager
        async def begin(self):
            yield _FakeConn()

    async def _fake_sleep(sec: float):
        sleep_delays.append(sec)

    monkeypatch.setattr("tests._db_helpers.asyncio.sleep", _fake_sleep)

    await _drop_schema_with_retry(_FakeAdminEngine(), "t_deadlock123", retries=5)
    assert drop_attempts["count"] == 3
    assert len(sleep_delays) == 2
    assert any("pg_terminate_backend(pid)" in s for s in executed_sqls)
    assert any('DROP SCHEMA IF EXISTS "t_deadlock123" CASCADE' in s for s in executed_sqls)
