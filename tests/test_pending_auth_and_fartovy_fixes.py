"""Регрессионные тесты для автоочистки pending_auth и защиты от холостых спинов в FartovyWorker."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select, text

from client.api.fartovy import FartovyAPI
from core.config import settings
from core.db import get_session, init_db
from core.db.accounts_repo import (
    cleanup_stale_pending_auth_accounts,
    get_slot_capacity_stats,
    register_or_get_telegram_user,
)
from core.db.engine import PROJECT_ROOT
from core.models import Account, ActionLog, BotConfig, GameGuardState, Notification, SessionData
from core.runtime_registry import runtime_registry
from core.scheduler import register_pending_auth_cleanup_job
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.fartovy_worker import FartovyWorker


@pytest.mark.asyncio
async def test_pending_auth_cleanup_cascades_and_ignores_unstarted_runtime(monkeypatch):
    """
    Просроченный pending_auth с дочерними таблицами, файлом сессии и лениво созданным
    незапущенным AccountRuntime удаляется без ForeignKeyViolation; свежие и активные защищены.
    """
    eng = await create_test_pg_engine()
    await init_db(eng)
    now_dt = datetime.utcnow()
    reg = type(runtime_registry)()

    sess_file = PROJECT_ROOT / "storage" / "sessions" / "acc_17.session"
    sess_file.parent.mkdir(parents=True, exist_ok=True)
    sess_file.write_text("dummy", encoding="utf-8")

    try:
        async with get_session(eng) as session:
            # #1 - суперадмин (защищен)
            session.add(Account(id=1, phone="tg:1", owner_tg_id=1, role="superadmin", tier="admin", status="active", is_active=True, created_at=now_dt - timedelta(days=5)))
            # #17 - просроченный pending_auth (> 60м) с дочерними таблицами и ленивым пустым AccountRuntime
            session.add(Account(id=17, phone="tg:17", owner_tg_id=1995491427, owner_username="chizh", role="user", tier="free", status="pending_auth", is_active=True, created_at=now_dt - timedelta(hours=3)))
            # #18 - свежий pending_auth (< 60м) -> НЕ удаляется
            session.add(Account(id=18, phone="tg:18", owner_tg_id=181818, owner_username="fresh", role="user", tier="free", status="pending_auth", is_active=True, created_at=now_dt - timedelta(minutes=25)))
            # #19 - активный авторизованный аккаунт (> 60м) -> НЕ удаляется
            session.add(Account(id=19, phone="tg:19", owner_tg_id=191919, game_user_id=55519, role="user", tier="free", status="active", is_active=True, created_at=now_dt - timedelta(days=2)))
            # #20 - pending_auth с заполненным game_user_id (> 60м) -> защищен от удаления
            session.add(Account(id=20, phone="tg:20", owner_tg_id=202020, game_user_id=55520, role="user", tier="free", status="pending_auth", is_active=True, created_at=now_dt - timedelta(hours=4)))
            await session.flush()

            session.add(BotConfig(account_id=17))
            session.add(ActionLog(account_id=17, action_type="init", endpoint="/api/init", status_code=200, success=True))
            session.add(Notification(account_id=17, category="system", title="t", subtitle="b"))
            session.add(SessionData(account_id=19, access_token="tok_19"))
            await session.commit()

        # Эмулируем баг: веб-роутер лениво создал пустой AccountRuntime без запуска воркеров
        reg.get_or_create(17)
        assert reg.get(17, fallback_default=False) is not None

        removed = await cleanup_stale_pending_auth_accounts(
            engine=eng,
            ttl_seconds=3600,
            admin_tg_id=1,
            runtime_registry=reg,
            now=now_dt,
        )
        assert [r["id"] for r in removed] == [17]
        assert not sess_file.exists()
        assert reg.get(17, fallback_default=False) is None

        async with get_session(eng) as session:
            ids_left = set((await session.execute(select(Account.id))).scalars().all())
            assert ids_left == {1, 18, 19, 20}

        # Проверка регистрации глобальной задачи очистки в APScheduler
        sched = AsyncIOScheduler()
        job_id = register_pending_auth_cleanup_job(sched, eng)
        job = sched.get_job(job_id)
        assert job is not None
        assert int(job.trigger.interval.total_seconds()) == 600
    finally:
        if sess_file.exists():
            sess_file.unlink()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_pending_auth_ondemand_cleanup_frees_slot_for_registration(monkeypatch):
    """При достижении лимита слотов просроченный pending_auth очищается on-demand и пускает нового игрока."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    now_dt = datetime.utcnow()
    monkeypatch.setattr(settings, "PENDING_AUTH_SLOT_TTL_SECONDS", 3600)

    try:
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", owner_tg_id=1, role="superadmin", tier="admin", status="active", is_active=True, created_at=now_dt - timedelta(days=3)))
            session.add(Account(id=2, phone="tg:2", owner_tg_id=2002, role="user", tier="free", status="pending_auth", is_active=True, created_at=now_dt - timedelta(hours=2)))
            await session.flush()
            session.add(BotConfig(account_id=2))
            await session.commit()

        # On-demand через get_slot_capacity_stats(cleanup_stale=True) при max_active_slots=1
        slots_after = await get_slot_capacity_stats(engine=eng, max_active_slots=1, cleanup_stale=True)
        assert slots_after["free_slots_left"] == 1

        # Повторный сценарий с просроченным #3 прямо при попытке регистрации нового пользователя
        async with get_session(eng) as session:
            session.add(Account(id=3, phone="tg:3", owner_tg_id=3003, role="user", tier="free", status="pending_auth", is_active=True, created_at=now_dt - timedelta(hours=2)))
            await session.flush()
            await session.execute(
                text("SELECT setval(pg_get_serial_sequence('accounts', 'id'), (SELECT MAX(id) FROM accounts))")
            )
            await session.commit()

        reg = await register_or_get_telegram_user(
            4004,
            username="newbie",
            nickname="New",
            engine=eng,
            max_active_slots=1,
        )
        assert reg["status"] == "pending_auth"
        assert reg["account_id"] != 3
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_fartovy_worker_skips_insufficient_grass_and_handles_400_gracefully(caplog):
    """FartovyWorker не дергает spin при нехватке спичек и мягко завершает цикл на 400 not_enough_slots_grass."""
    # Case 1: slotsGrass=1, spinCost=2, freeSpins=0 -> POST /api/slots-game/spin не вызывается
    calls: list[str] = []

    def _handler_insufficient(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/api/slots-game/info":
            return httpx.Response(200, json={"data": {"state": {"slotsGrass": 1, "spinCost": 2, "freeSpins": 0, "bonusActive": False}}})
        raise AssertionError(f"Unexpected call {request.method} {request.url.path}")

    async with httpx.AsyncClient(base_url="https://example.test", transport=httpx.MockTransport(_handler_insufficient)) as hc:
        api1 = FartovyAPI(http_client=hc)
        w1 = FartovyWorker(account_id=1, fartovy_api=api1, enable_jitter=False)
        cfg = SimpleNamespace(is_running=True, sleep_until=None, auto_fartovy_enabled=True, fartovy_goat_bonus_notified=False)
        res1 = await w1.run_cycle(config=cfg)

    assert res1 == {"status": "ok", "spins_done": 0, "free_spins_done": 0, "bonuses_triggered": 0}
    assert calls == ["GET /api/slots-game/info"]

    # Case 2: info говорит slotsGrass=1, но сервер вернул 400 not_enough_slots_grass -> без WARNING/ERROR и GameGuard
    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", owner_tg_id=1, role="superadmin", status="active", is_active=True))
            await session.commit()

        spin_calls = 0

        def _handler_400(request: httpx.Request) -> httpx.Response:
            nonlocal spin_calls
            if request.url.path == "/api/slots-game/info":
                return httpx.Response(200, json={"data": {"state": {"slotsGrass": 1, "freeSpins": 0, "bonusActive": False, "energyTsUtc": "2026-12-08T10:00:00Z"}}})
            if request.url.path == "/api/slots-game/spin":
                spin_calls += 1
                return httpx.Response(400, json={"success": False, "error": "not_enough_slots_grass"}, request=request)
            raise AssertionError(f"Unexpected call {request.method} {request.url.path}")

        scheduled: list[tuple[str, datetime]] = []
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="workers.fartovy_worker"):
            async with httpx.AsyncClient(base_url="https://example.test", transport=httpx.MockTransport(_handler_400)) as hc2:
                api2 = FartovyAPI(http_client=hc2)
                w2 = FartovyWorker(
                    account_id=1,
                    fartovy_api=api2,
                    db_engine=eng,
                    on_wakeup_schedule=lambda name, dt: scheduled.append((name, dt)),
                    enable_jitter=False,
                )
                res2 = await w2.run_cycle(config=cfg)

        assert res2 == {"status": "ok", "spins_done": 0, "free_spins_done": 0, "bonuses_triggered": 0}
        assert spin_calls == 1
        assert len(scheduled) == 1 and scheduled[0][0] == "fartovy"
        assert not any(r.levelno >= logging.WARNING for r in caplog.records)

        async with get_session(eng) as session:
            gg = (await session.execute(select(GameGuardState).where(GameGuardState.account_id == 1))).scalar_one_or_none()
            assert gg is None or not gg.guard_tripped
    finally:
        await dispose_test_pg_engine(eng)
