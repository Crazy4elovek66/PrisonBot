"""Регрессионные тесты обработки 4xx в POST /api/v1/zaruby/start и защиты Telethon от readonly SQLite."""

from __future__ import annotations

import logging
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from telegram.session_manager import _harden_telethon_sqlite_session, safe_disconnect_client


def test_zaruby_start_4xx_returns_clean_400_without_500_alert(monkeypatch):
    """HTTP 400 от игрового сервера при старте зарубы возвращает 400 без HTTP 500 и алертов."""
    import web.routers.games as games_router
    from web.app import app
    from web.auth import verify_admin

    req = httpx.Request("POST", "https://example.invalid/api/zaruba/start")
    resp = httpx.Response(400, json={"message": "reward_pending"}, request=req)
    fake_z_api = MagicMock()
    fake_z_api.start_zarub = AsyncMock(side_effect=httpx.HTTPStatusError("400 Bad Request", request=req, response=resp))
    fake_rt = SimpleNamespace(zaruby_api=fake_z_api, db_engine=None)
    monkeypatch.setattr(games_router, "get_runtime", lambda account_id=1: fake_rt)

    alerts = []
    monkeypatch.setattr("core.admin_observer.emit_admin_event", lambda *a, **kw: alerts.append(a))
    app.dependency_overrides[verify_admin] = lambda: "admin"

    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post("/api/v1/zaruby/start", json={"tier": "pacan"})
        assert r.status_code == 400
        assert r.json()["detail"] == "reward_pending"
        assert alerts == []
    finally:
        app.dependency_overrides.pop(verify_admin, None)


@pytest.mark.asyncio
async def test_telethon_sqlite_readonly_operational_error_caught_and_logged(caplog):
    """sqlite3.OperationalError ('attempt to write a readonly database') перехватывается при сохранении и disconnect."""
    def _raise_readonly(*args, **kwargs):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    fake_session = SimpleNamespace(
        filename="storage/sessions/acc_99.session",
        set_update_state=_raise_readonly,
        save=_raise_readonly,
    )
    fake_client = SimpleNamespace(
        session=fake_session,
        _save_states_and_entities=_raise_readonly,
        disconnect=AsyncMock(side_effect=sqlite3.OperationalError("attempt to write a readonly database")),
    )

    _harden_telethon_sqlite_session(fake_client, "storage/sessions/acc_99")

    with caplog.at_level(logging.WARNING, logger="telegram.session_manager"):
        # Ни один из вызовов не должен выбросить OperationalError
        assert fake_session.set_update_state(1, 2, 3, 4, 5) is None
        assert fake_session.save() is None
        assert fake_client._save_states_and_entities() is None
        await safe_disconnect_client(fake_client, "storage/sessions/acc_99")

    assert any("attempt to write a readonly database" in rec.message for rec in caplog.records)
