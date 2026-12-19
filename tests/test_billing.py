from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
import urllib.parse

from httpx import ASGITransport, AsyncClient
import pytest

from core.config import settings
from core.database import get_session, init_db
from core.db.billing_repo import (
    confirm_payment_and_extend_subscription,
    create_pending_payment,
    get_payment_by_id,
    get_subscription_by_telegram_id,
)
from core.feature_flags import invalidate_feature_flags_cache
from core.models import Subscription
from services.billing import (
    RobokassaConfigError,
    build_robokassa_payment_url,
    verify_robokassa_result_signature,
)
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import create_app


def _make_result_sig(raw_out_sum: str, inv_id: int, password_2: str, shp: dict | None = None) -> str:
    parts = [raw_out_sum, str(inv_id), password_2]
    if shp:
        for k in sorted(shp.keys()):
            parts.append(f"{k}={shp[k]}")
    return hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()


def test_robokassa_payment_url_test_and_live_modes():
    test_cfg = SimpleNamespace(
        ROBOKASSA_MERCHANT_LOGIN="obwakbot",
        ROBOKASSA_IS_TEST=True,
        ROBOKASSA_TEST_PASSWORD_1="test_p1",
        ROBOKASSA_TEST_PASSWORD_2="test_p2",
        ROBOKASSA_PASSWORD_1="live_p1",
        ROBOKASSA_PASSWORD_2="live_p2",
        ROBOKASSA_PAYMENT_URL="https://auth.robokassa.ru/Merchant/Index.aspx",
    )
    url_test, is_test = build_robokassa_payment_url(
        inv_id=42,
        amount_rub=Decimal("169.00"),
        description="Подписка Общак Бот - 1 месяц",
        shp_params={"Shp_tg_id": "12345", "Shp_plan": "plan_1m"},
        cfg=test_cfg,
    )
    assert is_test is True
    q_test = urllib.parse.parse_qs(urllib.parse.urlsplit(url_test).query)
    assert q_test["IsTest"] == ["1"]
    assert q_test["MerchantLogin"] == ["obwakbot"]
    assert q_test["OutSum"] == ["169.00"]
    assert q_test["InvId"] == ["42"]
    exp_test = hashlib.sha256(
        "obwakbot:169.00:42:test_p1:Shp_plan=plan_1m:Shp_tg_id=12345".encode("utf-8")
    ).hexdigest()
    assert q_test["SignatureValue"] == [exp_test]

    live_cfg = SimpleNamespace(**{**test_cfg.__dict__, "ROBOKASSA_IS_TEST": False})
    url_live, is_test_live = build_robokassa_payment_url(
        inv_id=43,
        amount_rub=Decimal("449.00"),
        description="Подписка Общак Бот - 3 месяца",
        shp_params={"Shp_plan": "plan_3m"},
        cfg=live_cfg,
    )
    assert is_test_live is False
    q_live = urllib.parse.parse_qs(urllib.parse.urlsplit(url_live).query)
    assert "IsTest" not in q_live
    exp_live = hashlib.sha256(
        "obwakbot:449.00:43:live_p1:Shp_plan=plan_3m".encode("utf-8")
    ).hexdigest()
    assert q_live["SignatureValue"] == [exp_live]

    bad_cfg = SimpleNamespace(**{**test_cfg.__dict__, "ROBOKASSA_TEST_PASSWORD_1": ""})
    with pytest.raises(RobokassaConfigError):
        build_robokassa_payment_url(inv_id=1, amount_rub=Decimal("169.00"), description="x", cfg=bad_cfg)


def test_verify_robokassa_result_signature_raw_out_sum_and_shp():
    p2 = "secret_pass_2"
    shp = {"Shp_tg_id": "999", "Shp_plan": "plan_1m"}
    sig_2dec = _make_result_sig("169.00", 10, p2, shp)
    sig_6dec = _make_result_sig("169.000000", 10, p2, shp)

    assert verify_robokassa_result_signature(
        raw_out_sum="169.00", raw_inv_id="10", received_signature=sig_2dec.upper(), password_2=p2, shp_params=shp
    ) is True
    assert verify_robokassa_result_signature(
        raw_out_sum="169.000000", raw_inv_id="10", received_signature=sig_6dec, password_2=p2, shp_params=shp
    ) is True
    # Tampered amount / InvId / Shp / password
    assert verify_robokassa_result_signature(
        raw_out_sum="169.01", raw_inv_id="10", received_signature=sig_2dec, password_2=p2, shp_params=shp
    ) is False
    assert verify_robokassa_result_signature(
        raw_out_sum="169.00", raw_inv_id="11", received_signature=sig_2dec, password_2=p2, shp_params=shp
    ) is False
    assert verify_robokassa_result_signature(
        raw_out_sum="169.00", raw_inv_id="10", received_signature=sig_2dec, password_2=p2, shp_params={"Shp_plan": "plan_12m", "Shp_tg_id": "999"}
    ) is False
    assert verify_robokassa_result_signature(
        raw_out_sum="169.00", raw_inv_id="10", received_signature=sig_2dec, password_2="wrong", shp_params=shp
    ) is False


@pytest.mark.asyncio
async def test_robokassa_webhook_lifecycle_idempotency_stacking_and_forgery(monkeypatch):
    from bot.handlers import bot_context

    eng = await create_test_pg_engine("billing_webhook")
    orig_engine = bot_context.db_engine
    orig_bot = getattr(bot_context, "bot", None)
    bot_context.db_engine = eng
    fake_bot = AsyncMock()
    bot_context.bot = fake_bot
    monkeypatch.setattr(settings, "ROBOKASSA_MERCHANT_LOGIN", "obwakbot")
    monkeypatch.setattr(settings, "ROBOKASSA_IS_TEST", True)
    monkeypatch.setattr(settings, "ROBOKASSA_TEST_PASSWORD_1", "tp1")
    monkeypatch.setattr(settings, "ROBOKASSA_TEST_PASSWORD_2", "tp2")

    try:
        await init_db(eng)
        app = create_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            p1 = await create_pending_payment(
                telegram_id=5001, plan_code="plan_1m", duration_days=30, amount_rub=Decimal("169.00"), is_test=True, engine=eng
            )

            # GET /obwak/billing/success НЕ активирует заказ
            r_succ = await client.get(f"/obwak/billing/success?InvId={p1.id}&OutSum=169.00")
            assert r_succ.status_code == 200
            assert (await get_payment_by_id(p1.id, engine=eng)).status == "pending"

            # Неверная подпись -> 400
            r_bad = await client.post(
                "/obwak/billing/result",
                data={"OutSum": "169.00", "InvId": str(p1.id), "SignatureValue": "deadbeef"},
            )
            assert r_bad.status_code == 400
            assert (await get_payment_by_id(p1.id, engine=eng)).status == "pending"

            # Несовпадение суммы -> 400
            sig_wrong_sum = _make_result_sig("100.00", p1.id, "tp2")
            r_amt = await client.post(
                "/obwak/billing/result",
                data={"OutSum": "100.00", "InvId": str(p1.id), "SignatureValue": sig_wrong_sum},
            )
            assert r_amt.status_code == 400
            assert (await get_payment_by_id(p1.id, engine=eng)).status == "pending"

            # Несуществующий InvId -> 404
            sig_missing = _make_result_sig("169.00", 999999, "tp2")
            r_nf = await client.post(
                "/obwak/billing/result",
                data={"OutSum": "169.00", "InvId": "999999", "SignatureValue": sig_missing},
            )
            assert r_nf.status_code == 404

            # Валидная оплата (OutSum с 6 знаками после запятой)
            shp = {"Shp_plan": "plan_1m", "Shp_tg_id": "5001"}
            sig_ok = _make_result_sig("169.000000", p1.id, "tp2", shp)
            r_ok = await client.post(
                "/obwak/billing/result",
                data={"OutSum": "169.000000", "InvId": str(p1.id), "SignatureValue": sig_ok, **shp},
            )
            assert r_ok.status_code == 200
            assert r_ok.text == f"OK{p1.id}"
            assert fake_bot.send_message.await_count == 1
            pay1_after = await get_payment_by_id(p1.id, engine=eng)
            assert pay1_after.status == "paid"
            assert "tp2" not in str(pay1_after.provider_payload)

            sub1 = await get_subscription_by_telegram_id(5001, engine=eng)
            assert sub1 is not None and sub1.status == "active"
            exp1 = sub1.expires_at

            # Повторный вебхук -> идемпотентный OK{InvId}, срок НЕ растет, дубль уведомления НЕ уходит
            r_dup = await client.post(
                "/obwak/billing/result",
                data={"OutSum": "169.000000", "InvId": str(p1.id), "SignatureValue": sig_ok, **shp},
            )
            assert r_dup.status_code == 200
            assert r_dup.text == f"OK{p1.id}"
            assert fake_bot.send_message.await_count == 1
            sub1_dup = await get_subscription_by_telegram_id(5001, engine=eng)
            assert sub1_dup.expires_at == exp1

            # Stacking: оплата нового заказа при активной подписке прибавляет 90 дней к exp1
            p2 = await create_pending_payment(
                telegram_id=5001, plan_code="plan_3m", duration_days=90, amount_rub=Decimal("449.00"), is_test=True, engine=eng
            )
            sig_ok2 = _make_result_sig("449.00", p2.id, "tp2")
            r_ok2 = await client.post(
                "/obwak/billing/result",
                data={"OutSum": "449.00", "InvId": str(p2.id), "SignatureValue": sig_ok2},
            )
            assert r_ok2.status_code == 200
            assert r_ok2.text == f"OK{p2.id}"
            sub2 = await get_subscription_by_telegram_id(5001, engine=eng)
            assert (sub2.expires_at - exp1).days == 90

            # Продление истекшей подписки считается от now_utc
            past = datetime.now(timezone.utc) - timedelta(days=10)
            async with get_session(eng) as session:
                row = await session.get(Subscription, 5001)
                row.expires_at = past
                await session.commit()
            p3 = await create_pending_payment(
                telegram_id=5001, plan_code="plan_1m", duration_days=30, amount_rub=Decimal("169.00"), is_test=True, engine=eng
            )
            now_fixed = datetime.now(timezone.utc)
            res3 = await confirm_payment_and_extend_subscription(
                inv_id=p3.id, received_out_sum=Decimal("169.00"), engine=eng, now_utc=now_fixed
            )
            assert res3["result"] == "paid"
            sub3 = await get_subscription_by_telegram_id(5001, engine=eng)
            assert abs((sub3.expires_at - (now_fixed + timedelta(days=30))).total_seconds()) < 2
    finally:
        bot_context.bot = orig_bot
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_billing_api_auth_feature_flag_and_checkout(monkeypatch):
    from bot.handlers import bot_context
    from web.auth import AuthPrincipal

    eng = await create_test_pg_engine("billing_api")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = eng
    invalidate_feature_flags_cache()
    monkeypatch.setattr(settings, "ROBOKASSA_MERCHANT_LOGIN", "obwakbot")
    monkeypatch.setattr(settings, "ROBOKASSA_IS_TEST", True)
    monkeypatch.setattr(settings, "ROBOKASSA_TEST_PASSWORD_1", "tp1")
    monkeypatch.setattr(settings, "ROBOKASSA_TEST_PASSWORD_2", "tp2")

    try:
        await init_db(eng)
        app = create_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1) Без авторизации -> 401
            monkeypatch.setattr("web.routers.billing.resolve_auth_principal", AsyncMock(return_value=None))
            assert (await client.get("/api/billing/status")).status_code == 401
            assert (await client.post("/api/billing/checkout", json={"plan_code": "plan_1m"})).status_code == 401

            # 2) Обычный пользователь при beta-флаге subscriptions_billing -> billing_enabled=False, checkout=403
            regular = AuthPrincipal(
                actor_type="tg_user",
                is_superadmin=False,
                tg_id=777001,
                tg_username="regular_guy",
                account_id=2,
                account_status="active",
                role="user",
                tier="free",
            )
            monkeypatch.setattr("web.routers.billing.resolve_auth_principal", AsyncMock(return_value=regular))
            r_st_reg = await client.get("/api/billing/status")
            assert r_st_reg.status_code == 200
            st_body = r_st_reg.json()
            assert st_body["billing_enabled"] is False
            assert len(st_body["plans"]) == 4
            assert (await client.post("/api/billing/checkout", json={"plan_code": "plan_1m"})).status_code == 403

            # 3) Разрешенный пользователь (бета-тестер / superadmin) -> checkout=200 + невалидный plan_code=400
            beta_user = AuthPrincipal(
                actor_type="tg_superadmin",
                is_superadmin=True,
                tg_id=777002,
                tg_username="wick_mode",
                account_id=1,
                account_status="active",
                role="superadmin",
                tier="admin",
            )
            monkeypatch.setattr("web.routers.billing.resolve_auth_principal", AsyncMock(return_value=beta_user))
            r_bad_plan = await client.post("/api/billing/checkout", json={"plan_code": "nonexistent"})
            assert r_bad_plan.status_code == 400

            r_chk = await client.post("/api/billing/checkout", json={"plan_code": "plan_6m"})
            assert r_chk.status_code == 200
            chk = r_chk.json()
            assert chk["plan_code"] == "plan_6m"
            assert chk["amount_rub"] == "799.00"
            assert chk["is_test"] is True
            assert "MerchantLogin=obwakbot" in chk["payment_url"]
            assert f"InvId={chk['inv_id']}" in chk["payment_url"]
            assert "SignatureValue=" in chk["payment_url"]
            pay = await get_payment_by_id(chk["inv_id"], engine=eng)
            assert pay is not None and pay.telegram_id == 777002 and pay.status == "pending"
    finally:
        invalidate_feature_flags_cache()
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(eng)


def test_billing_miniapp_ui_wiring_and_zero_emoji():
    import re
    from pathlib import Path

    emoji_re = re.compile(
        "["
        "\U0001F300-\U0001F5FF"
        "\U0001F600-\U0001F64F"
        "\U0001F680-\U0001F6FF"
        "\U0001F700-\U0001F77F"
        "\U0001F780-\U0001F7FF"
        "\U0001F800-\U0001F8FF"
        "\U0001F900-\U0001F9FF"
        "\U0001FA00-\U0001FA6F"
        "\U0001FA70-\U0001FAFF"
        "\U00002600-\U000027BF"
        "]+"
    )
    root = Path(__file__).resolve().parent.parent
    index_html = (root / "web" / "static" / "index.html").read_text(encoding="utf-8")
    billing_js = (root / "web" / "static" / "js" / "billing.js").read_text(encoding="utf-8")
    styles_css = (root / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    app_js = (root / "web" / "static" / "app.js").read_text(encoding="utf-8")

    # Изолированное подключение и скрытое состояние по умолчанию
    assert 'src="js/billing.js' in index_html
    assert 'id="header-sub-pill" class="header-sub-pill is-inactive" hidden' in index_html
    assert 'sub-pill-text-short' in index_html
    assert 'sub-pill-text-full' in index_html
    assert 'sub-pill-dot' in index_html
    assert 'id="drawer-item-billing" class="drawer-item" data-sec="billing" hidden' in index_html
    assert 'id="sec-billing"' in index_html
    assert 'id="billing-agree-checkbox"' in index_html
    assert 'id="btn-billing-checkout"' in index_html

    # Бюджет app.js (< 1200 строк)
    assert len(app_js.splitlines()) < 1200
    assert 'billing: "Подписка"' in app_js

    # Компактный однострочный мини-чип (без полноширинной второй строки) и ноль эмодзи
    css_start = styles_css.index("BILLING / SUBSCRIPTION INDICATOR")
    billing_css = styles_css[css_start:]
    assert "#header-sub-pill" in billing_css
    assert "flex-basis: 100%" not in billing_css
    assert "flex: 0 0 100%" not in billing_css
    assert "width: 100%;" not in billing_css.split(".billing-test-badge")[0]
    assert "@media (min-width: 1100px)" in billing_css
    assert "@media (max-width: 429px)" in billing_css
    assert 'pill.setAttribute("title", tooltip)' in billing_js
    assert 'pill.setAttribute("aria-label", tooltip)' in billing_js
    assert "formatSubDayMonth" in billing_js
    assert not emoji_re.search(billing_js)
    sec_start = index_html.index('id="sec-billing"')
    sec_end = index_html.index("</section>", sec_start)
    assert not emoji_re.search(index_html[sec_start:sec_end])
    assert not emoji_re.search(billing_css)


@pytest.mark.asyncio
async def test_billing_info_and_warning_logs_without_secrets(monkeypatch, caplog):
    import logging
    from bot.handlers import bot_context
    from services.billing import create_checkout, process_robokassa_result

    eng = await create_test_pg_engine("billing_logs")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = eng
    monkeypatch.setattr(settings, "ROBOKASSA_MERCHANT_LOGIN", "obwakbot")
    monkeypatch.setattr(settings, "ROBOKASSA_IS_TEST", True)
    monkeypatch.setattr(settings, "ROBOKASSA_TEST_PASSWORD_1", "SUPER_SECRET_P1")
    monkeypatch.setattr(settings, "ROBOKASSA_TEST_PASSWORD_2", "SUPER_SECRET_P2")

    try:
        await init_db(eng)
        with caplog.at_level(logging.INFO, logger="services.billing"):
            chk = await create_checkout(telegram_id=88001, plan_code="plan_1m", source="miniapp", engine=eng)
            inv_id = chk["inv_id"]
            assert any("[BILLING] Checkout created:" in r.message and f"inv_id={inv_id}" in r.message for r in caplog.records)

            # amount_mismatch -> WARNING
            sig_bad_amt = _make_result_sig("100.00", inv_id, "SUPER_SECRET_P2")
            r_amt = await process_robokassa_result(
                {"OutSum": "100.00", "InvId": str(inv_id), "SignatureValue": sig_bad_amt},
                engine=eng,
            )
            assert r_amt["ok"] is False
            assert any(
                r.levelno == logging.WARNING and "[BILLING] Payment confirmation rejected:" in r.message and "amount_mismatch" in r.message
                for r in caplog.records
            )

            # Успешная оплата -> INFO
            sig_ok = _make_result_sig("169.00", inv_id, "SUPER_SECRET_P2")
            r_ok = await process_robokassa_result(
                {"OutSum": "169.00", "InvId": str(inv_id), "SignatureValue": sig_ok},
                engine=eng,
                bot=AsyncMock(),
            )
            assert r_ok["ok"] is True
            assert any(
                r.levelno == logging.INFO and "[BILLING] Payment confirmed:" in r.message and f"inv_id={inv_id}" in r.message
                for r in caplog.records
            )

            # Повторный вебхук -> INFO already paid
            r_dup = await process_robokassa_result(
                {"OutSum": "169.00", "InvId": str(inv_id), "SignatureValue": sig_ok},
                engine=eng,
                bot=AsyncMock(),
            )
            assert r_dup["result"] == "already_paid"
            assert any(
                r.levelno == logging.INFO and "[BILLING] Duplicate ResultURL ignored (already paid):" in r.message
                for r in caplog.records
            )

            joined = "\n".join(r.message for r in caplog.records)
            assert "SUPER_SECRET_P1" not in joined
            assert "SUPER_SECRET_P2" not in joined
            assert sig_ok not in joined
            assert sig_bad_amt not in joined
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(eng)


def test_sprint52_billing_toggle_lock_and_square_pill_css():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    js_src = (root / "web" / "static" / "js" / "billing.js").read_text(encoding="utf-8")
    css_src = (root / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    html_src = (root / "web" / "static" / "index.html").read_text(encoding="utf-8")

    # Capture-phase blocking & auto-off sync in billing.js
    assert "syncBotToggleWithSubscription" in js_src
    assert 'addEventListener("click", _guardMasterToggleEvent, true)' in js_src
    assert 'addEventListener("change", _guardMasterToggleEvent, true)' in js_src
    assert "enforcement_enabled" in js_src
    assert "js/billing.js?v=20261219_03" in html_src

    # Square proportions & top-right dot without overlapping shield
    assert "min-width: 30px;" in css_src
    assert "flex: 0 0 30px;" in css_src
    assert "top: 3px;" in css_src
    assert "right: 3px;" in css_src
    assert "box-shadow: 0 0 0 1.5px" in css_src


@pytest.mark.asyncio
async def test_billing_status_exposes_enforcement_enabled(monkeypatch):
    from bot.handlers import bot_context
    from core.feature_flags import STAGE_BETA, STAGE_OFF, STAGE_PUBLIC, set_beta_testers, set_feature_override
    from web.auth import AuthPrincipal

    eng = await create_test_pg_engine("billing_enf_flag")
    await init_db(eng)
    orig_engine = getattr(bot_context, "db_engine", None)
    bot_context.db_engine = eng
    invalidate_feature_flags_cache()

    fake_principal = SimpleNamespace(
        account_id=1,
        tg_id=555777,
        tg_username="beta_sub_user",
        is_superadmin=False,
    )
    monkeypatch.setattr("web.routers.billing.resolve_auth_principal", AsyncMock(return_value=fake_principal))

    try:
        app = create_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await set_feature_override("subscriptions_enforcement", STAGE_OFF, engine=eng)
            r_off = await client.get("/api/billing/status")
            assert r_off.status_code == 200
            assert r_off.json()["enforcement_enabled"] is False

            await set_beta_testers(["beta_sub_user"], engine=eng)
            await set_feature_override("subscriptions_enforcement", STAGE_BETA, engine=eng)
            r_beta = await client.get("/api/billing/status")
            assert r_beta.status_code == 200
            assert r_beta.json()["enforcement_enabled"] is True

            await set_feature_override("subscriptions_enforcement", STAGE_PUBLIC, engine=eng)
            r_pub = await client.get("/api/billing/status")
            assert r_pub.status_code == 200
            assert r_pub.json()["enforcement_enabled"] is True
    finally:
        invalidate_feature_flags_cache()
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(eng)
