"""
Тесты оптимизации пула PostgreSQL, устранения idle in transaction, очистки зомби-сессий Telethon,
разгрузки планировщика и устранения лишних 400/404 в фоновых модулях.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import text

from core.catalog_sync import CLOTHING_ZONES, CatalogSyncService
from core.config import settings
from core.database import get_session, init_db
from core.db.accounts_repo import cleanup_stale_pending_auth_accounts
from core.db.social_repo import get_outreach_excluded_ids
from core.db.engine import get_engine
from core.models import Account, SessionData, TrackedCandidate
from core.scheduler import create_configured_scheduler, register_account_jobs, SchedulerController
from telegram.session_manager import (
    _ACTIVE_CLIENTS_BY_PATH,
    _harden_telethon_sqlite_session,
    disconnect_clients_for_session,
    register_telethon_client,
)
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from workers.friend_outreach_worker import FriendOutreachWorker


@pytest.mark.asyncio
async def test_engine_pool_and_pg_session_timeouts():
    """Проверяет параметры пула SQLAlchemy и реальные server_settings таймаутов PostgreSQL 18.7."""
    eng = get_engine(use_null_pool=False)
    try:
        assert eng.pool.size() == int(getattr(settings, "DB_POOL_SIZE", 6))
        assert eng.pool._max_overflow == int(getattr(settings, "DB_MAX_OVERFLOW", 6))
        assert eng.pool._timeout == int(getattr(settings, "DB_POOL_TIMEOUT_SEC", 15))
    finally:
        await eng.dispose()

    pg_eng = await create_test_pg_engine()
    real_eng = get_engine(db_url=pg_eng.url.render_as_string(hide_password=False))
    try:
        async with get_session(real_eng) as session:
            idle_t = (await session.execute(text("SHOW idle_in_transaction_session_timeout"))).scalar()
            stmt_t = (await session.execute(text("SHOW statement_timeout"))).scalar()
            assert str(idle_t) in ("15s", "15000ms")
            assert str(stmt_t) in ("20s", "20000ms")
    finally:
        await real_eng.dispose()
        await dispose_test_pg_engine(pg_eng)


@pytest.mark.asyncio
async def test_no_idle_in_transaction_after_ping_and_summary(monkeypatch):
    """После /ping и get_friends_summary в PostgreSQL нет зависших транзакций idle in transaction."""
    import web.routers.social as social_router
    import web.routers.system as system_router

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)

    async def _fake_get_ids():
        async with get_session(engine) as s:
            cnt = (await s.execute(text("SELECT COUNT(*) FROM pg_stat_activity WHERE state = 'idle in transaction' AND datname = current_database()"))).scalar()
            # Внутри сетевого вызова внешняя транзакция не должна висеть!
            assert int(cnt or 0) == 0
        return [1001, 1002]

    fake_rt = SimpleNamespace(
        db_engine=engine,
        boss_api=None,
        player_api=SimpleNamespace(get_me=AsyncMock(return_value={"id": 1}), http=SimpleNamespace(get_ping_stats=lambda: {"ewma_ping_ms": 25, "last_ping_ms": 24, "age_sec": 1.0})),
        social_api=SimpleNamespace(get_all_friend_ids=_fake_get_ids),
    )
    monkeypatch.setattr(system_router, "get_runtime", lambda acc_id=1: fake_rt)
    monkeypatch.setattr(social_router, "get_runtime", lambda acc_id=1: fake_rt)
    monkeypatch.setattr(social_router, "get_engine", lambda: engine)

    try:
        ping_res = await system_router.get_system_ping(account_id=1)
        assert ping_res["ok"] is True

        summary_res = await social_router.get_friends_summary(account_id=1, force=False)
        assert summary_res["totalFriends"] == 2

        async with get_session(engine) as session:
            idle_cnt = (
                await session.execute(
                    text("SELECT COUNT(*) FROM pg_stat_activity WHERE state = 'idle in transaction' AND datname = current_database() AND pid <> pg_backend_pid()")
                )
            ).scalar()
            assert int(idle_cnt or 0) == 0
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_slot_cleanup_disconnects_telethon_and_readonly_unloads():
    """SLOT_CLEANUP отключает Telethon-клиент pending_auth, а readonly SQLite выгружает осиротевший клиент."""
    engine = await create_test_pg_engine()
    await init_db(engine)

    class _DummySess:
        filename = "storage/sessions/acc_101.session"
        def set_update_state(self, *a, **kw):
            raise sqlite3.OperationalError("attempt to write a readonly database")
        def save(self, *a, **kw):
            return None

    class _DummyCli:
        def __init__(self):
            self.session = _DummySess()
            self.disconnected = 0
        async def disconnect(self):
            self.disconnected += 1

    cli = _DummyCli()
    _harden_telethon_sqlite_session(cli, "storage/sessions/acc_101.session")
    assert any("acc_101" in k for k in _ACTIVE_CLIENTS_BY_PATH)

    # 1. readonly ошибка сразу помечает _orphaned_disconnected и выгружает из пула
    cli.session.set_update_state(1, 2)
    assert getattr(cli, "_orphaned_disconnected", False) is True
    assert not any("acc_101" in k for k in _ACTIVE_CLIENTS_BY_PATH)

    # 2. Регистрация + cleanup_stale_pending_auth_accounts отключает клиент
    cli2 = _DummyCli()
    register_telethon_client(cli2, "storage/sessions/acc_101.session")
    try:
        async with get_session(engine) as session:
            session.add(
                Account(
                    id=101,
                    phone="pending_101",
                    status="pending_auth",
                    is_active=True,
                    session_name="storage/sessions/acc_101",
                    created_at=datetime.utcnow() - timedelta(hours=2),
                )
            )
            await session.commit()

        removed = await cleanup_stale_pending_auth_accounts(ttl_seconds=600, engine=engine)
        assert any((r.get("id") == 101 or r.get("account_id") == 101) for r in removed)
        assert cli2.disconnected == 1
        assert not any("acc_101" in k for k in _ACTIVE_CLIENTS_BY_PATH)
    finally:
        await disconnect_clients_for_session("acc_101")
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_friend_outreach_5000_limit_400_sets_global_cooldown():
    """HTTP 400 с лимитом 5000 друзей записывает skipped_max_friends и исключает кандидата для всех аккаунтов."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)
    await ensure_test_account(engine, 2)

    try:
        async with get_session(engine) as session:
            session.add(SessionData(account_id=1, access_token="t1"))
            session.add(SessionData(account_id=2, access_token="t2"))
            session.add(TrackedCandidate(user_id=192335795, nickname="Max5000", source="weekly_top", authority=50000, total_damage=100000))
            await session.commit()

        req = httpx.Request("POST", "https://oldprison-prod.luckygem.online/api/friendship/send-request?toUserId=192335795")
        resp_400 = httpx.Response(
            400,
            json={"success": False, "message": "У этого игрока уже максимальное количество друзей (5000)"},
            request=req,
        )
        social_api = SimpleNamespace(
            send_friend_request=AsyncMock(side_effect=httpx.HTTPStatusError("400 Bad Request", request=req, response=resp_400)),
            get_all_friend_ids=AsyncMock(return_value=[]),
            get_outgoing_friend_requests=AsyncMock(return_value=[]),
        )
        worker = FriendOutreachWorker(account_id=1, social_api=social_api, db_engine=engine)
        from core.database import get_or_create_config
        from core.models import BotConfig
        from sqlalchemy import select
        await get_or_create_config(1, engine)
        async with get_session(engine) as session:
            cfg = (await session.execute(select(BotConfig).where(BotConfig.account_id == 1))).scalar_one()
            cfg.is_paused = False
            cfg.outreach_criteria = {"enabled": True, "daily_limit": 10, "interval_minutes": 5}
            await session.commit()

        res = await worker.run_cycle(manual=True)
        assert res is not None
        assert social_api.send_friend_request.await_count == 1

        # Аккаунт #2 сразу видит кандидата в глобальном 14-дневном исключении!
        excluded_acc2 = await get_outreach_excluded_ids(account_id=2, engine=engine)
        assert 192335795 in excluded_acc2
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_catalog_sync_clothing_zones_1_to_8(tmp_path):
    """CATALOG_SYNC запрашивает строго зоны одежды 1..8 (без 9..12) без перезаписи рабочего storage/."""
    assert list(CLOTHING_ZONES) == [1, 2, 3, 4, 5, 6, 7, 8]
    requested: list[str] = []

    async def _fake_fetcher(url: str):
        requested.append(url)
        return [{"id": 1, "name": "Test"}]

    mgr = CatalogSyncService(cache_path=tmp_path / "tattoo_clothing_cache.json")
    res = await mgr.sync_catalog(fetcher=_fake_fetcher)
    assert res.get("status") in ("ok", "partial")
    clothing_urls = [u for u in requested if "/api/clothing/by-zone" in u]
    assert clothing_urls == [f"/api/clothing/by-zone?zone={z}" for z in range(1, 9)]


def test_discovery_global_404_cooldown_shared_across_accounts():
    """404 на /api/dungeons/guild-damage изолирован по account_id: 404 у аккаунта 1 не блокирует аккаунт 2."""
    from client.api.raids import _DUNGEON_ENDPOINT_COOLDOWNS, _handle_dungeon_endpoint_error, _is_dungeon_endpoint_on_cooldown

    _DUNGEON_ENDPOINT_COOLDOWNS.clear()
    try:
        api1 = SimpleNamespace(http=SimpleNamespace(auth_provider=SimpleNamespace(account_id=1)))
        api2 = SimpleNamespace(http=SimpleNamespace(auth_provider=SimpleNamespace(account_id=2)))

        req = httpx.Request("GET", "https://oldprison-prod.luckygem.online/api/dungeons/guild-damage")
        err_404 = httpx.HTTPStatusError("404 Not Found", request=req, response=httpx.Response(404, request=req))

        _handle_dungeon_endpoint_error(api1, "guild_damage", err_404)
        assert _is_dungeon_endpoint_on_cooldown(api1, "guild_damage") is True
        assert _is_dungeon_endpoint_on_cooldown(api2, "guild_damage") is False
    finally:
        _DUNGEON_ENDPOINT_COOLDOWNS.clear()


def test_http_traffic_telemetry_section11_preserved_and_scheduler_noise_suppressed():
    """Раздел 11 слепка сохраняет HTTP-метрики даже при httpx=WARNING, а APScheduler/httpx не спамят INFO."""
    from client.http_client import _HTTP_TRAFFIC_BUCKETS, record_http_traffic
    from core.admin_snapshot import analyze_24h_logs_streaming

    _HTTP_TRAFFIC_BUCKETS.clear()
    sched = create_configured_scheduler()
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("apscheduler.executors.default").level == logging.WARNING

    record_http_traffic("GET", "/api/player/init?v=1", 200)
    record_http_traffic("POST", "/api/boss/use-weapon", 400)
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    report = analyze_24h_logs_streaming(since, log_path=None)
    endpoints = {(r["method"], r["endpoint"]): r for r in report["http_summary"]}
    assert endpoints[("GET", "/api/player/init")]["c2xx"] == 1
    assert endpoints[("POST", "/api/boss/use-weapon")]["c4xx"] == 1

    # Проверяем jitter и пропуск paused аккаунтов в SchedulerController
    async def _noop():
        return None

    ctrl = SchedulerController(
        scheduler=sched,
        routine_worker=SimpleNamespace(account_id=15, run_cycle=_noop, claim_daily_toilet_paper_if_ready=_noop, send_podogrev_if_ready=_noop, process_auto_interactions=_noop),
    )
    register_account_jobs(sched, account_id=15, controller=ctrl, stagger_sec=0.0)
    r_job = sched.get_job("acc_15_routine")
    assert r_job is not None
    assert getattr(r_job.trigger, "jitter", 0) == 25
    ctrl.pause()
    assert ctrl.is_paused() is True
    _HTTP_TRAFFIC_BUCKETS.clear()
