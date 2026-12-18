"""Профильный сьют Спринта 2.2: ProxyPool (жизненный цикл, парсер, маршрутизация, fail-open, админ API)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx
import pytest


# ---------------------------------------------------------------------------
# 1. Инвариант двух тумблеров и обратимость цикла (ON -> OFF -> ON -> OFF -> ON)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_proxy_pool_two_toggles_invariant_and_reversible_lifecycle(monkeypatch):
    from core.proxy_pool import ProxyEntry, ProxyPoolManager

    mgr = ProxyPoolManager()
    evicted: list[str] = []

    async def _fake_evict(url: str) -> None:
        evicted.append(url)

    monkeypatch.setattr(mgr, "_evict_transport", _fake_evict)
    mgr._custom_fetch_fn = AsyncMock(return_value=[])
    monkeypatch.setattr("core.config.settings.PROXY_POOL_CHECK_INTERVAL_SEC", 5.0)

    # Нельзя включить redirect при выключенном checker
    with pytest.raises(ValueError):
        await mgr.configure(checker_enabled=False, redirect_enabled=True)

    # Многократное переключение ON -> OFF -> ON -> OFF -> ON
    for _ in range(3):
        st_on = await mgr.configure(checker_enabled=True, redirect_enabled=True)
        assert st_on["checker_enabled"] is True
        assert st_on["redirect_enabled"] is True
        assert mgr._checker_task is not None and not mgr._checker_task.done()

        # Симулируем живой прокси в пуле
        mgr._active_proxies["http://1.2.3.4:8080"] = ProxyEntry("http://1.2.3.4:8080", "DE", 120.0)

        st_off = await mgr.configure(checker_enabled=False, redirect_enabled=False)
        assert st_off["checker_enabled"] is False
        assert st_off["redirect_enabled"] is False
        assert mgr._checker_task is None
        assert mgr._stop_event is None
        assert len(mgr._active_proxies) == 0

    assert len(evicted) == 3


# ---------------------------------------------------------------------------
# 2. Парсинг proxifly формата, ранняя остановка и карантин медленных/упавших
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_proxy_pool_parsing_early_stop_and_quarantine(monkeypatch):
    from core.proxy_pool import ProxyPoolManager, parse_proxy_lines

    raw = """
    # comment
    socks4://10.0.0.1:1080
    socks5://10.0.0.2:1080
    http://bad..host:8080
    http://1.1.1.1:99999
    http://10.10.10.1:8080
    http://10.10.10.2:3128
    http://10.10.10.1:8080
    not-a-proxy
    """
    parsed = parse_proxy_lines(raw, country="DE")
    assert parsed == [
        ("socks5://10.0.0.2:1080", "DE"),
        ("http://10.10.10.1:8080", "DE"),
        ("http://10.10.10.2:3128", "DE"),
    ]

    mgr = ProxyPoolManager()
    monkeypatch.setattr("core.config.settings.PROXY_POOL_TARGET_SIZE", 2)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 500)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_CHECK_CONCURRENCY", 2)
    mgr._custom_tcp_probe_fn = AsyncMock(return_value=15.0)

    candidates = [
        ("http://10.0.0.1:8080", "DE"),  # быстрый
        ("http://10.0.0.2:8080", "NL"),  # медленный > 500ms -> карантин
        ("http://10.0.0.3:8080", "FI"),  # упавший (None) -> карантин
        ("http://10.0.0.4:8080", "DE"),  # быстрый (достигает target_size=2)
        ("http://10.0.0.5:8080", "DE"),  # лишний после early stop
    ]
    mgr._custom_fetch_fn = AsyncMock(return_value=candidates)

    probed: list[str] = []

    async def _probe(url: str, _target: str):
        probed.append(url)
        if url.endswith(".2:8080"):
            return 950.0
        if url.endswith(".3:8080"):
            return None
        return 110.0

    mgr._custom_probe_fn = _probe
    mgr.checker_enabled = True
    st = await mgr.run_check_cycle()

    assert st["active_count"] == 2
    assert "http://10.0.0.2:8080" in mgr._quarantine
    assert "http://10.0.0.3:8080" in mgr._quarantine
    assert mgr._is_quarantined("http://10.0.0.2:8080") is True


# ---------------------------------------------------------------------------
# 3. Гибридная маршрутизация и fail-open fallback в direct
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_hybrid_routing_and_fail_open_fallback(monkeypatch):
    from client.auth_provider import AuthProvider
    from client.http_client import GameHttpClient
    from core.config import settings
    from core.proxy_pool import ProxyEntry, proxy_pool_manager
    from core.state_hub import state_hub

    await proxy_pool_manager.stop_checker()
    proxy_pool_manager.fallback_to_direct_total = 0
    proxy_pool_manager.routed_requests_total = 0
    proxy_pool_manager.checker_enabled = True
    proxy_pool_manager.redirect_enabled = True
    proxy_pool_manager._active_proxies["http://9.9.9.9:8080"] = ProxyEntry("http://9.9.9.9:8080", "DE", 90.0)

    try:
        direct_calls: list[str] = []

        def direct_handler(request: httpx.Request) -> httpx.Response:
            direct_calls.append(request.url.path)
            return httpx.Response(200, json={"via": "direct", "path": request.url.path})

        mock_direct = httpx.AsyncClient(transport=httpx.MockTransport(direct_handler), base_url=settings.API_BASE_URL)
        auth = AuthProvider(account_id=701)
        auth._access_token = "tok"
        auth._access_exp = 9999999999
        auth.get_valid_token = AsyncMock(return_value="tok")

        # 1) Аккаунт со статическим proxy_url никогда не использует ProxyPool
        static_client = GameHttpClient(auth_provider=auth, proxy_url="http://127.0.0.1:9999")
        assert static_client._should_use_proxy_pool("/api/player/init", "player_init", False) is False

        # 2) Обычный аккаунт: /api/auth/* всегда direct
        cli = GameHttpClient(auth_provider=auth, custom_client=mock_direct)
        assert cli._should_use_proxy_pool("/api/auth/login", "auth", False) is False

        # 3) При активном SSE-подписчике запросы идут строго через direct
        q = state_hub.subscribe(701)
        try:
            assert cli._should_use_proxy_pool("/api/player/init", "player_init", False) is False
        finally:
            state_hub.unsubscribe(701, q)

        # 4) Фоновый запрос (0 подписчиков) идет через ProxyPool; при сбое прокси -> карантин + fail-open в direct
        assert cli._should_use_proxy_pool("/api/player/init", "player_init", False) is True

        async def _failing_dyn_proxy(dyn_proxy: str, *, method: str, url: str, headers: dict, **kwargs):
            await proxy_pool_manager.report_failure(dyn_proxy, reason="ConnectTimeout")
            proxy_pool_manager.record_direct_fallback()
            return None

        monkeypatch.setattr(cli, "_send_via_dynamic_proxy", _failing_dyn_proxy)

        resp = await cli.post("/api/player/init", json={})
        assert resp.status_code == 200
        assert resp.json()["via"] == "direct"
        assert "/api/player/init" in direct_calls
        assert proxy_pool_manager.fallback_to_direct_total == 1
        # Разовый сбой не выкидывает прокси; второй подряд сбой переводит в мягкий карантин
        assert proxy_pool_manager._is_quarantined("http://9.9.9.9:8080") is False

        resp2 = await cli.post("/api/player/init", json={})
        assert resp2.status_code == 200
        assert proxy_pool_manager.fallback_to_direct_total == 2
        assert proxy_pool_manager._is_quarantined("http://9.9.9.9:8080") is True
    finally:
        await proxy_pool_manager.stop_checker()


# ---------------------------------------------------------------------------
# 4. Админ API и персистентность в БД
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_admin_proxy_pool_api_auth_invariant_and_db_persistence(monkeypatch):
    from core.database import init_db
    from core.proxy_pool import ProxyPoolManager, proxy_pool_manager
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
    from web.app import create_app

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        from core.database import get_session
        from core.models import Account
        async with get_session(eng) as s:
            s.add(Account(id=1, phone="+70000000001", status="active"))
            await s.commit()
        await proxy_pool_manager.stop_checker()
        proxy_pool_manager._custom_fetch_fn = AsyncMock(return_value=[])
        monkeypatch.setattr("core.config.settings.WEB_ADMIN_TOKEN", "test_secret_admin_token")

        monkeypatch.setattr("web.admin_routes._get_engine", lambda: eng)
        if True:
            app = create_app()
            client = TestClient(app)

            # Без авторизации -> 401/403
            unauth = client.get("/api/v1/admin/proxy-pool/status")
            assert unauth.status_code in (401, 403)

            headers = {"X-Admin-Token": "test_secret_admin_token"}

            # Нарушение инварианта -> 400
            bad = client.post(
                "/api/v1/admin/proxy-pool/config",
                headers=headers,
                json={"checker_enabled": False, "redirect_enabled": True},
            )
            assert bad.status_code == 400

            # Включаем checker + redirect -> 200 и сохраняется в БД
            ok = client.post(
                "/api/v1/admin/proxy-pool/config",
                headers=headers,
                json={"checker_enabled": True, "redirect_enabled": True},
            )
            assert ok.status_code == 200
            body = ok.json()
            assert body["checker_enabled"] is True
            assert body["redirect_enabled"] is True

            # Новый ProxyPoolManager восстанавливает состояние из БД после рестарта
            restored = ProxyPoolManager()
            restored._custom_fetch_fn = AsyncMock(return_value=[])
            st_restored = await restored.load_from_db(engine=eng)
            assert st_restored["checker_enabled"] is True
            assert st_restored["redirect_enabled"] is True
            await restored.stop_checker()
            await proxy_pool_manager.stop_checker()
    finally:
        await dispose_test_pg_engine(eng)


# ---------------------------------------------------------------------------
# 5. Регрессия верстки карточки ProxyPool в реальных файлах админки
# ---------------------------------------------------------------------------
def test_admin_proxy_pool_layout_isolated_and_no_pipes():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    html_text = (root / "web" / "static" / "admin" / "index.html").read_text(encoding="utf-8")
    css_text = (root / "web" / "static" / "admin" / "admin.css").read_text(encoding="utf-8")
    js_text = (root / "web" / "static" / "admin" / "admin.js").read_text(encoding="utf-8")

    pp_start = html_text.index('id="admin-proxy-pool-card"')
    pp_end = html_text.index("Сервисные инструменты обслуживания", pp_start)
    pp_html = html_text[pp_start:pp_end]

    # Изолированные классы, текстовые заголовки НЕ внутри .admin-switch / .proxy-pool-switch
    assert 'class="proxy-pool-toggle-card"' in pp_html
    assert 'class="proxy-pool-switch"' in pp_html
    assert 'class="proxy-pool-slider"' in pp_html
    assert '<label class="admin-switch"' not in pp_html
    assert ".proxy-pool-switch" in css_text
    assert ".proxy-pool-toggle-card" in css_text
    assert ".proxy-pool-metrics" in css_text

    # Отсутствуют мусорные разделители " | " в строках метрик ProxyPool
    pp_js_start = js_text.index("function renderProxyPoolStatus")
    pp_js_end = js_text.index("async function loadProxyPoolStatus", pp_js_start)
    pp_js = js_text[pp_js_start:pp_js_end]
    for bad in ("| Живые прокси", "| Средний пинг", "| Карантин", "| Редиректы", "| Последняя проверка"):
        assert bad not in pp_html
        assert bad not in pp_js
    assert '.join(" | ")' not in pp_js

    # Все ID из admin.js присутствуют в index.html
    for req_id in (
        "admin-proxy-pool-card",
        "proxy-pool-state-badge",
        "btn-pp-refresh",
        "pp-checker-toggle",
        "pp-redirect-toggle",
        "pp-redirect-card",
        "pp-metrics",
        "pp-proxies-wrap",
        "pp-proxies-tbody",
    ):
        assert f'id="{req_id}"' in html_text


def test_admin_proxy_pool_last_check_formatting_and_css():
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    css_text = (root / "web" / "static" / "admin" / "admin.css").read_text(encoding="utf-8")
    js_text = (root / "web" / "static" / "admin" / "admin.js").read_text(encoding="utf-8")

    assert "font-variant-numeric: tabular-nums;" in css_text
    assert "flex-shrink: 0;" in css_text
    assert "formatProxyPoolLastCheck(" in js_text

    fn_start = js_text.index("function formatProxyPoolLastCheck")
    fn_end = js_text.index("function renderProxyPoolStatus", fn_start)
    fn_src = js_text[fn_start:fn_end]

    script = fn_src + """
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };
const c1 = formatProxyPoolLastCheck("2026-12-17T23:27:55.998994+00:00");
assert(c1 === "18.12 02:27", "c1=" + c1);
const c2 = formatProxyPoolLastCheck("2026-12-31T21:05:00+00:00");
assert(c2 === "01.01 00:05", "c2=" + c2);
const c3 = formatProxyPoolLastCheck("2026-12-17T10:09:12Z");
assert(c3 === "17.12 13:09", "c3=" + c3);
assert(formatProxyPoolLastCheck(null) === "-", "null");
assert(formatProxyPoolLastCheck(undefined) === "-", "undefined");
assert(formatProxyPoolLastCheck("") === "-", "empty");
assert(formatProxyPoolLastCheck("invalid-date") === "-", "invalid");
assert(!c1.includes("2026") && !c1.includes(",") && !c1.includes("МСК"), "artifacts");
console.log("JS_FORMAT_OK");
"""
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", check=True)
    assert "JS_FORMAT_OK" in proc.stdout


# ---------------------------------------------------------------------------
# 6. Спринт 2.3: персистентность состояния, socks5 и двухэтапный чекер 150 мс
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_proxy_pool_state_persistence_and_shutdown(monkeypatch):
    import time as _t
    from core.database import init_db
    from core.proxy_pool import ProxyEntry, ProxyPoolManager
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 150)

        mgr = ProxyPoolManager()
        mgr._custom_fetch_fn = AsyncMock(return_value=[])
        mgr.checker_enabled = True
        mgr.redirect_enabled = True
        mgr.last_check_at = "2026-12-18T00:00:00+00:00"
        mgr.routed_requests_total = 42
        mgr.fallback_to_direct_total = 3
        mgr.proxy_429_total = 1
        mgr._active_proxies["socks5://5.5.5.5:1080"] = ProxyEntry(
            "socks5://5.5.5.5:1080", "DE", "socks5", 85.0, ok_count=10, fail_count=1
        )
        now = _t.time()
        mgr._quarantine["http://dead.proxy:8080"] = now + 600.0
        mgr._quarantine["http://expired.proxy:8080"] = now - 60.0

        await mgr.save_to_db(engine=eng)
        await mgr.shutdown(db_engine=eng)

        restored = ProxyPoolManager()
        restored._custom_fetch_fn = AsyncMock(return_value=[])
        st = await restored.load_from_db(db_engine=eng)
        assert st["checker_enabled"] is True
        assert st["redirect_enabled"] is True
        assert st["active_count"] == 1
        assert "socks5://5.5.5.5:1080" in restored._active_proxies
        assert restored._is_quarantined("http://dead.proxy:8080") is True
        assert "http://expired.proxy:8080" not in restored._quarantine
        assert restored.last_check_at == "2026-12-18T00:00:00+00:00"
        assert restored.routed_requests_total == 42
        assert restored.fallback_to_direct_total == 3
        await restored.stop_checker()
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_proxy_pool_socks5_parsing_and_transport():
    from client.proxy_coordinator import ProxyTransportCoordinator
    from core.proxy_pool import parse_proxy_lines

    raw = """
    http://1.2.3.4:8080
    socks5://5.6.7.8:1080
    socks4://9.9.9.9:1080
    ftp://1.1.1.1:21
    """
    parsed = parse_proxy_lines(raw, country="NL")
    assert parsed == [("http://1.2.3.4:8080", "NL"), ("socks5://5.6.7.8:1080", "NL")]

    coord = ProxyTransportCoordinator("socks5://127.0.0.1:1080")
    tr = coord.get_transport()
    assert tr is not None
    await coord.aclose()


@pytest.mark.asyncio
async def test_proxy_pool_two_stage_checker_and_150ms_threshold(monkeypatch):
    from core.proxy_pool import ProxyPoolManager

    mgr = ProxyPoolManager()
    monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 150)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_TARGET_SIZE", 1)

    candidates = [
        ("http://tcp-dead.local:8080", "DE"),
        ("http://tcp-slow.local:8080", "DE"),
        ("socks5://https-slow.local:1080", "NL"),
        ("socks5://fast-winner.local:1080", "FI"),
        ("http://extra-after-stop.local:8080", "PL"),
    ]
    mgr._custom_fetch_fn = AsyncMock(return_value=candidates)

    stage2_called: list[str] = []

    async def _tcp_probe(url: str):
        if "tcp-dead" in url:
            return None
        if "tcp-slow" in url:
            return None  # tcp > 150ms отсекается на Этапе 1
        return 25.0

    async def _https_probe(url: str, _target: str):
        stage2_called.append(url)
        if "https-slow" in url:
            return 220.0
        if "fast-winner" in url:
            return 95.0
        return 110.0

    mgr._custom_tcp_probe_fn = _tcp_probe
    mgr._custom_probe_fn = _https_probe
    mgr.checker_enabled = True
    st = await mgr.run_check_cycle()

    assert "http://tcp-dead.local:8080" not in stage2_called
    assert "http://tcp-slow.local:8080" not in stage2_called
    assert mgr._is_quarantined("http://tcp-dead.local:8080") is True
    assert mgr._is_quarantined("socks5://https-slow.local:1080") is True
    assert st["active_count"] == 1
    assert "socks5://fast-winner.local:1080" in mgr._active_proxies


@pytest.mark.asyncio
async def test_stage2_warm_rtt_reuses_get_after_head_405(monkeypatch):
    from core.proxy_pool import ProxyPoolManager

    mgr = ProxyPoolManager()
    monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 150)

    calls: list[str] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def head(self, url: str):
            calls.append("HEAD")
            await asyncio.sleep(0.09)
            return httpx.Response(405)

        async def get(self, url: str):
            calls.append("GET")
            await asyncio.sleep(0.09)
            return httpx.Response(200)

    monkeypatch.setattr("core.proxy_pool.httpx.AsyncClient", _FakeAsyncClient)
    warm_ms = await mgr._probe_candidate("http://1.2.3.4:8080", "https://example.com/")

    assert calls == ["HEAD", "GET", "GET"]
    assert warm_ms is not None
    assert warm_ms <= 150.0


# ---------------------------------------------------------------------------
# 7. Спринт 2.4: _BorrowedTransport, 200 мс, дедупликация IP, мягкий карантин
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_borrowed_transport_does_not_close_shared_coordinator_transport(monkeypatch):
    from client.http_client import GameHttpClient
    from core.proxy_pool import ProxyEntry, proxy_pool_manager

    class _SpyTransport(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self.closed = False
            self.requests = 0

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            assert not self.closed, "Shared transport was closed!"
            self.requests += 1
            return httpx.Response(200, json={"ok": True, "n": self.requests})

        async def aclose(self) -> None:
            self.closed = True

    spy = _SpyTransport()

    class _FakeCoord:
        proxy_key = "http://10.20.30.40:8080"

        async def acquire(self, *args, **kwargs):
            return None

        def get_transport(self):
            return spy

        def record_success(self, *args, **kwargs):
            return None

        def record_429(self, *args, **kwargs):
            return 1.0

    proxy_url = "http://10.20.30.40:8080"
    proxy_pool_manager._active_proxies.clear()
    proxy_pool_manager._active_proxies[proxy_url] = ProxyEntry(proxy_url, "DE", "http", 70.0)
    monkeypatch.setattr("client.http_client.get_proxy_coordinator", lambda _u: _FakeCoord())

    auth = AsyncMock()
    auth.account_id = 1
    hc = GameHttpClient(auth_provider=auth, base_url="https://example.test")

    try:
        # 3 последовательных запроса
        for _ in range(3):
            r = await hc._send_via_dynamic_proxy(
                proxy_url, method="GET", url="/api/test", headers={}, endpoint_group="other"
            )
            assert r is not None and r.status_code == 200

        # 3 параллельных запроса
        par = await asyncio.gather(*[
            hc._send_via_dynamic_proxy(
                proxy_url, method="GET", url="/api/test", headers={}, endpoint_group="other"
            )
            for _ in range(3)
        ])
        assert all(r is not None and r.status_code == 200 for r in par)
        assert spy.closed is False
        assert spy.requests == 6
        assert proxy_url in proxy_pool_manager._active_proxies
    finally:
        proxy_pool_manager._active_proxies.clear()
        await hc.aclose()


@pytest.mark.asyncio
async def test_proxy_pool_200ms_threshold_and_runtime_degrade(monkeypatch):
    import time
    from core.proxy_pool import ProxyPoolManager

    mgr = ProxyPoolManager()
    monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 200)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_TARGET_SIZE", 2)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_RUNTIME_DEGRADE_MS", 600.0)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_SOFT_QUARANTINE_SEC", 240.0)

    p_url = "socks5://11.22.33.44:1080"
    mgr._custom_fetch_fn = AsyncMock(return_value=[(p_url, "DE")])
    mgr._custom_tcp_probe_fn = AsyncMock(return_value=45.0)
    mgr._custom_probe_fn = AsyncMock(return_value=185.0)
    mgr.checker_enabled = True

    st = await mgr.run_check_cycle()
    assert st["active_count"] == 1
    assert p_url in mgr._active_proxies

    # 3 успешных боевых запроса по 320 мс не выкидывают живой прокси
    for _ in range(3):
        mgr.report_success(p_url, latency_ms=320.0)
    assert p_url in mgr._active_proxies

    # 4 подряд запроса по 750 мс переводят в мягкий карантин (240 с)
    for _ in range(4):
        mgr.report_success(p_url, latency_ms=750.0)
    assert p_url not in mgr._active_proxies
    assert mgr._is_quarantined(p_url) is True
    ttl_left = mgr._quarantine[p_url] - time.time()
    assert 200.0 <= ttl_left <= 245.0


@pytest.mark.asyncio
async def test_proxy_pool_ip_dedup_and_all_slots_round_robin(monkeypatch):
    from core.proxy_pool import ProxyEntry, ProxyPoolManager

    mgr = ProxyPoolManager()
    monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 200)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_TARGET_SIZE", 8)

    mgr._custom_fetch_fn = AsyncMock(return_value=[
        ("http://1.2.3.4:8080", "DE"),
        ("socks5://1.2.3.4:1080", "DE"),
    ])
    mgr._custom_tcp_probe_fn = AsyncMock(return_value=30.0)
    mgr._custom_probe_fn = AsyncMock(side_effect=[90.0, 120.0])
    mgr.checker_enabled = True

    await mgr.run_check_cycle()
    assert len(mgr._active_proxies) == 1

    # Проверяем распределение по всем 6 активным слотам (а не только [:4])
    mgr._active_proxies.clear()
    for i in range(1, 7):
        u = f"http://10.0.0.{i}:8080"
        mgr._active_proxies[u] = ProxyEntry(u, "DE", "http", float(50 + i))
    mgr.redirect_enabled = True

    picked = [mgr.acquire_proxy() for _ in range(6)]
    assert len(set(picked)) == 6


@pytest.mark.asyncio
async def test_proxy_pool_quarantine_expiry_reenters_candidates(monkeypatch):
    import time
    from core.proxy_pool import ProxyPoolManager

    mgr = ProxyPoolManager()
    p_url = "http://9.8.7.6:8080"
    mgr._custom_fetch_fn = AsyncMock(return_value=[(p_url, "NL")])

    mgr._put_quarantine(p_url, ttl_sec=240.0)
    assert mgr._is_quarantined(p_url) is True
    assert await mgr._fetch_candidates() == []

    # Имитируем истечение TTL
    mgr._quarantine[p_url] = time.time() - 1.0
    cands = await mgr._fetch_candidates()
    assert cands == [(p_url, "NL")]
    assert p_url not in mgr._quarantine


# ---------------------------------------------------------------------------
# 8. Спринт 2.6: форматы парсера, 350 мс, мягкая перепроверка и last_cycle_stats
# ---------------------------------------------------------------------------
def test_parse_proxy_lines_formats_and_filtering():
    from core.proxy_pool import parse_proxy_lines

    raw = """
    # comment
    http://1.2.3.4:8080
    socks5://1.2.3.4:1080
    socks4://5.5.5.5:1080
    user:pass@6.6.6.6:8080
    7.7.7.7:99999
    8.8.8.8:8080
    """
    parsed_strict = parse_proxy_lines(raw, country="NL")
    assert parsed_strict == [
        ("http://1.2.3.4:8080", "NL"),
        ("socks5://1.2.3.4:1080", "NL"),
    ]

    bare_raw = """
    # header
    1.2.3.4:1080
    9.9.9.9:3128:de
    socks4://4.4.4.4:1080
    user:pass@2.2.2.2:1080
    10.0.0.1:0
    """
    parsed_socks = parse_proxy_lines(bare_raw, default_scheme="socks5")
    assert parsed_socks == [
        ("socks5://1.2.3.4:1080", ""),
        ("socks5://9.9.9.9:3128", "DE"),
    ]

    parsed_http = parse_proxy_lines("1.2.3.4:8080:de", default_scheme="http")
    assert parsed_http == [("http://1.2.3.4:8080", "DE")]


@pytest.mark.asyncio
async def test_proxy_pool_350ms_threshold(monkeypatch):
    from core.proxy_pool import ProxyPoolManager

    mgr = ProxyPoolManager()
    monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 350)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_TARGET_SIZE", 4)

    mgr._custom_fetch_fn = AsyncMock(return_value=[
        ("http://1.1.1.1:8080", "DE"),
        ("socks5://2.2.2.2:1080", "NL"),
    ])
    mgr._custom_tcp_probe_fn = AsyncMock(return_value=90.0)
    mgr._custom_probe_fn = AsyncMock(side_effect=lambda u, _t: 320.0 if "1.1.1.1" in u else 365.0)
    mgr.checker_enabled = True

    st = await mgr.run_check_cycle()
    assert st["active_count"] == 1
    assert "http://1.1.1.1:8080" in mgr._active_proxies
    assert "socks5://2.2.2.2:1080" not in mgr._active_proxies
    assert mgr._is_quarantined("socks5://2.2.2.2:1080") is True


@pytest.mark.asyncio
async def test_proxy_pool_soft_recheck_with_retry_and_soft_quarantine(monkeypatch):
    import time
    from core.proxy_pool import ProxyEntry, ProxyPoolManager

    mgr = ProxyPoolManager()
    monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 350)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_TARGET_SIZE", 2)
    monkeypatch.setattr("core.config.settings.PROXY_POOL_SOFT_QUARANTINE_SEC", 240.0)

    ok_retry = "http://3.3.3.3:8080"
    fail_both = "socks5://4.4.4.4:1080"
    mgr._active_proxies[ok_retry] = ProxyEntry(ok_retry, "DE", "http", 120.0)
    mgr._active_proxies[fail_both] = ProxyEntry(fail_both, "NL", "socks5", 140.0)

    attempts = {ok_retry: 0, fail_both: 0}

    async def _probe(u: str, _t: str):
        attempts[u] += 1
        if u == ok_retry:
            return None if attempts[u] == 1 else 180.0
        return None

    mgr._custom_fetch_fn = AsyncMock(return_value=[])
    mgr._custom_probe_fn = _probe
    mgr.checker_enabled = True

    await mgr.run_check_cycle()
    assert ok_retry in mgr._active_proxies
    assert mgr._active_proxies[ok_retry].latency_ms == 180.0
    assert fail_both not in mgr._active_proxies
    assert mgr._is_quarantined(fail_both) is True
    ttl_left = mgr._quarantine[fail_both] - time.time()
    assert 200.0 <= ttl_left <= 245.0


@pytest.mark.asyncio
async def test_proxy_pool_cycle_stats_collection_and_db_persistence(monkeypatch):
    from core.database import init_db
    from core.proxy_pool import ProxyEntry, ProxyPoolManager
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        monkeypatch.setattr("core.config.settings.PROXY_POOL_MAX_LATENCY_MS", 350)
        monkeypatch.setattr("core.config.settings.PROXY_POOL_TARGET_SIZE", 4)

        mgr = ProxyPoolManager()
        mgr._active_proxies["http://5.5.5.5:8080"] = ProxyEntry("http://5.5.5.5:8080", "DE", "http", 100.0)
        mgr._custom_fetch_fn = AsyncMock(return_value=[
            ("http://6.6.6.6:8080", "NL"),
            ("http://7.7.7.7:8080", "FI"),
        ])
        mgr._custom_tcp_probe_fn = AsyncMock(side_effect=lambda u: 50.0 if "6.6.6.6" in u else None)
        mgr._custom_probe_fn = AsyncMock(return_value=140.0)
        mgr.checker_enabled = True

        st = await mgr.run_check_cycle()
        cs = st["last_cycle_stats"]
        assert cs["rechecked_total"] == 1
        assert cs["rechecked_ok"] == 1
        assert cs["sampled"] == 2
        assert cs["tcp_ok"] == 1
        assert cs["https_ok"] == 1
        assert cs["duration_ms"] >= 0.0

        await mgr.save_to_db(engine=eng)
        await mgr.shutdown(db_engine=eng)

        restored = ProxyPoolManager()
        restored._custom_fetch_fn = AsyncMock(return_value=[])
        st2 = await restored.load_from_db(db_engine=eng)
        assert st2["last_cycle_stats"] == cs
        await restored.stop_checker()
    finally:
        await dispose_test_pg_engine(eng)
