"""Тесты Спринта 1: currency_tx_lock, сброс КД рукопашки, _cycle_lock, сон PrisonWorker, изоляция кэшей/рейдов, assets.py и HTTP/2 recovery."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import HTTPException


@pytest.fixture(autouse=True)
def _cleanup_sprint1_test_state():
    from core.runtime_registry import _FALLBACK_CURRENCY_LOCKS, runtime_registry
    from workers.boss.melee import clear_melee_cooldowns_for_account
    from client.api.raids import _DUNGEON_ENDPOINT_COOLDOWNS

    test_acc_ids = (55, 77, 78, 91, 92, 999)
    yield
    with runtime_registry._lock:
        for aid in test_acc_ids:
            runtime_registry._runtimes.pop(aid, None)
            _FALLBACK_CURRENCY_LOCKS.pop(aid, None)
    for aid in test_acc_ids:
        clear_melee_cooldowns_for_account(aid)
    _DUNGEON_ENDPOINT_COOLDOWNS.clear()


# ---------------------------------------------------------------------------
# 1. AUD-31-01: Гонка currency_tx_lock
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_currency_tx_lock_prevents_false_fartovy_guard_on_concurrent_buy_key(monkeypatch):
    from core.runtime_registry import get_account_currency_lock
    from workers.fartovy_worker import FartovyWorker

    acc_id = 77
    rubles = {"val": 755}
    spin_started = asyncio.Event()
    buy_attempted_while_spinning = {"flag": False}
    spinning = {"active": False}
    guard_tripped = {"called": False}

    class FakePlayerAPI:
        async def init_player(self, force: bool = False):
            return {"currencies": {"rubles": rubles["val"]}}

    class FakeFartovyAPI:
        def __init__(self):
            self._spun = False

        async def get_state(self):
            if self._spun:
                return {"slotsGrass": 0, "slotsRed": 0, "bonusBoxes": []}
            return {"slotsGrass": 1, "slotsRed": 0, "bonusBoxes": []}

        async def spin(self, bet: int = 1, allow_paid: bool = False):
            spinning["active"] = True
            spin_started.set()
            await asyncio.sleep(0.05)
            self._spun = True
            spinning["active"] = False
            return {"success": True, "winRed": 0}

    async def _fake_get_cfg(*args, **kwargs):
        return SimpleNamespace(is_paused=False, auto_fartovy_enabled=True, tg_notify_fartovy=False)

    async def _fake_get_guard(*args, **kwargs):
        return {"guard_tripped": False}

    async def _fake_trip_guard(*args, **kwargs):
        guard_tripped["called"] = True

    monkeypatch.setattr("workers.fartovy_worker.get_or_create_config", _fake_get_cfg)
    monkeypatch.setattr("workers.fartovy_worker.get_game_guard_state", _fake_get_guard)
    monkeypatch.setattr("workers.fartovy_worker.trip_game_guard", _fake_trip_guard)

    worker = FartovyWorker(
        account_id=acc_id,
        fartovy_api=FakeFartovyAPI(),
        player_api=FakePlayerAPI(),
        db_engine=object(),
        enable_jitter=False,
    )

    async def _concurrent_buy_key():
        await asyncio.wait_for(spin_started.wait(), timeout=2.0)
        async with get_account_currency_lock(acc_id):
            if spinning["active"]:
                buy_attempted_while_spinning["flag"] = True
            rubles["val"] -= 6

    res_fartovy, _ = await asyncio.gather(worker.run_cycle(), _concurrent_buy_key())
    assert res_fartovy["status"] == "ok"
    assert res_fartovy["spins_done"] == 1
    assert buy_attempted_while_spinning["flag"] is False
    assert guard_tripped["called"] is False
    assert rubles["val"] == 749


@pytest.mark.asyncio
async def test_fartovy_guard_still_trips_on_unexpected_internal_ruble_loss(monkeypatch):
    from workers.fartovy_worker import FartovyWorker

    acc_id = 78
    rubles = {"val": 500}
    guard_calls = []

    class FakePlayerAPI:
        async def init_player(self, force: bool = False):
            return {"currencies": {"rubles": rubles["val"]}}

    class LeakyFartovyAPI:
        def __init__(self):
            self._spun = False

        async def get_state(self):
            if self._spun:
                return {"slotsGrass": 0, "slotsRed": 0, "bonusBoxes": []}
            return {"slotsGrass": 1, "slotsRed": 0, "bonusBoxes": []}

        async def spin(self, bet: int = 1, allow_paid: bool = False):
            self._spun = True
            rubles["val"] -= 10
            return {"success": True}

    async def _fake_get_cfg(*args, **kwargs):
        return SimpleNamespace(is_paused=False, auto_fartovy_enabled=True, tg_notify_fartovy=False)

    async def _fake_get_guard(*args, **kwargs):
        return {"guard_tripped": False}

    async def _fake_trip_guard(account_id, module, reason, engine=None):
        guard_calls.append((account_id, module, reason))

    monkeypatch.setattr("workers.fartovy_worker.get_or_create_config", _fake_get_cfg)
    monkeypatch.setattr("workers.fartovy_worker.get_game_guard_state", _fake_get_guard)
    monkeypatch.setattr("workers.fartovy_worker.trip_game_guard", _fake_trip_guard)

    worker = FartovyWorker(
        account_id=acc_id,
        fartovy_api=LeakyFartovyAPI(),
        player_api=FakePlayerAPI(),
        db_engine=object(),
        enable_jitter=False,
    )
    res = await worker.run_cycle()
    assert res["status"] == "ok"
    assert len(guard_calls) == 1
    assert guard_calls[0][1] == "fartovy"
    assert "500->490" in guard_calls[0][2]


# ---------------------------------------------------------------------------
# 2. AUD-31-02 & AUD-31-03: Сброс КД рукопашки и защита _cycle_lock
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_melee_cooldown_cleared_on_claim_and_boss_disappear(monkeypatch):
    from workers.boss.melee import _MELEE_COOLDOWN_BY_ACCOUNT, clear_melee_cooldowns_for_account
    from workers.boss_worker import BossWorker
    from web.routers.bosses import _execute_action_boss_claim
    from core.runtime_registry import runtime_registry

    acc_id = 91
    _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, "", "kneeear")] = time.time() + 10000
    _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, "sess-1", "pokeeeys")] = time.time() + 10000
    _MELEE_COOLDOWN_BY_ACCOUNT[(999, "", "kneeear")] = time.time() + 10000

    # 1) _claim_pending_rewards очищает КД рукопашки
    bw = BossWorker(account_id=acc_id, boss_api=MagicMock(), db_engine=None, enable_jitter=False)
    bw._claim_reward_with_retry = AsyncMock(return_value={"success": True, "rewards": {}})
    bw._fetch_profile_snapshot_safe = AsyncMock(return_value=None)
    bw._fetch_wardrobe_inventory_safe = AsyncMock(return_value=None)
    bw._load_active_boss_context = AsyncMock(return_value={})
    bw.on_boss_fight_finished = AsyncMock(return_value=None)
    bw._log_action = AsyncMock(return_value=None)
    bw._record_battle_outcome = AsyncMock(return_value=None)
    monkeypatch.setattr("bot.notifier.dispatch_notification", AsyncMock(return_value=None))

    await bw._claim_pending_rewards(
        bootstrap={"unclaimedRewards": [{"claimId": "c1", "bossName": "Кирпич", "mode": "pacansky"}]},
        results={"rewards_claimed": 0, "victories": [], "errors": []},
        active_preset=None,
        preset_steps=[],
        claimed_keys_in_cycle=set(),
    )
    assert all(k[0] != acc_id for k in _MELEE_COOLDOWN_BY_ACCOUNT)
    assert (999, "", "kneeear") in _MELEE_COOLDOWN_BY_ACCOUNT

    # 2) action_boss_claim очищает КД рукопашки
    _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, "", "punchchest")] = time.time() + 10000
    rt = runtime_registry.get_or_create(acc_id)
    rt.boss_worker = bw
    mock_boss_api = MagicMock()
    mock_boss_api.claim_reward = AsyncMock(return_value={"success": True})
    monkeypatch.setattr("web.routers.bosses._log_action", AsyncMock(return_value=None))
    monkeypatch.setattr("web.routers.bosses._schedule_hub_refresh", lambda *a, **kw: None)

    claim_res = await _execute_action_boss_claim(acc_id, mock_boss_api, "c2", "Кирпич", "pacansky")
    assert claim_res["success"] is True
    assert all(k[0] != acc_id for k in _MELEE_COOLDOWN_BY_ACCOUNT)

    # 3) BossWorker.run_cycle при переходе активного боя -> idle (active_boss is None) очищает КД
    _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, "", "kickballs")] = time.time() + 10000
    bw._active_melee_session_key = "sess-old"
    bw._load_fresh_boss_config = AsyncMock(
        return_value=SimpleNamespace(is_paused=False, night_mode_enabled=False, auto_boss_summon=False)
    )
    bw._load_active_preset = AsyncMock(return_value=(None, []))
    bw._fetch_bootstrap_ready = AsyncMock(return_value={"state": "idle", "session": None})
    bw._claim_pending_rewards = AsyncMock(return_value=(0, None))
    bw._try_summon_next_boss = AsyncMock(return_value=(False, {"state": "idle"}, None))
    bw.refresh_active_battle_snapshot = MagicMock()

    await bw.run_cycle(force_manual=True)
    assert all(k[0] != acc_id for k in _MELEE_COOLDOWN_BY_ACCOUNT)
    clear_melee_cooldowns_for_account(999)


@pytest.mark.asyncio
async def test_action_boss_hit_returns_409_when_cycle_lock_busy(monkeypatch):
    from core.runtime_registry import runtime_registry
    from web.routers import bosses as bosses_router

    acc_id = 92
    rt = runtime_registry.get_or_create(acc_id)
    bw = MagicMock()
    bw._cycle_lock = asyncio.Lock()
    rt.boss_worker = bw
    hit_mock = AsyncMock(return_value={"success": True})
    rt.boss_api = MagicMock(hit_boss=hit_mock)

    monkeypatch.setattr(bosses_router, "BOSS_ACTION_LOCK_TIMEOUT_SEC", 0.05)

    await bw._cycle_lock.acquire()
    try:
        with pytest.raises(HTTPException) as exc_info:
            await bosses_router.action_boss_hit({"weapon": "punchChest", "count": 1}, account_id=acc_id)
        assert exc_info.value.status_code == 409
        assert hit_mock.await_count == 0
    finally:
        bw._cycle_lock.release()


# ---------------------------------------------------------------------------
# 3. AUD-31-04: Сон PrisonWorker > 300с до PRISON_MAX_SLEEP_SEC
# ---------------------------------------------------------------------------
def test_prison_reschedule_allows_long_sleep_up_to_max():
    from core.scheduler import SchedulerController
    from workers.prison_worker import PRISON_MAX_SLEEP_SEC

    fake_scheduler = MagicMock()
    fake_job = MagicMock()
    fake_scheduler.get_job.return_value = fake_job

    ctrl = SchedulerController(scheduler=fake_scheduler, routine_worker=SimpleNamespace(account_id=5))
    ctrl.reschedule_prison_in(1800.0)
    assert fake_scheduler.modify_job.call_count == 1
    next_dt_1800 = fake_scheduler.modify_job.call_args.kwargs["next_run_time"]

    fake_scheduler.modify_job.reset_mock()
    ctrl.reschedule_prison_in(50000.0)
    next_dt_capped = fake_scheduler.modify_job.call_args.kwargs["next_run_time"]

    assert PRISON_MAX_SLEEP_SEC == 7200.0
    assert (next_dt_capped - next_dt_1800).total_seconds() > 5000.0


# ---------------------------------------------------------------------------
# 4. AUD-34-01, AUD-34-02, AUD-34-03: Изоляция кэша, рейдов и защита assets.py
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_flight_cache_invalidate_isolated_by_account():
    from web.deps import _SingleFlightCache

    cache = _SingleFlightCache()
    await cache.get_or_set("boss:1", 60.0, AsyncMock(return_value={"acc": 1}))
    await cache.get_or_set("profile:1", 60.0, AsyncMock(return_value={"acc": 1}))
    await cache.get_or_set("boss:2", 60.0, AsyncMock(return_value={"acc": 2}))
    await cache.get_or_set("profile:2", 60.0, AsyncMock(return_value={"acc": 2}))

    cache.invalidate("boss", "profile", account_id=1)

    assert "boss:1" not in cache._cache
    assert "profile:1" not in cache._cache
    assert "boss:2" in cache._cache
    assert "profile:2" in cache._cache


def test_raids_404_cooldown_isolated_per_account():
    from client.api.raids import (
        _DUNGEON_ENDPOINT_COOLDOWNS,
        _handle_dungeon_endpoint_error,
        _is_dungeon_endpoint_on_cooldown,
    )

    _DUNGEON_ENDPOINT_COOLDOWNS.clear()
    api1 = SimpleNamespace(http=SimpleNamespace(auth_provider=SimpleNamespace(account_id=1)))
    api2 = SimpleNamespace(http=SimpleNamespace(auth_provider=SimpleNamespace(account_id=2)))

    resp_404 = httpx.Response(404, request=httpx.Request("GET", "https://example.com/api/dungeon"))
    exc = httpx.HTTPStatusError("Not Found", request=resp_404.request, response=resp_404)
    _handle_dungeon_endpoint_error(api1, "dungeon_state", exc)

    assert _is_dungeon_endpoint_on_cooldown(api1, "dungeon_state") is True
    assert _is_dungeon_endpoint_on_cooldown(api2, "dungeon_state") is False
    _DUNGEON_ENDPOINT_COOLDOWNS.clear()


def test_assets_client_disables_redirects_and_rejects_unsafe_paths():
    from web.routers.assets import _get_asset_client, _validate_safe_asset_path, close_asset_client

    client = _get_asset_client()
    assert client.follow_redirects is False

    assert _validate_safe_asset_path("assets/icons/rubles.webp") == "assets/icons/rubles.webp"
    for bad in ("../etc/passwd", "icons/a?x=1", "icons/a#frag", "http://evil.com/a.png", "icons\\a.png"):
        with pytest.raises(HTTPException) as exc_info:
            _validate_safe_asset_path(bad)
        assert exc_info.value.status_code == 400

    asyncio.run(close_asset_client())


# ---------------------------------------------------------------------------
# 5. AUD-32-01: HTTP/2 LocalProtocolError recovery в AuthProvider
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_auth_provider_recovers_from_h2_local_protocol_error(monkeypatch):
    from client.auth_provider import AuthProvider

    clients_created = []

    class FakeClient:
        def __init__(self, idx: int):
            self.idx = idx
            self.is_closed = False

        async def post(self, path: str, json=None, headers=None):
            if self.idx == 1:
                raise httpx.LocalProtocolError(
                    "Invalid input ConnectionInputs.RECV_PING in state ConnectionState.CLOSED"
                )
            return httpx.Response(
                200,
                json={"accessToken": "fresh_tok_2", "refreshToken": "fresh_ref_2", "accessExp": int(time.time()) + 3600},
                request=httpx.Request("POST", f"https://example.com{path}"),
            )

        async def aclose(self):
            self.is_closed = True

    provider = AuthProvider(account_id=55, db_engine=object())

    async def _fake_get_client():
        if provider._http_client is None or provider._http_client.is_closed:
            c = FakeClient(len(clients_created) + 1)
            clients_created.append(c)
            provider._http_client = c
        return provider._http_client

    async def _fake_sleep(_):
        return None

    provider._get_client = _fake_get_client
    provider._save_session = AsyncMock(return_value=None)
    monkeypatch.setattr("client.auth_provider.asyncio.sleep", _fake_sleep)

    resp = await provider._post_with_h2_recovery("/api/auth/refresh", json={"refresh": "r1"}, headers={})
    assert resp.status_code == 200
    assert resp.json()["accessToken"] == "fresh_tok_2"
    assert len(clients_created) == 2
    assert clients_created[0].is_closed is True
