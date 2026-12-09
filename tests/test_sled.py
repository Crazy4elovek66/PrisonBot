"""Тесты модуля события «Санки» (client/api/sled.py, workers/sled_worker.py, web/routers/sled.py, UI)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from client.api.sled import SLED_BOOST_IDS, SledAPI, parse_sled_state
from core.config import settings
from core.database import get_or_create_config, get_session, init_db
from core.models import Account, SessionData
from core.runtime_registry import runtime_registry
from core.server_health import server_health_monitor
from core.state_hub import LiveStateHub
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import app
from workers.sled_worker import SledWorker

ROOT = Path(__file__).resolve().parent.parent


def _sample_live_state(breath: int = 141, breath_at: int = 1796413459, race: dict | None = None) -> dict:
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    return {
        "runId": 24,
        "phase": "active",
        "startsAt": min(1796288758, now_epoch - 3600),
        "activeUntil": max(1796806800, now_epoch + 86400 * 7),
        "claimUntil": max(1796893200, now_epoch + 86400 * 8),
        "day": 2,
        "points": 6650,
        "level": 10,
        "breath": breath,
        "breathAt": breath_at,
        "details": 970,
        "sled": {
            "parts": [5, 6, 7, 8],
            "durability": 26,
            "maxDurability": 60,
            "stats": {"speed": 105, "reliability": 121, "handling": 149},
        },
        "tokens": {"pacan": 90, "blatnoy": 60, "avtoritet": 0, "ponty": 0},
        "streak": 2,
        "lastBoost": 2,
        "race": race,
    }


def _sample_live_config() -> dict:
    return {
        "breath": {"max": 200, "restoreSecondsPerPoint": 144, "raceCost": 10},
        "race": {"boostWindowSeconds": 5, "startCutoffSeconds": 10, "defaultBoost": 1},
        "levels": [{"level": 10, "minPoints": 5000}, {"level": 11, "minPoints": 7500}],
        "boosts": [
            {"boostId": 1, "name": "Слабый", "speed": -40, "reliability": 40, "handling": 0},
            {"boostId": 2, "name": "Средний", "speed": 1, "reliability": 0, "handling": 0},
            {"boostId": 3, "name": "Сильный", "speed": 40, "reliability": 0, "handling": -40},
        ],
    }


def test_parse_sled_state_real_payload_and_breath_regen():
    now_dt = datetime.fromtimestamp(1796413459 + 200, tz=timezone.utc)  # +200с -> +1 дыхалка (144с), осталось 88с
    parsed = parse_sled_state(_sample_live_state(breath=141, breath_at=1796413459), _sample_live_config(), now_utc=now_dt)

    assert parsed["active"] is True
    assert parsed["day"] == 2
    assert parsed["breath"]["current"] == 142
    assert parsed["breath"]["max"] == 200
    assert parsed["breath"]["cost_per_race"] == 10
    assert parsed["breath"]["regen_interval_sec"] == 144
    assert parsed["breath"]["next_regen_in_sec"] == 88
    assert parsed["tokens"] == 150
    assert parsed["tokens_by_kind"] == {"pacan": 90, "blatnoy": 60, "avtoritet": 0, "ponty": 0}
    assert parsed["parts"] == 970
    assert parsed["level"] == 10
    assert parsed["xp"] == 6650
    assert parsed["xp_need"] == 7500
    assert parsed["sled"]["speed"] == 105
    assert parsed["sled"]["reliability"] == 121
    assert parsed["sled"]["handling"] == 149
    assert parsed["sled"]["durability"] == 26
    assert parsed["sled"]["max_durability"] == 60
    assert parsed["sled"]["on_plank"] is False


@pytest.mark.asyncio
async def test_sled_worker_auto_drain_push_power_wakeup_and_fail_closed():
    now_ts = int(datetime.now(timezone.utc).timestamp())
    hub = LiveStateHub()
    wakeups: list[tuple[str, datetime]] = []

    # Имитируем старт с 25 дыхалки -> 2 заезда, остаток 5 -> wakeup до 10 дыхалки
    breath_box = {"val": 25}
    tokens_box = {"pacan": 100}

    async def fake_start():
        breath_box["val"] -= 10
        return {"race": {"seq": 1, "startedAtMs": now_ts * 1000, "boostUntilMs": 0, "opponents": []}, "breath": breath_box["val"], "breathAt": now_ts}

    async def fake_boost(power):
        return {"boost": SLED_BOOST_IDS.get(power, 2)}

    async def fake_finish():
        tokens_box["pacan"] += 20
        return {
            "seq": 1,
            "outcome": "win",
            "points": 6700,
            "level": 10,
            "details": 975,
            "tokens": {"pacan": tokens_box["pacan"], "blatnoy": 60, "avtoritet": 0, "ponty": 0},
            "breath": breath_box["val"],
            "breathAt": now_ts,
            "reward": {"points": 50, "details": 5, "tokens": {"pacan": 20}},
        }

    api = MagicMock(spec=SledAPI)
    api.get_state = AsyncMock(side_effect=lambda: _sample_live_state(breath=breath_box["val"], breath_at=now_ts))
    api.get_config = AsyncMock(return_value=_sample_live_config())
    api.start_race = AsyncMock(side_effect=fake_start)
    api.select_boost = AsyncMock(side_effect=fake_boost)
    api.finish_race = AsyncMock(side_effect=fake_finish)

    worker = SledWorker(
        account_id=1,
        sled_api=api,
        db_engine=None,
        on_wakeup_schedule=lambda name, dt: wakeups.append((name, dt)),
        state_hub=hub,
        inter_race_delay_sec=0.0,
    )
    cfg = SimpleNamespace(is_paused=False, auto_sled_enabled=True, sled_push_power="strong")

    res = await worker.run_cycle(config=cfg)
    assert res["status"] == "ok"
    assert res["races_done"] == 2
    assert breath_box["val"] == 5
    assert api.start_race.await_count == 2
    api.select_boost.assert_awaited_with("strong")
    assert len(wakeups) == 1 and wakeups[0][0] == "sled"
    dom = hub.get_domain_state(1, "sled")
    assert dom is not None and dom.data["tokens"] == 200  # 100+20+20+60

    # breath = 9 -> 0 заездов, только wakeup
    api.start_race.reset_mock()
    breath_box["val"] = 9
    wakeups.clear()
    res_low = await worker.run_cycle(config=cfg)
    assert res_low["races_done"] == 0
    assert api.start_race.await_count == 0
    assert len(wakeups) == 1

    # auto_sled_enabled=False, is_paused=True, maintenance=True -> 0 запросов
    breath_box["val"] = 50
    api.get_state.reset_mock()
    assert (await worker.run_cycle(config=SimpleNamespace(is_paused=False, auto_sled_enabled=False, sled_push_power="weak")))["reason"] == "disabled"
    assert (await worker.run_cycle(config=SimpleNamespace(is_paused=True, auto_sled_enabled=True, sled_push_power="weak")))["reason"] == "paused"
    server_health_monitor._state.is_maintenance = True
    assert (await worker.run_cycle(config=cfg))["reason"] == "maintenance"
    server_health_monitor._state.is_maintenance = False
    assert api.get_state.await_count == 0

    # Fail-Closed: никаких методов платных покупок (дыхалки за мыло, ремонта, сундуков) в SledAPI нет
    for forbidden in ("buy_energy", "repair_sled", "open_chest"):
        assert not hasattr(SledAPI, forbidden)


@pytest.mark.asyncio
async def test_sled_multiuser_isolation_and_http_endpoints(monkeypatch):
    engine = await create_test_pg_engine()
    await init_db(engine)
    now_ts = int(datetime.now(timezone.utc).timestamp())

    try:
        async with get_session(engine) as session:
            a1 = Account(id=1, phone="+79990001101", nickname="User1", role="admin", owner_tg_id=437225657)
            a2 = Account(id=2, phone="+79990001102", nickname="User2", role="user", owner_tg_id=222333444)
            session.add_all([a1, a2])
            await session.flush()
            session.add_all([SessionData(account_id=1, access_token="t1"), SessionData(account_id=2, access_token="t2")])
            await session.commit()

        await get_or_create_config(1, engine)
        await get_or_create_config(2, engine)

        api1 = MagicMock(spec=SledAPI)
        api1.get_state = AsyncMock(return_value=_sample_live_state(breath=30, breath_at=now_ts))
        api1.get_config = AsyncMock(return_value=_sample_live_config())
        api1.start_race = AsyncMock(return_value={"race": {"seq": 10, "startedAtMs": now_ts * 1000, "boostUntilMs": 0, "opponents": []}, "breath": 20, "breathAt": now_ts})
        api1.select_boost = AsyncMock(return_value={"boost": 1})
        api1.finish_race = AsyncMock(return_value={"seq": 10, "outcome": "win", "points": 6700, "level": 10, "details": 980, "tokens": {"pacan": 115, "blatnoy": 60, "avtoritet": 0, "ponty": 0}, "breath": 20, "breathAt": now_ts, "reward": {"points": 50, "details": 10, "tokens": {"pacan": 25}}})

        api2 = MagicMock(spec=SledAPI)
        api2.get_state = AsyncMock(return_value=_sample_live_state(breath=5, breath_at=now_ts))
        api2.get_config = AsyncMock(return_value=_sample_live_config())

        rt1 = runtime_registry.get_or_create(1)
        rt2 = runtime_registry.get_or_create(2)
        orig_rt1 = (rt1.db_engine, getattr(rt1, "sled_api", None), getattr(rt1, "sled_worker", None))
        orig_rt2 = (rt2.db_engine, getattr(rt2, "sled_api", None), getattr(rt2, "sled_worker", None))
        rt1.db_engine = engine
        rt2.db_engine = engine
        rt1.sled_api = api1
        rt2.sled_api = api2
        rt1.sled_worker = SledWorker(account_id=1, sled_api=api1, db_engine=engine, state_hub=LiveStateHub(), inter_race_delay_sec=0.0)
        rt2.sled_worker = SledWorker(account_id=2, sled_api=api2, db_engine=engine, state_hub=LiveStateHub(), inter_race_delay_sec=0.0)

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "sled_test_tok")
        headers = {"X-Admin-Token": "sled_test_tok"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Настройки аккаунта 1 и аккаунта 2 изолированы
            p1 = await client.patch("/api/v1/sled/config?account_id=1", json={"auto_sled_enabled": False, "sled_push_power": "weak"}, headers=headers)
            assert p1.status_code == 200
            assert p1.json()["auto_sled_enabled"] is False
            assert p1.json()["sled_push_power"] == "weak"

            p2 = await client.patch("/api/v1/sled/config?account_id=2", json={"auto_sled_enabled": False, "sled_push_power": "strong"}, headers=headers)
            assert p2.status_code == 200
            assert p2.json()["auto_sled_enabled"] is False
            assert p2.json()["sled_push_power"] == "strong"

            # Валидация невалидной силы толчка -> 422
            bad = await client.patch("/api/v1/sled/config?account_id=1", json={"sled_push_power": "turbo"}, headers=headers)
            assert bad.status_code == 422

            # 2. Состояние обоих аккаунтов независимо
            s1 = await client.get("/api/v1/sled/state?account_id=1&force=true", headers=headers)
            s2 = await client.get("/api/v1/sled/state?account_id=2&force=true", headers=headers)
            assert s1.status_code == 200 and s2.status_code == 200
            assert s1.json()["breath"]["current"] == 30 and s1.json()["sled_push_power"] == "weak"
            assert s2.json()["breath"]["current"] == 5 and s2.json()["sled_push_power"] == "strong"

            # 3. Ручной заезд для аккаунта 1 успешен, для аккаунта 2 (breath=5) -> 400
            r1 = await client.post("/api/v1/sled/race?account_id=1", json={}, headers=headers)
            assert r1.status_code == 200
            assert r1.json()["race_result"]["won"] is True
            assert r1.json()["tokens"] == 175
            assert r1.json()["breath"]["current"] == 20

            r2 = await client.post("/api/v1/sled/race?account_id=2", json={}, headers=headers)
            assert r2.status_code == 400
    finally:
        rt1.db_engine, rt1.sled_api, rt1.sled_worker = orig_rt1
        rt2.db_engine, rt2.sled_api, rt2.sled_worker = orig_rt2
        await dispose_test_pg_engine(engine)


def test_sled_frontend_files_and_icons():
    import json
    import subprocess

    js_path = ROOT / "web" / "static" / "js" / "sled.js"
    app_js_path = ROOT / "web" / "static" / "app.js"
    assert js_path.is_file()
    js_text = js_path.read_text(encoding="utf-8")
    app_js_text = app_js_path.read_text(encoding="utf-8")

    # 1. В sled.js нет вызовов apiCall и используется apiFetch из app.js
    assert "apiCall" not in js_text
    assert "apiFetch(" in js_text
    assert "async function apiFetch(" in app_js_text
    assert "_updateSledBreathTimerTick" in js_text
    assert "visibilitychange" in js_text
    assert "sled-tokens-val" not in js_text
    for tok_id in ("sled-token-pacan", "sled-token-blatnoy", "sled-token-avtoritet", "sled-token-ponty"):
        assert tok_id in js_text

    # Системные тумблеры в index.html (без старого class="switch")
    index_html = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="cfg-auto_sled_enabled"' in index_html
    assert 'id="cfg-auto_sled_buy_sled"' in index_html
    assert '<label class="switch">' not in index_html

    # Проверка валидности всех 11 оригинальных .webp иконок через Pillow
    from PIL import Image
    for icon_name in (
        "sled_icon.webp",
        "sled_breath.webp",
        "sled_details.webp",
        "sled_stat_speed.webp",
        "sled_stat_reliability.webp",
        "sled_stat_handling.webp",
        "sled_stat_durability.webp",
        "sled_token_pacan.webp",
        "sled_token_blatnoy.webp",
        "sled_token_avtoritet.webp",
        "sled_token_ponty.webp",
    ):
        ip = ROOT / "web" / "static" / "assets" / "icons" / icon_name
        assert ip.is_file() and ip.stat().st_size > 0
        with Image.open(ip) as im:
            assert im.width > 0 and im.height > 0

    # 2. Smoke-тест реального выполнения функций sled.js в Node.js VM с контрактом apiFetch из app.js
    node_script = f"""
    const fs = require("fs");
    const vm = require("vm");
    const sledCode = fs.readFileSync({json.dumps(str(js_path))}, "utf8");
    const calls = [];
    const elements = {{}};
    const mkEl = (id) => {{
      if (!elements[id]) {{
        elements[id] = {{
          id,
          textContent: "",
          innerHTML: "",
          value: "",
          checked: false,
          disabled: false,
          style: {{}},
          classList: {{ toggle: () => {{}} }},
          setAttribute: () => {{}},
          getAttribute: () => "strong",
          addEventListener: () => {{}},
        }};
      }}
      return elements[id];
    }};
    const powerBtn = mkEl("power-btn-strong");
    const ctx = {{
      console: {{ warn: (m, e) => {{ throw e || new Error(m); }}, error: () => {{}} }},
      Date, Math, Number, String, JSON,
      document: {{
        readyState: "complete",
        visibilityState: "visible",
        getElementById: (id) => mkEl(id),
        querySelectorAll: () => [powerBtn],
        querySelector: () => powerBtn,
        addEventListener: () => {{}},
      }},
      window: {{ addEventListener: () => {{}} }},
      escapeHtml: (s) => String(s),
      showToast: () => {{}},
      apiFetch: async (endpoint, options = {{}}) => {{
        calls.push({{ endpoint, options }});
        if (endpoint.startsWith("/sled/state")) {{
          return {{
            success: true,
            active: true,
            day: 2,
            server_now_ts: 1796413600,
            breath: {{ current: 141, max: 200, cost_per_race: 10, regen_interval_sec: 144, next_regen_in_sec: 80 }},
            tokens: 150,
            tokens_by_kind: {{ pacan: 90, blatnoy: 60, avtoritet: 0, ponty: 0 }},
            parts: 970,
            level: 10,
            xp: 6650,
            xp_need: 7500,
            sled: {{ speed: 105, reliability: 121, handling: 149, durability: 26, max_durability: 60, on_plank: false }},
            auto_sled_enabled: true,
            sled_push_power: "normal",
          }};
        }}
        if (endpoint === "/sled/config") {{
          return {{ success: true, auto_sled_enabled: true, auto_sled_buy_sled: true, sled_push_power: "strong" }};
        }}
        if (endpoint === "/sled/race") {{
          return {{
            success: true,
            active: true,
            breath: {{ current: 131, max: 200, cost_per_race: 10, regen_interval_sec: 144, next_regen_in_sec: 80 }},
            tokens: 170,
            tokens_by_kind: {{ pacan: 110, blatnoy: 60, avtoritet: 0, ponty: 0 }},
            race_result: {{ won: true, outcome: "win", tokens_gained: 20 }},
          }};
        }}
        throw new Error("Unexpected endpoint: " + endpoint);
      }},
    }};
    vm.createContext(ctx);
    ctx.calls = calls;
    ctx.elements = elements;
    const runner = `
      (async () => {{
        await loadSledState(false);
        await updateSledConfig({{ sled_push_power: "strong", auto_sled_buy_sled: true }});
        await triggerManualSledRace();
        if (calls.length !== 3) throw new Error("Expected 3 apiFetch calls, got " + calls.length);
        if (elements["sled-token-pacan"].textContent !== "110") throw new Error("Pacan tokens not updated");
        if (elements["sled-token-blatnoy"].textContent !== "60") throw new Error("Blatnoy tokens not updated");
        if (elements["cfg-auto_sled_buy_sled"].checked !== true) throw new Error("Buy sled toggle not updated");
        return "SLED_VM_OK";
      }})()
    `;
    const keepAlive = setTimeout(() => {{ console.error("TIMEOUT"); process.exit(2); }}, 5000);
    vm.runInContext(sledCode, ctx);
    vm.runInContext(runner, ctx).then((res) => {{
      clearTimeout(keepAlive);
      console.log(res);
    }}).catch((e) => {{
      clearTimeout(keepAlive);
      console.error(e);
      process.exit(1);
    }});
    """
    proc = subprocess.run(["node"], input=node_script, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"Node VM smoke test failed: {proc.stderr}\n{proc.stdout}"
    assert "SLED_VM_OK" in proc.stdout


@pytest.mark.asyncio
async def test_sled_warm_and_stale_state_hub_cache(monkeypatch):
    """
    Регрессия на AttributeError ('DomainState' object has no attribute 'is_stale'):
    1. Прогретый свежий кэш StateHub отдается без вызова SledAPI (HTTP 200) и с актуальным таймером дыхалки.
    2. Устаревший кэш (истекший TTL или dirty=True) и ?force=true вызывают SledAPI и обновляют StateHub.
    3. POST /api/v1/sled/race и PATCH /api/v1/sled/config поверх прогретого StateHub работают строго per-account.
    """
    import time as _time
    from web.deps import _get_hub
    from web.routers import sled as _sled_r
    _sled_r._SLED_LAST_FORCE_FETCH_TS.clear()

    engine = await create_test_pg_engine()
    await init_db(engine)
    now_ts = int(datetime.now(timezone.utc).timestamp())

    try:
        async with get_session(engine) as session:
            a1 = Account(id=1, phone="+79990002201", nickname="Warm1", role="admin", owner_tg_id=437225657)
            a2 = Account(id=2, phone="+79990002202", nickname="Warm2", role="user", owner_tg_id=333444555)
            session.add_all([a1, a2])
            await session.flush()
            session.add_all([SessionData(account_id=1, access_token="wt1"), SessionData(account_id=2, access_token="wt2")])
            await session.commit()

        await get_or_create_config(1, engine)
        await get_or_create_config(2, engine)

        api1 = MagicMock(spec=SledAPI)
        api1.get_state = AsyncMock(return_value=_sample_live_state(breath=55, breath_at=now_ts))
        api1.get_config = AsyncMock(return_value=_sample_live_config())
        api1.start_race = AsyncMock(return_value={"race": {"seq": 77, "startedAtMs": now_ts * 1000, "boostUntilMs": 0, "opponents": []}, "breath": 45, "breathAt": now_ts})
        api1.select_boost = AsyncMock(return_value={"boost": 2})
        api1.finish_race = AsyncMock(return_value={"seq": 77, "outcome": "win", "points": 7000, "level": 10, "details": 999, "tokens": {"pacan": 220, "blatnoy": 60, "avtoritet": 0, "ponty": 0}, "breath": 45, "breathAt": now_ts, "reward": {"points": 50, "details": 10, "tokens": {"pacan": 30}}})

        api2 = MagicMock(spec=SledAPI)
        api2.get_state = AsyncMock(return_value=_sample_live_state(breath=88, breath_at=now_ts))
        api2.get_config = AsyncMock(return_value=_sample_live_config())

        rt1 = runtime_registry.get_or_create(1)
        rt2 = runtime_registry.get_or_create(2)
        orig_rt1 = (rt1.db_engine, getattr(rt1, "sled_api", None), getattr(rt1, "sled_worker", None))
        orig_rt2 = (rt2.db_engine, getattr(rt2, "sled_api", None), getattr(rt2, "sled_worker", None))
        rt1.db_engine = engine
        rt2.db_engine = engine
        rt1.sled_api = api1
        rt2.sled_api = api2
        rt1.sled_worker = SledWorker(account_id=1, sled_api=api1, db_engine=engine, state_hub=_get_hub(1), inter_race_delay_sec=0.0)
        rt2.sled_worker = SledWorker(account_id=2, sled_api=api2, db_engine=engine, state_hub=_get_hub(2), inter_race_delay_sec=0.0)

        # Прогреваем свежий кэш StateHub для обоих аккаунтов
        warm1 = parse_sled_state(_sample_live_state(breath=141, breath_at=now_ts - 50), _sample_live_config(), now_utc=datetime.fromtimestamp(now_ts, tz=timezone.utc))
        warm2 = parse_sled_state(_sample_live_state(breath=12, breath_at=now_ts - 10), _sample_live_config(), now_utc=datetime.fromtimestamp(now_ts, tz=timezone.utc))
        hub1 = _get_hub(1)
        hub2 = _get_hub(2)
        hub1.set_domain_data(1, "sled", warm1)
        hub2.set_domain_data(2, "sled", warm2)

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "warm_cache_tok")
        headers = {"X-Admin-Token": "warm_cache_tok"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Свежий прогретый кэш -> HTTP 200 без вызова SledAPI
            g1 = await client.get("/api/v1/sled/state?account_id=1", headers=headers)
            g2 = await client.get("/api/v1/sled/state?account_id=2", headers=headers)
            assert g1.status_code == 200 and g2.status_code == 200
            assert g1.json()["breath"]["current"] == 141
            assert g2.json()["breath"]["current"] == 12
            assert api1.get_state.await_count == 0
            assert api2.get_state.await_count == 0

            # 2. Устаревший кэш -> вызывает SledAPI и обновляет StateHub
            dom1 = hub1.get_domain_state(1, "sled")
            dom1.monotonic_ts = _time.monotonic() - 120.0
            g1_stale = await client.get("/api/v1/sled/state?account_id=1", headers=headers)
            assert g1_stale.status_code == 200
            assert g1_stale.json()["breath"]["current"] == 55
            assert api1.get_state.await_count == 1

            # 3. ?force=true при свежем кэше -> вызывает SledAPI
            g2_force = await client.get("/api/v1/sled/state?account_id=2&force=true", headers=headers)
            assert g2_force.status_code == 200
            assert g2_force.json()["breath"]["current"] == 88
            assert api2.get_state.await_count == 1

            # 4. PATCH /config и POST /race поверх прогретого кэша изолированы по account_id
            pc = await client.patch("/api/v1/sled/config?account_id=1", json={"sled_push_power": "strong", "auto_sled_enabled": False}, headers=headers)
            assert pc.status_code == 200
            assert pc.json()["sled_push_power"] == "strong"

            rc = await client.post("/api/v1/sled/race?account_id=1", json={}, headers=headers)
            assert rc.status_code == 200
            assert rc.json()["tokens"] == 280  # 220 + 60
            assert rc.json()["breath"]["current"] == 45
            # Аккаунт #2 остался со своим кэшем (88) и дефолтной силой (normal)
            g2_after = await client.get("/api/v1/sled/state?account_id=2", headers=headers)
            assert g2_after.status_code == 200
            assert g2_after.json()["breath"]["current"] == 88
            assert g2_after.json()["sled_push_power"] == "normal"
    finally:
        rt1.db_engine, rt1.sled_api, rt1.sled_worker = orig_rt1
        rt2.db_engine, rt2.sled_api, rt2.sled_worker = orig_rt2
        await dispose_test_pg_engine(engine)


def test_select_best_affordable_sled_catalog_and_fail_closed():
    """Выбор самых дорогих доступных санок строго за шестеренки (details)."""
    from client.api.sled import select_best_affordable_sled

    cfg = {
        "baseStats": {"speed": 60, "reliability": 140, "handling": 140, "durability": 10},
        "sleds": [
            {"sledId": 1, "parts": [1, 2, 3, 4], "price": 400},
            {"sledId": 2, "parts": [5, 6, 7, 8], "price": 800},
            {"sledId": 3, "parts": [13, 14, 15, 16], "price": 2000},
            {"sledId": 99, "parts": [13, 14, 15, 16], "price": 10, "currency": "soap"},
        ],
        "parts": [
            {"partId": 1, "minLevel": 0, "durability": 10},
            {"partId": 2, "minLevel": 0, "durability": 10},
            {"partId": 3, "minLevel": 0, "durability": 10},
            {"partId": 4, "minLevel": 0, "durability": 5},
            {"partId": 5, "minLevel": 0, "durability": 15},
            {"partId": 6, "minLevel": 0, "durability": 15},
            {"partId": 7, "minLevel": 0, "durability": 10},
            {"partId": 8, "minLevel": 0, "durability": 10},
            {"partId": 13, "minLevel": 10, "durability": 25},
            {"partId": 14, "minLevel": 10, "durability": 25},
            {"partId": 15, "minLevel": 10, "durability": 20},
            {"partId": 16, "minLevel": 10, "durability": 20},
        ],
    }

    b1 = select_best_affordable_sled(cfg, level=2, details=900)
    assert b1 is not None and b1["sled_id"] == 2 and b1["price"] == 800 and b1["durability"] == 60

    b2 = select_best_affordable_sled(cfg, level=14, details=2500)
    assert b2 is not None and b2["sled_id"] == 3 and b2["price"] == 2000 and b2["durability"] == 100

    assert select_best_affordable_sled(cfg, level=14, details=350) is None


@pytest.mark.asyncio
async def test_sled_worker_auto_buy_sled_tracked_durability_and_no_idle_races():
    """
    1. При auto_sled_buy_sled=True, durability=0, details=2900, breath=20:
       - перед 1-м заездом покупает санки за 2000, ставит отметку sled_tracked_durability=100;
       - в 1-м заезде санки ломаются (outcome="destroy", durability=0);
       - перед 2-м заездом покупает санки за 800, обновляет отметку sled_tracked_durability=60 и только потом едет 2-й заезд.
    2. При ошибке buy_sled цикл прерывается без вызова race/start.
    3. При auto_sled_buy_sled=False метод buy_sled не вызывается.
    """
    engine = await create_test_pg_engine()
    await init_db(engine)
    now_ts = int(datetime.now(timezone.utc).timestamp())

    try:
        async with get_session(engine) as session:
            session.add(Account(id=1, phone="+79990003301", nickname="Buyer1", role="user"))
            session.add(Account(id=2, phone="+79990003302", nickname="Buyer2", role="user"))
            await session.commit()

        cfg1 = await get_or_create_config(1, engine)
        cfg2 = await get_or_create_config(2, engine)
        cfg1.auto_sled_enabled = True
        cfg1.auto_sled_buy_sled = True
        cfg2.auto_sled_enabled = True
        cfg2.auto_sled_buy_sled = False

        cfg_payload = {
            **_sample_live_config(),
            "baseStats": {"speed": 60, "reliability": 140, "handling": 140, "durability": 10},
            "sleds": [
                {"sledId": 1, "parts": [1, 2, 3, 4], "price": 400},
                {"sledId": 2, "parts": [5, 6, 7, 8], "price": 800},
                {"sledId": 3, "parts": [13, 14, 15, 16], "price": 2000},
            ],
            "parts": [
                {"partId": 1, "minLevel": 0, "durability": 10},
                {"partId": 2, "minLevel": 0, "durability": 10},
                {"partId": 3, "minLevel": 0, "durability": 10},
                {"partId": 4, "minLevel": 0, "durability": 5},
                {"partId": 5, "minLevel": 0, "durability": 15},
                {"partId": 6, "minLevel": 0, "durability": 15},
                {"partId": 7, "minLevel": 0, "durability": 10},
                {"partId": 8, "minLevel": 0, "durability": 10},
                {"partId": 13, "minLevel": 10, "durability": 25},
                {"partId": 14, "minLevel": 10, "durability": 25},
                {"partId": 15, "minLevel": 10, "durability": 20},
                {"partId": 16, "minLevel": 10, "durability": 20},
            ],
        }

        state_box = {
            "breath": 20,
            "details": 2900,
            "sled": {"parts": [], "durability": 0, "maxDurability": 0, "stats": {"speed": 60, "reliability": 140, "handling": 140}},
            "race_num": 0,
            "events": [],
        }

        async def fake_buy(sled_id: int):
            state_box["events"].append(("buy", sled_id))
            if sled_id == 3:
                state_box["details"] -= 2000
                state_box["sled"] = {"parts": [13, 14, 15, 16], "durability": 100, "maxDurability": 100, "stats": {"speed": 120, "reliability": 140, "handling": 140}}
            elif sled_id == 2:
                state_box["details"] -= 800
                state_box["sled"] = {"parts": [5, 6, 7, 8], "durability": 60, "maxDurability": 60, "stats": {"speed": 105, "reliability": 121, "handling": 149}}
            return {"sled": state_box["sled"], "details": state_box["details"]}

        async def fake_start():
            state_box["events"].append(("start", state_box["sled"]["durability"]))
            state_box["breath"] -= 10
            return {"race": {"seq": state_box["race_num"] + 1, "startedAtMs": now_ts * 1000, "boostUntilMs": 0, "opponents": []}, "breath": state_box["breath"], "breathAt": now_ts}

        async def fake_finish():
            state_box["race_num"] += 1
            if state_box["race_num"] == 1:
                state_box["sled"] = {"parts": [], "durability": 0, "maxDurability": 0, "stats": {"speed": 60, "reliability": 140, "handling": 140}}
                outcome = "destroy"
            else:
                state_box["sled"]["durability"] = 58
                outcome = "win"
            return {
                "seq": state_box["race_num"],
                "outcome": outcome,
                "points": 7000,
                "level": 14,
                "details": state_box["details"],
                "sled": state_box["sled"],
                "tokens": {"pacan": 100, "blatnoy": 60, "avtoritet": 0, "ponty": 0},
                "breath": state_box["breath"],
                "breathAt": now_ts,
                "reward": {"points": 50, "details": 0, "tokens": {"pacan": 20}},
            }

        def _get_state_fn():
            st = _sample_live_state(breath=state_box["breath"], breath_at=now_ts)
            st["level"] = 14
            st["details"] = state_box["details"]
            st["sled"] = dict(state_box["sled"])
            return st

        api1 = MagicMock(spec=SledAPI)
        api1.get_state = AsyncMock(side_effect=_get_state_fn)
        api1.get_config = AsyncMock(return_value=cfg_payload)
        api1.buy_sled = AsyncMock(side_effect=fake_buy)
        api1.start_race = AsyncMock(side_effect=fake_start)
        api1.select_boost = AsyncMock(return_value={"boost": 2})
        api1.finish_race = AsyncMock(side_effect=fake_finish)

        w1 = SledWorker(account_id=1, sled_api=api1, db_engine=engine, state_hub=LiveStateHub(), inter_race_delay_sec=0.0)
        res1 = await w1.run_cycle(config=cfg1)
        assert res1["status"] == "ok" and res1["races_done"] == 2
        assert state_box["events"] == [("buy", 3), ("start", 100), ("buy", 2), ("start", 60)]
        cfg1_db = await get_or_create_config(1, engine)
        assert cfg1_db.sled_tracked_id == 2
        assert cfg1_db.sled_tracked_durability == 58

        api_err = MagicMock(spec=SledAPI)
        api_err.get_state = AsyncMock(return_value={**_sample_live_state(breath=20, breath_at=now_ts), "level": 14, "details": 2500, "sled": {"parts": [], "durability": 0, "maxDurability": 0, "stats": {}}})
        api_err.get_config = AsyncMock(return_value=cfg_payload)
        api_err.buy_sled = AsyncMock(side_effect=RuntimeError("shop error"))
        api_err.start_race = AsyncMock()
        w_err = SledWorker(account_id=1, sled_api=api_err, db_engine=engine, state_hub=LiveStateHub(), inter_race_delay_sec=0.0)
        res_err = await w_err.run_cycle(config=cfg1)
        assert res_err["status"] == "error" and res_err["reason"] == "sled_buy_failed"
        api_err.start_race.assert_not_awaited()

        api2 = MagicMock(spec=SledAPI)
        api2.get_state = AsyncMock(return_value={**_sample_live_state(breath=10, breath_at=now_ts), "level": 14, "details": 2500, "sled": {"parts": [], "durability": 0, "maxDurability": 0, "stats": {}}})
        api2.get_config = AsyncMock(return_value=cfg_payload)
        api2.buy_sled = AsyncMock()
        api2.start_race = AsyncMock(return_value={"race": {"seq": 1, "startedAtMs": now_ts * 1000, "boostUntilMs": 0, "opponents": []}, "breath": 0, "breathAt": now_ts})
        api2.select_boost = AsyncMock(return_value={"boost": 2})
        api2.finish_race = AsyncMock(return_value={"seq": 1, "outcome": "win", "points": 7000, "level": 14, "details": 2500, "sled": {"parts": [], "durability": 0, "maxDurability": 0, "stats": {}}, "tokens": {"pacan": 100, "blatnoy": 60, "avtoritet": 0, "ponty": 0}, "breath": 0, "breathAt": now_ts, "reward": {"points": 50, "details": 0, "tokens": {"pacan": 20}}})
        w2 = SledWorker(account_id=2, sled_api=api2, db_engine=engine, state_hub=LiveStateHub(), inter_race_delay_sec=0.0)
        res2 = await w2.run_cycle(config=cfg2)
        assert res2["status"] == "ok" and res2["races_done"] == 1
        api2.buy_sled.assert_not_awaited()
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_sled_config_global_cache_30m_and_singleflight():
    """10 вызовов get_config() для разных account_id делают ровно 1 запрос GET /api/sani/config."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from client.api.sled import SledAPI, clear_sled_config_cache

    clear_sled_config_cache()
    try:
        http = MagicMock()
        http.get = AsyncMock(return_value=MagicMock(
            raise_for_status=lambda: None,
            json=lambda: {"success": True, "sleds": [{"id": 1, "price": 0, "durability": 10}]},
        ))
        apis = [SledAPI(http) for _ in range(10)]
        results = await asyncio.gather(*(a.get_config() for a in apis))
        assert len(results) == 10
        assert all(r.get("success") is True for r in results)
        assert http.get.await_count == 1
    finally:
        clear_sled_config_cache()


@pytest.mark.asyncio
async def test_sled_state_router_cooldown_singleflight_and_account_isolation(monkeypatch):
    """5 вызовов GET /api/v1/sled/state?force=true за 1с делают 1 запрос в игру; аккаунты изолированы."""
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from core.state_hub import LiveStateHub
    from web.routers import sled as sled_router

    hub = LiveStateHub()
    sled_router._SLED_LAST_FORCE_FETCH_TS.clear()
    now_ts = int(time.time())

    def _mk_api():
        api = MagicMock()
        api.get_state = AsyncMock(return_value={
            "active": True,
            "day": 2,
            "breath": 4,
            "maxBreath": 200,
            "breathRestoreSec": 144,
            "breathAt": now_ts,
            "tokens": 10,
            "parts": 5,
            "level": 1,
        })
        api.get_config = AsyncMock(return_value={"sleds": []})
        return api

    api_1 = _mk_api()
    api_3 = _mk_api()
    rt_map = {
        1: SimpleNamespace(account_id=1, sled_api=api_1, sled_worker=None, db_engine=None),
        3: SimpleNamespace(account_id=3, sled_api=api_3, sled_worker=None, db_engine=None),
    }
    monkeypatch.setattr(sled_router, "get_runtime", lambda aid: rt_map[int(aid)])
    monkeypatch.setattr(sled_router, "_get_hub", lambda aid: hub)

    for _ in range(5):
        r1 = await sled_router.get_sled_state(force=True, account_id=1)
        assert r1["success"] is True
        assert r1["breath"]["current"] >= 4

    assert api_1.get_state.await_count == 1
    assert api_3.get_state.await_count == 0

    r3 = await sled_router.get_sled_state(force=True, account_id=3)
    assert r3["success"] is True
    assert api_3.get_state.await_count == 1


@pytest.mark.asyncio
async def test_sled_worker_local_breath_accumulation_until_threshold():
    """После заезда при 0/10 дыхалки последующие тики не дергают игру до накопления >= 10."""
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from core.state_hub import LiveStateHub
    from workers.sled_worker import SledWorker

    now_ts = int(time.time())
    api = MagicMock()
    api.get_state = AsyncMock(return_value=_sample_live_state(breath=2, breath_at=now_ts))
    api.get_config = AsyncMock(return_value=_sample_live_config())

    hub = LiveStateHub()
    w = SledWorker(account_id=1, sled_api=api, state_hub=hub, inter_race_delay_sec=0.0)
    cfg = SimpleNamespace(is_paused=False, sleep_mode_enabled=False, auto_sled_enabled=True, auto_sled_buy_sled=False, sled_push_power="normal")

    # 1-й тик: нет опорной точки -> 1 запрос get_state (дыхалка 2/10)
    res1 = await w.run_cycle(config=cfg)
    assert res1["races_done"] == 0
    assert api.get_state.await_count == 1

    # 2-й тик: дыхалка < 10 -> 0 запросов к игре
    res2 = await w.run_cycle(config=cfg)
    assert res2.get("skipped_local_accumulation") is True
    assert api.get_state.await_count == 1

    # Имитируем, что по локальному времени прошло >= 10 интервалов (10 дыхалки накопилось)
    w._breath_anchor["synced_ts"] = now_ts - 2000
    w._breath_anchor["next_regen_at_ts"] = now_ts - 2000
    res3 = await w.run_cycle(config=cfg)
    assert res3["status"] == "ok"
    assert api.get_state.await_count == 2


def test_sled_js_local_timer_increments_without_apifetch():
    """Node.js VM: при достижении таймером 0 дыхалка локально +1 без вызова apiFetch."""
    import subprocess
    from pathlib import Path

    js_text = (Path(__file__).resolve().parents[1] / "web" / "static" / "js" / "sled.js").read_text(encoding="utf-8")
    start_idx = js_text.index("let _sledLastState = null;")
    end_idx = js_text.index("function _renderSledPowerSelector(")
    snippet = js_text[start_idx:end_idx]

    script = f"""
const elements = {{
  "sled-breath-value": {{ textContent: "" }},
  "sled-breath-timer": {{ textContent: "" }},
  "sled-breath-progress-fill": {{ style: {{ width: "" }} }},
  "btn-sled-race": {{ disabled: false }},
}};
const document = {{ getElementById: (id) => elements[id] || null }};
let apiCalls = 0;
function apiFetch() {{ apiCalls++; return Promise.resolve({{}}); }}
{snippet}
_sledBreathTracker = {{
  baseCurrent: 4,
  max: 200,
  costPerRace: 10,
  intervalSec: 144,
  nextRegenAtMs: Date.now() - 1000,
  serverOffsetMs: 0,
  active: true,
}};
_updateSledBreathTimerTick();
if (elements["sled-breath-value"].textContent !== "5 / 200") {{
  throw new Error("Expected 5 / 200, got " + elements["sled-breath-value"].textContent);
}}
if (apiCalls !== 0) throw new Error("Expected 0 apiFetch calls, got " + apiCalls);
console.log("SLED_TIMER_VM_OK");
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, check=True)
    assert "SLED_TIMER_VM_OK" in res.stdout


@pytest.mark.asyncio
async def test_sled_worker_429_preserves_anchor_and_schedules_backoff():
    """При HTTP 429 в SledWorker опорная точка _breath_anchor сохраняется и ставится backoff wake-up."""
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    import httpx
    from workers.sled_worker import SledWorker

    now_ts = int(time.time())
    req = httpx.Request("POST", "https://game.test/api/sani/race/start")
    resp = httpx.Response(429, json={"error": "rate_limited"}, request=req)

    api = MagicMock()
    api.get_state = AsyncMock(return_value=_sample_live_state(breath=12, breath_at=now_ts))
    api.get_config = AsyncMock(return_value=_sample_live_config())
    api.start_race = AsyncMock(side_effect=httpx.HTTPStatusError("429", request=req, response=resp))

    scheduled = []
    w = SledWorker(
        account_id=1,
        sled_api=api,
        on_wakeup_schedule=lambda name, dt: scheduled.append((name, dt)),
        inter_race_delay_sec=0.0,
    )
    cfg = SimpleNamespace(is_paused=False, sleep_mode_enabled=False, auto_sled_enabled=True, auto_sled_buy_sled=False, sled_push_power="normal")
    res = await w.run_cycle(config=cfg)
    assert res["status"] == "rate_limited"
    assert res["retry_after_sec"] == 90
    assert w._breath_anchor is not None
    assert len(scheduled) == 1 and scheduled[0][0] == "sled"


def _sample_parts_config() -> dict:
    return {
        **_sample_live_config(),
        "baseStats": {"speed": 60, "reliability": 140, "handling": 140, "durability": 10},
        "parts": [
            {"partId": 101, "slot": "wheel", "rank": 1, "price": 100, "minLevel": 1, "speed": 5, "reliability": 0, "handling": 0, "durability": 5},
            {"partId": 102, "slot": "wheel", "rank": 2, "price": 200, "minLevel": 2, "speed": 10, "reliability": -10, "handling": 0, "durability": 10},
            {"partId": 103, "slot": "wheel", "rank": 3, "price": 300, "minLevel": 3, "speed": 0, "reliability": -15, "handling": 20, "durability": 15},
            {"partId": 104, "slot": "wheel", "rank": 4, "price": 500, "minLevel": 5, "speed": -10, "reliability": 25, "handling": 10, "durability": 20},
            {"partId": 105, "slot": "wheel", "rank": 5, "price": 700, "minLevel": 7, "speed": -20, "reliability": 30, "handling": 15, "durability": 25},
            {"partId": 106, "slot": "wheel", "rank": 6, "price": 1000, "minLevel": 10, "speed": -30, "reliability": 10, "handling": 35, "durability": 30},

            {"partId": 201, "slot": "frame", "rank": 1, "price": 100, "minLevel": 1, "speed": 5, "reliability": 5, "handling": 0, "durability": 10},
            {"partId": 202, "slot": "frame", "rank": 2, "price": 200, "minLevel": 2, "speed": 10, "reliability": 0, "handling": -5, "durability": 15},
            {"partId": 203, "slot": "frame", "rank": 3, "price": 300, "minLevel": 3, "speed": 0, "reliability": 20, "handling": -15, "durability": 20},
            {"partId": 204, "slot": "frame", "rank": 4, "price": 500, "minLevel": 5, "speed": 25, "reliability": 0, "handling": -20, "durability": 25},
            {"partId": 205, "slot": "frame", "rank": 5, "price": 700, "minLevel": 7, "speed": -15, "reliability": 30, "handling": 5, "durability": 30},
            {"partId": 206, "slot": "frame", "rank": 6, "price": 1000, "minLevel": 10, "speed": -40, "reliability": 50, "handling": 10, "durability": 40},

            {"partId": 301, "slot": "runners", "rank": 1, "price": 100, "minLevel": 1, "speed": 5, "reliability": 0, "handling": 5, "durability": 5},
            {"partId": 302, "slot": "runners", "rank": 2, "price": 200, "minLevel": 2, "speed": 10, "reliability": 5, "handling": -5, "durability": 10},
            {"partId": 303, "slot": "runners", "rank": 3, "price": 300, "minLevel": 3, "speed": -10, "reliability": 15, "handling": 5, "durability": 15},
            {"partId": 304, "slot": "runners", "rank": 4, "price": 500, "minLevel": 5, "speed": 20, "reliability": -10, "handling": 0, "durability": 20},
            {"partId": 305, "slot": "runners", "rank": 5, "price": 700, "minLevel": 7, "speed": 25, "reliability": 0, "handling": -15, "durability": 25},
            {"partId": 306, "slot": "runners", "rank": 6, "price": 1000, "minLevel": 10, "speed": 40, "reliability": 5, "handling": -35, "durability": 35},

            {"partId": 401, "slot": "kit", "rank": 1, "price": 100, "minLevel": 1, "speed": 5, "reliability": 0, "handling": 0, "durability": 5},
            {"partId": 402, "slot": "kit", "rank": 2, "price": 200, "minLevel": 2, "speed": 10, "reliability": -5, "handling": 5, "durability": 10},
            {"partId": 403, "slot": "kit", "rank": 3, "price": 300, "minLevel": 3, "speed": -10, "reliability": 20, "handling": 5, "durability": 15},
            {"partId": 404, "slot": "kit", "rank": 4, "price": 500, "minLevel": 5, "speed": 15, "reliability": -15, "handling": 10, "durability": 20},
            {"partId": 405, "slot": "kit", "rank": 5, "price": 700, "minLevel": 7, "speed": 30, "reliability": -35, "handling": 10, "durability": 25},
            {"partId": 406, "slot": "kit", "rank": 6, "price": 1000, "minLevel": 10, "speed": -40, "reliability": 10, "handling": 40, "durability": 35},
            # Платная/невалидная деталь (должна быть отфильтрована fail-closed)
            {"partId": 999, "slot": "kit", "rank": 99, "price": 1, "priceRubles": 50, "speed": 999, "reliability": 999, "handling": 999, "durability": 999},
        ],
    }


def test_sled_presets_resolution_all_4_and_paid_currency_filtered():
    """Все 4 пресета корректно выбирают 4 детали, считают статы и игнорируют донатную цену."""
    from client.api.sled import resolve_sled_preset

    cfg = _sample_parts_config()
    eff = resolve_sled_preset(cfg, "best_efficiency", current_part_ids=[103, 203, 301, 401])
    assert eff["part_ids"] == [103, 203, 306, 405]
    assert eff["stats"]["speed"] == 130  # 60 + 0 + 0 + 40 + 30
    assert eff["stats"]["reliability"] == 115  # 140 - 15 + 20 + 5 - 35
    assert eff["stats"]["handling"] == 120  # 140 + 20 - 15 - 35 + 10
    assert eff["missing_cost"] == 1700  # 1000 + 700
    assert eff["already_installed"] is False

    bal = resolve_sled_preset(cfg, "ideal_balance")
    assert bal["part_ids"] == [103, 206, 306, 405]
    assert bal["stats"]["speed"] == 90
    assert bal["stats"]["reliability"] == 145
    assert bal["stats"]["handling"] == 145

    spd = resolve_sled_preset(cfg, "max_speed")
    assert spd["part_ids"] == [102, 204, 306, 405]
    assert spd["stats"]["speed"] == 165

    rel = resolve_sled_preset(cfg, "max_reliability")
    assert rel["part_ids"] == [105, 206, 303, 403]
    assert rel["stats"]["reliability"] == 255
    assert 999 not in rel["part_ids"]


@pytest.mark.asyncio
async def test_sled_worker_auto_build_idempotent_and_budget_guard():
    """SledWorker: 0 запросов при установленном пресете, автосборка при включенном тумблере и пропуск при нехватке шестеренок."""
    import time

    now_ts = int(time.time())
    cfg_payload = _sample_parts_config()

    # 1. Идемпотентность: все 4 детали best_efficiency [103, 203, 306, 405] уже стоят -> 0 buy_part
    api_same = MagicMock(spec=SledAPI)
    st_same = {**_sample_live_state(breath=12, breath_at=now_ts), "level": 12, "details": 5000, "sled": {"parts": [103, 203, 306, 405], "durability": 50, "maxDurability": 50, "stats": {}}}
    api_same.get_state = AsyncMock(return_value=st_same)
    api_same.get_config = AsyncMock(return_value=cfg_payload)
    api_same.buy_part = AsyncMock()
    api_same.start_race = AsyncMock(return_value={"race": {"seq": 1, "startedAtMs": now_ts * 1000, "boostUntilMs": 0, "opponents": []}, "breath": 2, "breathAt": now_ts})
    api_same.select_boost = AsyncMock(return_value={"boost": 2})
    api_same.finish_race = AsyncMock(return_value={"seq": 1, "outcome": "win", "points": 7000, "level": 12, "details": 5000, "sled": st_same["sled"], "tokens": {}, "breath": 2, "breathAt": now_ts, "reward": {"points": 10, "details": 0, "tokens": {}}})

    w_same = SledWorker(account_id=101, sled_api=api_same, inter_race_delay_sec=0.0)
    cfg_on = SimpleNamespace(is_paused=False, sleep_mode_enabled=False, auto_sled_enabled=True, auto_sled_buy_sled=False, sled_auto_build=True, sled_build_preset="best_efficiency", sled_push_power="normal", sled_tracked_durability=50)
    await w_same.run_cycle(config=cfg_on)
    api_same.buy_part.assert_not_awaited()

    # 2. Тумблер выключен -> 0 buy_part
    st_diff = {**_sample_live_state(breath=12, breath_at=now_ts), "level": 12, "details": 5000, "sled": {"parts": [101, 201, 301, 401], "durability": 50, "maxDurability": 50, "stats": {}}}
    api_off = MagicMock(spec=SledAPI)
    api_off.get_state = AsyncMock(return_value=st_diff)
    api_off.get_config = AsyncMock(return_value=cfg_payload)
    api_off.buy_part = AsyncMock()
    api_off.start_race = AsyncMock(return_value={"race": {"seq": 1, "startedAtMs": now_ts * 1000, "boostUntilMs": 0, "opponents": []}, "breath": 2, "breathAt": now_ts})
    api_off.select_boost = AsyncMock(return_value={"boost": 2})
    api_off.finish_race = AsyncMock(return_value={"seq": 1, "outcome": "win", "points": 7000, "level": 12, "details": 5000, "sled": st_diff["sled"], "tokens": {}, "breath": 2, "breathAt": now_ts, "reward": {"points": 10, "details": 0, "tokens": {}}})
    w_off = SledWorker(account_id=102, sled_api=api_off, inter_race_delay_sec=0.0)
    cfg_off = SimpleNamespace(is_paused=False, sleep_mode_enabled=False, auto_sled_enabled=True, auto_sled_buy_sled=False, sled_auto_build=False, sled_build_preset="best_efficiency", sled_push_power="normal", sled_tracked_durability=50)
    await w_off.run_cycle(config=cfg_off)
    api_off.buy_part.assert_not_awaited()

    # 3. Тумблер включен, budget 650 шестеренок: [103 (300), 203 (300)] куплены, 306 (1000) и 405 (700) пропущены без ошибки
    bought_ids = []

    async def fake_buy_part(pid: int):
        bought_ids.append(pid)
        return {"success": True, "sled": {"parts": [103 if 103 in bought_ids else 101, 203 if 203 in bought_ids else 201, 301, 401], "durability": 50, "maxDurability": 50, "stats": {}}}

    st_buy = {**_sample_live_state(breath=12, breath_at=now_ts), "level": 12, "details": 650, "sled": {"parts": [101, 201, 301, 401], "durability": 50, "maxDurability": 50, "stats": {}}}
    api_buy = MagicMock(spec=SledAPI)
    api_buy.get_state = AsyncMock(return_value=st_buy)
    api_buy.get_config = AsyncMock(return_value=cfg_payload)
    api_buy.buy_part = AsyncMock(side_effect=fake_buy_part)
    api_buy.start_race = AsyncMock(return_value={"race": {"seq": 1, "startedAtMs": now_ts * 1000, "boostUntilMs": 0, "opponents": []}, "breath": 2, "breathAt": now_ts})
    api_buy.select_boost = AsyncMock(return_value={"boost": 2})
    api_buy.finish_race = AsyncMock(return_value={"seq": 1, "outcome": "win", "points": 7000, "level": 12, "details": 50, "sled": dict(st_buy["sled"]), "tokens": {}, "breath": 2, "breathAt": now_ts, "reward": {"points": 10, "details": 0, "tokens": {}}})

    w_buy = SledWorker(account_id=103, sled_api=api_buy, inter_race_delay_sec=0.0)
    await w_buy.run_cycle(config=cfg_on)
    assert bought_ids == [103, 203]


@pytest.mark.asyncio
async def test_sled_config_auto_build_multiuser_isolation(monkeypatch):
    """Настройки sled_auto_build и sled_build_preset изолированы между account 1 и account 3."""
    from web.routers import sled as sled_router

    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        async with get_session(engine) as session:
            session.add_all([
                Account(id=1, phone="tg:1", nickname="A1", status="active", is_active=True),
                Account(id=3, phone="tg:3", nickname="A3", status="active", is_active=True),
            ])
            await session.commit()

        rt1 = SimpleNamespace(account_id=1, db_engine=engine, sled_api=None, sled_worker=None, scheduler_controller=None)
        rt3 = SimpleNamespace(account_id=3, db_engine=engine, sled_api=None, sled_worker=None, scheduler_controller=None)
        monkeypatch.setattr(sled_router, "get_runtime", lambda aid: rt1 if int(aid) == 1 else rt3)

        r1 = await sled_router.patch_sled_config({"sled_auto_build": True, "sled_build_preset": "max_speed"}, account_id=1)
        assert r1["sled_auto_build"] is True
        assert r1["sled_build_preset"] == "max_speed"

        cfg1 = await get_or_create_config(1, engine)
        cfg3 = await get_or_create_config(3, engine)
        assert cfg1.sled_auto_build is True and cfg1.sled_build_preset == "max_speed"
        assert cfg3.sled_auto_build is False and cfg3.sled_build_preset == "best_efficiency"
    finally:
        await dispose_test_pg_engine(engine)


def test_sled_preset_active_highlight_in_both_themes_and_js():
    """Проверяет подсветку .sled-preset-btn.is-active в обеих темах и aria-pressed в sled.js."""
    styles_css = (ROOT / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    copper_css = (ROOT / "web" / "static" / "theme_concrete_copper.css").read_text(encoding="utf-8")
    winter_css = (ROOT / "web" / "static" / "theme_winter.css").read_text(encoding="utf-8")
    sled_js = (ROOT / "web" / "static" / "js" / "sled.js").read_text(encoding="utf-8")

    assert ".sled-preset-btn.is-active" in styles_css
    assert 'html[data-theme="concrete-copper"] .sled-preset-btn.is-active' in copper_css
    assert 'html[data-theme="winter"] .sled-preset-btn.is-active' in winter_css
    assert 'btn.classList.toggle("is-active", isSel)' in sled_js
    assert 'btn.setAttribute("aria-pressed", isSel ? "true" : "false")' in sled_js
