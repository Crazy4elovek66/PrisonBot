import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from client.http_client import GameClientClosedError, GameHttpClient
from core.onboarding import TelegramOnboardingManager
from core.server_health import ServerHealthMonitor, is_client_closed_error, is_transient_upstream_error, log_upstream_exception
from workers.social_worker import SocialWorker


class LoginTokenSuccess:
    pass


@pytest.mark.asyncio
async def test_qr_login_handles_already_authorized_and_login_token_success(monkeypatch):
    """start_qr_login не падает с AttributeError при LoginTokenSuccess или уже авторизованной сессии."""
    mgr = TelegramOnboardingManager()
    fake_lm = SimpleNamespace(reload_account=AsyncMock(), start_account=AsyncMock())
    fake_wv = SimpleNamespace(fetch_fresh_init_data=AsyncMock(return_value="user=%7B%22id%22%3A7003%7D&hash=ok"))

    async def _fake_connect_game(acc_id, init_data, **kwargs):
        return {"status": "active", "account_id": acc_id, "game_user_id": 888009, "nickname": "AlreadyAuth"}

    monkeypatch.setattr("core.onboarding.connect_account_via_game_input", _fake_connect_game)

    # Case 1: qr_login._resp == LoginTokenSuccess и qr_login.url выбрасывает AttributeError
    class _BrokenQrLogin:
        def __init__(self):
            self._resp = LoginTokenSuccess()

        @property
        def url(self):
            raise AttributeError("'LoginTokenSuccess' object has no attribute 'token'")

    client1 = MagicMock()
    client1.connect = AsyncMock()
    client1.disconnect = AsyncMock()
    client1.is_user_authorized = AsyncMock(return_value=False)
    client1.qr_login = AsyncMock(return_value=_BrokenQrLogin())

    res1 = await mgr.start_qr_login(
        10,
        client_factory=lambda _p: client1,
        lifecycle_manager=fake_lm,
        webview_extractor=fake_wv,
    )
    assert res1["state"] == "completed"
    assert res1["status"] == "active"
    assert res1["already_authorized"] is True
    assert res1["qr_svg_data_uri"] is None
    client1.disconnect.assert_awaited()

    # Poll сразу возвращает результат авторизации
    p1 = await mgr.poll_qr_login(10, res1["flow_id"])
    assert p1["status"] == "active"

    # Case 2: is_user_authorized() возвращает True -> qr_login даже не вызывается
    client2 = MagicMock()
    client2.connect = AsyncMock()
    client2.disconnect = AsyncMock()
    client2.is_user_authorized = AsyncMock(return_value=True)
    client2.qr_login = AsyncMock()

    res2 = await mgr.start_qr_login(
        11,
        client_factory=lambda _p: client2,
        lifecycle_manager=fake_lm,
        webview_extractor=fake_wv,
    )
    assert res2["state"] == "completed"
    assert res2["already_authorized"] is True
    client2.qr_login.assert_not_awaited()
    client2.disconnect.assert_awaited()


@pytest.mark.asyncio
async def test_http_client_closed_race_raises_controlled_error_and_recreates_when_active():
    """Штатное aclose() во время запроса дает GameClientClosedError; неожиданное закрытие пересоздает клиент."""
    auth = MagicMock()
    auth.get_valid_token = AsyncMock(return_value="tok")
    hm = ServerHealthMonitor()

    # 1. Штатное закрытие во время ожидания get_valid_token -> GameClientClosedError без записи failure в health_monitor
    client = GameHttpClient(auth_provider=auth, base_url="https://example.test", health_monitor=hm, enable_rate_limiter=False)

    async def _slow_token():
        await asyncio.sleep(0.05)
        return "tok"

    auth.get_valid_token = _slow_token

    async def _close_soon():
        await asyncio.sleep(0.01)
        await client.aclose()

    closer = asyncio.create_task(_close_soon())
    with pytest.raises(GameClientClosedError):
        await client.get("/api/player/init")
    await closer
    assert hm.to_dict()["consecutive_failures"] == 0
    assert is_client_closed_error(GameClientClosedError("closed"))

    # 2. Внешнее/неожиданное закрытие внутреннего httpx.AsyncClient при активном GameHttpClient -> пересоздание и ретрай
    auth2 = MagicMock()
    auth2.get_valid_token = AsyncMock(return_value="tok")
    active_client = GameHttpClient(auth_provider=auth2, base_url="https://example.test", health_monitor=hm, enable_rate_limiter=False)
    calls = 0

    class _ClosedOnceClient:
        is_closed = False

        async def request(self, **kwargs):
            nonlocal calls
            calls += 1
            raise RuntimeError("Cannot send a request, as the client has been closed.")

        async def aclose(self):
            self.is_closed = True

    class _HealthyClient:
        is_closed = False

        async def request(self, **kwargs):
            nonlocal calls
            calls += 1
            req = httpx.Request("GET", "https://example.test/api/player/init")
            return httpx.Response(200, json={"ok": True}, request=req)

        async def aclose(self):
            self.is_closed = True

    active_client._client = _ClosedOnceClient()
    active_client._client.is_closed = True
    # Подменяем _get_client после сброса, чтобы не ходить в реальную сеть
    orig_get_client = active_client._get_client

    async def _fake_get_client():
        if active_client._client is None:
            active_client._client = _HealthyClient()
        return active_client._client

    active_client._get_client = _fake_get_client
    resp = await active_client.get("/api/player/init")
    assert resp.status_code == 200
    assert calls >= 1
    await active_client.aclose()


@pytest.mark.asyncio
async def test_transient_502_503_504_logged_as_warning_not_error(caplog):
    """Транзиентные 502/503/504 и HTML Server Error логируются как WARNING, а не ERROR."""
    req = httpx.Request("GET", "https://example.test/api/friends/requests")
    resp_502 = httpx.Response(502, text="<html><head><title>502 Bad Gateway</title></head></html>", headers={"content-type": "text/html"}, request=req)
    err_502 = httpx.HTTPStatusError("Server error '502 Bad Gateway'", request=req, response=resp_502)

    assert is_transient_upstream_error(err_502) is True

    test_logger = logging.getLogger("test.transient.upstream")
    with caplog.at_level(logging.WARNING, logger="test.transient.upstream"):
        log_upstream_exception(test_logger, "Ошибка запроса: %s", err_502)

    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)

    # Проверяем в реальном SocialWorker.check_incoming_friend_requests
    fake_api = MagicMock()
    fake_api.get_incoming_friend_requests = AsyncMock(side_effect=err_502)
    fake_api.get_enriched_friend_requests = AsyncMock(side_effect=err_502)
    worker = SocialWorker(account_id=1, social_api=fake_api, db_engine=None)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="workers.social_worker"):
        res = await worker.check_incoming_friend_requests(
            config=SimpleNamespace(is_running=True, sleep_until=None, auto_friends=True, friend_filter_mode="all")
        )
    assert res["status"] == "error"
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)
