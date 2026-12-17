"""Тесты Спринта 2: ProxyTransportCoordinator, 429 Retry-After, ServerHealthMonitor, StateHub, bounded-кэши и admin_snapshot."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest


# ---------------------------------------------------------------------------
# 1. Per-IP Rate Limiter, 429 Retry-After и изоляция сессий
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_proxy_coordinator_shares_429_and_isolates_sessions():
    from client.http_client import GameHttpClient
    from client.proxy_coordinator import close_all_proxy_coordinators, get_proxy_coordinator

    await close_all_proxy_coordinators()
    proxy_a = "http://user1:pass1@10.0.0.1:8080"
    proxy_b = "http://user2:pass2@10.0.0.2:8080"

    ap1 = SimpleNamespace(account_id=101, get_valid_token=AsyncMock(return_value="tok_acc1"), aclose=AsyncMock())
    ap2 = SimpleNamespace(account_id=102, get_valid_token=AsyncMock(return_value="tok_acc2"), aclose=AsyncMock())
    ap3 = SimpleNamespace(account_id=103, get_valid_token=AsyncMock(return_value="tok_acc3"), aclose=AsyncMock())

    hc1 = GameHttpClient(auth_provider=ap1, proxy_url=proxy_a, enable_rate_limiter=False)
    hc2 = GameHttpClient(auth_provider=ap2, proxy_url=proxy_a, enable_rate_limiter=False)
    hc3 = GameHttpClient(auth_provider=ap3, proxy_url=proxy_b, enable_rate_limiter=False)

    try:
        assert hc1.proxy_coordinator is hc2.proxy_coordinator
        assert hc1.proxy_coordinator is not hc3.proxy_coordinator

        c1 = await hc1._get_client()
        c2 = await hc2._get_client()
        assert c1 is not c2
        assert c1.cookies is not c2.cookies

        # Закрытие клиента 1 не ломает общий транспорт для клиента 2
        await hc1.aclose()
        assert get_proxy_coordinator(proxy_a)._transport is not None

        # 429 на proxy_a ставит cooldown для обоих аккаунтов на proxy_a, но не для proxy_b
        wait_sec = hc1.proxy_coordinator.record_429("12", endpoint_group="boss")
        assert wait_sec == 12.0
        assert hc2.proxy_coordinator.cooldown_until_ts > time.time() + 5.0
        assert hc3.proxy_coordinator.cooldown_until_ts == 0.0
    finally:
        await hc2.aclose()
        await hc3.aclose()
        await close_all_proxy_coordinators()


# ---------------------------------------------------------------------------
# 2. Изоляция ServerHealthMonitor по (proxy_key, endpoint_group)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_server_health_monitor_isolated_by_proxy_and_endpoint_group():
    from core.server_health import ServerHealthMonitor

    mon = ServerHealthMonitor(failure_threshold=2, failure_window_sec=30.0)
    for _ in range(2):
        await mon.record_failure(status_code=500, proxy_key="proxy_a", endpoint_group="raids")

    assert mon.is_maintenance is False
    assert mon.is_scope_degraded("proxy_a", "raids") is True
    assert mon.is_scope_degraded("proxy_b", "raids") is False
    assert mon.is_scope_degraded("proxy_a", "boss") is False

    await mon.record_success(proxy_key="proxy_a", endpoint_group="raids")
    assert mon.is_scope_degraded("proxy_a", "raids") is False


# ---------------------------------------------------------------------------
# 3. Единый StateHub (single-flight) и on-demand live_t1..t3
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_state_hub_single_flight_player_state_and_ondemand_live_tiers():
    from core.scheduler import SchedulerController
    from core.state_hub import LiveStateHub

    hub = LiveStateHub()
    acc_id = 301
    calls = {"count": 0}

    async def _slow_fetch():
        calls["count"] += 1
        await asyncio.sleep(0.03)
        return {"currencies": {"rubles": 42}, "energy": 88}

    results = await asyncio.gather(
        hub.get_fresh_player_state(acc_id, max_age_sec=10.0, fetcher=_slow_fetch, source="fartovy"),
        hub.get_fresh_player_state(acc_id, max_age_sec=10.0, fetcher=_slow_fetch, source="prison"),
        hub.get_fresh_player_state(acc_id, max_age_sec=10.0, fetcher=_slow_fetch, source="combo"),
        hub.get_fresh_player_state(acc_id, max_age_sec=10.0, fetcher=_slow_fetch, source="boss"),
    )
    assert calls["count"] == 1
    assert all(r == {"currencies": {"rubles": 42}, "energy": 88} for r in results)

    # On-demand live_t1..t3: 0 подписчиков -> 0 фоновых обновлений
    rw = SimpleNamespace(account_id=acc_id)
    ctrl = SchedulerController(scheduler=MagicMock(), routine_worker=rw, state_hub=hub)
    ctrl.refresh_slice = AsyncMock(return_value=None)
    ctrl.refresh_tier2 = AsyncMock(return_value=None)

    await ctrl.refresh_tier1_periodic()
    await ctrl.refresh_tier2_periodic()
    await ctrl.refresh_tier3_periodic()
    assert ctrl.refresh_slice.await_count == 0
    assert ctrl.refresh_tier2.await_count == 0

    # Подключение подписчика пробуждает событие и разрешает live_t1..t3
    ev = hub.get_subscriber_event(acc_id)
    assert ev.is_set() is False
    q = hub.subscribe(acc_id)
    assert ev.is_set() is True
    await ctrl.refresh_tier1_periodic()
    assert ctrl.refresh_slice.await_count == 4
    hub.unsubscribe(acc_id, q)
    assert ev.is_set() is False


# ---------------------------------------------------------------------------
# 4. Bounded-кэши, cleanup_account_runtime и скорость admin_snapshot
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_bounded_collections_cleanup_runtime_and_fast_snapshot(monkeypatch):
    from client.api.raids import _DUNGEON_ENDPOINT_COOLDOWNS
    from core.admin_snapshot import analyze_24h_logs_streaming, build_admin_diagnostic_snapshot_md
    from core.runtime_registry import (
        AccountRuntime,
        _FALLBACK_CURRENCY_LOCKS,
        cleanup_account_runtime,
        get_account_currency_lock,
        runtime_registry,
    )
    from core.state_hub import state_hub
    from web.deps import _ping_probe_locks, get_ping_probe_lock
    from workers.boss.melee import _MELEE_COOLDOWN_BY_ACCOUNT
    from workers.boss_worker import _BoundedKeySet, _BoundedSessionDict

    bset = _BoundedKeySet(maxsize=32)
    bdict = _BoundedSessionDict(maxsize=32)
    for i in range(1000):
        bset.add(f"k_{i}")
        bdict[f"s_{i}"] = float(i)
    assert len(bset) <= 32
    assert len(bdict) <= 32

    # cleanup_account_runtime удаляет только целевой аккаунт
    acc_del = 401
    acc_keep = 402
    rt_del = AccountRuntime(account_id=acc_del)
    rt_del.http_client = SimpleNamespace(aclose=AsyncMock())
    rt_del.auth_provider = SimpleNamespace(aclose=AsyncMock())
    rt_keep = AccountRuntime(account_id=acc_keep)
    runtime_registry.register(acc_del, rt_del)
    runtime_registry.register(acc_keep, rt_keep)

    get_account_currency_lock(acc_del)
    get_account_currency_lock(acc_keep)
    get_ping_probe_lock(acc_del)
    get_ping_probe_lock(acc_keep)
    state_hub.publish_player_state(acc_del, {"x": 1})
    state_hub.publish_player_state(acc_keep, {"x": 2})
    _MELEE_COOLDOWN_BY_ACCOUNT[(acc_del, "", "kneeear")] = time.time() + 100
    _MELEE_COOLDOWN_BY_ACCOUNT[(acc_keep, "", "kneeear")] = time.time() + 100
    _DUNGEON_ENDPOINT_COOLDOWNS[(acc_del, "guild_damage")] = time.monotonic() + 100
    _DUNGEON_ENDPOINT_COOLDOWNS[(acc_keep, "guild_damage")] = time.monotonic() + 100

    res = await cleanup_account_runtime(acc_del)
    assert res["closed_http"] is True
    assert res["closed_auth"] is True
    assert runtime_registry.get(acc_del, fallback_default=False) is None
    assert runtime_registry.get(acc_keep, fallback_default=False) is rt_keep
    assert acc_del not in _ping_probe_locks and acc_keep in _ping_probe_locks
    assert (acc_del, "", "kneeear") not in _MELEE_COOLDOWN_BY_ACCOUNT
    assert (acc_keep, "", "kneeear") in _MELEE_COOLDOWN_BY_ACCOUNT
    assert (acc_del, "guild_damage") not in _DUNGEON_ENDPOINT_COOLDOWNS
    assert (acc_keep, "guild_damage") in _DUNGEON_ENDPOINT_COOLDOWNS

    await cleanup_account_runtime(acc_keep)
    _FALLBACK_CURRENCY_LOCKS.pop(acc_del, None)
    _FALLBACK_CURRENCY_LOCKS.pop(acc_keep, None)

    # Быстрый скан логов с max_lines + деградация медленной секции без падения слепка
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    fast_rep = analyze_24h_logs_streaming(since, log_path=None, max_lines=500)
    assert "http_summary" in fast_rep

    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
    from core.database import init_db

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        from bot.handlers import bot_context
        monkeypatch.setattr(bot_context, "db_engine", eng)

        def _slow_log_scan(*args, **kwargs):
            time.sleep(0.3)
            return {"source": "ok", "total_lines": 0, "total_errors": 0, "unique_errors": [], "errors_by_hour": {}, "timeline": [], "raw_tail": []}

        monkeypatch.setattr("core.admin_snapshot.analyze_24h_logs_streaming", _slow_log_scan)
        monkeypatch.setattr("core.config.settings.SNAPSHOT_IO_TIMEOUT_SEC", 0.05)

        t0 = time.perf_counter()
        md = await build_admin_diagnostic_snapshot_md(engine=eng)
        elapsed = time.perf_counter() - t0
        assert elapsed < 2.0
        assert "Системные логи" in md
    finally:
        await dispose_test_pg_engine(eng)
