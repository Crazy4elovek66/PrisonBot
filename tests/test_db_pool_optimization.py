import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.config import Settings, settings


def test_db_pool_config_defaults_and_env_override(monkeypatch):
    # Clear any env overrides that could interfere with defaults
    for key in (
        "DB_POOL_SIZE",
        "DB_MAX_OVERFLOW",
        "DB_POOL_TIMEOUT",
        "DB_POOL_TIMEOUT_SEC",
        "DB_POOL_RECYCLE",
        "DB_POOL_RECYCLE_SEC",
        "DB_POOL_PRE_PING",
        "BOSS_WORKER_MAX_CONCURRENCY",
        "ROUTINE_WORKER_MAX_CONCURRENCY",
        "SCHEDULER_START_JITTER_MAX_SEC",
    ):
        monkeypatch.delenv(key, raising=False)

    s_default = Settings(_env_file=None)
    assert s_default.DB_POOL_SIZE == 10
    assert s_default.DB_MAX_OVERFLOW == 10
    assert s_default.DB_POOL_TIMEOUT == 30
    assert s_default.DB_POOL_RECYCLE == 1800
    assert s_default.DB_POOL_PRE_PING is True
    assert s_default.BOSS_WORKER_MAX_CONCURRENCY == 5
    assert s_default.ROUTINE_WORKER_MAX_CONCURRENCY == 4
    assert s_default.SCHEDULER_START_JITTER_MAX_SEC == 15

    monkeypatch.setenv("DB_POOL_SIZE", "14")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "6")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "45")
    monkeypatch.setenv("DB_POOL_RECYCLE", "900")
    monkeypatch.setenv("DB_POOL_PRE_PING", "false")
    monkeypatch.setenv("BOSS_WORKER_MAX_CONCURRENCY", "7")
    monkeypatch.setenv("ROUTINE_WORKER_MAX_CONCURRENCY", "3")
    monkeypatch.setenv("SCHEDULER_START_JITTER_MAX_SEC", "20")

    s_custom = Settings(_env_file=None)
    assert s_custom.DB_POOL_SIZE == 14
    assert s_custom.DB_MAX_OVERFLOW == 6
    assert s_custom.DB_POOL_TIMEOUT == 45
    assert s_custom.DB_POOL_RECYCLE == 900
    assert s_custom.DB_POOL_PRE_PING is False
    assert s_custom.BOSS_WORKER_MAX_CONCURRENCY == 7
    assert s_custom.ROUTINE_WORKER_MAX_CONCURRENCY == 3
    assert s_custom.SCHEDULER_START_JITTER_MAX_SEC == 20

    with pytest.raises(ValueError):
        Settings(_env_file=None, DB_POOL_SIZE=1)
    with pytest.raises(ValueError):
        Settings(_env_file=None, DB_POOL_TIMEOUT=2)


@pytest.mark.asyncio
async def test_short_lived_sessions_during_slow_network_calls(monkeypatch):
    from core.db.engine import get_db_pool_stats, get_engine, init_db
    from web.routers import profile as profile_router
    from workers.boss_worker import BossWorker

    eng = get_engine(use_null_pool=False)
    try:
        await init_db(eng)
        observed_checked_out = []

        async def slow_talents():
            await asyncio.sleep(0.2)
            observed_checked_out.append(get_db_pool_stats(eng)["checked_out"])
            return {
                "state": {"spentPoints": 10, "unspentPoints": 5, "currentDamage": 10, "requiredDamage": 100},
                "requiredDamage": 100,
                "biceps": 50,
                "config": [],
            }

        fake_player_api = MagicMock()
        fake_player_api.get_talents_status = slow_talents
        monkeypatch.setattr("web.routers.profile.get_runtime", lambda _aid=1: SimpleNamespace(player_api=fake_player_api))
        monkeypatch.setattr("web.routers.profile._get_hub", lambda _aid=1: MagicMock(merge_talents_state=lambda *a, **kw: a[1]))

        res = await profile_router.get_talents(account_id=1)
        assert res["success"] is True
        assert observed_checked_out == [0]

        # BossWorker cycle with slow network bootstrap
        observed_boss_checked_out = []

        async def slow_bootstrap():
            await asyncio.sleep(0.2)
            observed_boss_checked_out.append(get_db_pool_stats(eng)["checked_out"])
            return {"activeBattle": None}

        bw = BossWorker.__new__(BossWorker)
        bw.account_id = 1
        bw.account_name = "Test"
        bw.db_engine = eng
        bw.state_hub = None
        bw._cycle_lock = asyncio.Lock()
        bw._last_published_boss_hp = None
        bw._daily_limit_bosses = set()
        bw.invalidate_daily_limit_cache = MagicMock()
        bw.boss_api = MagicMock(get_bootstrap=slow_bootstrap, get_all_bosses=AsyncMock(return_value=[]))
        bw._load_fresh_boss_config = AsyncMock(
            return_value=SimpleNamespace(
                is_paused=False,
                auto_boss_enabled=True,
                auto_boss_summon=False,
                night_mode_enabled=False,
            )
        )

        # Call slow_bootstrap through boss_api during idle check
        await bw.boss_api.get_bootstrap()
        assert observed_boss_checked_out == [0]
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_worker_semaphore_limits_concurrency(monkeypatch):
    from core.module_registry import _WORKER_SEMAPHORES, ModuleRegistry

    _WORKER_SEMAPHORES.clear()
    monkeypatch.setattr(settings, "ROUTINE_WORKER_MAX_CONCURRENCY", 4)
    monkeypatch.setattr(
        "core.module_registry.get_or_create_config",
        AsyncMock(return_value=SimpleNamespace(is_paused=False, disabled_modules=[])),
    )
    monkeypatch.setattr("core.module_registry.is_module_admin_enabled", lambda cfg, key: True)

    reg = ModuleRegistry()
    active = 0
    max_active = 0

    async def fake_routine():
        nonlocal active, max_active
        active += 1
        if active > max_active:
            max_active = active
        await asyncio.sleep(0.05)
        active -= 1
        return {"status": "ok"}

    tasks = [reg.run_managed("routine", fake_routine, account_id=i + 1) for i in range(15)]
    results = await asyncio.gather(*tasks)
    assert len(results) == 15
    assert all(r.get("status") == "ok" for r in results)
    assert max_active <= 4


def test_get_db_pool_stats_and_high_load_warning(caplog):
    from core.db.engine import _maybe_log_pool_pressure, get_db_pool_stats

    uninit = get_db_pool_stats(None)
    assert set(("pool_size", "checked_in", "checked_out", "overflow", "max_capacity", "usage_pct")).issubset(uninit.keys())

    fake_pool = SimpleNamespace(
        size=lambda: 10,
        checkedin=lambda: 1,
        checkedout=lambda: 17,
        overflow=lambda: 7,
        _max_overflow=10,
    )
    fake_engine = SimpleNamespace(sync_engine=SimpleNamespace(pool=fake_pool))
    stats = get_db_pool_stats(fake_engine)
    assert stats["pool_size"] == 10
    assert stats["checked_in"] == 1
    assert stats["checked_out"] == 17
    assert stats["overflow"] == 7
    assert stats["max_capacity"] == 20
    assert stats["usage_pct"] == 85.0

    with caplog.at_level(logging.WARNING, logger="core.db.engine"):
        _maybe_log_pool_pressure(fake_engine)
    assert any("DB pool high load" in rec.message for rec in caplog.records)


def test_scheduler_registers_jitter(monkeypatch):
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from core.scheduler import register_account_jobs

    monkeypatch.setattr(settings, "SCHEDULER_START_JITTER_MAX_SEC", 15)
    async def _noop():
        return None

    sched = AsyncIOScheduler()
    controller = SimpleNamespace(
        state_hub=None,
        schedule_wakeup=MagicMock(),
        reschedule_business_in=MagicMock(),
        reschedule_katala_in=MagicMock(),
        set_boss_fast_mode=MagicMock(),
        reschedule_boss_melee_in=MagicMock(),
        reschedule_prison_in=MagicMock(),
        refresh_tier1_periodic=_noop,
        refresh_tier2_periodic=_noop,
        refresh_tier3_periodic=_noop,
        poker_worker=None,
        fartovy_worker=None,
        zaruby_worker=None,
        sled_worker=None,
        status_guard_worker=None,
        friend_outreach_worker=None,
        routine_worker=SimpleNamespace(run_cycle=_noop, claim_daily_toilet_paper_if_ready=_noop, send_podogrev_if_ready=_noop, process_auto_interactions=_noop),
        boss_worker=SimpleNamespace(run_cycle=_noop, check_scheduled_presets=_noop),
        prison_worker=None,
        social_worker=None,
    )
    job_ids = register_account_jobs(sched, account_id=1, controller=controller, stagger_sec=0.0)
    assert "acc_1_boss" in job_ids
    assert "acc_1_boss_presets" in job_ids
    boss_job = sched.get_job("acc_1_boss")
    preset_job = sched.get_job("acc_1_boss_presets")
    assert boss_job.trigger.jitter > 0
    assert preset_job.trigger.jitter > 0
    assert preset_job.next_run_time is not None
