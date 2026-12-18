"""Тесты Фазы 3Г: гибридный онбординг (initData и Telegram код/QR), изоляция AuthProvider и управление слотами в /admin."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote, urlencode

import httpx
import pytest
from sqlalchemy import select
from telethon.errors import SessionPasswordNeededError

from bot.handlers import bot_context
from client.auth_provider import AuthError, AuthProvider, _EXPIRY_NOTIFY_LAST_TS
from core.config import settings
from core.crypto import decrypt_secret, encrypt_secret
from core.db import (
    ensure_primary_admin_account,
    get_or_create_config,
    get_session,
    init_db,
)
from core.models import Account, AdminAuditLog, SessionData
from core.onboarding import (
    OnboardingError,
    TelegramOnboardingManager,
    extract_game_credentials_from_input,
)
from core.runtime_registry import runtime_registry, set_lifecycle_manager
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import create_app


def _make_tg_init_data(tg_id: int, bot_token: str, username: str = "player") -> str:
    user_json = json.dumps({"id": tg_id, "first_name": "Test", "username": username}, separators=(",", ":"))
    pairs = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": user_json,
    }
    data_check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    pairs["hash"] = sig
    return urlencode(pairs)


def test_phase3d_extract_game_credentials_formats():
    """1. Парсер extract_game_credentials_from_input корректно разбирает URL, двойное кодирование, initData, JWT и JSON."""
    raw_init = "query_id=Q123&user=%7B%22id%22%3A777%7D&auth_date=1700000000&hash=abc123def"

    # Полная ссылка с #tgWebAppData=
    url1 = f"https://oldprison-prod.luckygem.online/#tgWebAppData={quote(raw_init, safe='')}&tgWebAppVersion=7.0"
    res1 = extract_game_credentials_from_input(url1)
    assert res1 == {"mode": "init_data", "init_data": raw_init}

    # Двойное URL-кодирование
    url2 = f"https://oldprison-prod.luckygem.online/?tgWebAppData={quote(quote(raw_init, safe=''), safe='')}&tgWebAppPlatform=weba"
    res2 = extract_game_credentials_from_input(url2)
    assert res2 == {"mode": "init_data", "init_data": raw_init}

    # Чистая строка initData
    res3 = extract_game_credentials_from_input(raw_init)
    assert res3 == {"mode": "init_data", "init_data": raw_init}

    # Прямой JWT refreshToken и JSON
    jwt_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    assert extract_game_credentials_from_input(jwt_tok) == {"mode": "refresh_token", "refresh_token": jwt_tok}
    assert extract_game_credentials_from_input(json.dumps({"refreshToken": jwt_tok})) == {
        "mode": "refresh_token",
        "refresh_token": jwt_tok,
    }

    # Мусорный ввод -> OnboardingError
    with pytest.raises(OnboardingError):
        extract_game_credentials_from_input("just some random garbage text")


@pytest.mark.asyncio
async def test_phase3d_init_data_onboarding_duplicate_waitlist_and_disconnect(monkeypatch):
    """2. Подключение через initData, запуск рантайма, защита от дублей, 403 для waitlisted и disconnect."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    bot_token = "123456:TEST_PHASE3D_TOKEN"
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", bot_token)
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 900001)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "phase3d_admin_secret_token")
    monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 5)
    monkeypatch.setattr(settings, "REGISTRATION_MODE", "open")
    monkeypatch.setattr(bot_context, "db_engine", eng, raising=False)
    monkeypatch.setattr(runtime_registry, "_runtimes", {})

    fake_mgr = MagicMock()
    fake_mgr._runtimes = {}
    fake_mgr.start_account = AsyncMock(side_effect=lambda aid: fake_mgr._runtimes.__setitem__(aid, object()))
    fake_mgr.reload_account = AsyncMock()
    fake_mgr.stop_account = AsyncMock(side_effect=lambda aid: fake_mgr._runtimes.pop(aid, None))
    set_lifecycle_manager(fake_mgr)

    async def _fake_exchange(creds, *, proxy_url=None, http_client=None):
        return {
            "access_token": "acc_tok_3d",
            "refresh_token": "ref_tok_3d",
            "access_exp": int(time.time()) + 3600,
            "init_data": creds.get("init_data"),
            "game_user_id": 555001,
            "nickname": "PrisonHero",
        }

    monkeypatch.setattr("core.onboarding._exchange_credentials_with_game_server", _fake_exchange)

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    try:
        await ensure_primary_admin_account(engine=eng)
        async with get_session(eng) as session:
            session.add(Account(id=2, phone="tg:2002", owner_tg_id=2002, role="user", status="pending_auth", is_active=True))
            session.add(Account(id=3, phone="tg:2003", owner_tg_id=2003, role="user", status="pending_auth", is_active=True))
            session.add(Account(id=4, phone="tg:2004", owner_tg_id=2004, role="user", status="waitlisted", is_active=False))
            await session.commit()

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            h_u2 = {"X-Telegram-Init-Data": _make_tg_init_data(2002, bot_token, "u2")}
            h_u3 = {"X-Telegram-Init-Data": _make_tg_init_data(2003, bot_token, "u3")}
            h_u4 = {"X-Telegram-Init-Data": _make_tg_init_data(2004, bot_token, "u4")}

            # Успешное подключение u2
            r_conn = await client.post(
                "/api/v1/account/connect/init-data",
                json={"raw_input": "query_id=1&user=%7B%22id%22%3A555001%7D&auth_date=1700000000&hash=xyz"},
                headers=h_u2,
            )
            assert r_conn.status_code == 200
            body = r_conn.json()
            assert body["status"] == "active"
            assert body["game_user_id"] == 555001
            assert body["nickname"] == "PrisonHero"
            fake_mgr.start_account.assert_awaited_once_with(2)

            async with get_session(eng) as session:
                sess = (await session.execute(select(SessionData).where(SessionData.account_id == 2))).scalar_one()
                assert decrypt_secret(sess.access_token) == "acc_tok_3d"
                assert decrypt_secret(sess.refresh_token) == "ref_tok_3d"

            # Дубль game_user_id для u3 -> 409 Conflict
            r_dup = await client.post(
                "/api/v1/account/connect/init-data",
                json={"raw_input": "query_id=2&user=%7B%22id%22%3A555001%7D&auth_date=1700000000&hash=xyz"},
                headers=h_u3,
            )
            assert r_dup.status_code == 409

            # Waitlisted u4 -> 403 Forbidden
            r_wl = await client.post(
                "/api/v1/account/connect/init-data",
                json={"raw_input": "query_id=3&user=%7B%22id%22%3A999%7D&auth_date=1700000000&hash=xyz"},
                headers=h_u4,
            )
            assert r_wl.status_code == 403

            # Disconnect u2 -> stop_account + pending_auth + очистка токенов
            r_disc = await client.post("/api/v1/account/disconnect", headers=h_u2)
            assert r_disc.status_code == 200
            assert r_disc.json()["status"] == "pending_auth"
            fake_mgr.stop_account.assert_awaited_once_with(2)
    finally:
        set_lifecycle_manager(None)
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3d_telegram_onboarding_phone_2fa_and_qr(monkeypatch):
    """3. Подключение через TelegramOnboardingManager: Phone+Code, 2FA и QR-код (segno SVG)."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    monkeypatch.setattr(settings, "TG_API_ID", 123456)
    monkeypatch.setattr(settings, "TG_API_HASH", "test_hash")

    async def _fake_exchange(creds, *, proxy_url=None, http_client=None):
        return {
            "access_token": "tg_acc_tok",
            "refresh_token": "tg_ref_tok",
            "access_exp": int(time.time()) + 3600,
            "init_data": creds.get("init_data"),
            "game_user_id": 888002,
            "nickname": "TgPlayer",
        }

    monkeypatch.setattr("core.onboarding._exchange_credentials_with_game_server", _fake_exchange)

    try:
        async with get_session(eng) as session:
            session.add(Account(id=2, phone="tg:5002", owner_tg_id=5002, role="user", status="pending_auth", is_active=True))
            session.add(Account(id=3, phone="tg:5003", owner_tg_id=5003, role="user", status="pending_auth", is_active=True))
            await session.commit()

        mgr = TelegramOnboardingManager()
        fake_lm = MagicMock()
        fake_lm._runtimes = {}
        fake_lm.start_account = AsyncMock()
        fake_wv = MagicMock()
        fake_wv.fetch_fresh_init_data = AsyncMock(
            return_value="query_id=9&user=%7B%22id%22%3A888002%7D&auth_date=1700000000&hash=h9"
        )

        # Phone + Code + 2FA
        mock_client = MagicMock()
        mock_client.connect = AsyncMock()
        mock_client.disconnect = AsyncMock()
        mock_client.send_code_request = AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash_1"))

        async def _sign_in_side_effect(*args, **kwargs):
            if "password" not in kwargs:
                raise SessionPasswordNeededError(request=None)
            return SimpleNamespace(id=5002)

        mock_client.sign_in = AsyncMock(side_effect=_sign_in_side_effect)

        s1 = await mgr.start_phone_login(2, "+79991112233", client_factory=lambda _p: mock_client)
        assert s1["state"] == "awaiting_code"

        s2 = await mgr.verify_phone_code(
            2, s1["flow_id"], code="12345", db_engine=eng, lifecycle_manager=fake_lm, webview_extractor=fake_wv
        )
        assert s2["state"] == "awaiting_2fa"

        s3 = await mgr.verify_phone_code(
            2, s1["flow_id"], password="my_2fa_password", db_engine=eng, lifecycle_manager=fake_lm, webview_extractor=fake_wv
        )
        assert s3["status"] == "active"
        fake_lm.start_account.assert_awaited_once_with(2)

        async with get_session(eng) as session:
            acc2 = (await session.execute(select(Account).where(Account.id == 2))).scalar_one()
            assert acc2.session_name == "storage/sessions/acc_2"

        # QR Login
        qr_obj = MagicMock()
        qr_obj.url = "tg://login?token=abc123xyz"
        qr_obj.wait = AsyncMock(return_value=True)
        qr_client = MagicMock()
        qr_client.connect = AsyncMock()
        qr_client.disconnect = AsyncMock()
        qr_client.qr_login = AsyncMock(return_value=qr_obj)

        # Update mock game_user_id for acc 3 to avoid duplicate check with acc 2
        async def _fake_exchange_3(creds, *, proxy_url=None, http_client=None):
            return {
                "access_token": "tg_acc_tok3",
                "refresh_token": "tg_ref_tok3",
                "access_exp": int(time.time()) + 3600,
                "init_data": creds.get("init_data"),
                "game_user_id": 888003,
                "nickname": "QrPlayer",
            }

        monkeypatch.setattr("core.onboarding._exchange_credentials_with_game_server", _fake_exchange_3)

        q1 = await mgr.start_qr_login(
            3,
            client_factory=lambda _p: qr_client,
            db_engine=eng,
            lifecycle_manager=fake_lm,
            webview_extractor=fake_wv,
        )
        assert q1["state"] == "awaiting_qr"
        assert q1["qr_svg_data_uri"].startswith("data:image/svg+xml;base64,")

        q2 = {}
        for _ in range(30):
            q2 = await mgr.poll_qr_login(3, q1["flow_id"], db_engine=eng, lifecycle_manager=fake_lm, webview_extractor=fake_wv)
            if q2.get("status") == "active":
                break
            await asyncio.sleep(0.05)
        assert q2["status"] == "active"
        async with get_session(eng) as session:
            acc3 = (await session.execute(select(Account).where(Account.id == 3))).scalar_one()
            assert acc3.session_name == "storage/sessions/acc_3"
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3d_auth_provider_isolation_and_rate_limited_expiry_notify():
    """4. AuthProvider для account_id=2 без session_name НЕ вызывает WebViewExtractor и шлет rate-limited уведомление."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    _EXPIRY_NOTIFY_LAST_TS.clear()

    bot_mock = MagicMock()
    bot_mock.send_message = AsyncMock()
    prev_rt2 = runtime_registry._runtimes.get(2)
    rt2 = runtime_registry.get(2)
    rt2.notifier = SimpleNamespace(bot=bot_mock)

    try:
        async with get_session(eng) as session:
            session.add(
                Account(id=2, phone="tg:7002", owner_tg_id=7002, role="user", status="active", session_name=None, is_active=True)
            )
            session.add(
                SessionData(
                    account_id=2,
                    access_token=encrypt_secret("expired_acc"),
                    refresh_token=encrypt_secret("bad_ref"),
                    access_exp=10,
                )
            )
            await session.commit()

        mock_http = MagicMock()
        mock_http.post = AsyncMock(return_value=httpx.Response(401, json={"error": "expired"}))
        mock_wv = MagicMock()
        mock_wv.fetch_fresh_init_data = AsyncMock(side_effect=AssertionError("Admin fallback must NEVER be called!"))

        provider = AuthProvider(account_id=2, http_client=mock_http, webview_extractor=mock_wv, db_engine=eng)

        with pytest.raises(AuthError):
            await provider.get_valid_token()
        assert mock_wv.fetch_fresh_init_data.call_count == 0
        assert bot_mock.send_message.await_count == 1

        # Повторный сбой в пределах 6 часов не спамит
        with pytest.raises(AuthError):
            await provider.get_valid_token()
        assert bot_mock.send_message.await_count == 1
    finally:
        if prev_rt2 is None:
            runtime_registry._runtimes.pop(2, None)
        else:
            runtime_registry._runtimes[2] = prev_rt2
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3d_admin_accounts_slots_and_promote_next(monkeypatch):
    """5. Админ-эндпоинты /api/v1/admin/accounts* закрыты для обычного юзера (403) и управляются админом с AdminAuditLog."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    bot_token = "123456:TEST_PHASE3D_ADMIN"
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", bot_token)
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 900001)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "phase3d_admin_token_xyz")
    monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 2)
    monkeypatch.setattr(settings, "REGISTRATION_MODE", "open")
    monkeypatch.setattr(bot_context, "db_engine", eng, raising=False)

    fake_mgr = MagicMock()
    fake_mgr._runtimes = {2: object()}
    fake_mgr.pause_account = AsyncMock()
    fake_mgr.resume_account = AsyncMock()
    fake_mgr.stop_account = AsyncMock()
    fake_mgr.start_account = AsyncMock()
    fake_mgr.reload_account = AsyncMock()
    fake_mgr.get_status_snapshot = MagicMock(
        return_value={"running_account_ids": [2], "total_running": 1, "accounts": {2: {"jobs_count": 10, "has_proxy": False, "is_paused": False}}}
    )
    set_lifecycle_manager(fake_mgr)

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    try:
        await ensure_primary_admin_account(engine=eng)
        async with get_session(eng) as session:
            session.add(Account(id=2, phone="tg:8002", owner_tg_id=8002, role="user", status="active", tier="free", is_active=True))
            session.add(Account(id=3, phone="tg:8003", owner_tg_id=8003, role="user", status="waitlisted", tier="vip", priority_score=500, is_active=False))
            await session.commit()

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Обычный юзер -> 403/401
            r_user = await client.get(
                "/api/v1/admin/accounts",
                headers={"X-Telegram-Init-Data": _make_tg_init_data(8002, bot_token, "regular")},
            )
            assert r_user.status_code in (401, 403)

            adm_h = {"X-Admin-Token": "phase3d_admin_token_xyz"}

            r_list = await client.get("/api/v1/admin/accounts", headers=adm_h)
            assert r_list.status_code == 200
            assert len(r_list.json()["accounts"]) == 3

            # Pause 2
            r_pause = await client.post("/api/v1/admin/accounts/2/action", json={"action": "pause"}, headers=adm_h)
            assert r_pause.status_code == 200
            fake_mgr.pause_account.assert_awaited_once_with(2)

            # Tier 2
            r_tier = await client.post("/api/v1/admin/accounts/2/tier", json={"tier": "paid", "priority_score": 150}, headers=adm_h)
            assert r_tier.status_code == 200
            assert r_tier.json()["tier"] == "paid"

            # Slots config автоматически продвигает #3, а затем ручной promote-next продвигает #4
            r_slots = await client.post("/api/v1/admin/slots/config", json={"max_active_user_slots": 5}, headers=adm_h)
            assert r_slots.status_code == 200
            assert r_slots.json()["slots"]["max_active_slots"] == 5
            assert [p["id"] for p in r_slots.json()["promoted_from_waitlist"]] == [3]

            async with get_session(eng) as session:
                session.add(Account(id=4, phone="tg:8004", owner_tg_id=8004, role="user", status="waitlisted", tier="free", priority_score=0, is_active=False))
                await session.commit()

            r_prom = await client.post("/api/v1/admin/accounts/promote-next", headers=adm_h)
            assert r_prom.status_code == 200
            assert r_prom.json()["promoted"]["id"] == 4
            assert r_prom.json()["promoted"]["status"] == "pending_auth"

            async with get_session(eng) as session:
                audits = (await session.execute(select(AdminAuditLog))).scalars().all()
                actions = {a.action for a in audits}
                assert {"admin_account_action", "admin_account_tier", "admin_slots_config", "admin_promote_waitlist"}.issubset(actions)
    finally:
        set_lifecycle_manager(None)
        await dispose_test_pg_engine(eng)
