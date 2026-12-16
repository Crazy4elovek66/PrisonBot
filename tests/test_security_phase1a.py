import asyncio
import hashlib
import hmac
import json
import time
import urllib.parse
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from client.auth_provider import AuthProvider
from core.asset_cache import AssetCacheManager
from core.config import settings
from core.crypto import ENC_PREFIX, decrypt_secret, encrypt_secret, is_encrypted_secret
from core.database import get_session, init_db
from core.models import Account, SessionData
from web.app import SSEAwareGZipMiddleware, create_app
from web.auth import (
    _LIVE_TICKETS,
    admin_login_rate_limiter,
    get_client_ip,
    issue_live_ticket,
    validate_telegram_init_data,
)
from web.routes import _ASSET_NEGATIVE_CACHE, _AssetProxyRateLimiter, asset_proxy_rate_limiter
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


@pytest.fixture(autouse=True)
def _restore_bot_context_and_limiters():
    from bot.handlers import bot_context

    snapshot = dict(bot_context.__dict__)
    try:
        yield
    finally:
        bot_context.__dict__.clear()
        bot_context.__dict__.update(snapshot)
        admin_login_rate_limiter.clear_all()
        asset_proxy_rate_limiter.clear_all()
        _LIVE_TICKETS.clear()


def _build_signed_init_data(bot_token: str, user_id: int, auth_date: int) -> str:
    params = {
        "auth_date": str(auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": user_id, "first_name": "Tester"}, separators=(",", ":")),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = sig
    return urllib.parse.urlencode(params)


def test_telegram_init_data_auth_date_validation():
    bot_token = "123456:TEST_BOT_TOKEN"
    admin_id = 424242
    now = 1_700_000_000

    fresh = _build_signed_init_data(bot_token, admin_id, now - 30)
    assert validate_telegram_init_data(fresh, bot_token, admin_id, max_age_sec=86400, now_ts=now) is True

    expired = _build_signed_init_data(bot_token, admin_id, now - 90000)
    assert validate_telegram_init_data(expired, bot_token, admin_id, max_age_sec=86400, now_ts=now) is False

    future = _build_signed_init_data(bot_token, admin_id, now + 300)
    assert validate_telegram_init_data(future, bot_token, admin_id, max_age_sec=86400, now_ts=now) is False

    # Missing auth_date (re-signed without auth_date)
    params_no_date = {"user": json.dumps({"id": admin_id}, separators=(",", ":"))}
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(params_no_date.items()))
    sk = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    params_no_date["hash"] = hmac.new(sk, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
    assert validate_telegram_init_data(urllib.parse.urlencode(params_no_date), bot_token, admin_id, now_ts=now) is False


def test_get_client_ip_trusted_proxies_and_spoofing(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "127.0.0.1,::1,testclient")

    untrusted_req = MagicMock()
    untrusted_req.client = MagicMock(host="198.51.100.7")
    untrusted_req.headers = {"x-forwarded-for": "1.2.3.4", "x-real-ip": "5.6.7.8"}
    assert get_client_ip(untrusted_req) == "198.51.100.7"

    trusted_xff_req = MagicMock()
    trusted_xff_req.client = MagicMock(host="127.0.0.1")
    trusted_xff_req.headers = {"x-forwarded-for": "1.1.1.1, 203.0.113.55"}
    assert get_client_ip(trusted_xff_req) == "203.0.113.55"

    trusted_real_ip_req = MagicMock()
    trusted_real_ip_req.client = MagicMock(host="127.0.0.1")
    trusted_real_ip_req.headers = {"x-real-ip": "203.0.113.99", "x-forwarded-for": "1.1.1.1"}
    assert get_client_ip(trusted_real_ip_req) == "203.0.113.99"


def test_admin_login_rate_limiter_ignores_spoofed_xff(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_test_token_123")
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "127.0.0.1")
    admin_login_rate_limiter.clear_all()

    app = create_app()
    with TestClient(app) as client:
        for i in range(4):
            resp = client.post(
                "/api/v1/admin/auth/login",
                json={"token": f"wrong_{i}"},
                headers={"X-Forwarded-For": f"10.0.0.{i + 1}"},
            )
            assert resp.status_code == 401

        fifth = client.post(
            "/api/v1/admin/auth/login",
            json={"token": "wrong_4"},
            headers={"X-Forwarded-For": "10.0.0.5"},
        )
        assert fifth.status_code == 429

        blocked = client.post(
            "/api/v1/admin/auth/login",
            json={"token": "strong_test_token_123"},
            headers={"X-Forwarded-For": "10.0.0.99"},
        )
        assert blocked.status_code == 429

    admin_login_rate_limiter.clear_all()


def test_query_tokens_rejected_and_sse_ticket_single_use(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_test_token_123")
    monkeypatch.setattr(settings, "DEBUG", False)
    _LIVE_TICKETS.clear()

    app = create_app()
    with TestClient(app) as client:
        assert client.get("/api/v1/state?token=strong_test_token_123").status_code == 401
        assert client.get("/api/v1/live/stream?token=strong_test_token_123&once=true").status_code == 401
        assert client.get("/api/v1/live/stream?init_data=dummy&once=true").status_code == 401

        ticket_resp = client.post("/api/v1/live/ticket", headers={"X-Admin-Token": "strong_test_token_123"})
        assert ticket_resp.status_code == 200
        ticket = ticket_resp.json()["ticket"]

        stream_resp = client.get(f"/api/v1/live/stream?ticket={ticket}&once=true")
        assert stream_resp.status_code == 200

        reuse_resp = client.get(f"/api/v1/live/stream?ticket={ticket}&once=true")
        assert reuse_resp.status_code == 401


def test_live_tickets_overflow_preserves_fresh_tickets():
    _LIVE_TICKETS.clear()
    now = time.monotonic()
    for i in range(1000):
        _LIVE_TICKETS[f"old_{i}"] = now + 10.0 + i * 0.001

    fresh = issue_live_ticket(ttl_sec=60.0)
    assert fresh in _LIVE_TICKETS
    assert len(_LIVE_TICKETS) < 1000
    assert len(_LIVE_TICKETS) >= 800
    _LIVE_TICKETS.clear()


def test_fail_closed_default_admin_token(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "prison_local_admin")
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "ALLOW_INSECURE_DEFAULT_TOKEN", False)
    admin_login_rate_limiter.clear_all()

    app = create_app()
    with TestClient(app) as client:
        r_api = client.get("/api/v1/state", headers={"X-Admin-Token": "prison_local_admin"})
        assert r_api.status_code == 403

        r_login = client.post("/api/v1/admin/auth/login", json={"token": "prison_local_admin"})
        assert r_login.status_code == 403


def test_crypto_roundtrip_idempotency_and_legacy_plaintext(monkeypatch):
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", "unit_test_master_secret_key")
    plain = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.test.sig"
    enc1 = encrypt_secret(plain)
    assert enc1 is not None and enc1.startswith(ENC_PREFIX)
    assert is_encrypted_secret(enc1) is True
    assert encrypt_secret(enc1) == enc1
    assert decrypt_secret(enc1) == plain
    assert decrypt_secret("legacy_plain_jwt") == "legacy_plain_jwt"
    assert decrypt_secret(None) is None
    assert decrypt_secret("") == ""


@pytest.mark.asyncio
async def test_auth_provider_encrypts_tokens_in_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", "unit_test_db_secret")
    db_path = tmp_path / "sec_auth.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        acc = Account(phone="+70001112233", is_active=True)
        session.add(acc)
        await session.flush()
        session.add(SessionData(account_id=acc.id, refresh_token="plain_old_refresh"))
        acc_id = acc.id

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/refresh":
            return httpx.Response(
                200,
                json={
                    "accessToken": "secret_access_jwt_123",
                    "refreshToken": "secret_refresh_jwt_456",
                    "accessExp": int(time.time()) + 3600,
                },
            )
        return httpx.Response(404)

    mock_http = httpx.AsyncClient(base_url=settings.API_BASE_URL, transport=httpx.MockTransport(handler))
    provider = AuthProvider(account_id=acc_id, http_client=mock_http, db_engine=engine)
    try:
        token = await provider.refresh_or_relogin(force=True)
        assert token == "secret_access_jwt_123"
        assert await provider.get_valid_token() == "secret_access_jwt_123"

        async with get_session(engine) as session:
            row = (await session.execute(select(SessionData).where(SessionData.account_id == acc_id))).scalar_one()
            assert row.access_token.startswith(ENC_PREFIX)
            assert row.refresh_token.startswith(ENC_PREFIX)
            assert "secret_access_jwt_123" not in row.access_token
            assert "secret_refresh_jwt_456" not in row.refresh_token
    finally:
        await mock_http.aclose()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_asset_cache_inflight_locks_cleaned_up(tmp_path):
    mgr = AssetCacheManager(cache_dir=tmp_path)

    async def slow_fetcher(clean_path: str):
        await asyncio.sleep(0.02)
        return b"pngbytes", "image/png", True

    results = await asyncio.gather(
        mgr.get_or_fetch("assets/icons/test_a.png", slow_fetcher),
        mgr.get_or_fetch("assets/icons/test_a.png", slow_fetcher),
        mgr.get_or_fetch("assets/icons/test_b.png", slow_fetcher),
    )
    assert len(results) == 3
    assert len(mgr._inflight_locks) == 0


def test_asset_proxy_local_icon_negative_cache_and_rate_limit(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_test_token_123")
    _ASSET_NEGATIVE_CACHE.clear()
    asset_proxy_rate_limiter.clear_all()

    app = create_app()
    with TestClient(app) as client:
        # Local icon override without hitting CDN
        local_resp = client.get("/api/v1/assets/proxy?path=assets/icons/PlayerSpriteBack.png")
        assert local_resp.status_code == 200
        assert local_resp.headers.get("X-Asset-Cache") == "HIT-LOCAL-ICON"

        # Negative cache on 404 from CDN
        calls = {"count": 0}

        class FakeResp:
            status_code = 404
            headers = {}
            content = b""

        class FakeClient:
            async def get(self, url: str):
                calls["count"] += 1
                return FakeResp()

        monkeypatch.setattr("web.routers.assets._get_asset_client", lambda: FakeClient())
        r1 = client.get("/api/v1/assets/proxy?path=assets/nonexistent_test_sprite_404.png")
        r2 = client.get("/api/v1/assets/proxy?path=assets/nonexistent_test_sprite_404.png")
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert calls["count"] == 1

    # Rate limiter 429 check
    limiter = _AssetProxyRateLimiter(max_requests=3, window_sec=60.0)
    assert limiter.check_and_record("198.51.100.10")[0] is True
    assert limiter.check_and_record("198.51.100.10")[0] is True
    assert limiter.check_and_record("198.51.100.10")[0] is True
    allowed, retry_after = limiter.check_and_record("198.51.100.10")
    assert allowed is False
    assert retry_after >= 1


def test_security_headers_sse_gzip_and_audit_cleanup(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_test_token_123")
    monkeypatch.setattr(settings, "DEBUG", False)
    app = create_app()
    with TestClient(app) as client:
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert root_resp.headers.get("X-Content-Type-Options") == "nosniff"
        assert root_resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
        assert "X-Frame-Options" not in root_resp.headers
        csp = root_resp.headers.get("Content-Security-Policy", "")
        assert "frame-ancestors" in csp and "telegram.org" in csp

        admin_resp = client.get("/admin")
        assert admin_resp.status_code == 200
        assert admin_resp.headers.get("X-Frame-Options") == "DENY"
        assert "frame-ancestors 'none'" in admin_resp.headers.get("Content-Security-Policy", "")

    # SSEAwareGZipMiddleware skips /api/v1/admin/logs/stream
    called = {"inner": False}

    async def inner_app(scope, receive, send):
        called["inner"] = True

    mw = SSEAwareGZipMiddleware(inner_app)
    asyncio.run(mw({"type": "http", "path": "/api/v1/admin/logs/stream", "headers": []}, None, None))
    assert called["inner"] is True

    root_dir = Path(__file__).resolve().parent.parent
    assert not (root_dir / "vps_audit.md").exists()
    gitignore_text = (root_dir / ".gitignore").read_text(encoding="utf-8")
    assert "*audit*.md" in gitignore_text
