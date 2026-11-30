import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy.ext.asyncio import create_async_engine

from client.api.social import (
    _SHARED_PLAYER_VIEW_CACHE,
    _SHARED_PLAYER_VIEW_CACHE_MAX_SIZE,
    SocialAPI,
    _set_cached_player_view,
    clear_player_view_cache,
)
from core.config import settings
from core.database import get_session, init_db
from core.models import Account, BotConfig
from core.scheduler import SchedulerController
from core.state_hub import LiveStateHub
from workers.boss_worker import BossWorker


@pytest.mark.asyncio
async def test_boss_bootstrap_reuse_between_battle_watcher_and_run_cycle(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "BOSS_BOOTSTRAP_REUSE_TTL_SEC", 4.0)
    db_path = tmp_path / "phase1c_bs.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+70001112233", nickname="Hero"))
        session.add(
            BotConfig(
                account_id=1,
                is_paused=False,
                auto_boss_enabled=True,
                auto_boss_hits=False,
                boss_auto_melee=False,
            )
        )

    active_bootstrap = {
        "state": "active",
        "session": {
            "sessionId": "sess_100",
            "bossId": 1,
            "currentHp": 5000,
            "maxHp": 10000,
            "mode": "odin",
        },
    }
    mock_boss_api = MagicMock()
    mock_boss_api.get_bootstrap = AsyncMock(return_value=dict(active_bootstrap))
    mock_boss_api.get_weapons = AsyncMock(return_value={})
    mock_boss_api.get_all_bosses = AsyncMock(return_value=[])
    mock_boss_api.get_friend_damage = AsyncMock(return_value=[])

    hub = LiveStateHub()
    worker = BossWorker(
        account_id=1,
        boss_api=mock_boss_api,
        db_engine=engine,
        enable_jitter=False,
        state_hub=hub,
    )

    try:
        tick = await worker.watch_active_battle_tick()
        assert tick["active"] is True
        assert mock_boss_api.get_bootstrap.await_count == 1

        # Immediate run_cycle(force_manual=False) reuses cached bootstrap -> still 1 call
        res1 = await worker.run_cycle(force_manual=False)
        assert res1["boss_active"] is True
        assert mock_boss_api.get_bootstrap.await_count == 1

        # force_manual=True bypasses cache -> 2nd call
        await worker.run_cycle(force_manual=True)
        assert mock_boss_api.get_bootstrap.await_count == 2

        # Cache with HP <= 0 or state="reward" is NOT reused
        worker._store_bootstrap_cache({"state": "reward", "hasReward": True, "session": {"currentHp": 0}})
        assert worker._get_reusable_active_bootstrap() is None

        # Expired TTL is NOT reused
        worker._store_bootstrap_cache(dict(active_bootstrap))
        worker._last_bootstrap_mono -= 10.0
        assert worker._get_reusable_active_bootstrap() is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_scheduler_controller_watched_safety_interval(monkeypatch):
    monkeypatch.setattr(settings, "BOSS_WATCHED_SAFETY_INTERVAL_SEC", 30)
    scheduler = AsyncIOScheduler()
    routine_w = MagicMock(account_id=1, db_engine=None)
    boss_w = MagicMock(account_id=1)
    boss_w.watch_active_battle_tick = AsyncMock(return_value={"active": True, "needs_action": False})

    ctrl = SchedulerController(
        scheduler=scheduler,
        routine_worker=routine_w,
        boss_worker=boss_w,
        state_hub=LiveStateHub(),
    )

    async def _noop():
        return None

    scheduler.add_job(_noop, "interval", seconds=60, id="boss_worker_1")
    scheduler.start()
    try:
        ctrl.set_boss_fast_mode(True)
        job_fast = scheduler.get_job("boss_worker_1")
        assert int(job_fast.trigger.interval.total_seconds()) == 30

        ctrl.set_boss_fast_mode(False)
        job_idle = scheduler.get_job("boss_worker_1")
        assert int(job_idle.trigger.interval.total_seconds()) == SchedulerController.BOSS_IDLE_INTERVAL_SEC
    finally:
        ctrl.shutdown()
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_boss_worker_lazy_prisons_fetch(tmp_path):
    db_path = tmp_path / "phase1c_prisons.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+70001112233", nickname="Hero"))
        session.add(
            BotConfig(
                account_id=1,
                is_paused=False,
                auto_boss_enabled=True,
                auto_boss_hits=False,
                boss_auto_melee=False,
                boss_targets=[{"boss_id": 1, "mode": "pacansky"}],
            )
        )

    mock_prison_api = MagicMock()
    mock_prison_api.get_all_prisons = AsyncMock(return_value={"prisons": [{"id": 1, "name": "Бутырка"}]})
    mock_prison_api.get_prison_state = AsyncMock(return_value={"dayRuns": 0, "nightRuns": 0})

    mock_boss_api = MagicMock()
    mock_boss_api.get_bootstrap = AsyncMock(
        return_value={
            "state": "active",
            "session": {"sessionId": "s_active", "bossId": 1, "currentHp": 5000, "maxHp": 10000, "mode": "odin"},
        }
    )
    mock_boss_api.get_all_bosses = AsyncMock(return_value=[{"id": 1, "name": "Кирпич", "keys": 1}])
    mock_boss_api.get_weapons = AsyncMock(return_value={})

    worker = BossWorker(
        account_id=1,
        boss_api=mock_boss_api,
        prison_api=mock_prison_api,
        db_engine=engine,
        enable_jitter=False,
        state_hub=LiveStateHub(),
    )

    try:
        # Active battle: 0 calls to prison_api
        await worker.run_cycle(force_manual=True)
        assert mock_prison_api.get_all_prisons.await_count == 0
        assert mock_prison_api.get_prison_state.await_count == 0

        # No active battle + auto-summon: lazily loads prisons_data
        mock_boss_api.get_bootstrap = AsyncMock(return_value={"state": "none", "hasReward": False})
        mock_boss_api.start_battle = AsyncMock(return_value={"success": False})
        await worker.run_cycle(force_manual=True)
        assert mock_prison_api.get_all_prisons.await_count >= 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_record_friends_damage_dual_mode_throttling(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "BOSS_FRIEND_DAMAGE_UI_INTERVAL_SEC", 0.05)
    monkeypatch.setattr(settings, "BOSS_FRIEND_DAMAGE_BG_INTERVAL_SEC", 60.0)
    db_path = tmp_path / "phase1c_fd.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)

    hub = LiveStateHub()
    mock_boss_api = MagicMock()
    mock_boss_api.get_friend_damage = AsyncMock(return_value={"items": []})
    worker = BossWorker(
        account_id=1,
        boss_api=mock_boss_api,
        db_engine=engine,
        enable_jitter=False,
        state_hub=hub,
    )

    try:
        bs_hp1 = {"state": "active", "session": {"sessionId": "s_fd", "bossId": 1, "currentHp": 147592414}}
        bs_hp2 = {"state": "active", "session": {"sessionId": "s_fd", "bossId": 1, "currentHp": 147556283}}

        # 0 subscribers: 2nd call within 60s is throttled even when HP changed
        await worker.record_friends_damage(bs_hp1, force=False)
        await worker.record_friends_damage(bs_hp2, force=False)
        assert mock_boss_api.get_friend_damage.await_count == 1

        # With active SSE subscriber: after 0.05s UI interval, updates again
        q = hub.subscribe(1)
        await asyncio.sleep(0.06)
        await worker.record_friends_damage(bs_hp2, force=False)
        assert mock_boss_api.get_friend_damage.await_count == 2
        hub.unsubscribe(1, q)

        # force=True or finished battle always fetches immediately
        await worker.record_friends_damage(bs_hp2, force=True)
        assert mock_boss_api.get_friend_damage.await_count == 3

        bs_reward = {"state": "reward", "hasReward": True, "session": {"sessionId": "s_fd", "bossId": 1, "currentHp": 0}}
        await worker.record_friends_damage(bs_reward, force=False)
        assert mock_boss_api.get_friend_damage.await_count == 4
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_shared_player_view_lru_cache_and_no_biceps_refetch(monkeypatch):
    clear_player_view_cache()
    monkeypatch.setattr(settings, "PLAYER_VIEW_CACHE_TTL_SEC", 900.0)

    view_calls = {"count": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/friendship/requests":
            return httpx.Response(
                200,
                json={
                    "requests": [
                        {"userId": 777001, "nickname": "CandidateA"},
                    ]
                },
            )
        if request.url.path == "/api/player/view/777001":
            view_calls["count"] += 1
            return httpx.Response(
                200,
                json={
                    "userId": 777001,
                    "level": 25,
                    "authority": 12000,
                    "talents": 100,
                    "weaponDamage": {"poison": 250, "gunshot": 60, "knife": 30},
                    "obshak": {"id": 10, "name": "Бригада"},
                },
            )
        return httpx.Response(404)

    mock_auth = MagicMock()
    mock_auth.get_valid_token = AsyncMock(return_value="tok_123")

    from client.http_client import GameHttpClient

    http1 = httpx.AsyncClient(base_url="https://test.local", transport=httpx.MockTransport(handler))
    http2 = httpx.AsyncClient(base_url="https://test.local", transport=httpx.MockTransport(handler))
    cli1 = GameHttpClient(auth_provider=mock_auth, base_url="https://test.local", custom_client=http1, enable_rate_limiter=False)
    cli2 = GameHttpClient(auth_provider=mock_auth, base_url="https://test.local", custom_client=http2, enable_rate_limiter=False)

    try:
        api1 = SocialAPI(cli1)
        api2 = SocialAPI(cli2)

        res1 = await api1.get_enriched_friend_requests()
        res2 = await api2.get_enriched_friend_requests()
        assert len(res1) == 1 and len(res2) == 1
        assert view_calls["count"] == 1

        # Candidate with level, authority, weaponDamage, obshak, but biceps=None -> 0 /api/player/view calls
        clear_player_view_cache()
        view_calls["count"] = 0

        async def handler_full_req(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/friendship/requests":
                return httpx.Response(
                    200,
                    json={
                        "requests": [
                            {
                                "userId": 888002,
                                "nickname": "FullCandidate",
                                "level": 30,
                                "authority": 50000,
                                "weaponDamage": {"poison": 250, "gunshot": 60, "knife": 30},
                                "obshak": {"id": 5, "name": "Клан"},
                            }
                        ]
                    },
                )
            if request.url.path.startswith("/api/player/view/"):
                view_calls["count"] += 1
            return httpx.Response(404)

        http3 = httpx.AsyncClient(base_url="https://test.local", transport=httpx.MockTransport(handler_full_req))
        cli3 = GameHttpClient(auth_provider=mock_auth, base_url="https://test.local", custom_client=http3, enable_rate_limiter=False)
        try:
            api3 = SocialAPI(cli3)
            res3 = await api3.get_enriched_friend_requests()
            assert len(res3) == 1
            assert res3[0]["biceps"] is None
            assert view_calls["count"] == 0
        finally:
            await http3.aclose()

        # LRU cap check
        clear_player_view_cache()
        now_m = time.monotonic()
        for i in range(_SHARED_PLAYER_VIEW_CACHE_MAX_SIZE + 50):
            _set_cached_player_view(f"u_{i}", {"id": i}, now_m)
        assert len(_SHARED_PLAYER_VIEW_CACHE) == _SHARED_PLAYER_VIEW_CACHE_MAX_SIZE
        assert "u_0" not in _SHARED_PLAYER_VIEW_CACHE
        clear_player_view_cache()
    finally:
        await http1.aclose()
        await http2.aclose()
