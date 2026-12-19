"""Комплексные тесты Sprint OPT-2: Анти-429, HTML 403 WAF, HTTP/2, AuthProvider, ProxyPool и FartovyWorker."""

from __future__ import annotations

import asyncio
import time
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from client.api.raids import _fetch_guild_members_with_retry
from client.api.social import SocialAPI
from client.auth_provider import AuthError, AuthProvider
from client.http_client import GameHttpClient
from client.proxy_coordinator import (
    _MAX_COORDINATORS,
    _PROXY_COORDINATORS,
    ProxyTransportCoordinator,
    classify_endpoint_group,
    get_proxy_coordinator,
)
from core.database import get_session, init_db
from core.models import Account, BotConfig, SessionData
from core.proxy_pool import ProxyEntry, ProxyPoolManager
from core.crypto import encrypt_secret
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.fartovy_worker import FartovyWorker


def test_classify_endpoint_group_includes_social_and_routine():
    assert classify_endpoint_group("/api/friendship/profiles") == "social"
    assert classify_endpoint_group("/api/guild/10/members") == "social"
    assert classify_endpoint_group("/api/business/collect") == "routine"
    assert classify_endpoint_group("/api/monthly/state") == "routine"
    assert classify_endpoint_group("/api/player/init") == "player_init"
    assert classify_endpoint_group("/api/boss/bootstrap") == "boss"


@pytest.mark.asyncio
async def test_proxy_pool_request_skips_direct_coordinator_acquire(monkeypatch):
    """Запрос, ушедший через ProxyPool, не вызывает direct_coordinator.acquire()."""
    auth = MagicMock()
    auth.account_id = 77
    auth.proxy_url = None
    auth.get_valid_token = AsyncMock(return_value="tok_ok")
    client = GameHttpClient(auth_provider=auth, health_monitor=None)

    direct_acquire = AsyncMock()
    monkeypatch.setattr(client.proxy_coordinator, "acquire", direct_acquire)
    monkeypatch.setattr(client, "_should_use_proxy_pool", lambda url, grp, direct_only: True)

    fake_pool = SimpleNamespace(acquire_proxy=lambda: "http://10.0.0.1:8080")
    monkeypatch.setattr("core.proxy_pool.proxy_pool_manager", fake_pool)

    ok_resp = httpx.Response(200, json={"ok": True}, request=httpx.Request("GET", "https://example.com/api/friendship/list"))
    monkeypatch.setattr(client, "_send_via_dynamic_proxy", AsyncMock(return_value=ok_resp))

    resp = await client.get("/api/friendship/list")
    assert resp.status_code == 200
    direct_acquire.assert_not_awaited()
    await client.aclose()


@pytest.mark.asyncio
async def test_wait_if_cooldown_uses_jitter_and_full_wait(monkeypatch):
    """wait_if_cooldown добавляет джиттер и дожидается полного окончания кулдауна."""
    coord = ProxyTransportCoordinator(proxy_url=None)
    now = 1000.0
    fake_now = [now]
    sleeps: list[float] = []

    monkeypatch.setattr("client.proxy_coordinator.time.time", lambda: fake_now[0])
    monkeypatch.setattr("client.proxy_coordinator.random.uniform", lambda a, b: 0.5)

    async def _fake_sleep(sec: float):
        sleeps.append(sec)
        fake_now[0] += sec

    monkeypatch.setattr("client.proxy_coordinator.asyncio.sleep", _fake_sleep)

    coord.endpoint_cooldowns["player_init"] = now + 20.0
    waited = await coord.wait_if_cooldown(endpoint_group="player_init", max_slice_sec=15.0)
    assert len(sleeps) == 2
    assert sleeps[0] == pytest.approx(15.5)
    assert waited >= 20.0


@pytest.mark.asyncio
async def test_html_403_waf_sets_soft_backoff_without_token_reset():
    """HTML 403 Forbidden от WAF ставит мягкий backoff 15-30с без сброса токена и без повторов."""
    auth = MagicMock()
    auth.account_id = 12
    auth.proxy_url = None
    auth.get_valid_token = AsyncMock(return_value="tok_1")
    auth.refresh_or_relogin = AsyncMock()

    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403, headers={"content-type": "text/html"}, text="<html><body>403 Forbidden</body></html>")

    custom_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler), base_url="https://example.com")
    client = GameHttpClient(auth_provider=auth, custom_client=custom_http, health_monitor=None)
    client.proxy_coordinator.endpoint_cooldowns.clear()

    resp = await client.get("/api/player/me")
    assert resp.status_code == 403
    assert calls == 1
    auth.refresh_or_relogin.assert_not_awaited()
    assert client.proxy_coordinator.endpoint_cooldowns.get("other", 0.0) > time.time() + 10.0
    await custom_http.aclose()


@pytest.mark.asyncio
async def test_post_default_allow_retry_on_ambiguous_false_and_401_loops_through_429():
    """GameHttpClient.post() не повторяет ReadTimeout по умолчанию, а повтор после 401 проходит через 429."""
    auth = MagicMock()
    auth.account_id = 13
    auth.proxy_url = None
    auth.get_valid_token = AsyncMock(return_value="tok_old")
    auth.refresh_or_relogin = AsyncMock(return_value="tok_new")

    # 1. POST timeout -> ровно 1 попытка (не повторяет мутирующий запрос)
    post_calls = 0

    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        post_calls += 1
        raise httpx.ReadTimeout("timeout")

    http1 = httpx.AsyncClient(transport=httpx.MockTransport(_timeout_handler), base_url="https://example.com")
    c1 = GameHttpClient(auth_provider=auth, custom_client=http1, health_monitor=None)
    with pytest.raises(httpx.ReadTimeout):
        await c1.post("/api/bauls/buy", json={"baulId": 1})
    assert post_calls == 1
    await http1.aclose()

    # 2. 401 -> refresh -> повторный запрос получает 429 -> record_429 вызывается
    seq_codes = [401, 429]

    def _401_429_handler(request: httpx.Request) -> httpx.Response:
        code = seq_codes.pop(0) if seq_codes else 200
        return httpx.Response(code, json={"error": "rl"} if code == 429 else {"error": "unauth"})

    http2 = httpx.AsyncClient(transport=httpx.MockTransport(_401_429_handler), base_url="https://example.com")
    c2 = GameHttpClient(auth_provider=auth, custom_client=http2, health_monitor=None)
    c2.proxy_coordinator.endpoint_cooldowns.clear()
    c2.proxy_coordinator.consecutive_429_by_group.clear()

    resp = await c2.get("/api/boss/bootstrap", max_retries=0)
    assert resp.status_code == 429
    assert c2.proxy_coordinator.consecutive_429_by_group.get("boss", 0) >= 1
    auth.refresh_or_relogin.assert_awaited_once_with(force=True, failed_token="tok_old")
    await http2.aclose()


@pytest.mark.asyncio
async def test_auth_provider_ram_cache_double_refresh_guard_and_no_direct_reset():
    """RAM-кэш JWT (0 DB-запросов), 5 параллельных 401 -> 1 refresh, и запрет reset_transport() для direct."""
    eng = await create_test_pg_engine("opt2_auth")
    await init_db(eng)
    try:
        async with get_session(eng) as session:
            acc = Account(phone="+79995550001", owner_tg_id=777001, status="active", is_active=True)
            session.add(acc)
            await session.flush()
            session.add(
                SessionData(
                    account_id=acc.id,
                    access_token=encrypt_secret("valid_jwt_1"),
                    refresh_token=encrypt_secret("ref_1"),
                    access_exp=int(time.time()) + 3600,
                )
            )
            await session.commit()
            acc_id = acc.id

        refresh_calls = 0

        async def _refresh_handler(request: httpx.Request) -> httpx.Response:
            nonlocal refresh_calls
            refresh_calls += 1
            await asyncio.sleep(0.05)
            return httpx.Response(
                200,
                json={"accessToken": "fresh_jwt_2", "refreshToken": "ref_2", "accessExp": int(time.time()) + 7200},
            )

        custom_http = httpx.AsyncClient(transport=httpx.MockTransport(_refresh_handler), base_url="https://example.com")
        ap = AuthProvider(account_id=acc_id, http_client=custom_http, db_engine=eng, proxy_url=None)

        # 1. Первый get_valid_token читает БД, второй идет из RAM-кэша (даже при сломанном db_engine)
        t1 = await ap.get_valid_token()
        assert t1 == "valid_jwt_1"
        saved_eng = ap.db_engine
        ap.db_engine = None
        t2 = await ap.get_valid_token()
        assert t2 == "valid_jwt_1"
        ap.db_engine = saved_eng

        # 2. 5 параллельных 401 с failed_token="valid_jwt_1" -> ровно 1 HTTP /api/auth/refresh
        results = await asyncio.gather(
            *[ap.refresh_or_relogin(force=True, failed_token="valid_jwt_1") for _ in range(5)]
        )
        assert results == ["fresh_jwt_2"] * 5
        assert refresh_calls == 1

        # 3. LocalProtocolError в _post_with_h2_recovery НЕ сбрасывает direct транспорт
        reset_spy = AsyncMock()
        ap.proxy_coordinator = SimpleNamespace(
            proxy_key="direct",
            acquire=AsyncMock(),
            record_429=MagicMock(),
            record_success=MagicMock(),
            reset_transport=reset_spy,
        )
        proto_calls = 0

        def _proto_handler(request: httpx.Request) -> httpx.Response:
            nonlocal proto_calls
            proto_calls += 1
            if proto_calls == 1:
                raise httpx.LocalProtocolError("stream reset")
            return httpx.Response(200, json={"ok": True})

        ap._custom_http = httpx.AsyncClient(transport=httpx.MockTransport(_proto_handler), base_url="https://example.com")
        r_h2 = await ap._post_with_h2_recovery("/api/auth/refresh", json={"refresh": "x"}, headers={})
        assert r_h2.status_code == 200
        reset_spy.assert_not_awaited()

        await custom_http.aclose()
        await ap._custom_http.aclose()
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_proxy_coordinators_eviction_preserves_direct_and_closes_evicted(monkeypatch):
    """При переполнении _PROXY_COORDINATORS вытесняется не-direct координатор и вызывается его aclose()."""
    saved = dict(_PROXY_COORDINATORS)
    _PROXY_COORDINATORS.clear()
    try:
        monkeypatch.setattr("client.proxy_coordinator._MAX_COORDINATORS", 3)
        c_direct = get_proxy_coordinator(None)
        c_p1 = get_proxy_coordinator("http://1.1.1.1:8080")
        c_p2 = get_proxy_coordinator("http://2.2.2.2:8080")
        c_p1.aclose = AsyncMock()

        c_p3 = get_proxy_coordinator("http://3.3.3.3:8080")
        await asyncio.sleep(0.02)

        assert "direct" in _PROXY_COORDINATORS
        assert "http://1.1.1.1:8080" not in _PROXY_COORDINATORS
        assert "http://3.3.3.3:8080" in _PROXY_COORDINATORS
        c_p1.aclose.assert_awaited_once()
    finally:
        _PROXY_COORDINATORS.clear()
        _PROXY_COORDINATORS.update(saved)


@pytest.mark.asyncio
async def test_social_and_raids_pass_max_retries_0_and_propagate_auth_error():
    """Обертки в social.py и raids.py не множат ретраи и пробрасывают AuthError сразу."""
    http = MagicMock(spec=GameHttpClient)
    http.post = AsyncMock(side_effect=AuthError("expired"))
    s_api = SocialAPI(http_client=http)
    with pytest.raises(AuthError):
        await s_api._post_friendship_action("/api/friendship/accept-request?fromUserId=1")
    assert http.post.await_count == 1
    assert http.post.call_args.kwargs.get("max_retries") == 0

    fake_social = MagicMock()
    fake_social.get_guild_members = AsyncMock(side_effect=AuthError("expired"))
    with pytest.raises(AuthError):
        await _fetch_guild_members_with_retry(fake_social, 42, max_retries=2)
    assert fake_social.get_guild_members.await_count == 1


@pytest.mark.asyncio
async def test_fartovy_idle_tick_makes_zero_init_player_calls():
    """Пустой тик FartovyWorker (нет спинов и бонусов) делает 0 вызовов init_player(force=True)."""
    fake_fartovy = MagicMock()
    fake_fartovy.get_state = AsyncMock(
        return_value={
            "bonusActive": False,
            "bonusBoxesRemaining": 0,
            "freeSpinsLeft": 0,
            "greenMatches": 0,
            "spinCost": 1,
        }
    )
    fake_player = MagicMock()
    fake_player.init_player = AsyncMock(return_value={"currencies": {"rubles": 100}})

    worker = FartovyWorker(
        account_id=1,
        fartovy_api=fake_fartovy,
        player_api=fake_player,
        db_engine=None,
    )
    worker.enable_jitter = False
    cfg = SimpleNamespace(auto_fartovy_green_matches=True, auto_fartovy_enabled=True, is_paused=False)

    res = await worker._run_cycle_locked(cfg)
    assert res["spins_done"] == 0
    assert res["free_spins_done"] == 0
    assert res["bonuses_triggered"] == 0
    fake_player.init_player.assert_not_awaited()


@pytest.mark.asyncio
async def test_proxy_pool_topk_degradation_and_clean_shutdown_order(monkeypatch):
    """ProxyPool выбирает из top-K по EWMA, выгоняет деградировавший прокси и чисто останавливается."""
    pool = ProxyPoolManager()
    pool.checker_enabled = True
    pool.redirect_enabled = True

    for i, lat in enumerate((40.0, 50.0, 60.0, 70.0, 80.0, 290.0, 310.0), start=1):
        u = f"http://10.0.0.{i}:8080"
        pool._active_proxies[u] = ProxyEntry(proxy_url=u, country="DE", protocol="http", latency_ms=lat)

    picked = {pool.acquire_proxy() for _ in range(15)}
    assert "http://10.0.0.6:8080" not in picked
    assert "http://10.0.0.7:8080" not in picked
    assert len(picked) == 5

    # Деградация прокси -> вытесняется по строгому degrade_limit за 3 медленных ответа
    monkeypatch.setattr("core.proxy_pool.settings.PROXY_POOL_MAX_LATENCY_MS", 150)
    for _ in range(3):
        pool.report_success("http://10.0.0.1:8080", latency_ms=900.0)
    assert "http://10.0.0.1:8080" not in pool._active_proxies

    # shutdown() сначала останавливает _checker_task, затем вызывает save_state_to_db
    order: list[str] = []

    async def _slow_checker():
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            order.append("checker_cancelled")
            raise

    pool._checker_task = asyncio.create_task(_slow_checker())
    await asyncio.sleep(0)
    pool._stop_event = asyncio.Event()
    pool.save_state_to_db = AsyncMock(side_effect=lambda **kw: order.append("saved_db"))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        await pool.shutdown()

    assert order == ["checker_cancelled", "saved_db"]
    unawaited = [w for w in caught if "was never awaited" in str(w.message)]
    assert unawaited == []
