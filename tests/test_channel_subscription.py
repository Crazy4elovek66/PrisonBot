"""Регрессионные тесты системы обязательной подписки на канал @obwak_channel."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import select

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


async def _create_account(
    db_engine,
    *,
    acc_id: int,
    tg_id: int,
    status: str = "active",
    role: str = "user",
    terms_accepted: bool = True,
    subscription_paused_at=None,
):
    async with get_session(db_engine) as session:
        acc = Account(
            id=acc_id,
            phone=f"+7999000{acc_id:04d}",
            owner_tg_id=tg_id,
            role=role,
            status=status,
            terms_accepted_at=datetime.utcnow() if terms_accepted else None,
            terms_version="v1" if terms_accepted else None,
            subscription_paused_at=subscription_paused_at,
        )
        session.add(acc)
        await session.commit()
        return acc


@pytest.mark.asyncio
async def test_onboarding_gate_offer_subscribe_auth_and_unlock(db_engine, monkeypatch):
    """Пошаговый онбординг: offer -> subscribe_channel -> auth; 403 до подписки и разблокировка после."""
    import core.channel_subscription as cs_mod
    import web.routers.accounts as acc_router

    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, db_engine=db_engine, trigger_audit=False)
    monkeypatch.setattr(cs_mod, "channel_subscription_service", svc)

    await _create_account(db_engine, acc_id=2, tg_id=222001, status="pending_auth", terms_accepted=True)

    # Мокаем getChatMember -> left
    fake_bot = MagicMock()
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left", is_member=False))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    monkeypatch.setattr(acc_router, "_resolve_db_engine", lambda: db_engine)

    async def _fake_caller(*args, **kwargs):
        return SimpleNamespace(tg_id=222001, account_id=2, role="user", account_status="pending_auth", tier="free", is_superadmin=False)

    monkeypatch.setattr(acc_router, "_require_account_caller", _fake_caller)

    from web.app import app
    with TestClient(app) as client:
        me_r = client.get("/api/v1/account/me")
        assert me_r.status_code == 200
        me_data = me_r.json()
        assert me_data["channel_sub_required"] is True
        assert me_data["channel_subscribed"] is False
        assert me_data["onboarding_step"] == "subscribe_channel"

        # Попытка старта телефона или QR без подписки -> 403 subscription_required
        ph_r = client.post("/api/v1/onboarding/phone/start", json={"phone": "+79991112233"})
        assert ph_r.status_code == 403
        assert ph_r.json()["code"] == "subscription_required"

        qr_r = client.post("/api/v1/account/connect/tg/qr/start")
        assert qr_r.status_code == 403

        # Подписался -> check -> member -> шаг разблокирован
        fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member", is_member=True))
        chk_r = client.post("/api/v1/account/subscription/check")
        assert chk_r.status_code == 200
        assert chk_r.json()["subscribed"] is True

        me_r2 = client.get("/api/v1/account/me")
        assert me_r2.status_code == 200
        assert me_r2.json()["channel_subscribed"] is True
        assert me_r2.json()["onboarding_step"] != "subscribe_channel"


@pytest.mark.asyncio
async def test_audit_pauses_unsubscribed_and_resumes_on_check_and_callback(db_engine, monkeypatch):
    """Аудит ставит неподписанного на паузу; check/callback/аудит мгновенно возвращает в работу."""
    import core.channel_subscription as cs_mod
    import web.routers.system as sys_router

    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, db_engine=db_engine, trigger_audit=False)
    monkeypatch.setattr(cs_mod, "channel_subscription_service", svc)

    await _create_account(db_engine, acc_id=3, tg_id=333001, status="active")

    fake_mgr = MagicMock()
    fake_mgr.stop_account = AsyncMock(return_value=True)
    fake_mgr.start_account = AsyncMock(return_value=True)

    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left", is_member=False))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    stats = await svc.run_global_subscription_audit(db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert stats["paused"] == 1
    fake_mgr.stop_account.assert_awaited_once_with(3)
    fake_bot.send_message.assert_awaited()

    async with get_session(db_engine) as session:
        acc = (await session.execute(select(Account).where(Account.id == 3))).scalar_one()
        assert acc.status == "paused"
        assert acc.subscription_paused_at is not None

    gate = await sys_router._get_subscription_gate_safe(3, db_engine)
    assert gate["paused"] is True
    assert gate["delete_in_sec"] is not None

    # Пользователь подписывается и жмет кнопку проверки -> мгновенный возврат в работу
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member", is_member=True))
    res = await svc.verify_user_now(333001, db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert res["subscribed"] is True
    assert res["resumed"] is True
    fake_mgr.start_account.assert_awaited_once_with(3)

    async with get_session(db_engine) as session:
        acc2 = (await session.execute(select(Account).where(Account.id == 3))).scalar_one()
        assert acc2.status == "active"
        assert acc2.subscription_paused_at is None


@pytest.mark.asyncio
async def test_auto_delete_after_72h_and_preserve_71h(db_engine, monkeypatch):
    """Аккаунт без подписки >= 72ч полностью удаляется с прощанием; 71ч еще не удаляется."""
    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, db_engine=db_engine, trigger_audit=False)

    now_utc = datetime.now(timezone.utc)
    await _create_account(
        db_engine,
        acc_id=4,
        tg_id=444001,
        status="paused",
        subscription_paused_at=now_utc - timedelta(hours=73),
    )
    await _create_account(
        db_engine,
        acc_id=5,
        tg_id=555001,
        status="paused",
        subscription_paused_at=now_utc - timedelta(hours=71),
    )

    fake_mgr = MagicMock()
    fake_mgr._runtimes = {}
    fake_mgr.stop_account = AsyncMock()
    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="kicked", is_member=False))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    stats = await svc.run_global_subscription_audit(db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert stats["deleted"] == 1

    async with get_session(db_engine) as session:
        acc4 = (await session.execute(select(Account).where(Account.id == 4))).scalar_one_or_none()
        acc5 = (await session.execute(select(Account).where(Account.id == 5))).scalar_one_or_none()
        assert acc4 is None
        assert acc5 is not None


@pytest.mark.asyncio
async def test_admin_exempt_and_fail_open_on_telegram_error(db_engine, monkeypatch):
    """Админ id==1 неприкосновенен; при ошибке Bot API (ChatAdminRequired/таймаут) работает fail-open."""
    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, db_engine=db_engine, trigger_audit=False)

    await _create_account(db_engine, acc_id=1, tg_id=int(getattr(settings, "ADMIN_TG_ID", 111001) or 111001), status="active", role="superadmin")
    await _create_account(db_engine, acc_id=6, tg_id=666001, status="active")

    fake_mgr = MagicMock()
    fake_mgr.stop_account = AsyncMock()
    fake_bot = MagicMock()
    fake_bot.get_chat_member = AsyncMock(side_effect=RuntimeError("ChatAdminRequired"))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    stats = await svc.run_global_subscription_audit(db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert stats["paused"] == 0
    assert stats["deleted"] == 0
    assert stats["errors"] == 1
    fake_mgr.stop_account.assert_not_called()

    # Даже если get_chat_member вернет left для admin (id=1), он не будет проверен/заблокирован
    assert svc.is_admin_exempt(account_id=1) is True


@pytest.mark.asyncio
async def test_toggle_persistence_and_disable_resumes_paused_accounts(db_engine, monkeypatch):
    """Тумблер сохраняется в platform_settings, а выключение снимает подписочные паузы."""
    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, channel_username="@obwak_channel", db_engine=db_engine, trigger_audit=False)

    # Сбрасываем кэш и проверяем чтение из PostgreSQL
    svc.invalidate_cache()
    cfg = await svc.get_settings(db_engine=db_engine)
    assert cfg["enabled"] is True
    assert cfg["channel_username"] == "@obwak_channel"

    await _create_account(
        db_engine,
        acc_id=7,
        tg_id=777001,
        status="paused",
        subscription_paused_at=datetime.now(timezone.utc) - timedelta(hours=2),
    )

    fake_mgr = MagicMock()
    fake_mgr.start_account = AsyncMock(return_value=True)
    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    await svc.update_settings(enabled=False, db_engine=db_engine, lifecycle_manager=fake_mgr, trigger_audit=False)
    fake_mgr.start_account.assert_awaited_once_with(7)

    async with get_session(db_engine) as session:
        acc7 = (await session.execute(select(Account).where(Account.id == 7))).scalar_one()
        assert acc7.status == "active"
        assert acc7.subscription_paused_at is None


@pytest.mark.asyncio
async def test_test_tg_ids_filter_audit_isolation_and_global_rollout(db_engine, monkeypatch):
    """При test_tg_ids=[222222] аудит паузит только 222222; после очистки test_tg_ids паузит и 333333."""
    import core.channel_subscription as cs_mod
    import web.admin_routes as adm_mod
    from web.app import app
    from web.auth import require_admin

    svc = ChannelSubscriptionService()
    await svc.update_settings(
        enabled=True,
        test_tg_ids=[222222],
        db_engine=db_engine,
        trigger_audit=False,
    )
    monkeypatch.setattr(cs_mod, "channel_subscription_service", svc)
    monkeypatch.setattr(adm_mod, "_get_engine", lambda: db_engine)

    await _create_account(db_engine, acc_id=1, tg_id=111001, status="active", role="superadmin")
    await _create_account(db_engine, acc_id=8, tg_id=222222, status="active")
    await _create_account(db_engine, acc_id=9, tg_id=333333, status="active")

    fake_mgr = MagicMock()
    fake_mgr.stop_account = AsyncMock(return_value=True)
    fake_mgr.start_account = AsyncMock(return_value=True)
    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left", is_member=False))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    stats1 = await svc.run_global_subscription_audit(db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert stats1["checked"] == 1
    assert stats1["paused"] == 1
    fake_mgr.stop_account.assert_awaited_once_with(8)

    async with get_session(db_engine) as session:
        acc8 = (await session.execute(select(Account).where(Account.id == 8))).scalar_one()
        acc9 = (await session.execute(select(Account).where(Account.id == 9))).scalar_one()
        assert acc8.subscription_paused_at is not None
        assert acc9.subscription_paused_at is None

    # Очищаем test_tg_ids через админ-эндпоинт -> переход в глобальный режим
    app.dependency_overrides[require_admin] = lambda: "admin"
    try:
        with TestClient(app) as client:
            r_get = client.get("/api/v1/admin/channel-subscription")
            assert r_get.status_code == 200
            assert r_get.json()["test_tg_ids"] == [222222]
            assert r_get.json()["scope_mode"] == "test_only"

            r_bad = client.post("/api/v1/admin/channel-subscription", json={"test_tg_ids": "abc, -5"})
            assert r_bad.status_code == 400

            r_clear = client.post("/api/v1/admin/channel-subscription", json={"test_tg_ids": ""})
            assert r_clear.status_code == 200
            assert r_clear.json()["test_tg_ids"] == []
            assert r_clear.json()["scope_mode"] == "all_users"
    finally:
        app.dependency_overrides.pop(require_admin, None)

    stats2 = await svc.run_global_subscription_audit(db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert stats2["paused"] == 1
    async with get_session(db_engine) as session:
        acc9_after = (await session.execute(select(Account).where(Account.id == 9))).scalar_one()
        assert acc9_after.subscription_paused_at is not None


@pytest.mark.asyncio
async def test_test_tg_ids_filter_onboarding_and_state_isolation(db_engine, monkeypatch):
    """Для tg_user_id=333333 вне test_tg_ids=[222222] онбординг не требует подписку, а 222222 блокируется 403."""
    import core.channel_subscription as cs_mod
    import web.routers.accounts as acc_router
    import web.routers.system as sys_router

    svc = ChannelSubscriptionService()
    await svc.update_settings(
        enabled=True,
        test_tg_ids=[222222],
        db_engine=db_engine,
        trigger_audit=False,
    )
    monkeypatch.setattr(cs_mod, "channel_subscription_service", svc)
    monkeypatch.setattr(acc_router, "_resolve_db_engine", lambda: db_engine)

    await _create_account(db_engine, acc_id=10, tg_id=222222, status="pending_auth", terms_accepted=True)
    await _create_account(db_engine, acc_id=11, tg_id=333333, status="pending_auth", terms_accepted=True)

    fake_bot = MagicMock()
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left", is_member=False))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    current_principal = {"tg_id": 333333, "account_id": 11}

    async def _fake_caller(*args, **kwargs):
        return SimpleNamespace(
            tg_id=current_principal["tg_id"],
            account_id=current_principal["account_id"],
            role="user",
            account_status="pending_auth",
            tier="free",
            is_superadmin=False,
        )

    monkeypatch.setattr(acc_router, "_require_account_caller", _fake_caller)
    monkeypatch.setattr(acc_router.telegram_onboarding_manager, "start_phone_login", AsyncMock(return_value={"flow_id": "f1", "step": "waiting_code"}))

    from web.app import app
    with TestClient(app) as client:
        # 333333 вне фильтра -> подписка не требуется, phone/start не блокируется 403
        me_333 = client.get("/api/v1/account/me").json()
        assert me_333["channel_sub_required"] is False
        assert me_333["onboarding_step"] != "subscribe_channel"

        ph_333 = client.post("/api/v1/onboarding/phone/start", json={"phone": "+79991112233"})
        assert ph_333.status_code == 200

        # 222222 в фильтре -> шаг subscribe_channel и 403 subscription_required
        current_principal["tg_id"] = 222222
        current_principal["account_id"] = 10
        me_222 = client.get("/api/v1/account/me").json()
        assert me_222["channel_sub_required"] is True
        assert me_222["onboarding_step"] == "subscribe_channel"

        ph_222 = client.post("/api/v1/onboarding/phone/start", json={"phone": "+79991112233"})
        assert ph_222.status_code == 403
        assert ph_222.json()["code"] == "subscription_required"

    gate_333 = await sys_router._get_subscription_gate_safe(11, db_engine)
    assert gate_333["required"] is False
    assert gate_333["paused"] is False

    gate_222 = await sys_router._get_subscription_gate_safe(10, db_engine)
    assert gate_222["required"] is True


@pytest.mark.asyncio
async def test_aiogram_enum_status_left_and_member_parsing(db_engine, monkeypatch):
    """Реальный aiogram.enums.ChatMemberStatus.LEFT/MEMBER корректно парсится в unsubscribed/subscribed."""
    from aiogram.enums import ChatMemberStatus

    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, db_engine=db_engine, trigger_audit=False)

    await _create_account(db_engine, acc_id=12, tg_id=8712229364, status="active")

    fake_mgr = MagicMock()
    fake_mgr.stop_account = AsyncMock(return_value=True)
    fake_mgr.start_account = AsyncMock(return_value=True)
    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=ChatMemberStatus.LEFT, is_member=False))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    stats = await svc.run_global_subscription_audit(db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert stats["paused"] == 1
    assert stats["errors"] == 0
    assert stats["last_error"] is None

    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status=ChatMemberStatus.MEMBER, is_member=True))
    res = await svc.verify_user_now(8712229364, db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert res["subscribed"] is True
    assert res["resumed"] is True


@pytest.mark.asyncio
async def test_uses_public_bot_token_and_reports_last_error_diagnostics(db_engine, monkeypatch):
    """Fallback использует публичный TG_BOT_TOKEN (не TG_ADMIN_BOT_TOKEN), а ошибка попадает в last_error."""
    import core.channel_subscription as cs_mod
    import web.admin_routes as adm_mod
    from web.app import app
    from web.auth import require_admin

    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, db_engine=db_engine, trigger_audit=False)
    monkeypatch.setattr(cs_mod, "channel_subscription_service", svc)
    monkeypatch.setattr(adm_mod, "_get_engine", lambda: db_engine)

    await _create_account(db_engine, acc_id=1, tg_id=111001, status="active", role="superadmin")
    await _create_account(db_engine, acc_id=13, tg_id=8712229364, status="active")

    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: None)
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "999:PUBLIC_TOKEN_TEST")
    monkeypatch.setattr(settings, "TG_ADMIN_BOT_TOKEN", "111:ADMIN_TOKEN_MUST_NOT_BE_USED")

    called_urls = []

    class _FakeResp:
        status_code = 400

        def json(self):
            return {"ok": False, "error_code": 400, "description": "Bad Request: member list is inaccessible"}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            called_urls.append(url)
            return _FakeResp()

    monkeypatch.setattr(cs_mod.httpx, "AsyncClient", _FakeClient)

    fake_mgr = MagicMock()
    fake_mgr.stop_account = AsyncMock()
    stats = await svc.run_global_subscription_audit(db_engine=db_engine, lifecycle_manager=fake_mgr)
    assert len(called_urls) == 1
    assert "999:PUBLIC_TOKEN_TEST" in called_urls[0]
    assert "111:ADMIN_TOKEN_MUST_NOT_BE_USED" not in called_urls[0]
    assert stats["errors"] == 1
    assert stats["paused"] == 0
    assert "member list is inaccessible" in (stats["last_error"] or "")

    app.dependency_overrides[require_admin] = lambda: "admin"
    try:
        with TestClient(app) as client:
            r = client.get("/api/v1/admin/channel-subscription")
            assert r.status_code == 200
            body = r.json()
            assert body["last_audit_errors"] == 1
            assert "member list is inaccessible" in (body["last_error"] or "")
    finally:
        app.dependency_overrides.pop(require_admin, None)


@pytest.mark.asyncio
async def test_scheduler_registers_10m_audit_job_with_next_run_time(db_engine):
    """global_channel_subscription_audit регистрируется в AsyncIOScheduler с интервалом 10 минут и next_audit_at."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from core.channel_subscription import get_next_audit_at, register_global_channel_subscription_job

    sched = AsyncIOScheduler()
    sched.start()
    try:
        register_global_channel_subscription_job(sched, db_engine=db_engine)
        job = sched.get_job("global_channel_subscription_audit")
        assert job is not None
        assert int(job.trigger.interval.total_seconds()) == 600
        next_at = get_next_audit_at(sched)
        assert next_at is not None
    finally:
        sched.shutdown(wait=False)


@pytest.mark.asyncio
async def test_exempt_tg_ids_immunity_and_instant_resume_on_add(db_engine, monkeypatch):
    """exempt_tg_ids дает полный иммунитет (аудит, 73ч удаление, онбординг, /state) и сразу снимает паузу."""
    import core.channel_subscription as cs_mod
    import web.admin_routes as adm_mod
    import web.routers.accounts as acc_router
    import web.routers.system as sys_router
    from web.app import app
    from web.auth import require_admin

    svc = ChannelSubscriptionService()
    await svc.update_settings(enabled=True, test_tg_ids=[], exempt_tg_ids=[1335131776], db_engine=db_engine, trigger_audit=False)
    monkeypatch.setattr(cs_mod, "channel_subscription_service", svc)
    monkeypatch.setattr(adm_mod, "_get_engine", lambda: db_engine)
    monkeypatch.setattr(acc_router, "_resolve_db_engine", lambda: db_engine)

    await _create_account(db_engine, acc_id=1, tg_id=111001, status="active", role="superadmin")
    await _create_account(db_engine, acc_id=14, tg_id=1335131776, status="active")
    await _create_account(db_engine, acc_id=15, tg_id=999888777, status="active")

    fake_mgr = MagicMock()
    fake_mgr.stop_account = AsyncMock(return_value=True)
    fake_mgr.start_account = AsyncMock(return_value=True)
    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()
    fake_bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="left", is_member=False))
    monkeypatch.setattr(svc, "_get_bot", lambda bot=None: fake_bot)

    # 1. Аудит не трогает 1335131776, но паузит 999888777
    stats = await svc.run_global_subscription_audit(db_engine=db_engine, lifecycle_manager=fake_mgr, bot=fake_bot)
    assert stats["paused"] == 1
    fake_mgr.stop_account.assert_awaited_once_with(15)

    # 2. Онбординг и /state для 1335131776 -> required=False, paused=False
    async def _fake_caller(*args, **kwargs):
        return SimpleNamespace(tg_id=1335131776, account_id=14, role="user", account_status="active", tier="free", is_superadmin=False)

    monkeypatch.setattr(acc_router, "_require_account_caller", _fake_caller)
    with TestClient(app) as client:
        me_r = client.get("/api/v1/account/me").json()
        assert me_r["channel_sub_required"] is False
    gate = await sys_router._get_subscription_gate_safe(14, db_engine)
    assert gate["required"] is False
    assert gate["paused"] is False

    # 3. Добавление 999888777 (стоящего на паузе) в exempt_tg_ids -> мгновенно снимает паузу + валидация 400
    app.dependency_overrides[require_admin] = lambda: "admin"
    monkeypatch.setattr(adm_mod, "get_lifecycle_manager", lambda: fake_mgr, raising=False)
    try:
        with TestClient(app) as client:
            r_bad = client.post("/api/v1/admin/channel-subscription", json={"exempt_tg_ids": "abc, -1"})
            assert r_bad.status_code == 400

            r_ok = client.post(
                "/api/v1/admin/channel-subscription",
                json={"exempt_tg_ids": "1335131776, 999888777"},
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["exempt_tg_ids"] == [1335131776, 999888777]
    finally:
        app.dependency_overrides.pop(require_admin, None)

    async with get_session(db_engine) as session:
        acc15 = (await session.execute(select(Account).where(Account.id == 15))).scalar_one()
        assert acc15.status == "active"
        assert acc15.subscription_paused_at is None
