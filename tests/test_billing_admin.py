"""Тесты Sprint 5.1: админ-API подписок/платежей и контур enforcement (реальная PostgreSQL 18)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio

from core.config import settings
from core.database import get_session, init_db
from core.feature_flags import (
    FEATURE_REGISTRY,
    STAGE_BETA,
    STAGE_OFF,
    STAGE_PUBLIC,
    get_effective_stage,
    invalidate_feature_flags_cache,
    set_beta_testers,
    set_feature_override,
)
from core.models import Account, BotConfig, Payment
from core.subscription_enforcer import (
    SUBSCRIPTION_REQUIRED_MESSAGE,
    check_user_subscription_allowed,
    reset_enforcer_memory_state,
    run_subscription_enforcement_cycle,
)
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import create_app


@pytest_asyncio.fixture
async def billing_admin_env(monkeypatch):
    """Изолированная тестовая БД PostgreSQL 18 + FastAPI app с преднастроенным токеном админа."""
    engine = await create_test_pg_engine("billing_admin_51")
    await init_db(engine)

    from bot.handlers import bot_context
    prev_eng = getattr(bot_context, "db_engine", None)
    bot_context.db_engine = engine
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test-admin-secret-token-51")
    monkeypatch.setattr(settings, "ROBOKASSA_IS_TEST", True)
    monkeypatch.setattr("core.database.get_engine", lambda *a, **kw: engine)
    monkeypatch.setattr("core.db.engine.get_engine", lambda *a, **kw: engine)

    invalidate_feature_flags_cache()
    reset_enforcer_memory_state()

    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield SimpleNamespace(
            app=app,
            client=client,
            engine=engine,
            headers={"X-Admin-Token": "test-admin-secret-token-51"},
        )

    invalidate_feature_flags_cache()
    reset_enforcer_memory_state()
    bot_context.db_engine = prev_eng
    await dispose_test_pg_engine(engine)


def test_subscriptions_enforcement_default_stage_off():
    assert "subscriptions_enforcement" in FEATURE_REGISTRY
    assert FEATURE_REGISTRY["subscriptions_enforcement"]["default_stage"] == STAGE_OFF
    invalidate_feature_flags_cache()
    assert get_effective_stage("subscriptions_enforcement") == STAGE_OFF


def test_admin_billing_uses_canonical_prefix_and_no_legacy_path():
    from pathlib import Path
    from web.admin_routes import admin_router
    from web.routers.admin_billing import admin_billing_router

    assert admin_billing_router.prefix == f"{admin_router.prefix}/billing"
    assert admin_billing_router.prefix == "/api/v1/admin/billing"

    root = Path(__file__).resolve().parent.parent
    router_src = (root / "web" / "routers" / "admin_billing.py").read_text(encoding="utf-8")
    js_src = (root / "web" / "static" / "admin" / "admin_billing.js").read_text(encoding="utf-8")
    html_src = (root / "web" / "static" / "admin" / "index.html").read_text(encoding="utf-8")

    assert "/api/admin/billing" not in router_src
    assert "/api/admin/billing" not in js_src
    assert "adminFetch(" in js_src
    assert "admin_billing.js?v=" in html_src


@pytest.mark.asyncio
async def test_admin_billing_requires_auth(billing_admin_env):
    c = billing_admin_env.client
    for method, url, body in [
        ("GET", "/api/v1/admin/billing/overview", None),
        ("GET", "/api/v1/admin/billing/subscriptions", None),
        ("GET", "/api/v1/admin/billing/payments", None),
        ("POST", "/api/v1/admin/billing/subscriptions/grant", {"telegram_id": 101, "days": 30}),
        ("POST", "/api/v1/admin/billing/subscriptions/set-expiry", {"telegram_id": 101, "expires_at": "2030-01-01T00:00:00Z"}),
        ("POST", "/api/v1/admin/billing/subscriptions/revoke", {"telegram_id": 101}),
    ]:
        resp = await c.request(method, url, json=body)
        assert resp.status_code in (401, 403), f"{method} {url} -> {resp.status_code}"


@pytest.mark.asyncio
async def test_admin_grant_stacking_set_expiry_revoke_and_validation(billing_admin_env, caplog):
    c = billing_admin_env.client
    h = billing_admin_env.headers
    tg_id = 7001001

    # Validation bounds
    bad_low = await c.post("/api/v1/admin/billing/subscriptions/grant", headers=h, json={"telegram_id": tg_id, "days": 0})
    assert bad_low.status_code == 422
    bad_high = await c.post("/api/v1/admin/billing/subscriptions/grant", headers=h, json={"telegram_id": tg_id, "days": 3651})
    assert bad_high.status_code == 422

    with caplog.at_level(logging.INFO):
        r1 = await c.post(
            "/api/v1/admin/billing/subscriptions/grant",
            headers=h,
            json={"telegram_id": tg_id, "days": 10, "plan_code": "gift", "reason": "welcome"},
        )
        assert r1.status_code == 200
        sub1 = r1.json()["subscription"]
        assert sub1["status"] == "active"
        assert sub1["plan_code"] == "gift"
        exp1 = datetime.fromisoformat(sub1["expires_at"])

        # Stacking on active subscription
        r2 = await c.post(
            "/api/v1/admin/billing/subscriptions/grant",
            headers=h,
            json={"telegram_id": tg_id, "days": 20, "plan_code": "promo", "reason": "bonus"},
        )
        assert r2.status_code == 200
        sub2 = r2.json()["subscription"]
        exp2 = datetime.fromisoformat(sub2["expires_at"])
        delta_sec = (exp2 - exp1).total_seconds()
        assert abs(delta_sec - 20 * 86400) < 5

        # Set future expiry -> active
        future_iso = (datetime.now(timezone.utc) + timedelta(days=45)).replace(microsecond=0).isoformat()
        r3 = await c.post(
            "/api/v1/admin/billing/subscriptions/set-expiry",
            headers=h,
            json={"telegram_id": tg_id, "expires_at": future_iso, "plan_code": "manual", "reason": "adjust"},
        )
        assert r3.status_code == 200
        assert r3.json()["subscription"]["status"] == "active"

        # Set past expiry -> expired
        past_iso = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0).isoformat()
        r4 = await c.post(
            "/api/v1/admin/billing/subscriptions/set-expiry",
            headers=h,
            json={"telegram_id": tg_id, "expires_at": past_iso, "plan_code": "manual", "reason": "expire"},
        )
        assert r4.status_code == 200
        assert r4.json()["subscription"]["status"] == "expired"

        # Revoke -> canceled
        r5 = await c.post(
            "/api/v1/admin/billing/subscriptions/revoke",
            headers=h,
            json={"telegram_id": tg_id, "reason": "refund"},
        )
        assert r5.status_code == 200
        assert r5.json()["revoked"] is True
        sub5 = r5.json()["subscription"]
        assert sub5["status"] == "canceled"
        assert datetime.fromisoformat(sub5["expires_at"]) <= datetime.now(timezone.utc) + timedelta(seconds=2)

    assert "[BILLING_ADMIN]" in caplog.text


@pytest.mark.asyncio
async def test_admin_overview_filters_and_revenue_separation(billing_admin_env):
    eng = billing_admin_env.engine
    c = billing_admin_env.client
    h = billing_admin_env.headers

    async with get_session(eng) as session:
        session.add_all([
            Account(phone="+70001110001", owner_tg_id=1001, owner_username="alice", nickname="AliceG", status="active", is_active=True),
            Account(phone="+70001110002", owner_tg_id=1002, owner_username="bob", nickname="BobG", status="active", is_active=True),
            Account(phone="+70001110003", owner_tg_id=1003, owner_username="carol", nickname="CarolG", status="active", is_active=True),
            Account(phone="+70001110004", owner_tg_id=1004, owner_username="dave", nickname="DaveG", status="active", is_active=True),
        ])
        now = datetime.now(timezone.utc)
        session.add_all([
            Payment(telegram_id=1001, plan_code="plan_1m", duration_days=30, amount_rub=Decimal("299.00"), status="paid", is_test=False, source="miniapp", provider_payload={}, created_at=now, updated_at=now, paid_at=now),
            Payment(telegram_id=1002, plan_code="plan_3m", duration_days=90, amount_rub=Decimal("799.00"), status="paid", is_test=True, source="miniapp", provider_payload={}, created_at=now, updated_at=now, paid_at=now),
            Payment(telegram_id=1003, plan_code="plan_1m", duration_days=30, amount_rub=Decimal("299.00"), status="pending", is_test=False, source="miniapp", provider_payload={}, created_at=now, updated_at=now, paid_at=None),
        ])
        await session.commit()

    await c.post("/api/v1/admin/billing/subscriptions/grant", headers=h, json={"telegram_id": 1001, "days": 30, "plan_code": "plan_1m"})
    await c.post("/api/v1/admin/billing/subscriptions/grant", headers=h, json={"telegram_id": 1002, "days": 2, "plan_code": "plan_1m"})
    past_iso = (datetime.now(timezone.utc) - timedelta(days=5)).replace(microsecond=0).isoformat()
    await c.post("/api/v1/admin/billing/subscriptions/set-expiry", headers=h, json={"telegram_id": 1003, "expires_at": past_iso})

    ov = await c.get("/api/v1/admin/billing/overview", headers=h)
    assert ov.status_code == 200
    data = ov.json()
    assert data["active_count"] == 2
    assert data["expiring_3d_count"] == 1
    assert data["expired_or_canceled_count"] == 1
    assert data["live_paid_count"] == 1
    assert data["live_revenue_rub"] == "299.00"
    assert data["test_paid_count"] == 1
    assert data["pending_count"] == 1
    assert data["flags"]["subscriptions_enforcement"] == "off"

    assert (await c.get("/api/v1/admin/billing/subscriptions?status=active", headers=h)).json()["total"] == 2
    assert (await c.get("/api/v1/admin/billing/subscriptions?status=expiring", headers=h)).json()["total"] == 1
    assert (await c.get("/api/v1/admin/billing/subscriptions?status=expired", headers=h)).json()["total"] == 1
    assert (await c.get("/api/v1/admin/billing/subscriptions?status=none", headers=h)).json()["total"] == 1
    search_res = (await c.get("/api/v1/admin/billing/subscriptions?search=1002", headers=h)).json()
    assert search_res["total"] == 1
    assert search_res["items"][0]["telegram_id"] == 1002

    pay_live = (await c.get("/api/v1/admin/billing/payments?mode=live&status=paid", headers=h)).json()
    assert pay_live["total"] == 1
    assert pay_live["items"][0]["amount_rub"] == "299.00"
    pay_test = (await c.get("/api/v1/admin/billing/payments?mode=test&status=paid", headers=h)).json()
    assert pay_test["total"] == 1
    assert pay_test["items"][0]["is_test"] is True


@pytest.mark.asyncio
async def test_enforcement_off_vs_beta_on_and_audit_cycle(billing_admin_env):
    eng = billing_admin_env.engine
    c = billing_admin_env.client
    h = billing_admin_env.headers
    tg_id = 900123

    async with get_session(eng) as session:
        acc = Account(
            phone="+79990001234",
            owner_tg_id=tg_id,
            owner_username="enforced_user",
            nickname="Enforced",
            status="active",
            is_active=True,
        )
        session.add(acc)
        await session.flush()
        session.add(BotConfig(account_id=acc.id, is_paused=False))
        await session.commit()
        acc_id = acc.id

    # 1. OFF: user without subscription is allowed, audit is no-op
    await set_feature_override("subscriptions_enforcement", STAGE_OFF, engine=eng)
    ok_off, reason_off = await check_user_subscription_allowed(tg_id, engine=eng)
    assert (ok_off, reason_off) == (True, "enforcement_disabled")
    audit_off = await run_subscription_enforcement_cycle(db_engine=eng)
    assert audit_off["status"] == "disabled"
    assert audit_off["paused"] == 0

    # 2. BETA for specific user: blocked without subscription
    await set_beta_testers([str(tg_id)], engine=eng)
    await set_feature_override("subscriptions_enforcement", STAGE_BETA, engine=eng)
    ok_beta, reason_beta = await check_user_subscription_allowed(tg_id, engine=eng)
    assert (ok_beta, reason_beta) == (False, "subscription_required")

    # Audit pauses account and sends one-time notification (no duplicate on second tick)
    fake_bot = SimpleNamespace(send_message=AsyncMock())
    audit1 = await run_subscription_enforcement_cycle(db_engine=eng, bot=fake_bot)
    assert audit1["paused"] == 1
    assert fake_bot.send_message.await_count == 1

    audit2 = await run_subscription_enforcement_cycle(db_engine=eng, bot=fake_bot)
    assert audit2["paused"] == 0
    assert fake_bot.send_message.await_count == 1

    # Attempt to turn bot ON via PATCH /config is blocked with 403
    from web.routers import system as sys_router
    prev_get_rt = sys_router.get_runtime
    sys_router.get_runtime = lambda aid=1: SimpleNamespace(db_engine=eng, scheduler_controller=None)
    try:
        resp_block = await c.patch(f"/api/v1/config?account_id={acc_id}", headers=h, json={"is_paused": False})
        assert resp_block.status_code == 403
        assert SUBSCRIPTION_REQUIRED_MESSAGE in resp_block.json()["detail"]
    finally:
        sys_router.get_runtime = prev_get_rt

    # 3. Grant subscription via admin API -> access instantly restored & pause cleared
    r_grant = await c.post(
        "/api/v1/admin/billing/subscriptions/grant",
        headers=h,
        json={"telegram_id": tg_id, "days": 30, "plan_code": "manual"},
    )
    assert r_grant.status_code == 200
    ok_after, reason_after = await check_user_subscription_allowed(tg_id, engine=eng)
    assert (ok_after, reason_after) == (True, "active")

    async with get_session(eng) as session:
        acc_db = await session.get(Account, acc_id)
        assert acc_db.status == "active"

    # Public enforcement blocks non-subscribed users
    await set_feature_override("subscriptions_enforcement", STAGE_PUBLIC, engine=eng)
    ok_other, reason_other = await check_user_subscription_allowed(9999999, engine=eng)
    assert (ok_other, reason_other) == (False, "subscription_required")


@pytest.mark.asyncio
async def test_revoke_pauses_immediately_for_beta_username(billing_admin_env):
    """Регрессионный тест: revoke мгновенно ставит аккаунт на паузу (paused_accounts>=1), когда beta задан по username."""
    eng = billing_admin_env.engine
    c = billing_admin_env.client
    h = billing_admin_env.headers
    tg_id = 888444

    async with get_session(eng) as session:
        acc = Account(
            phone="+79998884444",
            owner_tg_id=tg_id,
            owner_username="username_only_tester",
            nickname="BetaTester",
            status="active",
            is_active=True,
        )
        session.add(acc)
        await session.flush()
        session.add(BotConfig(account_id=acc.id, is_paused=False))
        await session.commit()
        acc_id = acc.id

    await set_beta_testers(["username_only_tester"], engine=eng)
    await set_feature_override("subscriptions_enforcement", STAGE_BETA, engine=eng)

    # Сначала выдаем подписку
    r_grant = await c.post(
        "/api/v1/admin/billing/subscriptions/grant",
        headers=h,
        json={"telegram_id": tg_id, "days": 30, "plan_code": "manual"},
    )
    assert r_grant.status_code == 200

    # Снимаем подписку -> аккаунт должен быть остановлен МГНОВЕННО в этом же запросе
    r_revoke = await c.post(
        "/api/v1/admin/billing/subscriptions/revoke",
        headers=h,
        json={"telegram_id": tg_id, "reason": "instant_pause_check"},
    )
    assert r_revoke.status_code == 200
    body = r_revoke.json()
    assert body["revoked"] is True
    assert body["paused_accounts"] >= 1

    async with get_session(eng) as session:
        acc_db = await session.get(Account, acc_id)
        cfg_db = (await session.execute(
            __import__("sqlalchemy").select(BotConfig).where(BotConfig.account_id == acc_id)
        )).scalar_one()
        assert acc_db.status == "paused"
        assert cfg_db.is_paused is True
