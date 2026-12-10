"""Регрессионные тесты доставки уведомлений при паузе, [ПОДПИСКА], единого формата, идемпотентности оферты и RUNNING_APP_VERSION."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from core.admin_observer import (
    _format_event_html,
    format_admin_user_lines,
    notify_user_authorized,
)
from core.channel_subscription import ChannelSubscriptionService
from core.config import settings
from core.database import get_session, init_db
from core.models import Account
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine


@pytest_asyncio.fixture
async def db_engine():
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        yield engine
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_pause_notification_delivered_via_public_bot_fallback(db_engine, monkeypatch):
    """При pause_account_for_subscription сообщение с inline-кнопками уходит через TG_BOT_TOKEN fallback."""
    import core.channel_subscription as cs_mod

    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, db_engine=db_engine, trigger_audit=False)

    async with get_session(db_engine) as session:
        session.add(Account(id=30, phone="+79990000030", owner_tg_id=8712229364, role="user", status="active"))
        await session.commit()

    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: None)
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "888:PUBLIC_BOT_TEST")

    posted = []

    class _FakeResp:
        status_code = 200
        content = b'{"ok":true}'

        def json(self):
            return {"ok": True, "result": {"message_id": 1}}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None):
            posted.append((url, json))
            return _FakeResp()

    monkeypatch.setattr(cs_mod.httpx, "AsyncClient", _FakeClient)

    fake_mgr = MagicMock()
    fake_mgr.stop_account = AsyncMock(return_value=True)
    ok = await svc.pause_account_for_subscription(30, 8712229364, db_engine=db_engine, lifecycle_manager=fake_mgr)
    assert ok is True
    assert len(posted) == 1
    url, body = posted[0]
    assert "888:PUBLIC_BOT_TEST/sendMessage" in url
    assert body["chat_id"] == 8712229364
    assert "reply_markup" in body
    assert "inline_keyboard" in body["reply_markup"]


@pytest.mark.asyncio
async def test_admin_alert_channel_subscription_sent_on_onboarding_and_resume(db_engine, monkeypatch):
    """При подтверждении подписки (онбординг и возобновление) отправляется админ-оповещение [ПОДПИСКА]."""
    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, db_engine=db_engine, trigger_audit=False)

    async with get_session(db_engine) as session:
        session.add(
            Account(
                id=31,
                phone="+79990000031",
                owner_tg_id=558436611,
                owner_username="zaxkap",
                nickname="Снитч",
                game_user_id=9000000000531074,
                role="user",
                status="pending_auth",
            )
        )
        await session.commit()

    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member", is_member=True))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    events = []
    monkeypatch.setattr(
        "core.admin_observer.emit_admin_event",
        lambda cat, title, details, **kw: events.append((cat, title, details, kw)) or True,
    )

    res1 = await svc.verify_user_now(558436611, db_engine=db_engine, bot=fake_bot)
    assert res1["subscribed"] is True
    assert len(events) == 1
    assert events[0][0] == "ПОДПИСКА"
    assert events[0][2]["Канал"] == "@obwak_channel"
    assert events[0][2]["Контекст"] == "первый вход"
    assert events[0][2]["Игровой профиль"] == "9000000000531074"

    # Возобновление после паузы
    async with get_session(db_engine) as session:
        acc = await session.get(Account, 31)
        acc.status = "paused"
        acc.subscription_paused_at = datetime.now(timezone.utc)
        await session.commit()

    fake_mgr = MagicMock()
    fake_mgr.start_account = AsyncMock(return_value=True)
    res2 = await svc.resume_account_after_subscription(31, 558436611, notify_user=True, db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert res2 is True
    assert len(events) == 2
    assert events[1][0] == "ПОДПИСКА"
    assert events[1][2]["Контекст"] == "возобновление после паузы"


def test_unified_copyable_admin_user_format(monkeypatch):
    """format_admin_user_lines и _format_event_html выводят поля раздельно с чистым <code>ID</code>."""
    details = format_admin_user_lines(
        full_name="Захар Капустин",
        username="zaxkap",
        tg_id=558436611,
        account_id=47,
        nickname="Снитч",
        game_user_id=9000000000522465,
    )
    html_text = _format_event_html("АВТОРИЗАЦИЯ", "Новая авторизация в игре", details)
    assert "Имя: <code>Захар Капустин</code>" in html_text
    assert "Username: @zaxkap" in html_text
    assert "TG ID: <code>558436611</code>" in html_text
    assert "account_id: <code>47</code>" in html_text
    assert "Ник: <code>Снитч</code>" in html_text
    assert "Игровой профиль: <code>9000000000522465</code>" in html_text
    assert "(ID:" not in html_text

    captured = []
    monkeypatch.setattr("core.admin_observer.admin_observer.emit", lambda cat, title, det, **kw: captured.append((cat, title, det)) or True)
    notify_user_authorized(
        account_id=47,
        tg_id=558436611,
        username="zaxkap",
        full_name="Захар Капустин",
        game_user_id=9000000000522465,
        nickname="Снитч",
        is_new=True,
    )
    assert captured[0][2]["Игровой профиль"] == "9000000000522465"
    assert captured[0][2]["Ник"] == "Снитч"


@pytest.mark.asyncio
async def test_accept_offer_idempotent_single_notification(db_engine, monkeypatch):
    """Оба маршрута принятия оферты и прямой вызов notify_terms_accepted шлют ровно 1 уведомление [СОГЛАШЕНИЕ]."""
    import core.admin_observer as obs_mod
    import web.routers.accounts as acc_router
    import web.routers.system as sys_router
    from web.app import app
    from web.auth import verify_admin

    obs_mod._TERMS_DEDUP_CACHE.clear()

    async with get_session(db_engine) as session:
        session.add(
            Account(
                id=50,
                phone="+79990000050",
                owner_tg_id=420039157,
                owner_username="tester50",
                nickname="Иначе всё это зря",
                role="user",
                status="pending_auth",
            )
        )
        await session.commit()

    monkeypatch.setattr(acc_router, "_resolve_db_engine", lambda: db_engine)
    monkeypatch.setattr(sys_router, "get_runtime", lambda account_id=1: SimpleNamespace(db_engine=db_engine))

    async def _fake_caller(*args, **kwargs):
        return SimpleNamespace(tg_id=420039157, account_id=50, role="user", account_status="pending_auth", tier="free", is_superadmin=False, full_name="Тестер")

    monkeypatch.setattr(acc_router, "_require_account_caller", _fake_caller)
    app.dependency_overrides[verify_admin] = lambda: "admin"

    sent = []
    monkeypatch.setattr(obs_mod, "emit_admin_event", lambda cat, title, det, **kw: sent.append((cat, title, det)) or True)

    try:
        with TestClient(app) as client:
            r1 = client.post("/api/v1/account/accept-offer", json={})
            r2 = client.post("/api/v1/account/accept-offer", json={})
            r3 = client.post("/api/v1/auth/accept-terms?account_id=50", json={})
            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r3.status_code == 200

        # Прямой повторный вызов notify_terms_accepted для той же пары (50, "v1") тоже отбрасывается
        assert obs_mod.notify_terms_accepted(account_id=50, tg_id=420039157, version="v1") is False
        assert len(sent) == 1
        assert sent[0][2]["Ник"] == "Иначе всё это зря"
    finally:
        app.dependency_overrides.pop(verify_admin, None)


def test_running_app_version_frozen_on_startup(tmp_path, monkeypatch):
    """RUNNING_APP_VERSION не меняется при обновлении version.json на диске после старта процесса."""
    import core.version as ver_mod

    monkeypatch.setattr(ver_mod, "RUNNING_APP_VERSION", "3.26.0")
    monkeypatch.setattr(ver_mod, "get_version_info", lambda *a, **kw: {"version": "3.26.1"})
    assert ver_mod.get_running_app_version() == "3.26.0"
