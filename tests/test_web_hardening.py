import pytest
from fastapi.testclient import TestClient

from core.config import settings
from web.app import create_app, is_allowed_static_referer


def test_api_docs_disabled_by_default_and_configurable(monkeypatch):
    monkeypatch.setattr(settings, "EXPOSE_API_DOCS", False)
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404

    monkeypatch.setattr(settings, "EXPOSE_API_DOCS", True)
    app_with_docs = create_app()
    with TestClient(app_with_docs) as client_docs:
        assert client_docs.get("/docs").status_code == 200
        assert client_docs.get("/openapi.json").status_code == 200


def test_robots_txt_and_security_headers_without_x_frame_options(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "hardening_test_token")
    app = create_app()
    with TestClient(app) as client:
        robots = client.get("/robots.txt")
        assert robots.status_code == 200
        assert robots.headers.get("content-type", "").startswith("text/plain")
        assert "User-agent: *" in robots.text
        assert "Disallow: /" in robots.text

        for path in ("/", "/api/v1/server-health"):
            resp = client.get(path, headers={"X-Admin-Token": "hardening_test_token"})
            assert resp.status_code == 200
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
            assert resp.headers.get("Permissions-Policy") == "camera=(), microphone=(), geolocation=()"
            assert resp.headers.get("X-Robots-Tag") == "noindex, nofollow, noarchive"
            assert "X-Frame-Options" not in resp.headers
            assert "server" not in {k.lower() for k in resp.headers.keys()}


def test_static_hidden_files_and_sourcemaps_blocked():
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/static/.env").status_code == 404
        assert client.get("/static/.git/config").status_code == 404
        assert client.get("/static/app.js.map").status_code == 404
        assert client.get("/static/js/bosses_prisons.js.map").status_code == 404


def test_static_hotlink_protection_allows_webview_and_blocks_foreign(monkeypatch):
    monkeypatch.setattr(settings, "STATIC_HOTLINK_PROTECTION", True)
    app = create_app()
    img_path = "/static/assets/icons/achievement.png"

    with TestClient(app) as client:
        # Пустой / отсутствующий Referer должен проходить (мобильные WebView)
        assert client.get(img_path).status_code == 200
        assert client.get(img_path, headers={"Referer": ""}).status_code == 200

        # Домены Telegram должны проходить
        assert client.get(img_path, headers={"Referer": "https://web.telegram.org/"}).status_code == 200
        assert client.get(img_path, headers={"Referer": "https://webk.telegram.org/k/"}).status_code == 200
        assert client.get(img_path, headers={"Referer": "https://t.me/my_bot"}).status_code == 200

        # Собственный Host должен проходить
        assert client.get(
            img_path,
            headers={"Host": "zvezdoed.space", "Referer": "https://zvezdoed.space/"},
        ).status_code == 200

        # Явно чужой домен должен блокироваться с 403
        blocked = client.get(
            img_path,
            headers={"Host": "zvezdoed.space", "Referer": "https://evil-scraper.example/page"},
        )
        assert blocked.status_code == 403

    monkeypatch.setattr(settings, "STATIC_HOTLINK_PROTECTION", False)
    with TestClient(app) as client_off:
        assert client_off.get(
            img_path,
            headers={"Host": "zvezdoed.space", "Referer": "https://evil-scraper.example/page"},
        ).status_code == 200


def test_is_allowed_static_referer_helper():
    assert is_allowed_static_referer(None, "example.com") is True
    assert is_allowed_static_referer("   ", "example.com") is True
    assert is_allowed_static_referer("https://localhost:8080/test", "example.com") is True
    assert is_allowed_static_referer("https://web.telegram.org/", "example.com") is True
    assert is_allowed_static_referer("https://example.com:8443/app", "example.com") is True
    assert is_allowed_static_referer("https://other.site/img", "example.com") is False


def test_unhandled_500_exception_sanitized():
    app = create_app()

    async def _boom():
        raise RuntimeError("secret db error at /srv/app/core/db.py")

    app.add_api_route("/_test_boom", _boom, methods=["GET"])
    # Перемещаем тестовый роут перед mount("/", StaticFiles(...))
    app.router.routes.insert(0, app.router.routes.pop())

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/_test_boom")
        assert resp.status_code == 500
        assert resp.json() == {"detail": "Internal server error"}
        assert "/srv/app" not in resp.text
        assert "RuntimeError" not in resp.text
        assert "secret db error" not in resp.text


@pytest.mark.asyncio
async def test_global_http_429_handler_on_fartovy_spin(monkeypatch):
    """При httpx.HTTPStatusError(429) из /api/v1/fartovy/spin FastAPI возвращает 429 JSON, а не 500."""
    from types import SimpleNamespace
    import httpx
    from httpx import AsyncClient, ASGITransport
    from web.app import create_app
    from core.config import settings
    from web.routers import games as games_router

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_429_token")

    async def fake_spin(**kwargs):
        req = httpx.Request("POST", "https://game.test/api/slots-game/spin")
        resp = httpx.Response(429, json={"error": "Too Many Requests"}, request=req)
        raise httpx.HTTPStatusError("429 Too Many Requests", request=req, response=resp)

    fake_f_api = SimpleNamespace(spin=fake_spin)
    monkeypatch.setattr(games_router, "get_runtime", lambda aid: SimpleNamespace(fartovy_api=fake_f_api, db_engine=None))

    app = create_app()
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/api/v1/fartovy/spin?account_id=1", headers={"X-Admin-Token": "test_429_token"})
    assert resp.status_code == 429
    assert "ограничил частоту" in resp.json().get("detail", "")
