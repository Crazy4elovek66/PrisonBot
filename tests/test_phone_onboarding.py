import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)

from bot.handlers import bot_context, handle_onboarding_contact
from core.db.engine import init_db
from core.onboarding import TelegramOnboardingManager
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


@pytest_asyncio.fixture
async def db_engine():
    eng = await create_test_pg_engine()
    try:
        yield eng
    finally:
        await dispose_test_pg_engine(eng)


async def _create_pending_account(db_engine, account_id: int, tg_id: int | None = None):
    from sqlalchemy import select
    from core.db.engine import get_session
    from core.models import Account

    await ensure_test_account(db_engine, account_id=account_id)
    async with get_session(db_engine) as session:
        acc = (await session.execute(select(Account).where(Account.id == account_id))).scalar_one()
        acc.status = "pending_auth"
        if tg_id is not None:
            acc.owner_tg_id = tg_id
        await session.commit()
    return acc


def _mock_game_http_client(user_id: int = 555001, nickname: str = "МобильныйИгрок") -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"accessToken": "acc_tok", "refreshToken": "ref_tok", "accessExp": int(time.time()) + 3600})
        if request.url.path == "/api/player/init":
            return httpx.Response(200, json={"userId": user_id, "nickname": nickname})
        return httpx.Response(404)

    return httpx.AsyncClient(base_url="https://game.example", transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_phone_onboarding_happy_path_without_2fa(db_engine):
    await init_db(db_engine)
    await _create_pending_account(db_engine, account_id=2)

    mgr = TelegramOnboardingManager()
    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.disconnect = AsyncMock()
    fake_client.send_code_request = AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash_123"))
    fake_client.sign_in = AsyncMock()

    extractor = MagicMock()
    extractor.fetch_fresh_init_data = AsyncMock(return_value="user=%7B%22id%22%3A1%7D&hash=abc")

    s1 = await mgr.start_phone_login(2, "+79991234567", client_factory=lambda _: fake_client)
    assert s1["state"] == "awaiting_code"
    assert s1["onboarding_step"] == "waiting_code"
    assert s1["masked_phone"] == "+7999***4567"

    from core.database import get_account_by_id
    acc = await get_account_by_id(2, engine=db_engine)
    st = mgr.get_onboarding_status(acc, has_game_session=False)
    assert st["onboarding_step"] == "waiting_code"
    assert st["masked_phone"] == "+7999***4567"

    async with _mock_game_http_client() as hc:
        res = await mgr.verify_phone_code(
            2,
            s1["flow_id"],
            code="12-345",
            db_engine=db_engine,
            lifecycle_manager=None,
            webview_extractor=extractor,
            http_client=hc,
            retry_delay_sec=0.0,
        )

    assert res["status"] == "active"
    assert res["game_user_id"] == 555001
    fake_client.disconnect.assert_awaited()


@pytest.mark.asyncio
async def test_phone_onboarding_2fa_wrong_then_correct_password(db_engine):
    await init_db(db_engine)
    await _create_pending_account(db_engine, account_id=3)

    mgr = TelegramOnboardingManager()
    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.disconnect = AsyncMock()
    fake_client.send_code_request = AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash_2fa"))

    async def fake_sign_in(**kwargs):
        if "code" in kwargs:
            raise SessionPasswordNeededError(request=None)
        if kwargs.get("password") == "wrong":
            raise PasswordHashInvalidError(request=None)
        return SimpleNamespace(id=3)

    fake_client.sign_in = AsyncMock(side_effect=fake_sign_in)
    fake_client.side_effect = None
    fake_client.return_value = SimpleNamespace(hint="Кличка кота")
    # Make await client(GetPasswordRequest()) work
    async def call_client(*args, **kwargs):
        return SimpleNamespace(hint="Кличка кота")
    fake_client.__call__ = call_client

    extractor = MagicMock()
    extractor.fetch_fresh_init_data = AsyncMock(return_value="user=%7B%22id%22%3A2%7D&hash=def")

    s1 = await mgr.start_phone_login(3, "+79991112233", client_factory=lambda _: fake_client)
    s2 = await mgr.verify_phone_code(3, s1["flow_id"], code="54321", db_engine=db_engine)
    assert s2["state"] == "awaiting_2fa"
    assert s2["onboarding_step"] == "waiting_2fa"
    fake_client.disconnect.assert_not_awaited()

    from core.onboarding import OnboardingError
    with pytest.raises(OnboardingError) as exc_info:
        await mgr.verify_phone_2fa(3, "wrong", flow_id=s1["flow_id"], db_engine=db_engine)
    assert "Неверный облачный пароль (2FA)" in exc_info.value.message
    fake_client.disconnect.assert_not_awaited()

    async with _mock_game_http_client(user_id=555002) as hc:
        res = await mgr.verify_phone_2fa(
            3,
            "correct_pwd",
            flow_id=s1["flow_id"],
            db_engine=db_engine,
            lifecycle_manager=None,
            webview_extractor=extractor,
            http_client=hc,
            retry_delay_sec=0.0,
        )
    assert res["status"] == "active"
    assert res["game_user_id"] == 555002
    fake_client.disconnect.assert_awaited()


@pytest.mark.asyncio
async def test_phone_onboarding_telethon_error_mapping():
    from core.onboarding import OnboardingError

    mgr = TelegramOnboardingManager()
    bad_num_client = MagicMock()
    bad_num_client.connect = AsyncMock()
    bad_num_client.disconnect = AsyncMock()
    bad_num_client.send_code_request = AsyncMock(side_effect=PhoneNumberInvalidError(request=None))

    with pytest.raises(OnboardingError) as e_num:
        await mgr.start_phone_login(10, "+79990001122", client_factory=lambda _: bad_num_client)
    assert "Неверный формат номера" in e_num.value.message
    bad_num_client.disconnect.assert_awaited_once()

    err_client = MagicMock()
    err_client.connect = AsyncMock()
    err_client.disconnect = AsyncMock()
    err_client.send_code_request = AsyncMock(return_value=SimpleNamespace(phone_code_hash="h"))
    s1 = await mgr.start_phone_login(10, "+79990001122", client_factory=lambda _: err_client)

    err_client.sign_in = AsyncMock(side_effect=PhoneCodeInvalidError(request=None))
    with pytest.raises(OnboardingError) as e_code:
        await mgr.verify_phone_code(10, s1["flow_id"], code="11111")
    assert "Неверный код" in e_code.value.message

    err_client.sign_in = AsyncMock(side_effect=PhoneCodeExpiredError(request=None))
    with pytest.raises(OnboardingError) as e_exp:
        await mgr.verify_phone_code(10, s1["flow_id"], code="11111")
    assert "Код устарел" in e_exp.value.message

    fw = FloodWaitError(request=None, capture=45)
    fw.seconds = 45
    err_client.sign_in = AsyncMock(side_effect=fw)
    with pytest.raises(OnboardingError) as e_fw:
        await mgr.verify_phone_code(10, s1["flow_id"], code="11111")
    assert e_fw.value.flood_wait_sec == 45
    assert "45 сек" in e_fw.value.message


@pytest.mark.asyncio
async def test_game_connect_retry_and_preserve_tg_session_on_failure(db_engine):
    await init_db(db_engine)
    await _create_pending_account(db_engine, account_id=4)

    mgr = TelegramOnboardingManager()
    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.disconnect = AsyncMock()
    fake_client.send_code_request = AsyncMock(return_value=SimpleNamespace(phone_code_hash="h4"))
    fake_client.sign_in = AsyncMock()

    # 1) Первая попытка WebView падает, вторая проходит успешно
    extractor = MagicMock()
    extractor.fetch_fresh_init_data = AsyncMock(
        side_effect=[TimeoutError("webview timeout"), "user=%7B%22id%22%3A4%7D&hash=ok4"]
    )
    s1 = await mgr.start_phone_login(4, "+79994445566", client_factory=lambda _: fake_client)
    async with _mock_game_http_client(user_id=555004) as hc:
        res = await mgr.verify_phone_code(
            4,
            s1["flow_id"],
            code="12345",
            db_engine=db_engine,
            lifecycle_manager=None,
            webview_extractor=extractor,
            http_client=hc,
            retry_delay_sec=0.0,
        )
    assert res["status"] == "active"
    assert extractor.fetch_fresh_init_data.await_count == 2

    # 2) Полный сбой игры: TG-сессия сохраняется в БД
    await _create_pending_account(db_engine, account_id=5)
    s5 = await mgr.start_phone_login(5, "+79995556677", client_factory=lambda _: fake_client)
    bad_extractor = MagicMock()
    bad_extractor.fetch_fresh_init_data = AsyncMock(side_effect=TimeoutError("game down"))

    from core.onboarding import OnboardingError
    with pytest.raises(OnboardingError) as e_game:
        await mgr.verify_phone_code(
            5,
            s5["flow_id"],
            code="12345",
            db_engine=db_engine,
            lifecycle_manager=None,
            webview_extractor=bad_extractor,
            retry_delay_sec=0.0,
        )
    assert e_game.value.code == "game_connect_retryable"

    from core.database import get_account_by_id
    acc5 = await get_account_by_id(5, engine=db_engine)
    assert acc5.session_name == "storage/sessions/acc_5"
    st5 = mgr.get_onboarding_status(acc5, has_game_session=False)
    assert st5["can_retry_game"] is True
    assert st5["onboarding_step"] == "game_connect_error"


@pytest.mark.asyncio
async def test_bot_contact_handler_and_no_secret_logs(db_engine, caplog):
    await init_db(db_engine)
    await _create_pending_account(db_engine, account_id=6, tg_id=6006)

    with patch.object(bot_context, "db_engine", db_engine), caplog.at_level(logging.INFO):
        # Чужой контакт отклоняется
        foreign_msg = MagicMock()
        foreign_msg.from_user = SimpleNamespace(id=6006)
        foreign_msg.contact = SimpleNamespace(user_id=9999, phone_number="+79998887766")
        foreign_msg.answer = AsyncMock()
        await handle_onboarding_contact(foreign_msg)
        foreign_msg.answer.assert_awaited_once()
        assert "только собственный контакт" in foreign_msg.answer.call_args.args[0]

        # Свой контакт сохраняется
        own_msg = MagicMock()
        own_msg.from_user = SimpleNamespace(id=6006)
        own_msg.contact = SimpleNamespace(user_id=6006, phone_number="+79998887766")
        own_msg.answer = AsyncMock()
        await handle_onboarding_contact(own_msg)
        own_msg.answer.assert_awaited_once()

    from core.onboarding import telegram_onboarding_manager
    assert telegram_onboarding_manager.get_received_contact(6006, consume=True) == "+79998887766"
    assert "79998887766" not in caplog.text


@pytest.mark.asyncio
async def test_onboarding_cleanup_cancel_switch_and_ttl():
    mgr = TelegramOnboardingManager()
    c1 = MagicMock()
    c1.connect = AsyncMock()
    c1.disconnect = AsyncMock()
    c1.send_code_request = AsyncMock(return_value=SimpleNamespace(phone_code_hash="h1"))

    s1 = await mgr.start_phone_login(7, "+79997770001", client_factory=lambda _: c1)
    await mgr.cancel_flow(7, s1["flow_id"])
    c1.disconnect.assert_awaited_once()

    # Протухание по TTL (10 мин)
    c2 = MagicMock()
    c2.connect = AsyncMock()
    c2.disconnect = AsyncMock()
    c2.send_code_request = AsyncMock(return_value=SimpleNamespace(phone_code_hash="h2"))
    s2 = await mgr.start_phone_login(7, "+79997770002", client_factory=lambda _: c2)
    mgr._flows[s2["flow_id"]].created_at = time.monotonic() - 700.0
    await mgr._cleanup_expired()
    c2.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_admin_accounts_returns_onboarding_step_for_pending_auth(db_engine):
    await init_db(db_engine)
    await _create_pending_account(db_engine, account_id=8)

    from web.admin_routes import get_admin_accounts
    with patch("web.admin_routes._get_engine", return_value=db_engine):
        res = await get_admin_accounts()

    acc8 = [a for a in res["accounts"] if a["id"] == 8][0]
    assert acc8["onboarding_step"] == "offer"
    assert acc8["onboarding_step_label"] == "Оферта"
