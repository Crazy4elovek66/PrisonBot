import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from bot.handlers import bot_context
from client.api.boss import BossAPI, _load_bosses_catalog
from client.api.combo import (
    calculate_combo_cost_rubles,
    execute_combo_sequence,
    normalize_combo_step,
    sync_daily_combos_from_game,
)
from core.config import settings
from core.database import init_db
from core.db.combo_repo import current_msk_date, get_daily_combos, purge_old_daily_combos, upsert_daily_combo
from core.models import Account
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import app


def test_calculate_combo_cost_rubles_tariffs_and_breakdown():
    """Проверка точного расчета: яд=18, самопал=5, финка=4, 1-й удар рукопашки=0, повтор=3."""
    seq = ["poison", "gunshot", "punchChest", "kickBalls", "knife", "kickBalls", "yad", "samopal"]
    res = calculate_combo_cost_rubles(seq)
    # Яд x2 = 36, Самопал x2 = 10, Финка x1 = 4, kickBalls повтор x1 = 3 -> Итого 53
    assert res["total_rubles"] == 53
    bd = res["breakdown"]
    assert bd["poison_count"] == 2
    assert bd["gunshot_count"] == 2
    assert bd["knife_count"] == 1
    assert bd["melee_resets_count"] == 1
    assert normalize_combo_step("poke_eyes") == "pokeEyes"
    assert normalize_combo_step("finka") == "knife"


@pytest.mark.asyncio
async def test_daily_combos_rotation_purges_yesterday_and_filters_today():
    """Записи за прошлые сутки удаляются при ротации и не возвращаются из get_daily_combos."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        today = current_msk_date()
        yesterday = (datetime.now(timezone(timedelta(hours=3))) - timedelta(days=1)).strftime("%Y-%m-%d")

        await upsert_daily_combo(
            engine,
            day_msk=yesterday,
            boss_id=5,
            boss_name="Шайба",
            combo_mode="pacansky",
            sequence=["poison"],
            rewards={"authority": 2000},
            cost_rubles=18,
            cost_breakdown={},
            source="solved_live",
        )
        await upsert_daily_combo(
            engine,
            day_msk=today,
            boss_id=6,
            boss_name="Бурят",
            combo_mode="blotnoy",
            sequence=["knife", "gunshot"],
            rewards={"authority": 5000},
            cost_rubles=9,
            cost_breakdown={},
            source="solved_live",
        )

        # Фильтрация строго по today_msk
        today_rows = await get_daily_combos(engine, day_msk=today)
        assert all(r["day_msk"] == today for r in today_rows)
        assert any(r["boss_id"] == 6 for r in today_rows)
        assert not any(r["boss_id"] == 5 and r["day_msk"] == yesterday for r in today_rows)

        # Очистка прошлых суток
        purged = await purge_old_daily_combos(engine, today_msk=today)
        assert purged >= 1
        old_rows = await get_daily_combos(engine, day_msk=yesterday)
        assert old_rows == []
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_combo_mode_independent_of_battle_mode_and_backward_compatible():
    """Проверка передачи combo_mode в start_battle и обратной совместимости _normalize_boss_target."""
    from workers.boss.summon import BossSummonMixin

    fake_http = MagicMock()
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value={"success": True, "session": {"bossId": 5}})
    fake_http.post = AsyncMock(return_value=resp)

    api = BossAPI(fake_http)
    await api.start_battle(5, "odin", combo_mode="blotnoy")
    fake_http.post.assert_called_once_with(
        "/api/boss/start-attack",
        json={"bossId": 5, "mode": "odin", "comboMode": "blotnoy"},
    )

    # Старый формат без combo_mode
    old_t = BossSummonMixin._normalize_boss_target({"bossId": 5, "mode": "pacansky", "limit": 5})
    assert old_t is not None
    assert old_t["mode"] == "pacansky"
    assert old_t["combo_mode"] is None

    # Новый формат с combo_mode
    new_t = BossSummonMixin._normalize_boss_target({"bossId": 5, "mode": "blotnoy", "combo_mode": "avtoritetny", "limit": 3})
    assert new_t is not None
    assert new_t["mode"] == "blotnoy"
    assert new_t["combo_mode"] == "avtoritetny"


def test_bosses_catalog_has_combos_for_key_bosses():
    """Шайба, Бурят, Бандяк, Хирург и др. имеют реальные режимы комбо и награды в каталоге."""
    catalog = _load_bosses_catalog()
    by_name = {b["name"]: b for b in catalog}
    for bname in ("Шайба", "Бурят", "Бандяк", "Хирург"):
        b = by_name.get(bname)
        assert b is not None
        combos = b.get("combos")
        assert isinstance(combos, dict)
        for mk in ("pacansky", "blotnoy", "avtoritetny"):
            assert mk in combos
            assert int(combos[mk].get("authority") or 0) > 0
            assert int(combos[mk].get("length") or 0) > 0


@pytest.mark.asyncio
async def test_execute_combo_sequence_fail_closed_paid_resets():
    """При allow_paid_resets=False платный сброс КД рукопашки (3 руб.) строго заблокирован."""
    fake_http = MagicMock()
    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json = MagicMock(return_value={"success": True})
    fake_http.post = AsyncMock(return_value=fake_resp)

    boss_api = BossAPI(fake_http)
    boss_api.get_bootstrap = AsyncMock(return_value={"session": {"bossId": 5}, "combo": {"selectedComboType": "pacansky"}})
    boss_api.get_weapons = AsyncMock(return_value={"cooldowns": {}})
    boss_api.use_weapon = AsyncMock(return_value={"success": True})

    seq = ["kickBalls", "poison", "kickBalls"]  # Повтор kickBalls требует сброса КД (3 руб.)
    blocked = await execute_combo_sequence(boss_api, seq, boss_id=5, combo_mode="pacansky", allow_paid_resets=False)
    assert blocked["success"] is False
    assert blocked["blocked_reason"] == "paid_reset_not_confirmed"
    boss_api.use_weapon.assert_not_called()
    fake_http.post.assert_not_called()

    # С явным подтверждением allow_paid_resets=True -> вызывает restore-free-hit
    ok = await execute_combo_sequence(boss_api, seq, boss_id=5, combo_mode="pacansky", allow_paid_resets=True, step_delay_sec=0.0)
    assert ok["success"] is True
    assert ok["executed_steps"] == 3
    assert ok["resets_done"] == 1
    fake_http.post.assert_called_once_with("/api/boss/restore-free-hit", json={"weaponType": "KickBalls"})


@pytest.mark.asyncio
async def test_combo_api_endpoints_and_frontend_contract(monkeypatch):
    """Интеграционный тест GET /combo/daily, POST /combo/refresh и фронтенд-контракт вкладки Комбо."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with engine.begin() as conn:
        from sqlalchemy import text
        await conn.execute(text("DELETE FROM accounts"))
    from core.database import get_session
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000111", nickname="combo_tester"))

    from core.db.engine import reset_engine_cache
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_combo_admin")
    monkeypatch.setattr("core.database.get_engine", lambda: engine)
    monkeypatch.setattr("web.routers.combo.get_engine", lambda: engine)
    monkeypatch.setattr("core.runtime_registry.get_lifecycle_manager", lambda: None)

    try:
        headers = {"X-Admin-Token": "test_combo_admin"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_daily = await client.get("/api/v1/combo/daily", headers=headers)
            assert r_daily.status_code == 200
            d_json = r_daily.json()
            assert d_json["success"] is True
            assert d_json["day_msk"] == current_msk_date()
            assert d_json["total_count"] >= 33  # 11 боссов x 3 режима комбо

            r_ref = await client.post("/api/v1/combo/refresh", headers=headers)
            assert r_ref.status_code == 200
            assert r_ref.json()["success"] is True
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)
        reset_engine_cache()

    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert 'data-sec="combo"' in html
    assert 'id="sec-combo"' in html
    assert "<svg" in html.split('data-sec="combo"')[1].split("</div>")[0]
    assert "js/combo.js" in html
    assert Path("web/static/js/combo.js").exists()


def test_combo_section_navigation_in_app_js():
    """Проверяет, что вкладка 'combo' зарегистрирована в sectionTitles и switchSection('combo') не редиректит на 'main'."""
    import shutil
    import subprocess

    app_js = Path("web/static/app.js").read_text(encoding="utf-8")
    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert 'data-sec="combo"' in html
    assert 'id="sec-combo"' in html
    assert 'combo:' in app_js or '"combo":' in app_js

    node_bin = shutil.which("node")
    assert node_bin, "Node.js is required for frontend syntax/navigation checks"

    js_probe = r'''
const fs = require("fs");
const vm = require("vm");
const code = fs.readFileSync("web/static/app.js", "utf8");
const titlesMatch = code.match(/const sectionTitles\s*=\s*\{[\s\S]*?\};/);
if (!titlesMatch) throw new Error("sectionTitles not found");
const fnMatch = code.match(/function switchSection\(sec\)\s*\{[\s\S]*?\n\}/);
if (!fnMatch) throw new Error("switchSection not found");

const state = { active: null, titleText: null };
const sandbox = {
  document: {
    querySelectorAll: () => [],
    getElementById: (id) => {
      if (id === "sec-combo" || id === "sec-main") {
        return { classList: { add: () => { state.active = id; }, remove: () => {} } };
      }
      if (id === "page-title") return { set textContent(v) { state.titleText = v; } };
      return null;
    },
    querySelector: () => null,
  },
  localStorage: { setItem: () => {} },
  window: { location: { hash: "" } },
  history: { replaceState: () => {} },
  renderActiveSectionContent: () => {},
  syncLiveConnectionScope: () => {},
};
vm.runInNewContext(titlesMatch[0] + "\n" + fnMatch[0] + "\nswitchSection('combo');", sandbox);
if (sandbox.sectionTitles.combo !== "Комбо") {
  throw new Error("sectionTitles.combo missing: " + JSON.stringify(sandbox.sectionTitles));
}
if (state.active !== "sec-combo") {
  throw new Error("Expected sec-combo to be activated, got: " + state.active);
}
if (state.titleText !== "Комбо") {
  throw new Error("Expected page-title 'Комбо', got: " + state.titleText);
}
'''
    proc = subprocess.run([node_bin, "-e", js_probe], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"Node probe failed: {proc.stderr}\n{proc.stdout}"
