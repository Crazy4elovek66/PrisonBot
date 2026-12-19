"""Sprint 4 tests: DB pool/maintenance/JSON null, Alembic, BoundedTTLCache/memory, non-blocking I/O, S3 backup, deploy.yml."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time
from unittest.mock import MagicMock
import uuid

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
import yaml

from core.admin_snapshot import collect_memory_diagnostics
from core.cache_utils import BoundedTTLCache
from core.catalog_sync import CatalogSyncService
from core.config import settings
from core.db.engine import get_session, init_db
from core.db.maintenance import prune_old_records
from core.db.snapshots_repo import save_player_snapshot
from core.models import Account, ActionLog, PlayerSnapshot
from scripts import backup_pg_to_s3
from scripts.run_migrations import run_migrations
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account, get_test_db_url


# ---------------------------------------------------------------------------
# 1. PlayerSnapshot JSON null prevention & batch maintenance.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_player_snapshot_no_json_null_and_batch_maintenance():
    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        await ensure_test_account(eng, 1)

        # Save snapshot with explicit None raw_payload -> must store SQL NULL, not JSON 'null'
        snap, inserted = await save_player_snapshot(
            eng,
            1,
            {"level": 10, "authority": 500, "raw_payload": None},
            force_insert=True,
        )
        assert inserted is True
        async with get_session(eng) as session:
            row = (
                await session.execute(
                    text("SELECT raw_payload IS NULL, raw_payload::text FROM player_snapshots WHERE id = :id"),
                    {"id": snap.id},
                )
            ).first()
            assert row is not None
            assert row[0] is True

        # Insert 130 stale ActionLog rows (> 20 days old) + 5 fresh rows + 2 historical JSON 'null' snapshots
        old_dt = datetime.utcnow() - timedelta(days=25)
        fresh_dt = datetime.utcnow() - timedelta(hours=1)
        async with get_session(eng) as session:
            for i in range(130):
                session.add(
                    ActionLog(
                        account_id=1,
                        action_type="test_old",
                        endpoint="/api/test",
                        success=True,
                        created_at=old_dt,
                    )
                )
            for i in range(5):
                session.add(
                    ActionLog(
                        account_id=1,
                        action_type="test_fresh",
                        endpoint="/api/test",
                        success=True,
                        created_at=fresh_dt,
                    )
                )
            await session.execute(
                text(
                    "INSERT INTO player_snapshots (account_id, level, authority, biceps, energy, max_energy, "
                    "cigarettes, sugar, rubles, paper, soap, can_claim_toilet_paper, raw_payload, created_at) "
                    "VALUES (1, 1, 1, 0, 10, 10, 0, 0, 0, 0, 0, false, 'null'::json, :dt)"
                ),
                {"dt": fresh_dt},
            )
            await session.commit()

        stats = await prune_old_records(eng, batch_size=50, action_log_days=14)
        assert stats["action_logs"] == 130
        assert stats["snapshots_json_null_cleared"] >= 1

        async with get_session(eng) as session:
            rem_logs = (await session.execute(text("SELECT COUNT(*) FROM action_logs"))).scalar()
            rem_json_nulls = (
                await session.execute(
                    text("SELECT COUNT(*) FROM player_snapshots WHERE raw_payload IS NOT NULL AND raw_payload::text = 'null'")
                )
            ).scalar()
            assert rem_logs == 5
            assert rem_json_nulls == 0
    finally:
        await dispose_test_pg_engine(eng)


# ---------------------------------------------------------------------------
# 2. Alembic migrations: clean schema + existing DB stamp & upgrade
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alembic_run_migrations_clean_and_existing_db():
    url = get_test_db_url()
    clean_schema = f"t_alembic_clean_{uuid.uuid4().hex[:8]}"
    existing_schema = f"t_alembic_exist_{uuid.uuid4().hex[:8]}"

    admin_eng = create_async_engine(url, poolclass=NullPool)
    try:
        async with admin_eng.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{clean_schema}"'))
            await conn.execute(text(f'CREATE SCHEMA "{existing_schema}"'))

        # Case A: Clean schema -> full upgrade head
        res_clean = await run_migrations(db_url=url, schema=clean_schema)
        assert res_clean["stamped_baseline"] is False
        assert res_clean["current_rev"] == "0003_opt3_paid_sub_paused_at"

        # Case B: Existing schema created by init_db without alembic_version + JSON 'null' row
        exist_eng = create_async_engine(
            url,
            poolclass=NullPool,
            connect_args={"server_settings": {"search_path": existing_schema}},
        )
        try:
            await init_db(exist_eng)
            await ensure_test_account(exist_eng, 1)
            async with get_session(exist_eng) as session:
                await session.execute(
                    text(
                        "INSERT INTO player_snapshots (account_id, level, authority, biceps, energy, max_energy, "
                        "cigarettes, sugar, rubles, paper, soap, can_claim_toilet_paper, raw_payload, created_at) "
                        "VALUES (1, 1, 1, 0, 10, 10, 0, 0, 0, 0, 0, false, 'null'::json, NOW())"
                    )
                )
                await session.commit()
        finally:
            await exist_eng.dispose()

        res_exist = await run_migrations(db_url=url, schema=existing_schema)
        assert res_exist["stamped_baseline"] is True
        assert res_exist["current_rev"] == "0003_opt3_paid_sub_paused_at"

        # Verify JSON 'null' was normalized to SQL NULL
        verify_eng = create_async_engine(
            url,
            poolclass=NullPool,
            connect_args={"server_settings": {"search_path": existing_schema}},
        )
        try:
            async with verify_eng.connect() as conn:
                cnt = (
                    await conn.execute(
                        text("SELECT COUNT(*) FROM player_snapshots WHERE raw_payload IS NOT NULL AND raw_payload::text = 'null'")
                    )
                ).scalar()
                assert cnt == 0
        finally:
            await verify_eng.dispose()
    finally:
        async with admin_eng.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{clean_schema}" CASCADE'))
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{existing_schema}" CASCADE'))
        await admin_eng.dispose()


# ---------------------------------------------------------------------------
# 3. BoundedTTLCache, memory bounds, & memory_diagnostics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bounded_ttl_cache_and_memory_diagnostics():
    cache = BoundedTTLCache(maxsize=3, ttl_sec=0.05)
    cache.set((1, "a"), "v1")
    cache.set((1, "b"), "v2")
    cache.set((2, "c"), "v3")
    # Access (1, "a") to make it most-recently-used, then add 4th -> (1, "b") evicted
    assert cache.get((1, "a")) == "v1"
    cache.set((2, "d"), "v4")
    assert len(cache) == 3
    assert cache.get((1, "b")) is None
    assert cache.evictions == 1

    # clear_account removes only account 1 entries
    removed = cache.clear_account(1)
    assert removed == 1
    assert cache.get((1, "a")) is None
    assert cache.get((2, "c")) == "v3"

    # TTL expiration + prune
    await asyncio.sleep(0.08)
    pruned = cache.prune()
    assert pruned >= 1
    assert len(cache) == 0

    # _SingleFlightCache respects maxsize under thousands of keys
    from web.deps import _SingleFlightCache

    sfc = _SingleFlightCache(maxsize=64, max_locks=64)
    for idx in range(250):
        await sfc.get_or_set(f"k:{idx}", 60.0, lambda i=idx: asyncio.sleep(0, result=i))
    assert len(sfc._cache) <= 64

    diag = collect_memory_diagnostics()
    assert "rss_mb" in diag
    assert "active_runtimes" in diag
    assert "caches" in diag
    assert "db_pool" in diag
    assert "single_flight_cache" in diag["caches"]


# ---------------------------------------------------------------------------
# 4. Non-blocking I/O in catalog_sync via asyncio.to_thread
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_catalog_sync_uses_non_blocking_thread_io(tmp_path):
    cache_file = tmp_path / "tattoo_clothing_cache.json"
    mgr = CatalogSyncService(cache_path=cache_file)

    async def _fake_fetcher(endpoint: str):
        if "tattoo" in endpoint:
            return [{"id": 10, "name": "Dragon"}]
        if "clothing" in endpoint:
            return [{"id": 20, "name": "Jacket"}]
        if "camera" in endpoint:
            return [{"id": 30, "name": "Lux"}]
        return []

    ticks = 0

    async def _heartbeat():
        nonlocal ticks
        for _ in range(5):
            ticks += 1
            await asyncio.sleep(0.005)

    res, _ = await asyncio.gather(
        mgr.sync_catalog(fetcher=_fake_fetcher, force=True),
        _heartbeat(),
    )
    assert res["status"] == "ok"
    assert ticks == 5
    assert cache_file.exists()
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert data["tattoos"][0]["id"] == 10
    assert not cache_file.with_name(f"{cache_file.name}.tmp").exists()


# ---------------------------------------------------------------------------
# 5. Off-site S3 Backup script (offline)
# ---------------------------------------------------------------------------


def test_backup_pg_to_s3_cmd_encryption_and_retention(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))

    conn = backup_pg_to_s3.parse_pg_connection("postgresql+asyncpg://pguser:SuperSecret99@127.0.0.1:5432/prisonbot")
    assert conn["password"] == "SuperSecret99"
    out_dump = tmp_path / "test.dump"
    cmd, env = backup_pg_to_s3.build_pg_dump_command(conn, out_dump)
    assert "SuperSecret99" not in " ".join(cmd)
    assert env["PGPASSWORD"] == "SuperSecret99"

    # Encrypt -> decrypt byte-for-byte roundtrip
    raw_bytes = b"PGDMP-fake-binary-payload-\x00\x01\xff" * 20
    raw_file = tmp_path / "sample.dump"
    raw_file.write_bytes(raw_bytes)
    enc_file = backup_pg_to_s3.encrypt_backup_file(raw_file)
    assert enc_file.read_bytes() != raw_bytes
    dec_file = backup_pg_to_s3.decrypt_backup_file(enc_file, tmp_path / "sample.restored.dump")
    assert dec_file.read_bytes() == raw_bytes

    # Retention policy: always keep at least 3 newest backups even if all are older than retention_days
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    objs = [
        {"Key": "prisonbot/pg-backups/b1.dump.enc", "LastModified": now - timedelta(days=30)},
        {"Key": "prisonbot/pg-backups/b2.dump.enc", "LastModified": now - timedelta(days=25)},
        {"Key": "prisonbot/pg-backups/b3.dump.enc", "LastModified": now - timedelta(days=20)},
        {"Key": "prisonbot/pg-backups/b4.dump.enc", "LastModified": now - timedelta(days=18)},
        {"Key": "prisonbot/pg-backups/b5.dump.enc", "LastModified": now - timedelta(days=2)},
    ]
    to_del = backup_pg_to_s3.select_expired_s3_keys(objs, retention_days=14, now=now)
    # b5 (2d), b4 (18d), b3 (20d) are the 3 newest -> protected; b1 & b2 deleted
    assert set(to_del) == {"prisonbot/pg-backups/b1.dump.enc", "prisonbot/pg-backups/b2.dump.enc"}

    # If only 3 old objects exist, 0 are deleted
    only_three = objs[:3]
    assert backup_pg_to_s3.select_expired_s3_keys(only_three, retention_days=1, now=now) == []

    # Mocked S3 paginator & delete_objects
    fake_s3 = MagicMock()
    fake_paginator = MagicMock()
    fake_paginator.paginate.return_value = [{"Contents": objs}]
    fake_s3.get_paginator.return_value = fake_paginator
    deleted = backup_pg_to_s3.apply_s3_retention(fake_s3, "my-bucket", "prisonbot/pg-backups", 14, now=now)
    assert len(deleted) == 2
    fake_s3.delete_objects.assert_called_once()


# ---------------------------------------------------------------------------
# 6. .github/workflows/deploy.yml contract
# ---------------------------------------------------------------------------


def test_deploy_yml_uses_github_sha_migrations_healthcheck_and_rollback():
    deploy_path = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "deploy.yml"
    raw = deploy_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert "jobs" in parsed and "deploy" in parsed["jobs"]

    ssh_step = next(s for s in parsed["jobs"]["deploy"]["steps"] if s.get("name") == "Deploy via SSH")
    env_map = ssh_step.get("env") or {}
    assert env_map.get("TARGET_SHA") == "${{ github.sha }}"

    script = ssh_step["with"]["script"]
    assert "git pull" not in script
    assert 'git reset --hard "$TARGET_SHA"' in script
    assert "PREV_SHA=" in script
    assert "scripts/run_migrations.py" in script
    assert "rollback" in script
    assert "journalctl -u prisonbot.service" in script
