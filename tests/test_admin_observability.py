import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from bot.handlers import bot_context
from core.admin_logs import AdminLogBufferHandler, admin_log_buffer, sanitize_log_message
from core.config import settings
from core.database import get_session, init_db
from core.models import Account, ActionLog, AdminAuditLog, PlayerSnapshot, SessionData
from web.app import app
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def test_admin_log_buffer_ring_filter_and_sanitizer(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "my_super_admin_secret")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:BOT_SECRET_TOKEN")

    handler = AdminLogBufferHandler(maxlen=500)
    logger = logging.getLogger("test.admin.buffer")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        for i in range(600):
            if i == 595:
                logger.error(
                    "boss_worker error Bearer tok123 eyJhbGciOiJIUzI1NiJ9.eyJ1IjoxfQ.sig123 "
                    "my_super_admin_secret initData=abc prisonbot_admin_session=xyz hash=999"
                )
            else:
                logger.info(f"tick #{i}")
    finally:
        logger.removeHandler(handler)

    recent_all = handler.get_recent(limit=500)
    assert len(recent_all) == 500
    assert recent_all[0]["seq"] == 101
    assert recent_all[-1]["seq"] == 600

    errs = handler.get_recent(level="ERROR", q="boss", limit=50)
    assert len(errs) == 1
    msg = errs[0]["message"]
    assert "tok123" not in msg
    assert "sig123" not in msg
    assert "my_super_admin_secret" not in msg
    assert "prisonbot_admin_session=xyz" not in msg
    assert "hash=999" not in msg
    assert "<REDACTED" in msg

    sanitized = sanitize_log_message("Bearer secret_abc 123456:BOT_SECRET_TOKEN")
    assert "secret_abc" not in sanitized
    assert "BOT_SECRET_TOKEN" not in sanitized


@pytest.mark.asyncio
async def test_observability_acl_telemetry_stats_logs_and_maintenance(tmp_path, monkeypatch):
    db_path = tmp_path / "obs_test.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    now = datetime.utcnow()
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000031", nickname="obs_tester"))
        session.add(SessionData(account_id=1, access_token="raw_secret_access_tok", refresh_token="raw_refresh", access_exp=1890000000))
        session.add_all([
            ActionLog(account_id=1, action_type="boss_hit", endpoint="/api/boss/hit", status_code=200, success=True, created_at=now - timedelta(hours=2)),
            ActionLog(account_id=1, action_type="boss_hit", endpoint="/api/boss/hit", status_code=400, success=False, created_at=now - timedelta(hours=1)),
            ActionLog(account_id=1, action_type="friend_add", endpoint="/api/friend/add", status_code=429, success=False, created_at=now - timedelta(minutes=30)),
            ActionLog(account_id=1, action_type="prison_work", endpoint="/api/prison/work", status_code=500, success=False, created_at=now - timedelta(minutes=10)),
        ])
        session.add_all([
            PlayerSnapshot(account_id=1, authority=1000, cigarettes=50, rubles=10, sugar=100, paper=5, soap=2, created_at=now - timedelta(hours=3)),
            PlayerSnapshot(account_id=1, authority=1250, cigarettes=80, rubles=12, sugar=150, paper=6, soap=3, created_at=now - timedelta(minutes=5)),
        ])

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "obs_admin_tok")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 0)
    orig_engine = bot_context.db_engine
    orig_auth = getattr(bot_context, "auth_provider", None)
    bot_context.db_engine = engine
    mock_auth = MagicMock()
    mock_auth.refresh_or_relogin = AsyncMock(return_value="raw_secret_access_tok")
    bot_context.auth_provider = mock_auth

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. ACL: non-admin gets 403
            for ep in ("/api/v1/admin/telemetry", "/api/v1/admin/stats", "/api/v1/admin/logs"):
                r_403 = await client.get(ep)
                assert r_403.status_code == 403
            for ep in (
                "/api/v1/admin/maintenance/prune-asset-cache",
                "/api/v1/admin/maintenance/warmup-hub",
                "/api/v1/admin/maintenance/refresh-game-token",
                "/api/v1/admin/maintenance/prune-db",
            ):
                r_403_post = await client.post(ep)
                assert r_403_post.status_code == 403

            # 2. Cookie auth login
            r_login = await client.post("/api/v1/admin/auth/login", json={"token": "obs_admin_tok"})
            assert r_login.status_code == 200

            # 3. Telemetry
            r_tel = await client.get("/api/v1/admin/telemetry")
            assert r_tel.status_code == 200
            tel = r_tel.json()
            for k in ("process", "system", "database", "asset_cache", "connections", "maintenance"):
                assert k in tel

            # 4. Stats 24h, 7d, and invalid 999d
            r_st = await client.get("/api/v1/admin/stats?range=24h")
            assert r_st.status_code == 200
            st = r_st.json()
            assert st["actions"]["total"] == 4
            assert st["actions"]["success"] == 1
            assert st["actions"]["success_rate_pct"] == 25.0
            assert st["actions"]["http_classes"]["429"] == 1
            assert st["actions"]["http_classes"]["5xx"] == 1
            assert len(st["actions"]["series"]) == 24
            assert st["resources"]["deltas"]["authority"]["delta"] == 250
            assert st["resources"]["deltas"]["cigarettes"]["delta"] == 30

            r_st7 = await client.get("/api/v1/admin/stats?range=7d")
            assert r_st7.status_code == 200
            assert len(r_st7.json()["actions"]["series"]) == 7

            r_bad = await client.get("/api/v1/admin/stats?range=999d")
            assert r_bad.status_code == 422

            # 5. Logs endpoint & SSE stream headers
            root_logger = logging.getLogger("test.obs.endpoint")
            root_logger.setLevel(logging.INFO)
            root_logger.addHandler(admin_log_buffer)
            try:
                root_logger.info("obs check obs_admin_tok")
            finally:
                root_logger.removeHandler(admin_log_buffer)

            r_logs = await client.get("/api/v1/admin/logs?level=ALL&q=obs+check")
            assert r_logs.status_code == 200
            assert any("obs check <REDACTED_SECRET>" in item["message"] for item in r_logs.json()["logs"])

            # Verify /logs/stream route response headers and initial SSE chunk
            from fastapi import Request
            from web.admin_routes import stream_admin_logs

            fake_req = MagicMock(spec=Request)
            fake_req.is_disconnected = AsyncMock(return_value=True)
            sse_resp = await stream_admin_logs(fake_req, level="ALL", q="")
            assert sse_resp.headers.get("x-accel-buffering") == "no"
            assert "text/event-stream" in sse_resp.media_type
            first_chunk = await sse_resp.body_iterator.__anext__()
            assert "event: init" in first_chunk

            # 6. Maintenance endpoints
            from core.asset_cache import get_asset_cache_manager
            with patch.object(get_asset_cache_manager(), "prune_lru_sync", return_value=3):
                r_prune_c = await client.post("/api/v1/admin/maintenance/prune-asset-cache")
                assert r_prune_c.status_code == 200
                assert r_prune_c.json()["removed"] == 3

            r_prune_db = await client.post("/api/v1/admin/maintenance/prune-db")
            assert r_prune_db.status_code == 200
            assert r_prune_db.json()["success"] is True

            r_tok = await client.post("/api/v1/admin/maintenance/refresh-game-token")
            assert r_tok.status_code == 200
            assert "raw_secret_access_tok" not in r_tok.text
            assert r_tok.json()["access_exp"] == 1890000000

            async with get_session(engine) as session:
                aud_actions = (await session.execute(select(AdminAuditLog.action))).scalars().all()
            assert "maintenance_prune_asset_cache" in aud_actions
            assert "maintenance_prune_db" in aud_actions
            assert "maintenance_refresh_game_token" in aud_actions
    finally:
        bot_context.db_engine = orig_engine
        bot_context.auth_provider = orig_auth
        await dispose_test_pg_engine(engine)


def test_release_notes_neutral_and_admin_zero_emoji():
    rn = Path("RELEASE_NOTES.md").read_text(encoding="utf-8")
    assert "<!-- bump: patch -->" in rn or "<!-- bump: minor -->" in rn or "<!-- bump: beta -->" in rn
    low = rn.lower()
    for forbidden in ("админ", "admin", "statusguard", "мысль", "cookie", "телеметр", "кэш", "реестр", "лог"):
        assert forbidden not in low, f"Запрещенное слово '{forbidden}' в RELEASE_NOTES.md"

    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u23F0-\u23FF\u2B50\u25B6]")
    for fpath in (Path("web/static/admin/index.html"), Path("web/static/admin/admin.js")):
        txt = fpath.read_text(encoding="utf-8")
        assert not emoji_re.findall(txt), f"Найдены emoji в {fpath}"


@pytest.mark.asyncio
async def test_asset_cache_telemetry_real_nonzero_mb_and_admin_js_keys(tmp_path, monkeypatch):
    """Проверяет реальный ненулевой объем кэша ассетов в /api/v1/admin/telemetry и ключи в admin.js."""
    from core.asset_cache import AssetCacheManager

    cache_dir = tmp_path / "assets_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "sample_128kb.bin").write_bytes(b"x" * (128 * 1024))

    acm = AssetCacheManager(cache_dir=cache_dir, max_mb=512)
    db_path = tmp_path / "tel_cache.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000033", nickname="cache_tester"))

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "cache_tok")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    try:
        with patch("core.asset_cache.get_asset_cache_manager", return_value=acm):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r = await client.get("/api/v1/admin/telemetry", headers={"X-Admin-Token": "cache_tok"})
                assert r.status_code == 200
                ac = r.json()["asset_cache"]
                assert ac["files_count"] == 1
                assert ac["total_mb"] > 0
                assert ac["max_mb"] == 512
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)

    admin_js = Path("web/static/admin/admin.js").read_text(encoding="utf-8")
    assert "ac.total_mb" in admin_js
    assert "ac.max_mb" in admin_js
