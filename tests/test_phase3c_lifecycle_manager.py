"""Тесты Фазы 3В: AccountLifecycleManager, многопользовательский планировщик, proxy_url и удаление SQLite-моста."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from core.config import settings
from core.crypto import encrypt_secret
from core.db import get_engine, get_session, init_db, normalize_db_url
from core.lifecycle_manager import AccountLifecycleManager, compute_stagger_sec
from core.models import Account, BotConfig
from core.runtime_registry import AccountRuntimeRegistry
from core.scheduler import register_global_maintenance_job
from core.state_hub import LiveStateHub
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine


async def _seed_accounts(eng, rows: list[dict]) -> None:
    await init_db(eng)
    async with get_session(eng) as session:
        for item in rows:
            acc = Account(
                id=item["id"],
                owner_tg_id=item["tg_user_id"],
                phone=f"+7900000{item['id']:04d}",
                nickname=item.get("display_name", f"User{item['id']}"),
                status=item["status"],
                is_active=True,
                proxy_url=item.get("proxy_url"),
            )
            session.add(acc)
            session.add(BotConfig(account_id=item["id"]))
        await session.commit()


@pytest.mark.asyncio
async def test_phase3c_start_all_active_accounts_filtering_and_isolation():
    """1. start_all_active_accounts запускает только active (1 и 2), пропускает waitlisted/paused, стеки изолированы."""
    eng = await create_test_pg_engine()
    scheduler = AsyncIOScheduler()
    scheduler.start()
    registry = AccountRuntimeRegistry()
    hub = LiveStateHub()
    tg_bot = MagicMock()
    manager = AccountLifecycleManager(
        scheduler=scheduler,
        db_engine=eng,
        tg_bot=tg_bot,
        state_hub=hub,
        registry=registry,
    )
    try:
        await _seed_accounts(
            eng,
            [
                {"id": 1, "tg_user_id": 10001, "vk_user_id": "vk_1", "status": "active"},
                {"id": 2, "tg_user_id": 10002, "vk_user_id": "vk_2", "status": "active"},
                {"id": 3, "tg_user_id": 10003, "vk_user_id": "vk_3", "status": "waitlisted"},
                {"id": 4, "tg_user_id": 10004, "vk_user_id": "vk_4", "status": "paused"},
            ],
        )

        started = await manager.start_all_active_accounts()
        assert started == [1, 2]
        assert sorted(registry.list_account_ids()) == [1, 2]
        assert 3 not in registry.list_account_ids()
        assert 4 not in registry.list_account_ids()

        rt1 = registry.get(1)
        rt2 = registry.get(2)
        assert rt1 is not None and rt2 is not None
        assert rt1.http_client is not rt2.http_client
        assert rt1.auth_provider is not rt2.auth_provider
        assert rt1.notifier is not rt2.notifier
        assert rt1.routine_worker is not rt2.routine_worker
        assert rt1.boss_worker is not rt2.boss_worker
    finally:
        await manager.stop_all_accounts()
        scheduler.shutdown(wait=False)
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3c_dynamic_pause_resume_stop_and_reload():
    """2. pause/resume/stop/reload работают динамически и строго изолированы по account_id."""
    eng = await create_test_pg_engine()
    scheduler = AsyncIOScheduler()
    scheduler.start()
    registry = AccountRuntimeRegistry()
    hub = LiveStateHub()
    manager = AccountLifecycleManager(
        scheduler=scheduler,
        db_engine=eng,
        tg_bot=MagicMock(),
        state_hub=hub,
        registry=registry,
    )
    try:
        await _seed_accounts(
            eng,
            [
                {"id": 1, "tg_user_id": 20001, "status": "active"},
                {"id": 2, "tg_user_id": 20002, "status": "active"},
            ],
        )
        await manager.start_all_active_accounts()

        # Pause 2 -> only acc_2_* jobs are paused, acc_1_* keep next_run_time
        await manager.pause_account(2)
        acc1_jobs = [j for j in scheduler.get_jobs() if j.id.startswith("acc_1_")]
        acc2_jobs = [j for j in scheduler.get_jobs() if j.id.startswith("acc_2_")]
        assert len(acc1_jobs) > 0 and len(acc2_jobs) > 0
        assert all(j.next_run_time is not None for j in acc1_jobs)
        assert all(j.next_run_time is None for j in acc2_jobs)

        # Resume 2 -> acc_2_* jobs get next_run_time back
        await manager.resume_account(2)
        acc2_jobs_resumed = [j for j in scheduler.get_jobs() if j.id.startswith("acc_2_")]
        assert all(j.next_run_time is not None for j in acc2_jobs_resumed)

        # Stop 2 -> acc_2_* removed, runtime 2 gone, acc_1_* intact
        await manager.stop_account(2)
        assert 2 not in registry.list_account_ids()
        assert 2 not in manager.get_status_snapshot()["accounts"]
        assert [j for j in scheduler.get_jobs() if j.id.startswith("acc_2_")] == []
        assert len([j for j in scheduler.get_jobs() if j.id.startswith("acc_1_")]) == len(acc1_jobs)

        # Reload 1 -> recreates runtime 1 without duplicating acc_1_* jobs
        old_rt1 = registry.get(1)
        new_rt1 = await manager.reload_account(1)
        assert new_rt1 is not None and new_rt1 is not old_rt1
        assert registry.get(1) is new_rt1
        acc1_ids = [j.id for j in scheduler.get_jobs() if j.id.startswith("acc_1_")]
        assert len(acc1_ids) == len(set(acc1_ids)) == len(acc1_jobs)
    finally:
        await manager.stop_all_accounts()
        scheduler.shutdown(wait=False)
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3c_staggering_and_single_global_maintenance_job():
    """3. Задачи acc_2_* имеют сдвиг относительно acc_1_*, а prune_db_records_global ровно одна."""
    eng = await create_test_pg_engine()
    scheduler = AsyncIOScheduler()
    scheduler.start()
    registry = AccountRuntimeRegistry()
    manager = AccountLifecycleManager(
        scheduler=scheduler,
        db_engine=eng,
        tg_bot=MagicMock(),
        state_hub=LiveStateHub(),
        registry=registry,
    )
    try:
        await _seed_accounts(
            eng,
            [
                {"id": 1, "tg_user_id": 30001, "status": "active"},
                {"id": 2, "tg_user_id": 30002, "status": "active"},
            ],
        )
        register_global_maintenance_job(scheduler, eng)
        await manager.start_all_active_accounts()

        assert compute_stagger_sec(0) == 0.0
        assert compute_stagger_sec(1) > 0.0

        j1 = scheduler.get_job("acc_1_routine")
        j2 = scheduler.get_job("acc_2_routine")
        assert j1 is not None and j2 is not None
        assert j1.next_run_time is not None and j2.next_run_time is not None
        diff_sec = (j2.next_run_time - j1.next_run_time).total_seconds()
        assert abs(diff_sec) > 0.5

        prune_jobs = [j for j in scheduler.get_jobs() if j.id == "prune_db_records_global"]
        assert len(prune_jobs) == 1
    finally:
        await manager.stop_all_accounts()
        scheduler.shutdown(wait=False)
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3c_personal_proxy_decryption_and_snapshot_confidentiality(monkeypatch):
    """4. Зашифрованный proxy_url расшифровывается в http_client, но не утекает в get_status_snapshot()."""
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_phase3c_master_secret_for_proxy_encryption")
    eng = await create_test_pg_engine()
    scheduler = AsyncIOScheduler()
    scheduler.start()
    registry = AccountRuntimeRegistry()
    manager = AccountLifecycleManager(
        scheduler=scheduler,
        db_engine=eng,
        tg_bot=MagicMock(),
        state_hub=LiveStateHub(),
        registry=registry,
    )
    try:
        raw_proxy = "http://user:secretpass@10.0.0.2:8080"
        encrypted_proxy = encrypt_secret(raw_proxy)
        await _seed_accounts(
            eng,
            [
                {"id": 2, "tg_user_id": 40002, "status": "active", "proxy_url": encrypted_proxy},
            ],
        )

        rt2 = await manager.start_account(2)
        assert rt2.http_client.proxy_url == raw_proxy
        assert rt2.auth_provider.proxy_url == raw_proxy
        assert "secretpass" not in repr(rt2.http_client)
        assert "secretpass" not in repr(rt2.auth_provider)

        snapshot = manager.get_status_snapshot()
        assert 2 in snapshot["accounts"]
        assert snapshot["accounts"][2]["has_proxy"] is True
        assert "secretpass" not in str(snapshot)
    finally:
        await manager.stop_all_accounts()
        scheduler.shutdown(wait=False)
        await dispose_test_pg_engine(eng)


def test_phase3c_sqlite_bridge_removed_from_engine_and_requirements():
    """5. Временный SQLite-мост полностью удален: normalize_db_url/get_engine отклоняют SQLite, aiosqlite нет в requirements.txt."""
    with pytest.raises(ValueError):
        normalize_db_url("sqlite+aiosqlite:///test.db")
    with pytest.raises(ValueError):
        get_engine("sqlite+aiosqlite:///:memory:")

    req_path = Path(__file__).resolve().parent.parent / "requirements.txt"
    req_text = req_path.read_text(encoding="utf-8").lower()
    assert "aiosqlite" not in req_text
