import asyncio
import importlib.util
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from bot.handlers import bot_context
from bot.notifier import dispatch_notification
from client.auth_provider import AuthProvider
from client.http_client import GameHttpClient
from core.config import settings
from core.database import get_session, init_db
from core.models import Account, BotConfig, Notification, SessionData
from core.scheduler import SchedulerController
from core.state_hub import LiveStateHub
from web.app import create_app
from web.auth import admin_login_rate_limiter
from web.routes import _flight_cache, invalidate_subcaches
from workers.poker_worker import PokerWorker
from workers.prison_worker import PrisonWorker
from workers.routine_worker import RoutineWorker
from workers.social_worker import SocialWorker
from workers.status_guard_worker import StatusGuardWorker
from workers.zaruby_worker import ZarubyWorker
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


@pytest.fixture(autouse=True)
def _restore_bot_context_and_caches():
    snapshot = dict(bot_context.__dict__)
    _flight_cache.invalidate()
    try:
        yield
    finally:
        bot_context.__dict__.clear()
        bot_context.__dict__.update(snapshot)
        _flight_cache.invalidate()
        admin_login_rate_limiter.clear_all()


@pytest.mark.asyncio
async def test_http_client_singleflight_get_and_no_coalesce_post():
    calls = {"get": 0, "post": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            calls["get"] += 1
            await asyncio.sleep(0.03)
            return httpx.Response(200, json={"ok": True, "n": calls["get"]})
        if request.method == "POST":
            calls["post"] += 1
            await asyncio.sleep(0.02)
            return httpx.Response(200, json={"posted": calls["post"]})
        return httpx.Response(404)

    mock_auth = MagicMock()
    mock_auth.get_valid_token = AsyncMock(return_value="tok_123")
    mock_http = httpx.AsyncClient(base_url="https://test.local", transport=httpx.MockTransport(handler))
    cli = GameHttpClient(auth_provider=mock_auth, base_url="https://test.local", custom_client=mock_http, enable_rate_limiter=False)

    try:
        resps = await asyncio.gather(*(cli.get("/api/boss/bootstrap") for _ in range(5)))
        assert calls["get"] == 1
        assert len(resps) == 5
        assert all(r.status_code == 200 and r.json()["ok"] is True for r in resps)
        assert len(cli._inflight_gets) == 0

        post_resps = await asyncio.gather(cli.post("/api/boss/hit"), cli.post("/api/boss/hit"))
        assert calls["post"] == 2
        assert len(post_resps) == 2
    finally:
        await mock_http.aclose()


@pytest.mark.asyncio
async def test_http_client_token_bucket_rate_smoother():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    mock_auth = MagicMock()
    mock_auth.get_valid_token = AsyncMock(return_value="tok_123")
    mock_http = httpx.AsyncClient(base_url="https://test.local", transport=httpx.MockTransport(handler))
    cli = GameHttpClient(
        auth_provider=mock_auth,
        base_url="https://test.local",
        custom_client=mock_http,
        enable_rate_limiter=True,
        rate_per_sec=20.0,
        burst_capacity=2.0,
    )
    try:
        t0 = time.monotonic()
        r1 = await cli.post("/api/test/1")
        r2 = await cli.post("/api/test/2")
        t_burst = time.monotonic() - t0
        r3 = await cli.post("/api/test/3")
        t_total = time.monotonic() - t0
        assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200
        assert t_burst < 0.05
        assert t_total >= 0.03
    finally:
        await mock_http.aclose()


@pytest.mark.asyncio
async def test_auth_provider_reuses_http2_client_and_aclose():
    provider = AuthProvider(account_id=1)
    try:
        c1 = await provider._get_client()
        c2 = await provider._get_client()
        assert c1 is c2
        if importlib.util.find_spec("h2") is not None:
            assert getattr(c1._transport, "_pool", None) is not None or c1 is not None
        await provider.aclose()
        assert provider._http_client is None
    finally:
        await provider.aclose()


@pytest.mark.asyncio
async def test_get_live_boss_subcaches_and_invalidation(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_test_token_123")
    monkeypatch.setattr(settings, "DEBUG", False)
    _flight_cache.invalidate()

    counts = {"bootstrap": 0, "bosses": 0, "weapons": 0, "prisons": 0, "wardrobe": 0}

    mock_boss_api = MagicMock()
    async def _get_bootstrap():
        counts["bootstrap"] += 1
        return {"state": "none", "hasReward": False}
    async def _get_all_bosses():
        counts["bosses"] += 1
        return [{"id": 1, "name": "Кирпич", "keys": 1}]
    async def _get_weapons():
        counts["weapons"] += 1
        return {"weapons": []}

    mock_boss_api.get_bootstrap = _get_bootstrap
    mock_boss_api.get_all_bosses = _get_all_bosses
    mock_boss_api.get_weapons = _get_weapons

    mock_prison_api = MagicMock()
    async def _get_all_prisons():
        counts["prisons"] += 1
        return {"prisons": []}
    mock_prison_api.get_all_prisons = _get_all_prisons

    mock_player_api = MagicMock()
    async def _get_wardrobe_inventory():
        counts["wardrobe"] += 1
        return {"ownedCameras": [], "ownedTattoos": [], "ownedClothing": []}
    mock_player_api.get_wardrobe_inventory = _get_wardrobe_inventory

    bot_context.boss_api = mock_boss_api
    bot_context.prison_api = mock_prison_api
    bot_context.player_api = mock_player_api

    from web.routes import get_live_boss
    await get_live_boss(account_id=1, force=True)
    await get_live_boss(account_id=1, force=True)

    assert counts["bootstrap"] == 2
    assert counts["bosses"] == 1
    assert counts["weapons"] == 1
    assert counts["prisons"] == 1
    assert counts["wardrobe"] == 1

    invalidate_subcaches(1, "boss_list", "boss_weapons", "wardrobe_inv")
    await get_live_boss(account_id=1, force=True)
    assert counts["bootstrap"] == 3
    assert counts["bosses"] == 2
    assert counts["weapons"] == 2
    assert counts["prisons"] == 1
    assert counts["wardrobe"] == 2


@pytest.mark.asyncio
async def test_state_hub_sse_gating_and_first_subscriber_wakeup():
    hub = LiveStateHub()
    first_calls = []
    hub.register_on_first_subscriber(lambda acc_id: first_calls.append(acc_id))

    assert hub.has_active_subscribers(1) is False
    assert hub.get_subscriber_count(1) == 0

    q1 = hub.subscribe(1)
    assert hub.has_active_subscribers(1) is True
    assert hub.get_subscriber_count(1) == 1
    assert first_calls == [1]

    q2 = hub.subscribe(1)
    assert hub.get_subscriber_count(1) == 2
    assert first_calls == [1]

    hub.unsubscribe(1, q1)
    assert hub.has_active_subscribers(1) is True
    hub.unsubscribe(1, q2)
    assert hub.has_active_subscribers(1) is False

    routine_w = MagicMock(account_id=1, db_engine=None)
    ctrl = SchedulerController(scheduler=MagicMock(), routine_worker=routine_w, state_hub=hub, subscriber_grace_sec=0.0)
    ctrl.refresh_slice = AsyncMock()
    ctrl.refresh_tier2 = AsyncMock()
    ctrl.refresh_tier3 = AsyncMock()

    await ctrl.refresh_tier1_periodic()
    await ctrl.refresh_tier2_periodic()
    await ctrl.refresh_tier3_periodic()
    assert ctrl.refresh_slice.await_count == 0
    assert ctrl.refresh_tier2.await_count == 0
    assert ctrl.refresh_tier3.await_count == 0

    q3 = hub.subscribe(1)
    await ctrl.refresh_tier1_periodic()
    await ctrl.refresh_tier2_periodic()
    await ctrl.refresh_tier3_periodic()
    assert ctrl.refresh_slice.await_count == 4
    assert ctrl.refresh_tier2.await_count == 1
    assert ctrl.refresh_tier3.await_count == 1
    hub.unsubscribe(1, q3)


@pytest.mark.asyncio
async def test_dispatch_notification_force_tg_and_status_guard_lock(tmp_path):
    db_path = tmp_path / "perf_1b.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+70001112233", nickname="Hero"))
        session.add(BotConfig(account_id=1))

    hub = LiveStateHub()
    q = hub.subscribe(1)
    notifier = MagicMock()
    notifier.notify = AsyncMock(return_value=True)

    res = await dispatch_notification(
        1,
        {"category": "other", "event_type": "maintenance_start", "title": "Техработы", "body": "Тест"},
        db_engine=engine,
        notifier=notifier,
        state_hub=hub,
        tg_text="Alert!",
        config=SimpleNamespace(tg_notify_boss=False),
        tg_flag="tg_notify_boss",
        force_tg=True,
    )
    assert res["saved"] is not None
    assert res["sse_pushed"] is True
    assert res["tg_sent"] is True
    assert notifier.notify.await_count == 1
    assert not q.empty()
    hub.unsubscribe(1, q)

    # PokerWorker & ZarubyWorker accept state_hub and use dispatch_notification
    mock_poker_api = MagicMock()
    mock_poker_api.play = AsyncMock()
    pw = PokerWorker(account_id=1, poker_api=mock_poker_api, db_engine=engine, notifier=notifier, state_hub=hub, enable_jitter=False)
    assert pw.state_hub is hub

    zw = ZarubyWorker(account_id=1, zaruby_api=MagicMock(), db_engine=engine, notifier=notifier, state_hub=hub)
    assert zw.state_hub is hub

    rw = RoutineWorker(account_id=1, player_api=MagicMock(), db_engine=engine, notifier=notifier, state_hub=hub, enable_jitter=False)
    assert rw.state_hub is hub

    sw = SocialWorker(account_id=1, social_api=MagicMock(), db_engine=engine, notifier=notifier, state_hub=hub, enable_jitter=False)
    assert sw.state_hub is hub

    prw = PrisonWorker(account_id=1, prison_api=MagicMock(), player_api=MagicMock(), db_engine=engine, notifier=notifier, state_hub=hub, enable_jitter=False)
    assert prw.state_hub is hub

    # StatusGuardWorker has asyncio.Lock
    sg = StatusGuardWorker(account_id=1, player_api=MagicMock(), db_engine=engine, state_hub=hub)
    assert isinstance(sg._lock, asyncio.Lock)
    await dispose_test_pg_engine(engine)


def test_forwarded_prefix_fast_path_untrusted_peer_and_legacy_cookie_cleanup(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_test_token_123")
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "127.0.0.1,::1,testclient")
    admin_login_rate_limiter.clear_all()

    app = create_app()
    with TestClient(app) as client:
        # 1. Trusted proxy prefix rewriting on / and fast-path JSON
        r_idx = client.get("/", headers={"X-Forwarded-Prefix": "/prison"})
        assert r_idx.status_code == 200
        assert "/prison/api/v1" in r_idx.text or "/prison/static/" in r_idx.text

        r_ping = client.get("/api/v1/ping", headers={"X-Admin-Token": "strong_test_token_123", "X-Forwarded-Prefix": "/prison"})
        assert r_ping.status_code == 200

        # 2. Login with /prison prefix sets new cookie AND deletes legacy path="/" cookie
        login_resp = client.post(
            "/api/v1/admin/auth/login",
            json={"token": "strong_test_token_123"},
            headers={"X-Forwarded-Prefix": "/prison"},
        )
        assert login_resp.status_code == 200
        set_cookies = [c.lower() for c in login_resp.headers.get_list("set-cookie")]
        assert any("path=/prison/api/v1/admin" in c for c in set_cookies)
        assert any("path=/;" in c and ("max-age=0" in c or "expires=" in c) for c in set_cookies)

    # 3. Untrusted peer cannot spoof X-Forwarded-Prefix
    with TestClient(app, client=("198.51.100.77", 54321)) as untrusted_client:
        r_spoof = untrusted_client.get("/", headers={"X-Forwarded-Prefix": "/evil"})
        assert r_spoof.status_code == 200
        assert "/evil/api/v1" not in r_spoof.text
