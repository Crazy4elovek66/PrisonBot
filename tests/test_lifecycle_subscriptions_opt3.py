"""Комплексные тесты Sprint ОПТ-3: персистентная пауза подписок, развязка с каналом, LiveStateHub, psutil, catalog_sync, биллинг и демо-SSE."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
from httpx import ASGITransport, AsyncClient
import pytest

from core.catalog_sync import CatalogSyncService
from core.channel_subscription import ChannelSubscriptionService
from core.config import settings
from core.database import get_session, init_db
from core.db.billing_repo import (
    create_pending_payment,
    get_subscription_by_telegram_id,
    grant_or_extend_subscription,
)
from core.event_lifecycle import EventLifecycleService
from core.lifecycle_manager import AccountLifecycleManager
from core.models import Account, BotConfig
from core.state_hub import LiveStateHub
from core.subscription_enforcer import (
    clear_paid_subscription_pause,
    pause_account_for_paid_subscription,
    reset_enforcer_memory_state,
)
from services.billing import process_robokassa_result
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import create_app
from web.auth import consume_live_ticket_info, issue_live_ticket


def _sig_v2(raw_sum: str, inv_id: int, pwd2: str) -> str:
    return hashlib.sha256(f"{raw_sum}:{inv_id}:{pwd2}".encode("utf-8")).hexdigest()


@pytest.mark.asyncio
async def test_persistent_paid_sub_pause_survives_restart_and_blocks_channel_bypass():
    """
    1) pause_account_for_paid_subscription пишет accounts.paid_sub_paused_at в БД;
    2) после сброса RAM (симуляция рестарта) clear_paid_subscription_pause находит аккаунт в БД,
       сбрасывает paid_sub_paused_at и subscription_paused_at, переводит в active и запускает через lifecycle_manager;
    3) переподписка на канал (resume_account_after_subscription) НЕ снимает платную паузу.
    """
    eng = await create_test_pg_engine("opt3_sub_persist")
    await init_db(eng)
    reset_enforcer_memory_state()
    try:
        async with get_session(eng) as session:
            acc = Account(
                phone="+79997001001",
                owner_tg_id=701001,
                owner_username="paid_user",
                status="active",
                is_active=True,
            )
            session.add(acc)
            await session.flush()
            session.add(BotConfig(account_id=acc.id, is_paused=False))
            await session.commit()
            acc_id = acc.id

        # 1. Ставим на паузу из-за платной подписки
        changed = await pause_account_for_paid_subscription(acc_id, 701001, db_engine=eng, send_notification=False)
        assert changed is True

        async with get_session(eng) as session:
            acc_db = await session.get(Account, acc_id)
            assert acc_db.status == "paused"
            assert acc_db.paid_sub_paused_at is not None

        # 2. Симулируем попытку обойти платную подписку переподпиской на бесплатный канал
        ch_svc = ChannelSubscriptionService()
        fake_mgr = SimpleNamespace(
            start_account=AsyncMock(),
            resume_account=AsyncMock(return_value=False),
            stop_account=AsyncMock(),
        )
        resumed_by_channel = await ch_svc.resume_account_after_subscription(
            acc_id,
            701001,
            notify_user=False,
            db_engine=eng,
            lifecycle_manager=fake_mgr,
        )
        assert resumed_by_channel is False
        fake_mgr.start_account.assert_not_awaited()
        async with get_session(eng) as session:
            acc_db = await session.get(Account, acc_id)
            assert acc_db.status == "paused"
            assert acc_db.paid_sub_paused_at is not None

        # 3. Симулируем рестарт сервера (RAM очищена) -> оплата/выдача вызывает clear_paid_subscription_pause
        reset_enforcer_memory_state()
        cleared = await clear_paid_subscription_pause(701001, db_engine=eng, lifecycle_manager=fake_mgr)
        assert cleared == 1
        fake_mgr.start_account.assert_awaited_once_with(acc_id)
        async with get_session(eng) as session:
            acc_db = await session.get(Account, acc_id)
            assert acc_db.status == "active"
            assert acc_db.paid_sub_paused_at is None
            assert acc_db.subscription_paused_at is None
    finally:
        reset_enforcer_memory_state()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_channel_audit_skips_active_paid_subscribers():
    """Фоновый аудит ChannelSubscriptionService не проверяет и не ставит на паузу активных платных подписчиков."""
    eng = await create_test_pg_engine("opt3_paid_immunity")
    await init_db(eng)
    try:
        async with get_session(eng) as session:
            # account 1 (admin exempt) + account 2 (active paid sub)
            session.add(Account(phone="+79990000001", owner_tg_id=1, status="active", is_active=True))
            acc2 = Account(phone="+79997002002", owner_tg_id=702002, status="active", is_active=True)
            session.add(acc2)
            await session.commit()
            acc2_id = acc2.id

        await grant_or_extend_subscription(telegram_id=702002, days=30, plan_code="plan_1m", engine=eng)

        ch_svc = ChannelSubscriptionService()
        await ch_svc.update_settings(enabled=True, db_engine=eng, trigger_audit=False)
        ch_svc.check_member_status = AsyncMock(return_value="unsubscribed")

        stats = await ch_svc.run_global_subscription_audit(db_engine=eng)
        assert stats["checked"] == 0
        assert stats["paused"] == 0
        ch_svc.check_member_status.assert_not_awaited()
        async with get_session(eng) as session:
            acc2_db = await session.get(Account, acc2_id)
            assert acc2_db.status == "active"
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_lifecycle_manager_clears_state_hub_locks_and_callbacks():
    """Остановка аккаунта вызывает state_hub.clear_account и очищает _domain_locks и _wakeup_callbacks_by_account."""
    hub = LiveStateHub()
    hub.update_slice(42, "boss", {"hp": 100})
    hub._domain_locks[(42, "boss")] = asyncio.Lock()
    hub._wakeup_callbacks_by_account[42] = [lambda *a: None]

    mgr = AccountLifecycleManager(
        scheduler=MagicMock(),
        db_engine=MagicMock(),
        state_hub=hub,
        registry=MagicMock(),
    )
    await mgr._stop_account_locked(42)

    assert 42 not in hub._slices
    assert (42, "boss") not in hub._domain_locks
    assert 42 not in hub._wakeup_callbacks_by_account


@pytest.mark.asyncio
async def test_admin_telemetry_uses_to_thread_and_event_lifecycle_emits_event(monkeypatch):
    """record_system_metrics_tick вызывает _collect_os_process_metrics через asyncio.to_thread; event_lifecycle вызывает emit_admin_event."""
    from core import admin_telemetry

    to_thread_called = []
    orig_to_thread = asyncio.to_thread

    async def _spy_to_thread(fn, *args, **kwargs):
        to_thread_called.append(getattr(fn, "__name__", str(fn)))
        return {"process": {"rss_mb": 100.0}, "system": {"ram_pct": 40.0}}

    monkeypatch.setattr(asyncio, "to_thread", _spy_to_thread)
    eng = await create_test_pg_engine("opt3_telemetry")
    await init_db(eng)
    try:
        await admin_telemetry.record_system_metrics_tick(engine=eng)
        assert "_collect_os_process_metrics" in to_thread_called
    finally:
        monkeypatch.setattr(asyncio, "to_thread", orig_to_thread)
        await dispose_test_pg_engine(eng)

    emitted = []
    monkeypatch.setattr(
        "core.admin_observer.emit_admin_event",
        lambda title, msg, **kw: emitted.append((title, msg, kw)),
    )
    EventLifecycleService._notify_admin_once("Ивент завершен")
    assert len(emitted) == 1
    assert emitted[0][1] == "Ивент завершен"


@pytest.mark.asyncio
async def test_catalog_sync_skips_paused_runtime_and_falls_back_on_401():
    """catalog_sync пропускает is_paused()==True рантайм и переключается на резервный клиент при 401."""
    paused_rt = SimpleNamespace(account_id=1, is_paused=lambda: True, http_client=MagicMock(is_closed=False))
    bad_401_client = MagicMock(is_closed=False)
    bad_401_client.get = AsyncMock(return_value=httpx.Response(401, json={"error": "unauth"}))
    ok_client = MagicMock(is_closed=False)
    ok_client.get = AsyncMock(return_value=httpx.Response(200, json={"items": []}))

    rt2 = SimpleNamespace(account_id=2, is_paused=lambda: False, http_client=bad_401_client)
    rt3 = SimpleNamespace(account_id=3, is_paused=lambda: False, http_client=ok_client)
    fake_lm = SimpleNamespace(_runtimes={1: paused_rt, 2: rt2, 3: rt3})

    clients, _checked = CatalogSyncService._iter_active_http_clients(lifecycle_manager=fake_lm)
    acc_ids = [aid for aid, _ in clients]
    assert 1 not in acc_ids
    assert acc_ids == [2, 3]


@pytest.mark.asyncio
async def test_billing_concurrent_first_grant_mode_mismatch_demo_ticket_and_rate_limit(monkeypatch):
    """Параллельная выдача без UniqueViolation, проверка is_test, demo SSE тикет и rate-limit /api/billing/checkout."""
    eng = await create_test_pg_engine("opt3_billing_race")
    await init_db(eng)
    try:
        # 1. 4 параллельных grant_or_extend_subscription для нового telegram_id -> без UniqueViolation, сумма = 40 дней
        tg_id = 8889991
        await asyncio.gather(
            *[grant_or_extend_subscription(telegram_id=tg_id, days=10, plan_code="manual", engine=eng) for _ in range(4)]
        )
        sub = await get_subscription_by_telegram_id(tg_id, engine=eng)
        assert sub is not None
        assert sub.status == "active"
        delta_days = (sub.expires_at - sub.started_at).total_seconds() / 86400.0
        assert abs(delta_days - 40.0) < 0.05

        # 2. Несовпадение is_test (платеж создан в TEST, но шлюз переключен в LIVE) -> mode_mismatch (400)
        p = await create_pending_payment(
            telegram_id=tg_id,
            plan_code="plan_1m",
            duration_days=30,
            amount_rub=Decimal("169.00"),
            is_test=True,
            engine=eng,
        )
        live_cfg = SimpleNamespace(
            ROBOKASSA_MERCHANT_LOGIN="obwakbot",
            ROBOKASSA_IS_TEST=False,
            ROBOKASSA_PASSWORD_1="live_p1",
            ROBOKASSA_PASSWORD_2="live_p2",
            ROBOKASSA_TEST_PASSWORD_1="test_p1",
            ROBOKASSA_TEST_PASSWORD_2="test_p2",
        )
        sig = _sig_v2("169.00", int(p.id), "live_p2")
        res_mm = await process_robokassa_result(
            {"OutSum": "169.00", "InvId": str(p.id), "SignatureValue": sig},
            engine=eng,
            cfg=live_cfg,
        )
        assert res_mm["ok"] is False
        assert res_mm["reason"] == "mode_mismatch"
        assert res_mm["status_code"] == 400

        # 3. _LIVE_TICKETS сохраняет is_demo и tg_id
        t = issue_live_ticket(ttl_sec=60.0, account_id=5, is_superadmin=False, is_demo=True, tg_id=123456)
        info = consume_live_ticket_info(t)
        assert info == {"account_id": 5, "is_superadmin": False, "is_demo": True, "tg_id": 123456}

        # 4. /api/billing/checkout попадает под api_rate_limit_middleware
        monkeypatch.setattr(settings, "API_RATE_LIMIT_ENABLED", True)
        monkeypatch.setattr(settings, "API_ONBOARDING_RATE_LIMIT_PER_MIN", 2)
        from web.auth import onboarding_rate_limiter
        onboarding_rate_limiter._hits.clear()

        app = create_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.post("/api/billing/checkout", json={"plan_code": "plan_1m"})
            r2 = await client.post("/api/billing/checkout", json={"plan_code": "plan_1m"})
            r3 = await client.post("/api/billing/checkout", json={"plan_code": "plan_1m"})
            assert r1.status_code == 401
            assert r2.status_code == 401
            assert r3.status_code == 429
    finally:
        await dispose_test_pg_engine(eng)
