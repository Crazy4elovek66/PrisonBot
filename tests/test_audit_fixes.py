from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from client.http_client import GameHttpClient
from core.catalog_cache import clear_catalog_cache, get_bosses_catalog, get_tattoo_clothing_cache
from core.config import settings
from core.database import get_or_create_config, get_session, init_db, prune_old_records
from core.models import ActionLog, DailyInteractionTarget, PlayerSnapshot
from core.state_hub import LiveStateHub
from workers.routine_worker import RoutineWorker
from tests._frontend_helpers import read_all_frontend_js
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def test_catalog_cache_single_load(monkeypatch):
    clear_catalog_cache()
    b1 = get_bosses_catalog()
    b2 = get_bosses_catalog()
    assert isinstance(b1, list) and len(b1) > 0
    assert b1 is b2

    w1 = get_tattoo_clothing_cache()
    w2 = get_tattoo_clothing_cache()
    assert isinstance(w1, dict) and ("tattoos" in w1 or "clothing" in w1)
    assert w1 is w2


@pytest.mark.asyncio
async def test_http_client_ewma_ping_and_429_backoff():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, json={"ok": True})
        if calls["n"] == 2:
            return httpx.Response(429, json={"error": "Too many"}, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"ok": True})

    auth = SimpleNamespace(get_valid_token=AsyncMock(return_value="tok"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://example.test") as raw_cli:
        cli = GameHttpClient(auth_provider=auth, custom_client=raw_cli, health_monitor=None)
        r1 = await cli.get("/api/player/me")
        assert r1.status_code == 200
        stats = cli.get_ping_stats()
        assert stats["ewma_ping_ms"] is not None and stats["ewma_ping_ms"] >= 1

        r2 = await cli.get("/api/player/me", max_retries=1)
        assert r2.status_code == 200
        assert cli.rate_limit_until_ts > 0


@pytest.mark.asyncio
async def test_routine_worker_daily_persistence_podogrev_and_business_400(tmp_path):
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        await ensure_test_account(engine, 1)
        await get_or_create_config(1, engine)
        async with get_session(engine) as s:
            from core.models import BotConfig
            cfg = (await s.execute(select(BotConfig).where(BotConfig.account_id == 1))).scalar_one()
            cfg.auto_podogrev_send = True
            cfg.auto_biceps = True
            await s.commit()

        social_api = MagicMock()
        social_api.get_all_friend_profiles = AsyncMock(return_value=[{"userId": 901}, {"userId": 902}])
        social_api.perform_interaction = AsyncMock(return_value={"success": True})

        req_dummy = httpx.Request("POST", "https://example.test/api/podogrev/send")
        resp_pod = httpx.Response(400, json={"success": False, "message": "Подогрев уже отправлен сегодня."}, request=req_dummy)

        player_api = MagicMock()
        player_api.get_podogrev_friends = AsyncMock(return_value={"friends": [{"userId": 901}]})
        player_api.send_podogrev = AsyncMock(side_effect=httpx.HTTPStatusError("400", request=req_dummy, response=resp_pod))

        rw = RoutineWorker(account_id=1, player_api=player_api, social_api=social_api, db_engine=engine, enable_jitter=False)

        # 1. Podogrev 400 caches daily flag so second call skips network
        res_p1 = await rw.send_podogrev_if_ready()
        assert res_p1.get("reason") == "already_sent_today"
        res_p2 = await rw.send_podogrev_if_ready()
        assert res_p2.get("reason") == "already_sent_today"
        assert player_api.send_podogrev.await_count == 1

        # 2. DailyInteractionTarget persisted in SQLite
        await rw.process_auto_interactions(player_data={"userId": 100})
        assert social_api.perform_interaction.await_count == 2
        await rw.process_auto_interactions(player_data={"userId": 100})
        assert social_api.perform_interaction.await_count == 2

        async with get_session(engine) as s:
            rows = (await s.execute(select(DailyInteractionTarget))).scalars().all()
            assert len(rows) == 2
    finally:
        await dispose_test_pg_engine(engine)


def test_security_routes_ping_ticket_docs_batch_and_xss(monkeypatch):
    from bot.handlers import bot_context
    from web.app import app

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_secret_token_xyz")
    monkeypatch.setattr(bot_context, "player_api", SimpleNamespace(
        http=SimpleNamespace(get_ping_stats=lambda: {"ewma_ping_ms": 42, "last_ping_ms": 40, "age_sec": 1.2})
    ))

    with TestClient(app) as client:
        # /docs disabled in production
        assert client.get("/docs").status_code == 404

        # /api/v1/ping returns real EWMA ping
        r_ping = client.get("/api/v1/ping", headers={"X-Admin-Token": "test_secret_token_xyz"})
        assert r_ping.status_code == 200
        assert r_ping.json()["game_ping_ms"] == 42

        # /api/v1/live/ticket -> one-time SSE ticket
        r_tk = client.post("/api/v1/live/ticket", headers={"X-Admin-Token": "test_secret_token_xyz"})
        assert r_tk.status_code == 200
        ticket = r_tk.json()["ticket"]
        assert client.get(f"/api/v1/live/stream?ticket={ticket}&once=true").status_code == 200
        # Replay or invalid ticket rejected
        assert client.get(f"/api/v1/live/stream?ticket={ticket}&once=true").status_code == 401
        assert client.get("/api/v1/live/stream?ticket=bad_ticket&once=true").status_code == 401

        # /api/v1/assets/batch requires auth and validates prefixes/traversal
        assert client.post("/api/v1/assets/batch", json={"paths": ["assets/icons/boss.webp"]}).status_code == 401
        assert client.post(
            "/api/v1/assets/batch",
            headers={"X-Admin-Token": "test_secret_token_xyz"},
            json={"paths": ["../.env"]},
        ).status_code == 400

        # /assets/{rest_path} no longer raises TypeError
        r_asset = client.get("/assets/icons/boss.webp")
        assert r_asset.status_code in (200, 404)

    js_text = read_all_frontend_js()
    assert '"1488"' not in js_text
    assert "sanitizeNewsHtml(" in js_text
    assert "escapeHtml(p.nickname" in js_text


@pytest.mark.asyncio
async def test_state_hub_begin_shutdown_and_prune_old_records(tmp_path):
    hub = LiveStateHub()
    q = hub.subscribe(1)
    hub.begin_shutdown()
    assert hub.is_shutting_down is True
    assert q.get_nowait() is None

    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        await ensure_test_account(engine, 1)
        old_dt = datetime.utcnow() - timedelta(days=20)
        fresh_dt = datetime.utcnow()
        async with get_session(engine) as s:
            s.add(PlayerSnapshot(account_id=1, created_at=old_dt))
            s.add(PlayerSnapshot(account_id=1, created_at=fresh_dt))
            s.add(ActionLog(account_id=1, action_type="t", endpoint="/t", status_code=200, success=True, created_at=old_dt))
            s.add(ActionLog(account_id=1, action_type="t", endpoint="/t", status_code=200, success=True, created_at=fresh_dt))
            await s.commit()

        res = await prune_old_records(engine, snapshot_days=7, action_log_days=14)
        assert res["snapshots"] == 1
        assert res["action_logs"] == 1
    finally:
        await dispose_test_pg_engine(engine)
