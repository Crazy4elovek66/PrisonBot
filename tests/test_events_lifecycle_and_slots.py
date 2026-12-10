import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from client.api.sled import SledAPI
from core.config import settings
from core.server_health import GameMaintenanceError
from core.database import get_slot_capacity_stats, init_db
from core.db.accounts_repo import (
    load_platform_settings_into_runtime,
    set_max_slots,
    set_platform_setting,
)
from core.event_lifecycle import EventLifecycleService
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.sled_worker import SledWorker


@pytest_asyncio.fixture
async def db_engine():
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        yield engine
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_platform_settings_slots_persist_across_restart(db_engine, monkeypatch):
    """Настройка max_slots и registration_mode из platform_settings переживает сброс runtime."""
    orig_max = settings.MAX_ACTIVE_USER_SLOTS
    orig_mode = settings.REGISTRATION_MODE
    try:
        await set_max_slots(35, engine=db_engine)
        await set_platform_setting("registration_mode", "waitlist_only", engine=db_engine)
        # Имитируем рестарт со значениями по умолчанию из .env
        monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 10)
        monkeypatch.setattr(settings, "REGISTRATION_MODE", "open")

        loaded = await load_platform_settings_into_runtime(engine=db_engine)
        assert loaded["max_slots"] == 35
        assert loaded["registration_mode"] == "waitlist_only"
        assert settings.MAX_ACTIVE_USER_SLOTS == 35
        assert settings.REGISTRATION_MODE == "waitlist_only"

        stats = await get_slot_capacity_stats(engine=db_engine)
        assert stats["max_active_slots"] == 35
        assert stats["registration_mode"] == "waitlist_only"
    finally:
        await set_max_slots(orig_max, engine=db_engine)
        await set_platform_setting("registration_mode", orig_mode, engine=db_engine)
        settings.MAX_ACTIVE_USER_SLOTS = orig_max
        settings.REGISTRATION_MODE = orig_mode


@pytest.mark.asyncio
async def test_sled_404_auto_disables_event_and_blocks_network_calls(db_engine, monkeypatch):
    """HTTP 404 на /api/sani/state переводит sled в неактивный статус и отключает сетевые запросы."""
    import core.event_lifecycle as el_mod

    svc = EventLifecycleService()
    await svc.mark_event_active("sled", db_engine=db_engine, notify_if_changed=False)
    monkeypatch.setattr(el_mod, "event_lifecycle_service", svc)

    notify_calls = []
    monkeypatch.setattr(svc, "_notify_admin_once", lambda text: notify_calls.append(text))

    # Имитируем 404 от игрового сервера
    req = httpx.Request("GET", "https://example.invalid/api/sani/state")
    resp = httpx.Response(404, request=req)
    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=httpx.HTTPStatusError("404 Not Found", request=req, response=resp))

    api = SledAPI(mock_client)
    state = await api.get_state()
    assert state["active"] is False
    assert state["ended"] is True
    assert svc.is_event_active("sled") is False
    assert len(notify_calls) == 1

    # Повторный вызов SledAPI.get_state() не делает сетевых запросов и не шлет повторных уведомлений
    mock_client.get.reset_mock()
    state2 = await api.get_state()
    assert state2["ended"] is True
    mock_client.get.assert_not_called()
    assert len(notify_calls) == 1

    # SledWorker.run_cycle() тоже завершается без сетевых запросов
    worker = SledWorker(account_id=1, sled_api=api, db_engine=db_engine)
    res = await worker.run_cycle()
    assert res["status"] == "ok"
    assert res["active"] is False
    assert res["ended"] is True
    mock_client.get.assert_not_called()


@pytest.mark.asyncio
async def test_sled_timer_expiration_disables_without_network(db_engine, monkeypatch):
    """Если ends_at_utc в прошлом, is_event_active=False и воркер не ходит в сеть."""
    import core.event_lifecycle as el_mod

    svc = EventLifecycleService()
    past_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    await svc.mark_event_active("sled", ends_at_utc=past_iso, db_engine=db_engine, notify_if_changed=False)
    monkeypatch.setattr(el_mod, "event_lifecycle_service", svc)

    assert svc.is_event_active("sled") is False

    mock_client = MagicMock()
    mock_client.get = AsyncMock()
    api = SledAPI(mock_client)
    worker = SledWorker(account_id=1, sled_api=api, db_engine=db_engine)
    res = await worker.run_cycle()
    assert res["active"] is False
    assert res["ended"] is True
    mock_client.get.assert_not_called()


@pytest.mark.asyncio
async def test_global_check_reactivates_sled_when_server_returns_active(db_engine, monkeypatch):
    """Глобальная проверка раз в 2 часа снова включает событие, если сервер вернул 200 active=True."""
    svc = EventLifecycleService()
    await svc.mark_event_ended("sled", reason="endpoint_404", db_engine=db_engine)
    assert svc.is_event_active("sled") is False

    sled_api = MagicMock()
    sled_api.get_state = AsyncMock(
        return_value={"active": True, "activeUntil": (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()}
    )
    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"activeEvents": []})

    fake_lm = SimpleNamespace(_runtimes={1: SimpleNamespace(sled_api=sled_api, player_api=player_api)})
    notify_calls = []
    monkeypatch.setattr(svc, "_notify_admin_once", lambda text: notify_calls.append(text))

    res = await svc.run_global_check(lifecycle_manager=fake_lm, db_engine=db_engine)
    assert res["status"] == "ok"
    assert svc.is_event_active("sled") is True
    assert len(notify_calls) == 1
    sled_api.get_state.assert_awaited_once_with(bypass_lifecycle=True)


def test_game_maintenance_error_returns_503_without_500_alert(monkeypatch):
    """GameMaintenanceError отдает 503 без эскалации HTTP 500 и без уведомлений об ошибке."""
    from web.app import app
    import web.routers.bosses as bosses_router
    from web.auth import verify_admin

    fake_bosses_api = SimpleNamespace(
        get_bootstrap=AsyncMock(side_effect=GameMaintenanceError("Техработы на сервере"))
    )
    fake_rt = SimpleNamespace(boss_api=fake_bosses_api, player_api=None)
    monkeypatch.setattr(bosses_router, "get_runtime", lambda account_id=1: fake_rt)

    alerts = []
    monkeypatch.setattr("core.admin_observer.emit_admin_event", lambda *a, **kw: alerts.append(a))
    app.dependency_overrides[verify_admin] = lambda: {"role": "admin", "account_id": 1}

    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.get("/api/v1/live/boss?force=true")
        assert r.status_code == 503
        body = r.json()
        assert body["maintenance"] is True
        assert body["active"] is False
        assert alerts == []
    finally:
        app.dependency_overrides.pop(verify_admin, None)
