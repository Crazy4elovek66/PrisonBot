import asyncio
import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from core.admin_observer import (
    AdminObserver,
    AdminObserverLogHandler,
    admin_observer,
    emit_admin_event,
    notify_first_webapp_open,
    notify_new_bot_user,
    notify_session_expired,
    notify_terms_accepted,
    notify_user_authorized,
    sanitize_text,
)
from core.config import settings
from web.app import create_app


def test_sanitize_text_masks_all_secrets(monkeypatch):
    monkeypatch.setattr(settings, "TG_ADMIN_BOT_TOKEN", "123456:ADMIN_SECRET_TOKEN")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "654321:BOT_SECRET_TOKEN")
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "super_web_admin_tok")

    raw = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret "
        "access_token=abc12345 refresh_token='ref98765' "
        "init_data=\"query_id=1&hash=deadbeef\" "
        "db=postgresql+asyncpg://postgres:MyDbPass123@127.0.0.1:5432/prisonbot "
        "tg=123456:ADMIN_SECRET_TOKEN main=654321:BOT_SECRET_TOKEN web=super_web_admin_tok"
    )
    cleaned = sanitize_text(raw)
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "abc12345" not in cleaned
    assert "ref98765" not in cleaned
    assert "MyDbPass123" not in cleaned
    assert "ADMIN_SECRET_TOKEN" not in cleaned
    assert "BOT_SECRET_TOKEN" not in cleaned
    assert "super_web_admin_tok" not in cleaned
    assert "***" in cleaned


@pytest.mark.asyncio
async def test_admin_observer_fault_tolerance_empty_token_and_network_errors(monkeypatch):
    # 1. Пустой токен -> не бросает исключений, не блокирует, возвращает False
    monkeypatch.setattr(settings, "TG_ADMIN_BOT_TOKEN", "")
    monkeypatch.setattr(settings, "ADMIN_OBSERVER_ENABLED", True)
    obs = AdminObserver(maxsize=16)
    await obs.start()
    try:
        assert obs.emit("INFO", "Test", {"k": "v"}) is False
    finally:
        await obs.stop()

    # 2. Сетевая ошибка / таймаут + 429 retry_after -> воркер не падает
    monkeypatch.setattr(settings, "TG_ADMIN_BOT_TOKEN", "999:TEST_TOKEN")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 437225657)

    attempts = {"count": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 0.01}})
        if attempts["count"] == 2:
            return httpx.Response(200, json={"ok": True})
        raise httpx.ConnectTimeout("simulated timeout")

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    obs2 = AdminObserver(maxsize=16)
    await obs2.start(http_client=client)
    try:
        assert obs2.emit("ТЕСТ", "Событие 1", {"a": 1}) is True
        assert obs2.emit("ТЕСТ", "Событие 2", {"b": 2}) is True
        await asyncio.wait_for(obs2._queue.join(), timeout=3.0)
        assert attempts["count"] == 3
    finally:
        await obs2.stop()


@pytest.mark.asyncio
async def test_log_handler_new_error_spike_cooldown_and_no_recursion(monkeypatch):
    monkeypatch.setattr(settings, "TG_ADMIN_BOT_TOKEN", "999:TEST_TOKEN")
    monkeypatch.setattr(settings, "ADMIN_OBSERVER_ENABLED", True)
    monkeypatch.setattr(settings, "ADMIN_OBSERVER_ERROR_SPIKE_COUNT", 5)
    monkeypatch.setattr(settings, "ADMIN_OBSERVER_ERROR_SPIKE_WINDOW_SEC", 300)
    monkeypatch.setattr(settings, "ADMIN_OBSERVER_ERROR_COOLDOWN_SEC", 900)

    sent_texts = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sent_texts.append(body["text"])
        return httpx.Response(200, json={"ok": True})

    obs = AdminObserver(maxsize=32)
    await obs.start(http_client=httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)))
    handler = AdminObserverLogHandler(obs)

    try:
        # Собственные логи core.admin_observer игнорируются (защита от рекурсии)
        own_rec = logging.LogRecord("core.admin_observer", logging.ERROR, __file__, 1, "Self error", (), None)
        handler.emit(own_rec)
        assert obs._queue.qsize() == 0

        # 1-я ошибка -> немедленный алерт [НОВАЯ ОШИБКА]
        for i in range(1, 7):
            rec = logging.LogRecord(
                "workers.raids",
                logging.ERROR,
                __file__,
                10,
                "Timeout on guild %s",
                (10000 + i,),
                None,
            )
            handler.emit(rec)

        await asyncio.wait_for(obs._queue.join(), timeout=2.0)
        # Ожидаем ровно 2 сообщения: 1-я новая ошибка и 5-я (spike), а 2,3,4 и 6 подавлены
        assert len(sent_texts) == 2
        assert "[НОВАЯ ОШИБКА]" in sent_texts[0]
        assert "[УЧАЩЕНИЕ ОШИБКИ]" in sent_texts[1]
    finally:
        await obs.stop()


@pytest.mark.asyncio
async def test_user_lifecycle_cards_and_http_500_event(monkeypatch):
    monkeypatch.setattr(settings, "TG_ADMIN_BOT_TOKEN", "999:TEST_TOKEN")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 437225657)
    monkeypatch.setattr(settings, "ADMIN_OBSERVER_ENABLED", True)

    sent_cards = []

    def _capture(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sent_cards.append(body["text"])
        return httpx.Response(200, json={"ok": True})

    await admin_observer.start(http_client=httpx.AsyncClient(transport=httpx.MockTransport(_capture)))
    try:
        assert notify_new_bot_user(111222, username="ivan_test", full_name="Иван", is_first_visit=True) is True
        assert notify_first_webapp_open(111222, username="ivan_test", full_name="Иван", account_id=5) is True
        assert notify_user_authorized(
            account_id=5,
            tg_id=111222,
            username="ivan_test",
            full_name="Иван",
            game_user_id=777888,
            nickname="ИгровойНик",
            method="init_data",
            is_new=True,
        ) is True
        assert notify_terms_accepted(account_id=5, tg_id=111222, username="ivan_test", version="v1") is True
        assert notify_session_expired(account_id=5, owner_tg_id=111222) is True
        # Повторный алерт о потере сессии подавляется cooldown
        assert notify_session_expired(account_id=5, owner_tg_id=111222) is False

        await asyncio.wait_for(admin_observer._queue.join(), timeout=2.0)
        assert len(sent_cards) == 5
        joined = "\n---\n".join(sent_cards)
        assert "Первый вход в бота" in joined
        assert "@ivan_test" in joined
        assert "111222" in joined
        assert "Первое открытие WebApp" in joined
        assert "Новая авторизация в игре" in joined
        assert "Приняты условия использования" in joined
        assert "Потеря игровой сессии" in joined
    finally:
        await admin_observer.stop()

    # Проверка HTTP 500 перехвата в web/app.py
    captured_500 = []
    monkeypatch.setattr(
        admin_observer,
        "emit",
        lambda cat, title, details=None, **kw: captured_500.append((cat, title, details)) or True,
    )
    app = create_app()

    async def _boom_500():
        raise RuntimeError("boom token=secret123")

    app.add_api_route("/_test_observer_500", _boom_500, methods=["GET"])
    app.router.routes.insert(0, app.router.routes.pop())

    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/_test_observer_500")
        assert r.status_code == 500
        assert any(cat == "HTTP 500" and "/_test_observer_500" in title for cat, title, _ in captured_500)
