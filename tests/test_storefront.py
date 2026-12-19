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


def test_storefront_public_routes_noindex_and_zero_emoji():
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
        assert not _EMOJI_RE.search(resp.text), f"Emoji found on {route}"
        assert "—" not in resp.text, f"Em dash found on {route}"

    css_resp = client.get("/obwak/assets/storefront.css")
    assert css_resp.status_code == 200
    assert "text/css" in css_resp.headers.get("content-type", "")
    assert "--copper" in css_resp.text


def test_storefront_plans_requisites_and_offer_clean():
    app = create_app()
    client = TestClient(app)

    assert len(BILLING_PLANS) == 4
    idx = client.get("/obwak").text
    for price in ("169", "449", "799", "1 490"):
        assert price in idx
    assert "344208863705" in idx
    assert "obwakbot@gmail.com" in idx
    assert "+7 961 677-43-04" in idx
    assert "/obwak/offer" in idx
    assert "/obwak/privacy" in idx

    offer = client.get("/obwak/offer").text
    assert "оказываемых Заказчиком" not in offer
    assert "оказываемых Заказчику" in offer
    assert "ОГРН/ОГРНИП" not in offer


def test_storefront_dynamic_executor_and_xss_escaping(monkeypatch):
    app = create_app()
    client = TestClient(app)

    raw_name = 'Тестовый <script>alert("xss")</script> (НПД)'
    monkeypatch.setattr(settings, "LEGAL_EXECUTOR_NAME", raw_name)
    for route in ("/obwak", "/obwak/offer", "/obwak/privacy"):
        body = client.get(route).text
        assert "<script>alert(" not in body
        assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in body

    succ = client.get("/obwak/billing/success", params={"InvId": "<script>alert(1)</script>", "OutSum": "169"}).text
    assert "<script>alert(1)</script>" not in succ
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in succ


def test_subscriptions_billing_feature_flag_beta():
    assert "subscriptions_billing" in FEATURE_REGISTRY
    flag = FEATURE_REGISTRY["subscriptions_billing"]
    assert flag["default_stage"] == STAGE_BETA
