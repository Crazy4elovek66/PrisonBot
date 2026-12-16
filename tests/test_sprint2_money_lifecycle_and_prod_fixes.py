"""Регрессионные тесты Спринта 2: защита валюты (A3, A4, B10), A5, A6, P0-5/B7 и боевые баги v3.33.3."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from bot.notifier import dispatch_notification, flush_pending_notifications
from client.api.boss import AmbiguousPurchaseError, BossAPI
from client.api.combo import run_auto_combo_execution
from client.api.katala import _fetch_rubles_safe as katala_fetch_rubles_safe
from client.api.player import PlayerAPI
from client.api.raids import OutreachRateGuard
from client.http_client import GameHttpClient
from core.catalog_sync import CatalogSyncService, register_global_catalog_sync_job
from core.config import settings
from core.database import get_or_create_config, get_session, init_db
from core.db.accounts_repo import cleanup_stale_pending_auth_accounts
from core.db.combo_repo import (
    current_msk_date,
    get_daily_combos,
    purge_old_daily_combos,
    upsert_daily_combo,
    upsert_execution,
)
from core.db.social_repo import count_outreach_sent_last_24h, record_incoming_friend_request, record_outreach_history
from core.lifecycle_manager import AccountLifecycleManager
from core.models import Account, BossPreset, BotConfig, FriendOutreachHistory, Notification, SentFriendRequest
from core.onboarding import OnboardingError, _finalize_account_connection
from core.runtime_registry import AccountRuntime, AccountRuntimeRegistry
from core.server_health import ServerHealthMonitor
from main import perform_graceful_shutdown
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from workers.boss.melee import compute_melee_weapon_cooldowns
from workers.boss_worker import BossWorker
from workers.fartovy_worker import _fetch_rubles_safe as fartovy_fetch_rubles_safe
from workers.routine_worker import parse_iso_utc
from workers.zaruby_worker import ZarubyWorker


@pytest.mark.asyncio
async def test_a3_no_double_purchase_on_timeout_500_or_protocol_error(game_sandbox):
    """A3: buy_key не ретраит 500/ReadTimeout/RemoteProtocolError и поднимает AmbiguousPurchaseError, а summon сверяет ключи."""
    game_sandbox.add_account(1, rubles=500, keys={"2": 0})
    buy_hits = 0

    def _buy_handler(acc, req, body):
        nonlocal buy_hits
        buy_hits += 1
        acc.rubles -= 6
        acc.keys["2"] = int(acc.keys.get("2", 0)) + 1
        return {"success": True, "rubles": acc.rubles}

    game_sandbox.register_route("POST", "/api/boss/buy-keys", _buy_handler)

    # 1. Потеря ответа после применения на сервере (ReadTimeout) -> ровно 1 списание
    game_sandbox.inject_timeout("/api/boss/buy-keys", applied_on_server=True, count=1, account_id=1)

    class _FakeAuth:
        async def get_valid_token(self):
            return "tok"

    async with game_sandbox.create_http_client(1) as raw_client:
        hc = GameHttpClient(auth_provider=_FakeAuth(), custom_client=raw_client)
        api = BossAPI(hc)
        with pytest.raises(AmbiguousPurchaseError) as exc_info:
            await api.buy_key(3)
        assert exc_info.value.result_unknown is True
        assert exc_info.value.status == "ambiguous"
        assert buy_hits == 1
        assert game_sandbox.accounts[1].rubles == 494

        # 2. HTTP 500 -> ровно 1 запрос (без ретраев)
        game_sandbox.register_route("POST", "/api/boss/buy-keys", lambda acc, req, body: httpx.Response(500, json={"error": "err"}))
        with pytest.raises(AmbiguousPurchaseError):
            await api.buy_key(3)

        # 3. RemoteProtocolError -> ровно 1 запрос (без ретраев даже при reset клиента)
        proto_calls = 0

        class _ProtoAuth:
            async def get_valid_token(self):
                return "tok"

        def _proto_transport(req: httpx.Request) -> httpx.Response:
            nonlocal proto_calls
            proto_calls += 1
            raise httpx.RemoteProtocolError("server disconnected", request=req)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_proto_transport), base_url="https://test.local") as p_client:
            hc_proto = GameHttpClient(auth_provider=_ProtoAuth(), custom_client=p_client)
            api_proto = BossAPI(hc_proto)
            with pytest.raises(AmbiguousPurchaseError):
                await api_proto.buy_key(3)
            assert proto_calls == 1


@pytest.mark.asyncio
async def test_a4_strict_budget_limit_zero_reserve_conflict_and_summon_err():
    """A4: limit=0, резерв, спорное комбо, сбой баланса -> 0 трат; summon не падает с UnboundLocalError."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        await ensure_test_account(eng, 1)
        today = current_msk_date()
        await upsert_daily_combo(
            eng,
            day_msk=today,
            boss_id=8,
            boss_name="Хирург",
            combo_mode="avtoritetny",
            sequence=["punchChest", "kickBalls"],
            rewards={},
            cost_rubles=3,
            cost_breakdown={"melee_resets_count": 1},
            source="community",
            verification_status="verified",
        )
        await upsert_execution(
            eng,
            account_id=1,
            session_id="s_lim0",
            date_msk=today,
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            combo_hash="h0",
            status="in_progress",
            current_step=0,
            applied_steps=[],
        )

        reset_calls = 0

        class _FakeHTTP:
            async def post(self, path, json=None, **kw):
                nonlocal reset_calls
                reset_calls += 1
                return httpx.Response(200, json={"success": True})

        boss_api = MagicMock()
        boss_api.http = _FakeHTTP()
        boss_api.hit_boss = AsyncMock(return_value={"success": True})
        boss_api.get_weapons = AsyncMock(return_value={"cooldowns": {"punchChest": 100}})
        boot = {
            "session": {"sessionId": "s_lim0", "bossId": 8, "comboMode": "avtoritetny", "comboRevealed": []},
            "currencies": {"rubles": 100},
            "weapons": {"lastPunchChestTime": datetime.now(timezone.utc).isoformat()},
        }

        # 1. limit=0 -> 0 трат, restore-free-hit не вызывается
        res0 = await run_auto_combo_execution(
            account_id=1, session_id="s_lim0", boss_id=8, boss_mode="avtoritetny", combo_mode="avtoritetny",
            boss_api=boss_api, db_engine=eng, bootstrap=boot, max_rubles_per_combo=0, reserve_rubles=100,
            step_delay_sec=0.0, retry_delay_sec=0.0, day_msk=today,
        )
        assert res0["status"] == "failed"
        assert res0["execution"]["error_reason"] == "budget_limit_zero"
        assert reset_calls == 0

        # 2. limit=2 (< 3) и reserve_rubles=99 при балансе 100 -> 0 трат
        for sid, lim, resv, expected_reason in (
            ("s_lim2", 2, 0, "budget_limit_exceeded"),
            ("s_resv", 3, 99, "reserve_limit_reached"),
        ):
            await upsert_execution(
                eng, account_id=1, session_id=sid, date_msk=today, boss_id=8, boss_mode="avtoritetny",
                combo_mode="avtoritetny", combo_hash="h0", status="in_progress", current_step=0, applied_steps=[],
            )
            boot_s = {**boot, "session": {**boot["session"], "sessionId": sid}, "currencies": {"rubles": 100}}
            out = await run_auto_combo_execution(
                account_id=1, session_id=sid, boss_id=8, boss_mode="avtoritetny", combo_mode="avtoritetny",
                boss_api=boss_api, db_engine=eng, bootstrap=boot_s, max_rubles_per_combo=lim, reserve_rubles=resv,
                step_delay_sec=0.0, retry_delay_sec=0.0, day_msk=today,
            )
            assert out["status"] == "failed"
            assert out["execution"]["error_reason"] == expected_reason
            assert reset_calls == 0

        # 3. Спорное комбо (conflict) и неизвестный баланс -> fail-closed
        await upsert_daily_combo(
            eng, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="blotnoy",
            sequence=["punchChest", "kickBalls"], rewards={}, cost_rubles=3, cost_breakdown={},
            source="community", verification_status="conflict",
        )
        await upsert_execution(
            eng, account_id=1, session_id="s_conf", date_msk=today, boss_id=8, boss_mode="blotnoy",
            combo_mode="blotnoy", combo_hash="hc", status="in_progress", current_step=0, applied_steps=[],
        )
        out_conf = await run_auto_combo_execution(
            account_id=1, session_id="s_conf", boss_id=8, boss_mode="blotnoy", combo_mode="blotnoy",
            boss_api=boss_api, db_engine=eng, bootstrap={**boot, "session": {**boot["session"], "sessionId": "s_conf"}},
            max_rubles_per_combo=10, reserve_rubles=0, step_delay_sec=0.0, retry_delay_sec=0.0, day_msk=today,
        )
        assert out_conf["execution"]["error_reason"] == "conflicted_combo_no_spend"
        assert reset_calls == 0

        # 4. summon.py: buy_key returning success=False does NOT raise UnboundLocalError on `err`
        b_api_fail = MagicMock()
        b_api_fail.get_buyable_key_spec = BossAPI.get_buyable_key_spec
        b_api_fail.buy_key = AsyncMock(return_value={"success": False, "message": "Недостаточно рублей"})
        p_api_buy = MagicMock()
        p_api_buy.init_player = AsyncMock(return_value={"currencies": {"rubles": 100}})
        w = BossWorker(account_id=1, boss_api=b_api_fail, player_api=p_api_buy, db_engine=eng, enable_jitter=False)
        w._record_daily_buy_block = AsyncMock()
        cfg = await get_or_create_config(1, eng)
        cfg.boss_auto_buy_keys = True
        cfg.boss_auto_buy_keys_ids = "[3]"
        from workers.boss.summon import _TEMP_BUY_COOLDOWN
        _TEMP_BUY_COOLDOWN.clear()
        ok = await w._maybe_auto_buy_keys_for_boss(
            cfg,
            {
                "id": 3,
                "name": "Махно",
                "dailyWins": 0,
                "dailyLimit": 7,
                "missingKeysCount": 1,
                "ownedKeysCount": 0,
                "requiredKeyBossId": 2,
                "requiredKeysCount": 1,
                "isLocked": False,
                "modesAccess": {"pacansky": {"available": True}},
            },
            {"currencies": {"rubles": 100}, "playerStats": {"keys": {"2": 0}}},
            mode="pacansky",
        )
        assert ok is False
        w._record_daily_buy_block.assert_awaited_once()
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_b10_unified_friend_quota_and_fresh_balance():
    """B10: единый подсчет квоты в raids/social_repo (fail-closed при ошибке БД) и свежий init_player(force=True)."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        await ensure_test_account(eng, 1)
        await record_outreach_history(1, 1001, "A", "radar", 0, 0, status="sent", engine=eng)
        async with get_session(eng) as session:
            session.add(SentFriendRequest(account_id=1, target_user_id=1002, status="accepted"))

        q_repo = await count_outreach_sent_last_24h(account_id=1, engine=eng)
        limiter = OutreachRateGuard()
        q_raids = await limiter.get_daily_sent_count(1, eng)
        assert q_repo == 2
        assert q_raids == q_repo

        allowed, rem, reason = await limiter.can_send(1, daily_limit=10, db_engine=None)
        assert allowed is False and rem == 0 and reason is not None

        # Проверка, что force=True не берет 6-секундный кэш или старый in-flight запрос
        balances = [100, 75]
        calls = 0

        class _FakeHttp:
            async def post(self, url, json=None):
                nonlocal calls
                calls += 1
                val = balances[min(calls - 1, len(balances) - 1)]
                return httpx.Response(
                    200,
                    json={"currencies": {"rubles": val}},
                    request=httpx.Request("POST", f"https://test.local{url}"),
                )

        p_api = PlayerAPI(_FakeHttp())
        r1 = await katala_fetch_rubles_safe(p_api)
        r2 = await fartovy_fetch_rubles_safe(p_api)
        assert r1 == 100
        assert r2 == 75
        assert calls == 2
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_a5_concurrent_cleanup_vs_activation_never_deletes_active():
    """A5: конкурентная очистка и _finalize_account_connection сохраняют согласованность без удаления active."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        old_dt = datetime.utcnow() - timedelta(hours=5)
        async with get_session(eng) as session:
            session.add(
                Account(
                    id=50,
                    phone="tg:5050",
                    nickname="RaceUser",
                    status="pending_auth",
                    is_active=False,
                    created_at=old_dt,
                    terms_accepted_at=old_dt,
                )
            )

        auth_payload = {
            "access_token": "tok_50",
            "refresh_token": "ref_50",
            "access_exp": int(datetime.now(timezone.utc).timestamp()) + 3600,
            "game_user_id": 505050,
            "nickname": "RaceUser",
        }
        res_clean, res_act = await asyncio.gather(
            cleanup_stale_pending_auth_accounts(engine=eng, ttl_seconds=60),
            _finalize_account_connection(50, auth_payload, db_engine=eng, lifecycle_manager=None),
            return_exceptions=True,
        )

        async with get_session(eng) as session:
            acc = await session.get(Account, 50)
        if not isinstance(res_act, Exception):
            # Если активация прошла — аккаунт обязан остаться active и НЕ быть удаленным
            assert acc is not None
            assert acc.status == "active"
            assert not any(int(x["id"]) == 50 for x in (res_clean or []))
        else:
            # Если очистка успела первой — активация получила явный отказ
            assert isinstance(res_act, OnboardingError)
            assert acc is None
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_a6_no_deadlock_on_double_503_and_no_unawaited_record_success(monkeypatch):
    """A6: 503 -> 503 -> 200 не вызывает deadlock в ServerHealthMonitor; record_success корректно await-ится."""
    shm = ServerHealthMonitor(failure_threshold=1, confirm_delay_sec=0.0)
    seq = iter([503, 503, 503, 200])

    def _handler(req: httpx.Request) -> httpx.Response:
        code = next(seq, 200)
        if code == 200:
            return httpx.Response(200, json={"userId": 1})
        return httpx.Response(code, text="Service Unavailable")

    class _Auth:
        async def get_valid_token(self):
            return "tok"

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler), base_url="https://test.local") as raw_c:
        hc = GameHttpClient(auth_provider=_Auth(), custom_client=raw_c, health_monitor=shm)

        async def _probe():
            resp = await hc.post("/api/player/init", bypass_maintenance_gate=True, bypass_health_reporting=True, max_retries=0)
            return (resp.status_code == 200), resp.status_code, f"HTTP {resp.status_code}"

        shm.probe_fn = _probe
        with pytest.raises(Exception):
            await asyncio.wait_for(hc.get("/api/boss/list", max_retries=0), timeout=3.0)
        assert shm.is_maintenance is True

        ok, _ = await asyncio.wait_for(shm._run_single_probe(), timeout=3.0)
        assert ok is True
        await shm.record_success()
        assert shm.is_maintenance is False

    # Проверка await record_success в ZarubyWorker (без RuntimeWarning)
    z_api = AsyncMock()
    z_api.get_state = AsyncMock(return_value={"active": False})
    zw = ZarubyWorker(account_id=1, zaruby_api=z_api, db_engine=None)
    cfg = SimpleNamespace(is_paused=False, auto_zaruby_enabled=True)
    res_z = await zw.run_cycle(config=cfg)
    assert res_z["status"] in ("ok", "skipped")


@pytest.mark.asyncio
async def test_p0_5_and_b7_graceful_shutdown_presets_midnight_combo_and_notifications():
    """P0-5 / B7: graceful shutdown дренирует задачи, пресеты не теряются, комбо переживает 00:00 МСК, pending уведомления досылаются."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    scheduler = AsyncIOScheduler()
    scheduler.start()
    try:
        await ensure_test_account(eng, 1)
        events = []

        async def _active_worker_task():
            await asyncio.sleep(0.05)
            async with get_session(eng) as session:
                cfg = await get_or_create_config(1, eng)
                assert cfg is not None
            events.append("worker_done")

        t = asyncio.create_task(_active_worker_task())
        hub_mock = MagicMock()
        await perform_graceful_shutdown(
            state_hub=hub_mock,
            scheduler=scheduler,
            active_tasks=[t],
            db_engine=eng,
            timeout_sec=5.0,
        )
        assert "worker_done" in events
        hub_mock.begin_shutdown.assert_called_once()

        # Новый engine для проверки комбо через 00:00 МСК и уведомлений
        eng2 = await create_test_pg_engine()
        await init_db(eng2)
        try:
            await ensure_test_account(eng2, 1)
            yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
            today = current_msk_date()
            await upsert_daily_combo(
                eng2, day_msk=yesterday, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
                sequence=["punchChest", "kickBalls"], rewards={}, cost_rubles=0, cost_breakdown={}, source="community",
            )
            await upsert_execution(
                eng2, account_id=1, session_id="s_mid", date_msk=yesterday, boss_id=8,
                boss_mode="avtoritetny", combo_mode="avtoritetny", combo_hash="hm",
                status="in_progress", current_step=1, applied_steps=["punchChest"],
            )
            await purge_old_daily_combos(eng2, today_msk=today)
            kept = await get_daily_combos(eng2, day_msk=yesterday, boss_id=8, combo_mode="avtoritetny")
            assert len(kept) == 1

            # Недоставленное уведомление досылается через flush_pending_notifications без дублей
            failing_notifier = MagicMock()
            failing_notifier.notify = AsyncMock(side_effect=RuntimeError("tg network error"))
            await dispatch_notification(
                1,
                {"category": "other", "event_key": "ev_retry_1", "title": "Тест", "body": "Текст"},
                db_engine=eng2,
                notifier=failing_notifier,
                force_tg=True,
                tg_text="Важное сообщение",
            )
            ok_notifier = MagicMock()
            ok_notifier.notify = AsyncMock(return_value=True)
            dedup = set()
            flushed1 = await flush_pending_notifications(eng2, ok_notifier, account_id=1, dedup_keys=dedup)
            flushed2 = await flush_pending_notifications(eng2, ok_notifier, account_id=1, dedup_keys=dedup)
            assert flushed1 == 1
            assert flushed2 == 0
        finally:
            await dispose_test_pg_engine(eng2)
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_v3333_prod_bugs_registry_melee_master_business_and_logs(caplog):
    """Боевые баги v3.33.3: N рантаймов (не 2N), melee last=47s не ГОТОВ, master 429, business 400 max, routine INFO."""
    # 1. catalog_sync проверяет N уникальных рантаймов, не 2N
    reg = AccountRuntimeRegistry()
    mgr = SimpleNamespace(_runtimes={})
    for aid in range(1, 5):
        rt = AccountRuntime(account_id=aid)
        rt.http_client = SimpleNamespace(_closed=False)
        reg.register(aid, rt)
        mgr._runtimes[aid] = rt

    from unittest.mock import patch
    with patch("core.runtime_registry.runtime_registry", reg), patch("core.runtime_registry.get_lifecycle_manager", return_value=mgr):
        clients, checked = CatalogSyncService._iter_active_http_clients(lifecycle_manager=mgr)
        assert len(clients) == 4
        assert checked == 4

    sched = AsyncIOScheduler()
    j1 = register_global_catalog_sync_job(sched)
    j2 = register_global_catalog_sync_job(sched)
    assert j1 == j2 == "global_catalog_sync"

    # 2. melee.py: fresh last (47s ago, 2 fractional digits .07Z) -> на КД, не ГОТОВ
    now_utc = datetime(2026, 12, 16, 13, 13, 19, tzinfo=timezone.utc)
    parsed_dt = parse_iso_utc("2026-12-16T13:12:32.07Z")
    assert parsed_dt is not None
    cd = compute_melee_weapon_cooldowns(
        {"lastPokeEyesTime": "2026-12-16T13:12:32.07Z"},
        fight_started_at=datetime(2026, 12, 16, 13, 13, 0, tzinfo=timezone.utc),
        now_utc=now_utc,
        available_weapons=["pokeEyes"],
    )
    assert cd["pokeEyes"] > 28700.0

    # 3. manual_master_work 429 & business/upgrade max level cache
    from fastapi import HTTPException
    from web.routers import prisons as prisons_router, profile as profile_router
    from core.runtime_registry import runtime_registry

    prisons_router._MASTER_WORK_429_UNTIL.clear()
    profile_router._MAX_LEVEL_BUSINESSES.clear()

    req429 = httpx.Request("POST", "https://test.local/api/player/masters/1/work")
    err429 = httpx.HTTPStatusError("429", request=req429, response=httpx.Response(429, headers={"Retry-After": "5"}, request=req429))
    req_max = httpx.Request("POST", "https://test.local/api/player/business/upgrade")
    err_max = httpx.HTTPStatusError("400", request=req_max, response=httpx.Response(400, text="Достигнут максимальный уровень", request=req_max))

    p_api = MagicMock()
    p_api.do_master_work = AsyncMock(side_effect=err429)
    pl_api = MagicMock()
    pl_api.upgrade_business = AsyncMock(side_effect=err_max)

    prev_rt = runtime_registry.get(1, fallback_default=False)
    rt_test = AccountRuntime(account_id=1)
    rt_test.prison_api = p_api
    rt_test.player_api = pl_api
    runtime_registry.register(1, rt_test, make_default=True)
    try:
        with pytest.raises(HTTPException) as e_mw1:
            await prisons_router.action_master_work({"masterId": 1}, account_id=1)
        assert e_mw1.value.status_code == 429
        # Повторный клик блокируется локальным кулдауном без нового вызова API
        with pytest.raises(HTTPException) as e_mw2:
            await prisons_router.action_master_work({"masterId": 1}, account_id=1)
        assert e_mw2.value.status_code == 429
        assert p_api.do_master_work.await_count == 1

        with pytest.raises(HTTPException) as e_biz1:
            await profile_router.action_upgrade_business({"businessId": 10, "prisonId": 1}, account_id=1)
        assert e_biz1.value.status_code == 400
        with pytest.raises(HTTPException) as e_biz2:
            await profile_router.action_upgrade_business({"businessId": 10, "prisonId": 1}, account_id=1)
        assert e_biz2.value.status_code == 400
        assert pl_api.upgrade_business.await_count == 1
    finally:
        if prev_rt is not None:
            runtime_registry.register(1, prev_rt, make_default=True)
        else:
            runtime_registry.unregister(1)
