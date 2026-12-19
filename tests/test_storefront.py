import re

from fastapi.testclient import TestClient

from core.config import BILLING_PLANS, settings
from core.feature_flags import FEATURE_REGISTRY, STAGE_BETA
from web.app import create_app

_EMOJI_RE = re.compile(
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


def test_storefront_public_routes_noindex_favicon_and_zero_emoji():
    app = create_app()
    client = TestClient(app)

    html_routes = (
        "/obwak",
        "/obwak/offer",
        "/obwak/privacy",
        "/obwak/billing/success",
        "/obwak/billing/fail",
    )
    for route in html_routes:
        resp = client.get(route)
        assert resp.status_code == 200, f"{route} returned {resp.status_code}"
        assert "text/html" in resp.headers.get("content-type", "")
        assert '<meta name="robots" content="noindex, nofollow">' in resp.text
        assert '<link rel="icon" href="/obwak/assets/favicon.ico"' in resp.text
        assert '<img class="sf-brand-logo" src="/obwak/assets/brand-logo.svg"' in resp.text
        assert "zvezdoed.space" not in resp.text.lower()
        assert not _EMOJI_RE.search(resp.text), f"Emoji found on {route}"
        assert "—" not in resp.text, f"Em dash found on {route}"
        assert "961 677-43-04" not in resp.text
        assert "Телефон:" not in resp.text
        assert "тюряг" not in resp.text.lower()

    css_resp = client.get("/obwak/assets/storefront.css")
    assert css_resp.status_code == 200
    assert "text/css" in css_resp.headers.get("content-type", "")
    assert "--copper" in css_resp.text

    fav_resp = client.get("/obwak/assets/favicon.ico")
    assert fav_resp.status_code == 200
    assert len(fav_resp.content) > 0
    assert fav_resp.headers.get("content-type", "").split(";")[0].strip() in (
        "image/x-icon",
        "image/vnd.microsoft.icon",
    )

    logo_resp = client.get("/obwak/assets/brand-logo.svg")
    assert logo_resp.status_code == 200
    assert len(logo_resp.content) > 0
    assert logo_resp.headers.get("content-type", "").split(";")[0].strip() == "image/svg+xml"


def test_storefront_plans_requisites_and_updated_legal_texts():
    app = create_app()
    client = TestClient(app)

    assert len(BILLING_PLANS) == 4
    for route in ("/obwak", "/obwak/offer", "/obwak/privacy", "/obwak/billing/fail"):
        body = client.get(route).text
        assert "@wick_mode" in body
        assert "https://t.me/wick_mode" in body
        assert "obwakbot@gmail.com" in body
        assert "344208863705" in body

    idx = client.get("/obwak").text
    assert "24/7" not in idx
    assert "игровых профилей" in idx
    assert "1 Telegram-аккаунт = 1 игровой профиль" in idx
    assert "1 аккаунта Telegram и 1 подключенного игрового профиля" in idx
    for price in ("169", "449", "799", "1 490"):
        assert price in idx
    assert "/obwak/offer" in idx
    assert "/obwak/privacy" in idx

    offer = client.get("/obwak/offer").text
    assert "24/7" not in offer
    assert "оказываемых Заказчиком" not in offer
    assert "ОГРН/ОГРНИП" not in offer
    assert "as is" in offer
    assert "один аккаунт Telegram и один" in offer
    assert "подключенный игровой профиль" in offer
    assert "полных неиспользованных календарных дней" in offer
    assert "до момента" in offer and "оплаты ознакомился" in offer
    assert "24 часов" in offer

    privacy = client.get("/obwak/privacy").text
    assert "идентификаторы и технические параметры подключаемых пользователем профилей" in privacy


def test_storefront_dynamic_contacts_and_xss_escaping(monkeypatch):
    app = create_app()
    client = TestClient(app)

    raw_name = 'Тестовый <script>alert("xss")</script> (НПД)'
    raw_phone = '+7 900 <script>1</script>'
    raw_tg = '@bad<script>x</script>'
    monkeypatch.setattr(settings, "LEGAL_EXECUTOR_NAME", raw_name)
    monkeypatch.setattr(settings, "LEGAL_CONTACT_PHONE", raw_phone)
    monkeypatch.setattr(settings, "LEGAL_SUPPORT_TELEGRAM", raw_tg)

    for route in ("/obwak", "/obwak/offer", "/obwak/privacy"):
        body = client.get(route).text
        assert "<script>alert(" not in body
        assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in body
        assert "Телефон:" in body
        assert "<script>1</script>" not in body
        assert "&lt;script&gt;1&lt;/script&gt;" in body
        assert "<script>x</script>" not in body
        assert "&lt;script&gt;x&lt;/script&gt;" in body

    succ = client.get("/obwak/billing/success", params={"InvId": "<script>alert(1)</script>", "OutSum": "169"}).text
    assert "<script>alert(1)</script>" not in succ
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in succ


def test_subscriptions_billing_feature_flag_beta():
    assert "subscriptions_billing" in FEATURE_REGISTRY
    flag = FEATURE_REGISTRY["subscriptions_billing"]
    assert flag["default_stage"] == STAGE_BETA


def test_storefront_service_bot_username_isolation_and_escaping(monkeypatch):
    app = create_app()
    client = TestClient(app)

    monkeypatch.setattr(settings, "BOT_USERNAME", "true_prison_bot")
    monkeypatch.setattr(settings, "SERVICE_BOT_USERNAME", "obwak_bot")

    succ = client.get("/obwak/billing/success").text
    assert "https://t.me/obwak_bot" in succ
    assert "true_prison_bot" not in succ

    for route in ("/obwak", "/obwak/offer", "/obwak/privacy", "/obwak/billing/fail"):
        assert "true_prison_bot" not in client.get(route).text

    monkeypatch.setattr(settings, "SERVICE_BOT_USERNAME", "@custom_obwak_bot")
    succ_custom = client.get("/obwak/billing/success").text
    assert "https://t.me/custom_obwak_bot" in succ_custom
    assert "https://t.me/@" not in succ_custom

    monkeypatch.setattr(settings, "SERVICE_BOT_USERNAME", '@bot<script>1</script>')
    succ_xss = client.get("/obwak/billing/success").text
    assert "<script>1</script>" not in succ_xss
    assert "&lt;script&gt;1&lt;/script&gt;" in succ_xss
