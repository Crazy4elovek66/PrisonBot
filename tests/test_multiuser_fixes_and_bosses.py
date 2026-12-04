from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from client.api.boss import CATEGORY_NAMES, BossAPI, _load_bosses_catalog
from core.admin_telemetry import collect_global_candidates_summary
from core.config import settings
from core.database import (
    compute_daily_resource_deltas,
    get_or_create_config,
    get_session,
    init_db,
    save_player_snapshot,
)
from core.models import Account, BotConfig, TrackedCandidate
from core.runtime_registry import runtime_registry
from core.scheduler import register_account_jobs
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.deps import get_runtime
from workers.boss_worker import BossWorker


@pytest.mark.asyncio
async def test_added_24h_counts_only_new_candidates():
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        now = datetime.utcnow()
        old_dt = now - timedelta(hours=48)

        async with get_session(engine) as session:
            for i in range(3):
                session.add(
                    TrackedCandidate(
                        user_id=900100 + i,
                        nickname=f"NewPlayer{i}",
                        first_seen_at=now - timedelta(hours=1),
                        last_seen_at=now,
                        last_snapshot_at=now,
                    )
                )
            for j in range(5):
                session.add(
                    TrackedCandidate(
                        user_id=900200 + j,
                        nickname=f"OldPlayer{j}",
                        first_seen_at=old_dt,
                        last_seen_at=now,
                        last_snapshot_at=now,
                    )
                )
            await session.commit()

        summary = await collect_global_candidates_summary(engine)
        assert summary["total_candidates"] == 8
        assert summary["added_24h"] == 3
    finally:
        await dispose_test_pg_engine(engine)


def test_secret_category_and_free_sizy_catalog():
    assert CATEGORY_NAMES[4] == "Засекречено"
    assert 2 not in BossAPI.BUYABLE_BOSS_KEYS_SPEC

    catalog = _load_bosses_catalog()
    by_id = {int(b["id"]): b for b in catalog}

    assert 59 in by_id
    kirpich = by_id[59]
    assert kirpich["categoryId"] == 4
    assert kirpich["categoryName"] == "Засекречено"
    assert kirpich["requiredKeysCount"] == 0
    assert kirpich["requiredKeyBossId"] is None

    assert 2 in by_id
    sizy = by_id[2]
    assert sizy["categoryId"] == 1
    assert sizy["sortOrder"] == 0
    assert sizy["requiredKeysCount"] == 0
    assert sizy["requiredKeyBossId"] is None
    assert sizy["dailyLimit"] == 7


@pytest.mark.asyncio
async def test_boss_worker_summons_free_sizy_without_buying_keys_and_stops_at_7():
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        async with get_session(engine) as session:
            session.add(Account(id=1, nickname="Acc1", phone="+79990000001", status="active", is_active=True))
            await session.commit()

        cfg = await get_or_create_config(1, engine)
        cfg.boss_auto_buy_keys = True
        boss_api = MagicMock()
        boss_api.buy_key = AsyncMock()

        worker = BossWorker(boss_api=boss_api, db_engine=engine, account_id=1)

        b_meta = {
            "id": 2,
            "name": "Сизый",
            "categoryId": 1,
            "requiredKeyBossId": None,
            "requiredKeysCount": 0,
            "dailyWins": 0,
            "dailyLimit": 7,
            "available": True,
            "canAttack": True,
            "modesAccess": {"pacansky": {"available": True, "canAttack": True, "requiredKeysCount": 0}},
        }

        bought = await worker._maybe_auto_buy_keys_for_boss(
            config=cfg,
            b_meta=b_meta,
            mode="pacansky",
            bootstrap={"playerStats": {"keys": {}}},
            user_limit=7,
        )
        assert bought is False
        boss_api.buy_key.assert_not_awaited()

        b_meta["dailyWins"] = 7
        b_meta["isDailyLimitReached"] = True
        b_meta["canAttack"] = False
        b_meta["modesAccess"]["pacansky"]["canAttack"] = False
        from workers.boss.summon import check_boss_attack_eligibility

        ok, reason = check_boss_attack_eligibility(b_meta, mode="pacansky", user_limit=7)
        assert ok is False
        assert reason
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_status_guard_interval_default_and_reschedule(monkeypatch):
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        async with get_session(engine) as session:
            session.add(Account(id=1, nickname="Admin", phone="+79990000001", owner_tg_id=437225657, status="active", is_active=True, role="superadmin"))
            session.add(Account(id=2, nickname="User2", phone="+79990000002", owner_tg_id=100002, status="active", is_active=True, role="user"))
            await session.commit()

        cfg1 = await get_or_create_config(1, engine)
        assert int(cfg1.status_guard_interval_minutes) == 3

        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from core.scheduler import SchedulerController

        sched = AsyncIOScheduler()
        sg_worker = MagicMock()
        sg_worker.run_cycle = AsyncMock()
        ctrl = SchedulerController(scheduler=sched, routine_worker=MagicMock(account_id=1))
        ctrl.status_guard_worker = sg_worker
        register_account_jobs(
            sched,
            account_id=1,
            controller=ctrl,
            routine_interval_minutes=15,
            boss_interval_minutes=5,
            prison_interval_minutes=5,
            social_interval_minutes=5,
            status_guard_interval_minutes=3,
        )
        job = sched.get_job("acc_1_status_guard")
        assert job is not None
        assert 180 <= job.trigger.interval.total_seconds() <= 210

        from web.app import app
        from web.routes import bot_context

        monkeypatch.setattr(bot_context, "db_engine", engine)
        monkeypatch.setattr(bot_context, "scheduler_controller", ctrl)
        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_adm_tok")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.patch(
                "/api/v1/admin/status-guard",
                json={"intervalMinutes": 5},
                headers={"X-Admin-Token": "test_adm_tok"},
            )
            assert resp.status_code == 200
            assert resp.json()["intervalMinutes"] == 5

        job_after = sched.get_job("acc_1_status_guard")
        assert 300 <= job_after.trigger.interval.total_seconds() <= 330

        async with get_session(engine) as session:
            cfgs = (await session.execute(select(BotConfig))).scalars().all()
            assert all(int(c.status_guard_interval_minutes) == 5 for c in cfgs)
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_multiuser_daily_deltas_isolation_and_energy_preservation():
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        async with get_session(engine) as session:
            session.add(Account(id=1, nickname="Admin", phone="+79990000001", status="active", is_active=True))
            session.add(Account(id=2, nickname="NewUser", phone="+79990000002", status="active", is_active=True))
            await session.commit()

        # get_runtime(2) must never fallback to AccountRuntime(1)
        rt1 = runtime_registry.get_or_create(1)
        orig_rt1_api = rt1.player_api
        rt1.player_api = MagicMock()
        try:
            rt2 = get_runtime(2)
            assert rt2.account_id == 2
            assert rt2 is not rt1
            assert rt2.player_api is None
        finally:
            rt1.player_api = orig_rt1_api

        # Daily resource deltas isolation
        res1 = {"cigarettes": 100000, "sugar": 200000, "rubles": 500, "paper": 1000, "soap": 50}
        res2 = {"cigarettes": 10000, "sugar": 8000, "rubles": 50, "paper": 100, "soap": 5}
        d1 = await compute_daily_resource_deltas(res1, engine=engine, account_id=1)
        d2 = await compute_daily_resource_deltas(res2, engine=engine, account_id=2)
        assert d1["deltas"]["cigarettes"] == 0
        assert d2["deltas"]["cigarettes"] == 0
        assert d2["baseline"]["cigarettes"] == 10000

        # Partial snapshot without energy/maxEnergy (like /api/player/me) must preserve latest energy
        await save_player_snapshot(
            engine,
            2,
            {"level": 10, "energy": 42, "maxEnergy": 50, "cigarettes": 10000, "sugar": 8000, "rubles": 50, "paper": 100, "soap": 5},
            force_insert=True,
        )
        snap2, _ = await save_player_snapshot(
            engine,
            2,
            {"level": 10, "cigarettes": 10050, "sugar": 8000, "rubles": 50, "paper": 100, "soap": 5},
            force_insert=True,
        )
        assert snap2.energy == 42
        assert snap2.max_energy == 50
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_obsolete_kirpich_removed_from_rotation_queues_for_all_accounts():
    from pathlib import Path
    import httpx
    from core.database import normalize_boss_targets
    from core.models import BossPreset
    from client.http_client import GameHttpClient

    # 1. normalize_boss_targets removes bossId=1 and preserves order/modes of remaining bosses
    cleaned = normalize_boss_targets([
        {"bossId": 1, "name": "Кирпич", "mode": "pacansky", "limit": 7, "enabled": True},
        {"bossId": 2, "name": "Сизый", "mode": "blotnoy", "limit": 7, "enabled": True},
        {"bossId": 3, "name": "Махно", "mode": "pacansky", "limit": 7, "enabled": True},
    ])
    assert [x["bossId"] for x in cleaned] == [2, 3]
    assert [x["mode"] for x in cleaned] == ["blotnoy", "pacansky"]
    assert [x["priority"] for x in cleaned] == [0, 1]

    # 2. Startup migration cleans existing DB rows across all accounts (bot_configs & boss_presets)
    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        async with get_session(engine) as session:
            session.add(Account(id=1, nickname="Acc1", phone="+79990000011", status="active", is_active=True))
            session.add(Account(id=2, nickname="Acc2", phone="+79990000012", status="active", is_active=True))
            await session.flush()
            session.add(BotConfig(
                account_id=1,
                boss_targets=[
                    {"bossId": 1, "mode": "pacansky", "limit": 7, "enabled": True},
                    {"bossId": 2, "mode": "blotnoy", "limit": 7, "enabled": True},
                    {"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True},
                ],
            ))
            session.add(BotConfig(
                account_id=2,
                boss_targets=[
                    {"bossId": 1, "mode": "pacansky", "limit": 7, "enabled": True},
                    {"bossId": 4, "mode": "avtoritetny", "limit": 7, "enabled": True},
                ],
            ))
            session.add(BossPreset(
                account_id=2,
                name="P1",
                items=[
                    {"bossId": 1, "bossName": "Кирпич", "mode": "pacansky", "count": 1},
                    {"bossId": 2, "bossName": "Сизый", "mode": "blotnoy", "count": 2},
                ],
            ))
            await session.commit()

        # Re-run init_db (idempotent migration)
        await init_db(engine)

        async with get_session(engine) as session:
            c1 = (await session.execute(select(BotConfig).where(BotConfig.account_id == 1))).scalar_one()
            c2 = (await session.execute(select(BotConfig).where(BotConfig.account_id == 2))).scalar_one()
            p2 = (await session.execute(select(BossPreset).where(BossPreset.account_id == 2))).scalar_one()
            assert [x["bossId"] for x in c1.boss_targets] == [2, 3]
            assert c1.boss_targets[0]["mode"] == "blotnoy"
            assert [x["bossId"] for x in c2.boss_targets] == [4]
            assert [x["bossId"] for x in p2.items] == [2]
    finally:
        await dispose_test_pg_engine(engine)

    # 3. Live /api/boss/list HP overrides static 0 (and never falls back to 500)
    def mock_handler(request: httpx.Request):
        cat = request.url.params.get("categoryId")
        if cat == "4":
            return httpx.Response(200, json={
                "bosses": [
                    {
                        "id": 59,
                        "name": "Кирпич",
                        "categoryId": 4,
                        "baseHp": 250000000,
                        "battleModes": {
                            "pacansky": {"hp": 250000000},
                            "blotnoy": {"hp": 750000000},
                        },
                    }
                ]
            })
        return httpx.Response(200, json={"bosses": []})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler), base_url="https://test.local")
    mock_auth = MagicMock()
    mock_auth.get_valid_token = AsyncMock(return_value="tok")
    http_client = GameHttpClient(auth_provider=mock_auth, custom_client=mock_client)
    boss_api = BossAPI(http_client=http_client)
    all_b = await boss_api.get_all_bosses()
    kirpich = next(b for b in all_b if b["id"] == 59)
    assert kirpich["baseHp"] == 250000000
    assert kirpich["modes"]["pacansky"]["hp"] == 250000000
    assert kirpich["modes"]["blotnoy"]["hp"] == 750000000

    js_presets = (Path(__file__).resolve().parent.parent / "web" / "static" / "js" / "boss_menu_presets.js").read_text(encoding="utf-8")
    assert "|| 500" not in js_presets
