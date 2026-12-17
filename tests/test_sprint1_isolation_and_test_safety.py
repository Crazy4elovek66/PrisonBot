"""Регрессионные тесты Спринта 1: изоляция аккаунтов (A1, A2, B6), P0-3 auth и безопасность тестовой БД (T1)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import subprocess
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.base import STATE_RUNNING
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from core.config import settings
from core.database import get_session, init_db
from core.lifecycle_manager import AccountLifecycleManager
from core.models import Account, BotConfig
from core.module_registry import ModuleRegistry
from core.runtime_registry import AccountRuntime, AccountRuntimeRegistry
from core.scheduler import register_account_jobs
from core.state_hub import LiveStateHub
from tests._db_helpers import (
    assert_safe_test_db_url,
    cleanup_stale_test_schemas,
    create_test_pg_engine,
    dispose_test_pg_engine,
    ensure_test_account,
    get_test_db_url,
)


def _make_tg_init_data(bot_token: str, user_id: int, username: str = "tester") -> str:
    user_str = json.dumps({"id": user_id, "first_name": "Test", "username": username}, separators=(",", ":"))
    params = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF60uAAAAAN0XrS4",
        "user": user_str,
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    params["hash"] = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(params)


@pytest.mark.asyncio
async def test_t1_safe_db_guard_and_scoped_schema_cleanup():
    """T1: запрет очистки не-тестовой БД и удаление только схем текущего запуска."""
    with pytest.raises(RuntimeError):
        assert_safe_test_db_url("postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot")

    url = get_test_db_url()
    admin_eng = create_async_engine(url, poolclass=NullPool)
    foreign_schema = "t_foreign_keep_999"
    control_table = "public_control_keep_t1"
    own_eng = None
    try:
        async with admin_eng.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{foreign_schema}"'))
            await conn.execute(text(f'CREATE TABLE IF NOT EXISTS public."{control_table}" (id INT)'))

        own_eng = await create_test_pg_engine(isolated_schema=True)
        await init_db(own_eng)

        # Очистка текущего запуска удаляет только собственную схему own_eng, не трогая foreign_schema и public
        dropped = await cleanup_stale_test_schemas()
        assert dropped >= 1

        async with admin_eng.connect() as conn:
            sch_rows = (
                await conn.execute(text("SELECT schema_name FROM information_schema.schemata"))
            ).fetchall()
            schemas = {str(r[0]) for r in sch_rows}
            assert foreign_schema in schemas

            tbl_rows = (
                await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
            ).fetchall()
            public_tables = {str(r[0]) for r in tbl_rows}
            assert control_table in public_tables
    finally:
        if own_eng is not None:
            await own_eng.dispose()
        async with admin_eng.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{foreign_schema}" CASCADE'))
            await conn.execute(text(f'DROP TABLE IF EXISTS public."{control_table}" CASCADE'))
        await admin_eng.dispose()


@pytest.mark.asyncio
async def test_a1_per_account_pause_isolation_and_restart_persistence():
    """A1: пауза аккаунта A не останавливает общий APScheduler и аккаунт B, а статус паузы переживает рестарт."""
    engine = await create_test_pg_engine(isolated_schema=True)
    await init_db(engine)
    scheduler = AsyncIOScheduler()
    scheduler.start()
    try:
        await ensure_test_account(engine, 1)
        await ensure_test_account(engine, 2)
        async with get_session(engine) as session:
            session.add(BotConfig(account_id=1, is_paused=False))
            session.add(BotConfig(account_id=2, is_paused=False))

        reg = AccountRuntimeRegistry()
        hub = LiveStateHub()
        mgr = AccountLifecycleManager(db_engine=engine, scheduler=scheduler, registry=reg, state_hub=hub)

        async def _noop():
            return None

        scheduler.add_job(_noop, "interval", seconds=60, id="global_health_check", replace_existing=True)

        rt1 = AccountRuntime(account_id=1, db_engine=engine, scheduler=scheduler, state_hub=hub)
        rt2 = AccountRuntime(account_id=2, db_engine=engine, scheduler=scheduler, state_hub=hub)
        reg.register(1, rt1, make_default=True)
        reg.register(2, rt2)
        mgr._runtimes[1] = rt1
        mgr._runtimes[2] = rt2

        register_account_jobs(scheduler, account_id=1, controller=MagicMock(), stagger_sec=1)
        register_account_jobs(scheduler, account_id=2, controller=MagicMock(), stagger_sec=1)

        # Ставим на паузу только аккаунт 1
        rt1.pause()
        await mgr.pause_account(1)

        assert scheduler.state == STATE_RUNNING
        assert rt1.is_paused() is True
        assert rt2.is_paused() is False

        job_a = scheduler.get_job("acc_1_routine")
        job_b = scheduler.get_job("acc_2_routine")
        job_g = scheduler.get_job("global_health_check")
        assert job_a is not None and job_a.next_run_time is None
        assert job_b is not None and job_b.next_run_time is not None
        assert job_g is not None and job_g.next_run_time is not None

        # Сохраняем is_paused=True в БД и имитируем рестарт/перезагрузку аккаунта 1
        async with get_session(engine) as session:
            from sqlalchemy import select
            cfg1 = (await session.execute(select(BotConfig).where(BotConfig.account_id == 1))).scalar_one()
            cfg1.is_paused = True

        # Подменяем Account.session_data, чтобы _start_account_locked смог загрузить аккаунт 1
        async with get_session(engine) as session:
            from sqlalchemy import select
            from core.models import SessionData
            acc1 = (await session.execute(select(Account).where(Account.id == 1))).scalar_one()
            acc1.session_data = SessionData(account_id=1, access_token="tok1", refresh_token="ref1")

        restarted_rt1 = await mgr.reload_account(1)
        assert restarted_rt1 is not None
        assert restarted_rt1.is_paused() is True
        assert mgr._paused_accounts.get(1) is True
        assert scheduler.get_job("acc_1_routine").next_run_time is None
        assert scheduler.state == STATE_RUNNING
    finally:
        scheduler.shutdown(wait=False)
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_a2_collections_admin_run_module_registry_and_idor(monkeypatch):
    """A2: изоляция get_collections, run_admin_module_now, защита от двойного вызова TypeError и IDOR."""
    from fastapi import HTTPException
    from core.runtime_registry import runtime_registry
    from web.app import app
    from web.routers import system as system_router

    engine = await create_test_pg_engine(isolated_schema=True)
    await init_db(engine)
    try:
        await ensure_test_account(engine, 1)
        await ensure_test_account(engine, 2)

        hub = LiveStateHub()
        p_api_1 = MagicMock()
        p_api_1.get_collections = AsyncMock(return_value={
            "collections": [{"prisonid": 1, "collections": [{"id": 10, "name": "CollA", "items": []}]}],
            "playerProgress": {"data": {}},
        })
        p_api_1.init_player = AsyncMock(return_value={"stashes": []})
        p_api_1.get_stashgear_all = AsyncMock(return_value={})

        p_api_2 = MagicMock()
        p_api_2.get_collections = AsyncMock(return_value={
            "collections": [{"prisonid": 2, "collections": [{"id": 20, "name": "CollB", "items": []}]}],
            "playerProgress": {"data": {}},
        })
        p_api_2.init_player = AsyncMock(return_value={"stashes": []})
        p_api_2.get_stashgear_all = AsyncMock(return_value={})

        worker_2 = MagicMock()
        worker_2.account_id = 2
        worker_2.run_cycle = AsyncMock(return_value={"status": "ok"})

        rt1 = AccountRuntime(account_id=1, db_engine=engine, state_hub=hub)
        rt1.player_api = p_api_1
        rt2 = AccountRuntime(account_id=2, db_engine=engine, state_hub=hub)
        rt2.player_api = p_api_2
        rt2.routine_worker = worker_2
        rt2.module_registry = ModuleRegistry()

        prev_rt1 = runtime_registry.get(1, fallback_default=False)
        runtime_registry.register(1, rt1, make_default=True)
        runtime_registry.register(2, rt2)

        # 1. refresh_hub_slice("collections") для аккаунта 2 вызывает p_api_2, не p_api_1, и не возвращает raw
        res_col_2 = await system_router.refresh_hub_slice(account_id=2, slice_name="collections", force=True)
        assert res_col_2 is not None
        assert res_col_2["collections"][0]["name"] == "CollB"
        assert "raw" not in res_col_2
        p_api_2.get_collections.assert_awaited_once()
        p_api_1.get_collections.assert_not_called()

        # 2. run_admin_module_now вызывает воркер именно аккаунта 2 и падает с 404 для отсутствующего аккаунта 999
        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_admin_token_strong")
        monkeypatch.setattr("web.admin_routes._get_engine", lambda: engine)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_run = await client.post(
                "/api/v1/admin/modules/routine/run?account_id=2",
                headers={"X-Admin-Token": "test_admin_token_strong"},
            )
            assert r_run.status_code == 200
            for _ in range(30):
                if worker_2.run_cycle.await_count >= 1:
                    break
                await asyncio.sleep(0.05)
            worker_2.run_cycle.assert_awaited_once()

            r_missing = await client.post(
                "/api/v1/admin/modules/routine/run?account_id=999",
                headers={"X-Admin-Token": "test_admin_token_strong"},
            )
            assert r_missing.status_code == 404

            # 3. IDOR-проверка: пользователь аккаунта 1 не может читать данные аккаунта 2
            monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11")
            monkeypatch.setattr(settings, "ADMIN_TG_ID", 999999)
            async with get_session(engine) as session:
                from sqlalchemy import select
                acc1 = (await session.execute(select(Account).where(Account.id == 1))).scalar_one()
                acc1.owner_tg_id = 111111
            init_acc1 = _make_tg_init_data(settings.TG_BOT_TOKEN, 111111)
            r_idor = await client.get(
                "/api/v1/config?account_id=2",
                headers={"X-Telegram-Init-Data": init_acc1},
            )
            assert r_idor.status_code == 403

        # 4. ModuleRegistry: внутренний TypeError внутри воркера вызывается строго 1 раз
        calls = 0

        async def _broken_worker(force: bool = False):
            nonlocal calls
            calls += 1
            raise TypeError("internal type bug")

        mod_reg = ModuleRegistry()
        out = await mod_reg.run_managed("routine", _broken_worker, account_id=1, db_engine=engine, force=True)
        assert calls == 1
        assert out["status"] == "error"
    finally:
        runtime_registry.unregister(2)
        if prev_rt1 is not None:
            runtime_registry.register(1, prev_rt1, make_default=True)
        else:
            runtime_registry.unregister(1)
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_p0_3_no_fail_open_when_admin_tg_id_zero(monkeypatch):
    """P0-3: при ADMIN_TG_ID=0 и owner_tg_id=None незарегистрированный пользователь блокируется на защищенных роутах."""
    from web.app import app

    engine = await create_test_pg_engine(isolated_schema=True)
    await init_db(engine)
    try:
        await ensure_test_account(engine, 1)
        monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11")
        monkeypatch.setattr(settings, "ADMIN_TG_ID", 0)
        monkeypatch.setattr("bot.handlers.bot_context.db_engine", engine)

        init_stranger = _make_tg_init_data(settings.TG_BOT_TOKEN, 777888999, username="stranger")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_me = await client.get("/api/v1/account/me", headers={"X-Telegram-Init-Data": init_stranger})
            assert r_me.status_code == 200
            assert r_me.json()["registered"] is False

            r_onb = await client.get("/api/v1/onboarding/status", headers={"X-Telegram-Init-Data": init_stranger})
            assert r_onb.status_code == 200

            for protected in ("/api/v1/config", "/api/v1/live/profile", "/api/v1/live/boss"):
                r_prot = await client.get(protected, headers={"X-Telegram-Init-Data": init_stranger})
                assert r_prot.status_code in (401, 403), f"{protected} leaked with {r_prot.status_code}"
    finally:
        await dispose_test_pg_engine(engine)


def test_b6_per_account_cache_monotonic_versions_and_js_epoch():
    """B6: инвалидация кэша аккаунта 1 не сбрасывает версию аккаунта 2, версии монотонны, live_sse.js сбрасывает при смене epoch."""
    from core.runtime_registry import runtime_registry
    from web.deps import _flight_cache

    hub = LiveStateHub()
    rt1 = AccountRuntime(account_id=1, state_hub=hub)
    rt2 = AccountRuntime(account_id=2, state_hub=hub)
    prev_rt1 = runtime_registry.get(1, fallback_default=False)
    runtime_registry.register(1, rt1, make_default=True)
    runtime_registry.register(2, rt2)
    try:
        for idx in range(1, 9):
            hub.update_slice(2, "config", {"step": idx})
        assert hub.get_versions(2)["config"] == 8

        hub.update_slice(1, "config", {"step": 1})
        _flight_cache.invalidate("state", "config", account_id=1)

        # Срез и версия аккаунта 2 не пострадали
        assert hub.get_slice(2, "config") is not None
        assert hub.get_versions(2)["config"] == 8

        # Инвалидация самого аккаунта 2 + новое обновление -> версия 9, не 1
        _flight_cache.invalidate("state", "config", account_id=2)
        assert hub.get_slice(2, "config") is None
        _, entry_9 = hub.update_slice(2, "config", {"step": 9})
        assert entry_9.version == 9

        # Проверка JS-логики смены hub_epoch через node
        js_path = Path(__file__).resolve().parent.parent / "web" / "static" / "js" / "live_sse.js"
        js_src = js_path.read_text(encoding="utf-8")
        node_test = f"""
        const document = {{ hidden: false, addEventListener: () => {{}} }};
        const window = {{ addEventListener: () => {{}}, __prisonUnifiedTimerId: 1 }};
        const liveSlices = {{ versions: {{}}, data: {{}} }};
        let currentAccountId = 2;
        let botConfig = null;
        function updateConfigUI() {{}}
        function syncServerClock() {{}}
        {js_src.split('function tickAllTimers()')[0]}
        liveSyncClient.handleRealtimeEvent('slice_update', {{ hub_epoch: 'ep1', slice: 'config', version: 8, data: {{ v: 8 }} }});
        liveSyncClient.handleRealtimeEvent('slice_update', {{ hub_epoch: 'ep1', slice: 'config', version: 5, data: {{ v: 5 }} }});
        const vAfterStale = liveSlices.data.config.v;
        liveSyncClient.handleRealtimeEvent('snapshot', {{ hub_epoch: 'ep2', versions: {{ config: 1 }}, slices: {{ config: {{ v: 100 }} }} }});
        console.log(JSON.stringify({{ vAfterStale, vAfterEpoch: liveSlices.data.config.v, verAfterEpoch: liveSlices.versions.config }}));
        """
        out = subprocess.check_output(["node"], input=node_test, text=True).strip()
        parsed = json.loads(out)
        assert parsed == {"vAfterStale": 8, "vAfterEpoch": 100, "verAfterEpoch": 1}
    finally:
        runtime_registry.unregister(2)
        if prev_rt1 is not None:
            runtime_registry.register(1, prev_rt1, make_default=True)
        else:
            runtime_registry.unregister(1)
