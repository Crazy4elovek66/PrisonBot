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

    boss_api = AsyncMock(spec=BossAPI)
    boss_api.http = fake_http
    boss_api.get_bootstrap = AsyncMock(return_value={"session": {"bossId": 5}, "combo": {"selectedComboType": "pacansky"}})
    boss_api.get_weapons = AsyncMock(return_value={"cooldowns": {}})
    boss_api.hit_boss = AsyncMock(return_value={"success": True})

    seq = ["kickBalls", "poison", "kickBalls"]  # Повтор kickBalls требует сброса КД (3 руб.)
    blocked = await execute_combo_sequence(boss_api, seq, boss_id=5, combo_mode="pacansky", allow_paid_resets=False)
    assert blocked["success"] is False
    assert blocked["blocked_reason"] == "paid_reset_not_confirmed"
    boss_api.hit_boss.assert_not_called()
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
            assert isinstance(d_json.get("seconds_until_reset"), int) and d_json["seconds_until_reset"] > 0
            assert isinstance(d_json.get("chat_scan_status"), dict)
            assert d_json["total_count"] >= 33  # 11 боссов x 3 режима комбо
            assert len(d_json["items"]) == d_json["total_count"]
            assert any(it.get("rewards") for it in d_json["items"])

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


def test_combo_section_navigation_in_app_js(tmp_path: Path):
    """Проверяет, что вкладка 'combo' зарегистрирована в sectionTitles и switchSection('combo') не редиректит на 'main' (LF и CRLF)."""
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

function extractBalancedBlock(src, headerRegex) {
  const m = headerRegex.exec(src);
  if (!m) return null;
  const openIdx = src.indexOf("{", m.index);
  if (openIdx === -1) return null;

  let depth = 0;
  let inSingle = false;
  let inDouble = false;
  let inTemplate = false;
  let inLineComment = false;
  let inBlockComment = false;
  let escaped = false;

  for (let i = openIdx; i < src.length; i++) {
    const ch = src[i];
    const next = src[i + 1];

    if (inLineComment) {
      if (ch === "\n") inLineComment = false;
      continue;
    }
    if (inBlockComment) {
      if (ch === "*" && next === "/") {
        inBlockComment = false;
        i++;
      }
      continue;
    }
    if (escaped) {
      escaped = false;
      continue;
    }
    if (inSingle) {
      if (ch === "\\") escaped = true;
      else if (ch === "'") inSingle = false;
      continue;
    }
    if (inDouble) {
      if (ch === "\\") escaped = true;
      else if (ch === '"') inDouble = false;
      continue;
    }
    if (inTemplate) {
      if (ch === "\\") escaped = true;
      else if (ch === "`") inTemplate = false;
      continue;
    }

    if (ch === "/" && next === "/") {
      inLineComment = true;
      i++;
      continue;
    }
    if (ch === "/" && next === "*") {
      inBlockComment = true;
      i++;
      continue;
    }
    if (ch === "'") { inSingle = true; continue; }
    if (ch === '"') { inDouble = true; continue; }
    if (ch === "`") { inTemplate = true; continue; }

    if (ch === "{") depth++;
    else if (ch === "}") {
      depth--;
      if (depth === 0) {
        let endIdx = i + 1;
        if (src[endIdx] === ";") endIdx++;
        return src.slice(m.index, endIdx);
      }
    }
  }
  return null;
}

const targetPath = process.argv[2] || "web/static/app.js";
const code = fs.readFileSync(targetPath, "utf8").replace(/\r\n?/g, "\n");
const titlesCode = extractBalancedBlock(code, /(?:const|let|var)\s+sectionTitles\s*=\s*\{/);
if (!titlesCode) throw new Error("sectionTitles not found");
const fnCode = extractBalancedBlock(code, /function\s+switchSection\s*\([^)]*\)\s*\{/);
if (!fnCode) throw new Error("switchSection not found");

const state = { activeAttr: null, activePanes: [], comboLoaded: false };
const makePane = (id) => ({
  id,
  classList: {
    add: (cls) => { if (cls === "active" && !state.activePanes.includes(id)) state.activePanes.push(id); },
    remove: (cls) => { if (cls === "active") state.activePanes = state.activePanes.filter(x => x !== id); },
  },
});
const panes = [makePane("sec-main"), makePane("sec-combo")];

const sandbox = {
  activeSection: null,
  hudSectionTitle: { textContent: null },
  document: {
    documentElement: { setAttribute: (k, v) => { if (k === "data-active-sec") state.activeAttr = v; } },
    querySelectorAll: (sel) => (sel === ".section-pane" ? panes : []),
  },
  localStorage: { setItem: () => {} },
  window: { location: { hash: "" } },
  closeDrawer: () => {},
  loadComboDaily: () => { state.comboLoaded = true; },
};

const result = vm.runInNewContext(
  titlesCode + "\n" + fnCode + "\nswitchSection('combo');\n({ sectionTitles, activeSection, hudSectionTitle });",
  sandbox
);
if (!result || !result.sectionTitles || result.sectionTitles.combo !== "Комбо") {
  throw new Error("sectionTitles.combo missing: " + JSON.stringify(result && result.sectionTitles));
}
if (result.activeSection !== "combo" || state.activeAttr !== "combo") {
  throw new Error("Expected activeSection 'combo', got: " + result.activeSection + " / " + state.activeAttr);
}
if (state.activePanes.length !== 1 || state.activePanes[0] !== "sec-combo") {
  throw new Error("Expected only sec-combo active, got: " + JSON.stringify(state.activePanes));
}
if (result.hudSectionTitle.textContent !== "Комбо") {
  throw new Error("Expected hudSectionTitle 'Комбо', got: " + result.hudSectionTitle.textContent);
}
if (!state.comboLoaded) {
  throw new Error("Expected loadComboDaily() to be called for combo section");
}
'''

    probe_file = tmp_path / "combo_nav_probe.js"
    probe_file.write_text(js_probe, encoding="utf-8")

    lf_copy = tmp_path / "app_lf.js"
    crlf_copy = tmp_path / "app_crlf.js"
    normalized = app_js.replace("\r\n", "\n").replace("\r", "\n")
    lf_copy.write_bytes(normalized.encode("utf-8"))
    crlf_copy.write_bytes(normalized.replace("\n", "\r\n").encode("utf-8"))

    for target in (Path("web/static/app.js"), lf_copy, crlf_copy):
        proc = subprocess.run(
            [node_bin, str(probe_file), str(target)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc.returncode == 0, f"Node probe failed for {target}: {proc.stderr}\n{proc.stdout}"


def test_combo_dom_uniqueness_and_search_autocomplete():
    """В web/static/index.html ровно один блок #sec-combo, уникальные ID и autocomplete='off' у поиска."""
    import re

    html = Path("web/static/index.html").read_text(encoding="utf-8")
    for elem_id in (
        "sec-combo",
        "combo-day-title",
        "combo-reset-timer",
        "btn-combo-refresh",
        "combo-search-input",
        "combo-mode-filters",
        "combo-only-solved",
        "combo-daily-list",
    ):
        assert html.count(f'id="{elem_id}"') == 1, f"Expected exactly 1 id=\"{elem_id}\" in index.html"

    m = re.search(r'<input[^>]*id="combo-search-input"[^>]*>', html)
    assert m is not None
    tag = m.group(0)
    assert 'type="search"' in tag
    assert 'autocomplete="off"' in tag


def test_combo_js_idempotent_render_and_timer(tmp_path: Path):
    """Проверяет combo.js в Node vm: loadComboDaily() обновляет таймер, рендерит строки и не дублирует DOM."""
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    assert node_bin, "Node.js is required for combo.js check"

    probe_code = r'''
const fs = require("fs");
const vm = require("vm");

const comboCode = fs.readFileSync("web/static/js/combo.js", "utf8").replace(/\r\n?/g, "\n");
const dom = {
  "combo-day-title": { textContent: "" },
  "combo-reset-timer": { textContent: "" },
  "combo-daily-list": { innerHTML: "", querySelectorAll: () => [] },
  "btn-combo-refresh": { disabled: false, textContent: "Обновить", addEventListener: () => {} },
  "combo-search-input": { addEventListener: () => {} },
  "combo-only-solved": { addEventListener: () => {} },
};

const intervals = [];
const cleared = [];
let nextId = 1;

const sandbox = {
  document: {
    readyState: "complete",
    getElementById: (id) => dom[id] || null,
    querySelectorAll: () => [],
  },
  window: { confirm: () => true },
  setInterval: (fn) => { const id = nextId++; intervals.push(id); return id; },
  clearInterval: (id) => { cleared.push(id); },
  escapeHtml: (s) => String(s ?? ""),
  showToast: () => {},
  apiFetch: async (url) => {
    if (url === "/combo/daily") {
      return {
        success: true,
        day_msk: "2026-12-11",
        seconds_until_reset: 3661,
        items: [
          {
            boss_id: 5,
            boss_name: "Шайба",
            combo_mode: "pacansky",
            is_solved: true,
            cost_rubles: 27,
            cost_breakdown: { melee_resets_count: 1, items: [] },
            rewards: { authority: 50, length: 10 },
            steps_labeled: [{ step: "poison", label: "Яд" }],
            verification_status: "verified",
            confirmations_count: 2,
          },
        ],
      };
    }
    throw new Error("Unexpected url: " + url);
  },
  console,
};

(async () => {
  vm.runInNewContext(comboCode, sandbox);
  await sandbox.loadComboDaily();
  const firstHtml = dom["combo-daily-list"].innerHTML;
  await sandbox.loadComboDaily();
  const secondHtml = dom["combo-daily-list"].innerHTML;

  if (!firstHtml.includes("Шайба") || firstHtml !== secondHtml) {
    throw new Error("Expected idempotent render of combo-daily-list");
  }
  if ((firstHtml.match(/combo-item-card/g) || []).length !== 1) {
    throw new Error("Expected exactly 1 combo-item-card, got: " + firstHtml);
  }
  if (dom["combo-reset-timer"].textContent !== "Сброс: 01:01:01") {
    throw new Error("Unexpected timer text: " + dom["combo-reset-timer"].textContent);
  }
  if (!dom["combo-day-title"].textContent.includes("11.12.2026")) {
    throw new Error("Unexpected day title: " + dom["combo-day-title"].textContent);
  }
  if (cleared.length < 1) {
    throw new Error("Expected previous interval to be cleared on reload");
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
'''
    probe_file = tmp_path / "combo_ui_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo.js probe failed: {proc.stderr}\n{proc.stdout}"


@pytest.mark.asyncio
async def test_combo_preflight_checks_autostart_and_resume_revealed(monkeypatch):
    """Проверяет pre-flight (ресурсы/ключи/активный бой), автозапуск боя и добивку оставшихся шагов."""
    from client.api.combo import compute_combo_execution_check

    # 1. Pre-flight check: нехватка ресурсов
    ec_missing = compute_combo_execution_check(
        {
            "boss_id": 5,
            "boss_name": "Шайба",
            "combo_mode": "pacansky",
            "sequence": ["poison", "kickBalls", "kickBalls"],
            "cost_breakdown": {"poison_count": 1, "gunshot_count": 0, "knife_count": 0, "melee_resets_count": 1},
        },
        {
            "rubles": 1,
            "weapons": {"poison": 0, "gunshot": 0, "knife": 0},
            "active_battle": {"boss_id": 0},
            "bosses": {"5": {"owned_keys": 5}},
        },
    )
    assert ec_missing["has_enough_resources"] is False
    assert ec_missing["blocking_reason"] == "insufficient_resources"

    # 2. Автозапуск боя, когда активного боя нет
    fake_http = MagicMock()
    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json = MagicMock(return_value={"success": True})
    fake_http.post = AsyncMock(return_value=fake_resp)

    boss_api = AsyncMock(spec=BossAPI)
    boss_api.http = fake_http
    boss_api.get_bootstrap = AsyncMock(return_value={"session": None, "playerStats": {"dailyWins": {"5": 0}, "keys": {"4": 5}}})
    boss_api.get_weapons = AsyncMock(return_value={"cooldowns": {}, "counts": {"poison": 2, "gunshot": 2, "knife": 2}})
    boss_api.start_battle = AsyncMock(return_value={"success": True})
    boss_api.hit_boss = AsyncMock(return_value={"success": True})

    res_start = await execute_combo_sequence(
        boss_api,
        ["poison", "kickBalls"],
        boss_id=5,
        combo_mode="pacansky",
        fight_mode="pacansky",
        allow_paid_resets=False,
        step_delay_sec=0.0,
        account_id=101,
    )
    assert res_start["success"] is True
    assert res_start["started_battle"] is True
    assert res_start["executed_steps"] == 2
    boss_api.start_battle.assert_awaited_once_with(5, mode="pacansky", combo_mode="pacansky")

    # 3. Продолжение активного боя с тем же боссом и раскрытым префиксом
    boss_api.start_battle.reset_mock()
    boss_api.hit_boss.reset_mock()
    boss_api.get_bootstrap = AsyncMock(
        return_value={
            "session": {"bossId": 5},
            "combo": {"selectedComboType": "pacansky", "revealed": ["poison", "kickBalls"]},
        }
    )
    res_resume = await execute_combo_sequence(
        boss_api,
        ["poison", "kickBalls", "gunshot"],
        boss_id=5,
        combo_mode="pacansky",
        allow_paid_resets=False,
        step_delay_sec=0.0,
        account_id=102,
    )
    assert res_resume["success"] is True
    assert res_resume["started_battle"] is False
    assert res_resume["skipped_revealed_steps"] == 2
    assert res_resume["executed_steps"] == 1
    boss_api.start_battle.assert_not_awaited()
    boss_api.hit_boss.assert_awaited_once_with("gunshot", count=1)

    # 4. Активный бой с другим боссом -> battle_already_active
    boss_api.hit_boss.reset_mock()
    boss_api.get_bootstrap = AsyncMock(return_value={"session": {"bossId": 6, "title": "Бурят"}})
    res_busy = await execute_combo_sequence(
        boss_api,
        ["poison", "kickBalls"],
        boss_id=5,
        combo_mode="pacansky",
        step_delay_sec=0.0,
        account_id=103,
    )
    assert res_busy["success"] is False
    assert res_busy["code"] == "battle_already_active"
    boss_api.hit_boss.assert_not_awaited()

    # 5. Реальный BossAPI с замоканным http_client: HTTP 400 на шаге удара -> безопасный отказ без AttributeError
    real_http = MagicMock()

    async def fake_get(url, **kwargs):
        r = MagicMock()
        r.raise_for_status = MagicMock()
        if "bootstrap" in url:
            r.json = MagicMock(return_value={"session": None})
        else:
            r.json = MagicMock(return_value={"cooldowns": {}})
        return r

    async def fake_post(url, json=None, **kwargs):
        if url == "/api/boss/use-weapon":
            req = httpx.Request("POST", "https://example.test/api/boss/use-weapon")
            resp = httpx.Response(400, json={"message": "Удар на перезарядке", "timeLeft": 15}, request=req)
            raise httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)
        r = MagicMock()
        r.raise_for_status = MagicMock()
        r.json = MagicMock(return_value={"success": True})
        return r

    real_http.get = AsyncMock(side_effect=fake_get)
    real_http.post = AsyncMock(side_effect=fake_post)
    real_boss_api = BossAPI(real_http)
    res_400 = await execute_combo_sequence(
        real_boss_api,
        ["poison", "gunshot"],
        boss_id=5,
        combo_mode="pacansky",
        step_delay_sec=0.0,
        account_id=104,
    )
    assert res_400["success"] is False
    assert res_400["code"] == "cooldown"
    assert res_400["notice_type"] == "info"
    assert res_400["executed_steps"] == 0


def test_combo_ui_v2_icons_badges_and_html_cleanup(tmp_path: Path):
    """Проверяет UI комбо: нет расценок в шапке, нет 'Из чата', 'Пока неизвестно', иконки, время МСК и 'Не хватает ресурсов'."""
    import shutil
    import subprocess

    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert "Яд 18р | Самопал 5р" not in html

    node_bin = shutil.which("node")
    assert node_bin

    probe_code = r'''
const fs = require("fs");
const vm = require("vm");
const comboCode = fs.readFileSync("web/static/js/combo.js", "utf8").replace(/\r\n?/g, "\n");
const dom = {
  "combo-day-title": { textContent: "" },
  "combo-reset-timer": { textContent: "" },
  "combo-daily-list": { innerHTML: "", querySelectorAll: () => [] },
  "btn-combo-refresh": { disabled: false, textContent: "Обновить", addEventListener: () => {} },
  "combo-search-input": { addEventListener: () => {} },
  "combo-only-solved": { addEventListener: () => {} },
};
const sandbox = {
  document: { readyState: "complete", getElementById: (id) => dom[id] || null, querySelectorAll: () => [] },
  window: { confirm: () => true },
  setInterval: () => 1,
  clearInterval: () => {},
  escapeHtml: (s) => String(s ?? ""),
  resolveAppAssetUrl: (u) => u,
  showToast: () => {},
  apiFetch: async () => ({
    success: true,
    day_msk: "2026-12-12",
    seconds_until_reset: 1200,
    items: [
      {
        boss_id: 5,
        boss_name: "Шайба",
        combo_mode: "pacansky",
        is_solved: true,
        confirmations_count: 2,
        verification_status: "verified",
        added_at_msk: "00:05",
        cost_rubles: 21,
        cost_breakdown: { poison_count: 1, gunshot_count: 0, knife_count: 0, melee_resets_count: 1 },
        rewards: { authority: 4000, length: 10 },
        steps_labeled: Array.from({ length: 10 }, () => ({ step: "poison", label: "Яд" })),
        execution_check: { has_enough_resources: false, blocking_reason: "insufficient_resources", blocking_message: "Нужно: Яд 1 (есть 0)" },
      },
      {
        boss_id: 6,
        boss_name: "Бурят",
        combo_mode: "blotnoy",
        is_solved: false,
        rewards: { authority: 5000, length: 15 },
        steps_labeled: [],
      },
    ],
  }),
  console,
};

(async () => {
  vm.runInNewContext(comboCode, sandbox);
  await sandbox.loadComboDaily();
  const out = dom["combo-daily-list"].innerHTML;
  if (out.includes("Из чата")) throw new Error("Found forbidden 'Из чата' in combo card");
  if (!out.includes("2 источника")) throw new Error("Expected '2 источника' badge");
  if (!out.includes("10 ударов")) throw new Error("Expected '10 ударов' in header");
  if (!out.includes("00:05 МСК")) throw new Error("Expected '00:05 МСК' badge");
  if (!out.includes("Пока неизвестно")) throw new Error("Expected 'Пока неизвестно'");
  if (!out.includes("<img src=")) throw new Error("Expected <img> icons in combo card");
  if (!out.includes("disabled") || !out.includes("Не хватает ресурсов")) throw new Error("Expected disabled 'Не хватает ресурсов' button");
  const buryatChunk = out.split("Бурят")[1] || "";
  if (buryatChunk.includes("Комбинация ударов")) throw new Error("Unsolved card must not show 'Комбинация ударов' label");
})().catch((e) => { console.error(e); process.exit(1); });
'''
    probe_file = tmp_path / "combo_ui_v2_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo UI v2 probe failed: {proc.stderr}\n{proc.stdout}"


@pytest.mark.asyncio
async def test_combo_created_at_immutable_on_recheck_and_consensus():
    """created_at (added_at_msk) фиксируется при первом добавлении и не перезаписывается при повторных сканах/подтверждениях."""
    from core.db.combo_repo import recompute_combo_consensus, record_combo_report

    engine = await create_test_pg_engine()
    await init_db(engine)
    msk_tz = timezone(timedelta(hours=3))
    t1_utc = datetime(2026, 12, 12, 8, 10, tzinfo=msk_tz).astimezone(timezone.utc)
    t2_utc = datetime(2026, 12, 12, 12, 0, tzinfo=msk_tz).astimezone(timezone.utc)
    day = "2026-12-12"
    seq = ["poison", "gunshot", "knife", "punchChest", "kickBalls"]

    try:
        # 1-й репорт в 08:10 МСК
        await record_combo_report(
            engine,
            day_msk=day,
            boss_id=5,
            combo_mode="pacansky",
            sender_id=1001,
            sender_name="u1",
            message_id=1,
            sequence=seq,
            reported_at=t1_utc,
        )
        r1 = await recompute_combo_consensus(engine, day_msk=day, boss_id=5, combo_mode="pacansky", boss_name="Шайба")
        assert r1 is not None
        assert r1["added_at_msk"] == "08:10"

        # 2-й репорт в 12:00 МСК -> created_at / added_at_msk остается 08:10, updated_at обновляется
        await record_combo_report(
            engine,
            day_msk=day,
            boss_id=5,
            combo_mode="pacansky",
            sender_id=1002,
            sender_name="u2",
            message_id=2,
            sequence=seq,
            reported_at=t2_utc,
        )
        r2 = await recompute_combo_consensus(engine, day_msk=day, boss_id=5, combo_mode="pacansky", boss_name="Шайба")
        assert r2 is not None
        assert r2["confirmations_count"] == 2
        assert r2["added_at_msk"] == "08:10"
    finally:
        await dispose_test_pg_engine(engine)


def test_combo_execution_check_keys_and_resources_matrix():
    """Проверяет раздельную и совместную блокировку по ключам и ресурсам, а также пропуск ключей в активном бою."""
    from client.api.combo import compute_combo_execution_check

    base_item = {
        "boss_id": 5,
        "boss_name": "Шайба",
        "combo_mode": "pacansky",
        "sequence": ["poison", "kickBalls", "kickBalls"],
        "cost_breakdown": {"poison_count": 1, "gunshot_count": 0, "knife_count": 0, "melee_resets_count": 1},
    }

    # 1. Хватает ресурсов, не хватает ключей -> has_enough_resources=True, has_enough_keys=False
    ec_no_keys = compute_combo_execution_check(
        base_item,
        {
            "rubles": 10,
            "weapons": {"poison": 2, "gunshot": 0, "knife": 0},
            "active_battle": {"boss_id": 0},
            "bosses": {"5": {"owned_keys": 1, "required_keys": 3, "required_combo_keys": {"pacansky": 0}, "daily_wins": 0, "daily_limit": 7}},
        },
    )
    assert ec_no_keys["has_enough_resources"] is True
    assert ec_no_keys["has_enough_keys"] is False
    assert ec_no_keys["keys_required"] == 3
    assert ec_no_keys["keys_owned"] == 1
    assert ec_no_keys["blocking_reason"] == "insufficient_keys"

    # 2. Не хватает ресурсов, хватает ключей -> has_enough_resources=False, has_enough_keys=True
    ec_no_res = compute_combo_execution_check(
        base_item,
        {
            "rubles": 10,
            "weapons": {"poison": 0, "gunshot": 0, "knife": 0},
            "active_battle": {"boss_id": 0},
            "bosses": {"5": {"owned_keys": 5, "required_keys": 3, "required_combo_keys": {"pacansky": 0}, "daily_wins": 0, "daily_limit": 7}},
        },
    )
    assert ec_no_res["has_enough_resources"] is False
    assert ec_no_res["has_enough_keys"] is True
    assert ec_no_res["blocking_reason"] == "insufficient_resources"

    # 3. Активный бой с тем же боссом и режимом комбо при owned_keys=0 -> has_enough_keys=True
    ec_same_battle = compute_combo_execution_check(
        base_item,
        {
            "rubles": 10,
            "weapons": {"poison": 2, "gunshot": 0, "knife": 0},
            "active_battle": {"boss_id": 5, "combo_mode": "pacansky"},
            "bosses": {"5": {"owned_keys": 0, "required_keys": 3, "required_combo_keys": {"pacansky": 0}, "daily_wins": 0, "daily_limit": 7}},
        },
    )
    assert ec_same_battle["is_same_battle"] is True
    assert ec_same_battle["has_enough_keys"] is True
    assert ec_same_battle["blocking_reason"] is None


def test_combo_ui_v3_fist_svg_keys_lock_and_added_at_msk(tmp_path: Path):
    """Проверяет inline SVG кулака в затратах, disabled 'Не хватает ключей' и приоритет added_at_msk."""
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    assert node_bin

    probe_code = r'''
const fs = require("fs");
const vm = require("vm");
const comboCode = fs.readFileSync("web/static/js/combo.js", "utf8").replace(/\r\n?/g, "\n");
const dom = {
  "combo-day-title": { textContent: "" },
  "combo-reset-timer": { textContent: "" },
  "combo-daily-list": { innerHTML: "", querySelectorAll: () => [] },
  "btn-combo-refresh": { disabled: false, textContent: "Обновить", addEventListener: () => {} },
  "combo-search-input": { addEventListener: () => {} },
  "combo-only-solved": { addEventListener: () => {} },
};
const sandbox = {
  document: { readyState: "complete", getElementById: (id) => dom[id] || null, querySelectorAll: () => [] },
  window: { confirm: () => true },
  setInterval: () => 1,
  clearInterval: () => {},
  escapeHtml: (s) => String(s ?? ""),
  resolveAppAssetUrl: (u) => u,
  showToast: () => {},
  apiFetch: async () => ({
    success: true,
    day_msk: "2026-12-12",
    seconds_until_reset: 1200,
    items: [
      {
        boss_id: 5,
        boss_name: "Шайба",
        combo_mode: "pacansky",
        is_solved: true,
        confirmations_count: 2,
        verification_status: "verified",
        added_at_msk: "08:10",
        updated_at_msk: "12:00",
        cost_rubles: 21,
        cost_breakdown: { poison_count: 1, gunshot_count: 0, knife_count: 0, melee_resets_count: 2 },
        rewards: { authority: 4000, length: 10 },
        steps_labeled: Array.from({ length: 10 }, () => ({ step: "poison", label: "Яд" })),
        execution_check: {
          has_enough_resources: true,
          has_enough_keys: false,
          keys_required: 3,
          keys_owned: 1,
          blocking_reason: "insufficient_keys",
          blocking_message: "Не хватает ключей",
        },
      },
    ],
  }),
  console,
};

(async () => {
  vm.runInNewContext(comboCode, sandbox);
  await sandbox.loadComboDaily();
  const out = dom["combo-daily-list"].innerHTML;
  if (!out.includes("<svg ") || !out.includes("combo-fist-svg")) throw new Error("Expected inline fist SVG in cost breakdown");
  if (!out.includes("disabled") || !out.includes("Не хватает ключей")) throw new Error("Expected disabled 'Не хватает ключей' button");
  if (!out.includes("08:10 МСК")) throw new Error("Expected added_at_msk '08:10 МСК' badge");
  if (out.includes(">12:00 МСК<")) throw new Error("Must display added_at_msk, not updated_at_msk as badge text");
})().catch((e) => { console.error(e); process.exit(1); });
'''
    probe_file = tmp_path / "combo_ui_v3_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo UI v3 probe failed: {proc.stderr}\n{proc.stdout}"


@pytest.mark.asyncio
async def test_skip_combo_confirm_per_account_persistence(monkeypatch):
    """Настройка skip_combo_confirm по умолчанию False и сохраняется строго per-account."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with engine.begin() as conn:
        from sqlalchemy import text
        await conn.execute(text("DELETE FROM accounts"))
    from core.database import get_session
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000101", nickname="acc1"))
        session.add(Account(id=2, phone="+79990000102", nickname="acc2"))

    from core.db.engine import reset_engine_cache
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_pref_admin")
    monkeypatch.setattr("core.database.get_engine", lambda: engine)
    monkeypatch.setattr("web.routers.combo.get_engine", lambda: engine)
    monkeypatch.setattr("core.runtime_registry.get_lifecycle_manager", lambda: None)

    try:
        headers = {"X-Admin-Token": "test_pref_admin"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r1 = await client.get("/api/v1/combo/daily?account_id=1", headers=headers)
            assert r1.status_code == 200
            assert r1.json()["user_context"]["skip_combo_confirm"] is False

            r_pref = await client.post("/api/v1/combo/preferences?account_id=1", json={"skip_combo_confirm": True}, headers=headers)
            assert r_pref.status_code == 200
            assert r_pref.json()["skip_combo_confirm"] is True

            r1_after = await client.get("/api/v1/combo/daily?account_id=1", headers=headers)
            r2_after = await client.get("/api/v1/combo/daily?account_id=2", headers=headers)
            assert r1_after.json()["user_context"]["skip_combo_confirm"] is True
            assert r2_after.json()["user_context"]["skip_combo_confirm"] is False
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)
        reset_engine_cache()


def test_combo_inapp_confirm_modal_no_native_confirm_and_no_ctrl_shift_r(tmp_path: Path):
    """Проверяет отсутствие window.confirm и Ctrl+Shift+R, а также логику модалки и чекбокса в Node vm."""
    import shutil
    import subprocess

    combo_js = Path("web/static/js/combo.js").read_text(encoding="utf-8")
    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert "window.confirm(" not in combo_js and "confirm(" not in combo_js
    assert "Ctrl+Shift+R" not in html and "CTRL+SHIFT+R" not in html
    assert 'id="btn-ui-update-apply"' in html
    assert "Вышло обновление" in html

    node_bin = shutil.which("node")
    assert node_bin

    probe_code = r'''
const fs = require("fs");
const vm = require("vm");
const comboCode = fs.readFileSync("web/static/js/combo.js", "utf8").replace(/\r\n?/g, "\n");

const listeners = {};
const dom = {
  "combo-day-title": { textContent: "" },
  "combo-reset-timer": { textContent: "" },
  "combo-daily-list": {
    innerHTML: "",
    querySelectorAll: (sel) => {
      if (sel === ".btn-combo-execute") {
        return [{
          disabled: false,
          getAttribute: (k) => (k === "data-boss-id" ? "5" : (k === "data-cmode" ? "pacansky" : "0")),
          addEventListener: (ev, fn) => { listeners[ev] = fn; },
        }];
      }
      return [];
    },
  },
  "btn-combo-refresh": { disabled: false, textContent: "Обновить", addEventListener: () => {} },
  "combo-search-input": { addEventListener: () => {} },
  "combo-only-solved": { addEventListener: () => {} },
};

const lsStore = {};
let confirmCalls = 0;
let nextConfirmAns = { confirmed: false, dontAsk: false };
const executedPayloads = [];

const sandbox = {
  document: { readyState: "complete", getElementById: (id) => dom[id] || null, querySelectorAll: () => [] },
  localStorage: {
    getItem: (k) => lsStore[k] ?? null,
    setItem: (k, v) => { lsStore[k] = String(v); },
    removeItem: (k) => { delete lsStore[k]; },
  },
  setInterval: () => 1,
  clearInterval: () => {},
  escapeHtml: (s) => String(s ?? ""),
  resolveAppAssetUrl: (u) => u,
  showToast: () => {},
  showActionFeedbackToast: () => {},
  showInAppConfirm: async (opts) => {
    confirmCalls++;
    if (opts.message !== "Начать новый бой?") throw new Error("Unexpected modal message: " + opts.message);
    if (!opts.showDontAskCheckbox) throw new Error("Expected checkbox enabled");
    return nextConfirmAns;
  },
  apiFetch: async (url, opts) => {
    if (url === "/combo/daily") {
      return {
        success: true,
        day_msk: "2026-12-12",
        seconds_until_reset: 1200,
        user_context: { account_id: 7, skip_combo_confirm: false },
        items: [{
          boss_id: 5,
          boss_name: "Шайба",
          combo_mode: "pacansky",
          is_solved: true,
          cost_rubles: 0,
          cost_breakdown: {},
          rewards: { authority: 4000, length: 10 },
          steps_labeled: [{ step: "kickBalls", label: "Пах" }],
          execution_check: { has_enough_resources: true, has_enough_keys: true },
        }],
      };
    }
    if (url === "/combo/execute") {
      executedPayloads.push(JSON.parse(opts.body));
      return { success: true, executed_steps: 1 };
    }
    throw new Error("Unexpected url: " + url);
  },
  console,
};

(async () => {
  vm.runInNewContext(comboCode, sandbox);
  await sandbox.loadComboDaily();
  // 1. Отмена с галкой -> не сохраняется и execute не вызывается
  nextConfirmAns = { confirmed: false, dontAsk: true };
  await listeners.click();
  if (confirmCalls !== 1 || executedPayloads.length !== 0 || lsStore["prison_skip_combo_confirm_7"]) {
    throw new Error("Cancel must not persist skip_combo_confirm or execute");
  }
  // 2. Подтверждение с галкой -> сохраняется и передает suppress_confirm: true
  nextConfirmAns = { confirmed: true, dontAsk: true };
  await listeners.click();
  if (confirmCalls !== 2 || executedPayloads.length !== 1 || !executedPayloads[0].suppress_confirm || lsStore["prison_skip_combo_confirm_7"] !== "1") {
    throw new Error("Confirm with checkbox must persist and pass suppress_confirm");
  }
  // 3. Следующий клик -> модалка не открывается
  await listeners.click();
  if (confirmCalls !== 2 || executedPayloads.length !== 2) {
    throw new Error("Third click must skip modal");
  }
})().catch((e) => { console.error(e); process.exit(1); });
'''
    probe_file = tmp_path / "combo_inapp_confirm_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo inapp confirm probe failed: {proc.stderr}\n{proc.stdout}"


@pytest.mark.asyncio
async def test_combo_no_fail_open_on_empty_cache_and_api_failure(monkeypatch):
    """При пустом кэше догружает контекст через fallback, а при сбое API отдает context_unavailable без fail-open."""
    from types import SimpleNamespace
    from client.api.combo import compute_combo_execution_check
    from web.deps import _flight_cache
    from web.routers import combo as combo_router

    # 1. compute_combo_execution_check не должен делать fail-open при context_ready=False или отсутствии босса
    ec_unavail = compute_combo_execution_check(
        {"boss_id": 5, "boss_name": "Шайба", "combo_mode": "avtoritetny", "sequence": ["poison"]},
        {"context_ready": False, "bosses": {}, "weapons": {}, "rubles": None},
    )
    assert ec_unavail["context_ready"] is False
    assert ec_unavail["has_enough_keys"] is False
    assert ec_unavail["has_enough_resources"] is False
    assert ec_unavail["blocking_reason"] == "context_unavailable"

    ec_missing_boss = compute_combo_execution_check(
        {"boss_id": 5, "boss_name": "Шайба", "combo_mode": "blotnoy", "sequence": ["kickBalls"]},
        {"context_ready": True, "bosses": {}, "weapons": {"poison": 5}, "rubles": 100},
    )
    assert ec_missing_boss["keys_required"] >= 1
    assert ec_missing_boss["keys_owned"] == 0
    assert ec_missing_boss["has_enough_keys"] is False
    assert ec_missing_boss["blocking_reason"] == "insufficient_keys"

    # 2. _build_combo_user_context: fallback при сбое API без last_good -> context_ready=False
    combo_router._COMBO_CTX_CACHE.clear()
    combo_router._LAST_GOOD_USER_CONTEXT.clear()
    _flight_cache.invalidate("combo_user_context:51", "combo_boot:51", "combo_player:51", "boss_weapons:51")
    monkeypatch.setattr(combo_router, "get_skip_combo_confirm", AsyncMock(return_value=False))
    monkeypatch.setattr(combo_router, "_get_hub", lambda aid: SimpleNamespace(get_slice=lambda *a, **kw: None))
    monkeypatch.setattr(
        combo_router,
        "get_runtime",
        lambda aid: SimpleNamespace(
            boss_api=SimpleNamespace(
                get_bootstrap=AsyncMock(side_effect=RuntimeError("api down")),
                get_weapons=AsyncMock(side_effect=RuntimeError("api down")),
                get_all_bosses=AsyncMock(side_effect=RuntimeError("api down")),
            ),
            player_api=SimpleNamespace(get_me=AsyncMock(side_effect=RuntimeError("api down"))),
        ),
    )
    ctx_fail = await combo_router._build_combo_user_context(51)
    assert ctx_fail["context_ready"] is False

    # 3. Изоляция аккаунтов 51 (0 ключей) и 52 (10 ключей) при холодном кэше
    combo_router._COMBO_CTX_CACHE.clear()
    combo_router._LAST_GOOD_USER_CONTEXT.clear()
    _flight_cache.invalidate("combo_user_context:51", "combo_user_context:52", "combo_boot:51", "combo_boot:52")

    def fake_rt(aid: int):
        keys = {"4": 0} if aid == 51 else {"4": 10}
        avail = 0 if aid == 51 else 10
        return SimpleNamespace(
            boss_api=SimpleNamespace(
                get_bootstrap=AsyncMock(return_value={"session": None, "playerStats": {"keys": keys, "dailyWins": {}}}),
                get_weapons=AsyncMock(return_value={"counts": {"poison": 10, "gunshot": 10, "knife": 10}}),
                get_all_bosses=AsyncMock(return_value=[{"id": 5, "name": "Шайба", "requiredKeysCount": 1, "availableKeys": avail, "dailyWins": 0, "dailyLimit": 7, "modes": {"pacansky": {"keys": 1}}, "combos": {"avtoritetny": {"keys": 1}}}]),
            ),
            player_api=SimpleNamespace(get_me=AsyncMock(return_value={"rubles": 100})),
        )

    monkeypatch.setattr(combo_router, "get_runtime", fake_rt)
    ctx_51 = await combo_router._build_combo_user_context(51)
    ctx_52 = await combo_router._build_combo_user_context(52)
    assert ctx_51["context_ready"] is True and ctx_52["context_ready"] is True
    ec_51 = compute_combo_execution_check({"boss_id": 5, "boss_name": "Шайба", "combo_mode": "avtoritetny", "sequence": ["poison"]}, ctx_51)
    ec_52 = compute_combo_execution_check({"boss_id": 5, "boss_name": "Шайба", "combo_mode": "avtoritetny", "sequence": ["poison"]}, ctx_52)
    assert ec_51["has_enough_keys"] is False and ec_51["blocking_reason"] == "insufficient_keys"
    assert ec_52["has_enough_keys"] is True and ec_52["blocking_reason"] is None


def test_combo_ui_context_unavailable_disables_button_and_prevents_race(tmp_path: Path):
    """При blocking_reason === 'context_unavailable' кнопка disabled ('Нет данных'), а повторный рендер сохраняет блокировки."""
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    assert node_bin

    probe_code = r'''
const fs = require("fs");
const vm = require("vm");
const comboCode = fs.readFileSync("web/static/js/combo.js", "utf8").replace(/\r\n?/g, "\n");
const dom = {
  "combo-day-title": { textContent: "" },
  "combo-reset-timer": { textContent: "" },
  "combo-daily-list": { innerHTML: "", querySelectorAll: () => [] },
  "btn-combo-refresh": { disabled: false, textContent: "Обновить", addEventListener: () => {} },
  "combo-search-input": { addEventListener: () => {} },
  "combo-only-solved": { addEventListener: () => {} },
};
const sandbox = {
  document: { readyState: "complete", getElementById: (id) => dom[id] || null, querySelectorAll: () => [] },
  setInterval: () => 1,
  clearInterval: () => {},
  escapeHtml: (s) => String(s ?? ""),
  resolveAppAssetUrl: (u) => u,
  showToast: () => {},
  apiFetch: async () => ({
    success: true,
    day_msk: "2026-12-12",
    seconds_until_reset: 1200,
    user_context: { account_id: 1, context_ready: false },
    items: [{
      boss_id: 5,
      boss_name: "Шайба",
      combo_mode: "avtoritetny",
      is_solved: true,
      cost_rubles: 0,
      cost_breakdown: {},
      rewards: { authority: 4000, length: 19 },
      steps_labeled: [{ step: "poison", label: "Яд" }],
      execution_check: {
        context_ready: false,
        has_enough_resources: false,
        has_enough_keys: false,
        blocking_reason: "context_unavailable",
        blocking_message: "Проверяем наличие ключей и ресурсов...",
      },
    }],
  }),
  console,
};

(async () => {
  vm.runInNewContext(comboCode, sandbox);
  await sandbox.loadComboDaily();
  const out = dom["combo-daily-list"].innerHTML;
  if (!out.includes("disabled") || !out.includes("Нет данных")) {
    throw new Error("Expected disabled 'Нет данных' button on context_unavailable, got: " + out);
  }
  if (out.includes("Выполнить комбо")) {
    throw new Error("Must not render active 'Выполнить комбо' when context_unavailable");
  }
})().catch((e) => { console.error(e); process.exit(1); });
'''
    probe_file = tmp_path / "combo_ctx_unavail_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo context_unavailable probe failed: {proc.stderr}\n{proc.stdout}"


@pytest.mark.asyncio
async def test_build_combo_user_context_contract_with_real_api_specs(monkeypatch):
    """Контрактный тест _build_combo_user_context на пустом кэше с AsyncMock(spec=PlayerAPI/BossAPI)."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from client.api.boss import BossAPI
    from client.api.combo import compute_combo_execution_check
    from client.api.player import PlayerAPI
    from core.state_hub import LiveStateHub
    from web.routers import combo as combo_router

    combo_router.invalidate_combo_user_context(101)

    p_api = AsyncMock(spec=PlayerAPI)
    p_api.get_me.return_value = {"data": {"rubles": 150}}

    b_api = AsyncMock(spec=BossAPI)
    b_api.get_weapons.return_value = {"inventory": {"poison": 2, "gunshot": 1, "knife": 3}}
    b_api.get_bootstrap.return_value = {"session": None, "hasReward": False}
    b_api.get_all_bosses.return_value = [
        {
            "id": 5,
            "name": "Шайба",
            "requiredKeysCount": 1,
            "requiredKeyBossName": "Кирпич",
            "availableKeys": 0,
            "dailyWins": 0,
            "dailyLimit": 7,
            "modes": {"pacansky": {"keys": 1}},
            "combos": {"avtoritetny": {"keys": 1}},
        },
        {
            "id": 8,
            "name": "Бурят",
            "requiredKeysCount": 1,
            "requiredKeyBossName": "Бурят",
            "availableKeys": 5,
            "dailyWins": 1,
            "dailyLimit": 7,
            "modes": {"pacansky": {"keys": 1}},
            "combos": {"avtoritetny": {"keys": 2}},
        },
    ]

    empty_hub = LiveStateHub()
    monkeypatch.setattr(combo_router, "_get_hub", lambda aid: empty_hub)
    monkeypatch.setattr(combo_router, "_hub_source_tag", lambda aid: "test")
    monkeypatch.setattr(combo_router, "get_runtime", lambda aid: SimpleNamespace(player_api=p_api, boss_api=b_api))

    async def _no_skip(*a, **kw):
        return False

    monkeypatch.setattr(combo_router, "get_skip_combo_confirm", _no_skip)

    ctx = await combo_router._build_combo_user_context(101)
    assert ctx["context_ready"] is True
    assert ctx["rubles"] == 150
    assert ctx["weapons"] == {"poison": 2, "gunshot": 1, "knife": 3}
    p_api.get_me.assert_awaited_once()
    b_api.get_weapons.assert_awaited_once()
    b_api.get_bootstrap.assert_awaited_once()
    b_api.get_all_bosses.assert_awaited_once()

    sh_check = compute_combo_execution_check(
        {"boss_id": 5, "boss_name": "Шайба", "combo_mode": "avtoritetny", "sequence": ["poison"]},
        ctx,
    )
    assert sh_check["context_ready"] is True
    assert sh_check["has_enough_keys"] is False
    assert sh_check["blocking_reason"] == "insufficient_keys"

    bur_check = compute_combo_execution_check(
        {"boss_id": 8, "boss_name": "Бурят", "combo_mode": "avtoritetny", "sequence": ["poison"]},
        ctx,
    )
    assert bur_check["context_ready"] is True
    assert bur_check["has_enough_keys"] is True
    combo_router.invalidate_combo_user_context(101)


@pytest.mark.asyncio
async def test_build_combo_user_context_zero_balances_are_ready(monkeypatch):
    """Нулевые остатки (0 рублей, 0 оружия, 0 ключей) дают context_ready=True, а не context_unavailable."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from client.api.boss import BossAPI
    from client.api.combo import compute_combo_execution_check
    from client.api.player import PlayerAPI
    from core.state_hub import LiveStateHub
    from web.routers import combo as combo_router

    combo_router.invalidate_combo_user_context(102)
    p_api = AsyncMock(spec=PlayerAPI)
    p_api.get_me.return_value = {"rubles": 0}
    b_api = AsyncMock(spec=BossAPI)
    b_api.get_weapons.return_value = {"counts": {"poison": 0, "gunshot": 0, "knife": 0}}
    b_api.get_bootstrap.return_value = {"session": None, "hasReward": False}
    b_api.get_all_bosses.return_value = [
        {
            "id": 5,
            "name": "Шайба",
            "requiredKeysCount": 1,
            "availableKeys": 0,
            "dailyWins": 0,
            "dailyLimit": 7,
            "modes": {"pacansky": {"keys": 1}},
            "combos": {"avtoritetny": {"keys": 1}},
        }
    ]

    empty_hub = LiveStateHub()
    monkeypatch.setattr(combo_router, "_get_hub", lambda aid: empty_hub)
    monkeypatch.setattr(combo_router, "_hub_source_tag", lambda aid: "test")
    monkeypatch.setattr(combo_router, "get_runtime", lambda aid: SimpleNamespace(player_api=p_api, boss_api=b_api))

    async def _no_skip(*a, **kw):
        return False

    monkeypatch.setattr(combo_router, "get_skip_combo_confirm", _no_skip)

    ctx = await combo_router._build_combo_user_context(102)
    assert ctx["context_ready"] is True
    assert ctx["rubles"] == 0
    assert ctx["weapons"] == {"poison": 0, "gunshot": 0, "knife": 0}

    chk = compute_combo_execution_check(
        {
            "boss_id": 5,
            "boss_name": "Шайба",
            "combo_mode": "avtoritetny",
            "sequence": ["poison", "punchChest", "punchChest"],
        },
        ctx,
    )
    assert chk["context_ready"] is True
    assert chk["blocking_reason"] != "context_unavailable"
    assert chk["has_enough_resources"] is False
    assert chk["has_enough_keys"] is False
    combo_router.invalidate_combo_user_context(102)


def test_no_manual_refresh_prompt_and_auto_retry_in_combo_js(tmp_path):
    """Проверяет отсутствие фразы 'нажмите «Обновить»' и наличие тихого авто-повтора в combo.js."""
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    py_combo = (root / "client" / "api" / "combo.py").read_text(encoding="utf-8")
    js_combo = (root / "web" / "static" / "js" / "combo.js").read_text(encoding="utf-8")
    assert "нажмите «Обновить»" not in py_combo
    assert "нажмите «Обновить»" not in js_combo

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not found")

    probe_code = f'''
const fs = require("fs");
const vm = require("vm");
const comboCode = fs.readFileSync({str(root / "web" / "static" / "js" / "combo.js")!r}, "utf8");
function makeEl(id) {{
  return {{
    id, innerHTML: "", textContent: "", value: "", checked: false, disabled: false,
    style: {{}}, dataset: {{}},
    classList: {{ add(){{}}, remove(){{}}, contains: (c) => c === "active" }},
    addEventListener(){{}}, querySelectorAll(){{ return []; }}, getAttribute(){{ return null; }},
  }};
}}
const dom = {{ "combo-daily-list": makeEl("combo-daily-list"), "combo-day-title": makeEl("combo-day-title"), "sec-combo": makeEl("sec-combo") }};
let scheduledMs = [];
const sandbox = {{
  document: {{
    readyState: "complete",
    getElementById: (id) => dom[id] || makeEl(id),
    querySelectorAll: () => [],
    addEventListener(){{}},
  }},
  localStorage: {{ getItem: () => null, setItem(){{}} }},
  escapeHtml: (s) => String(s ?? ""),
  formatNum: (n) => String(n),
  showToast(){{}},
  setInterval: () => 1,
  clearInterval(){{}},
  setTimeout: (fn, ms) => {{ scheduledMs.push(ms); return 1; }},
  clearTimeout(){{}},
  apiFetch: async () => ({{
    success: true,
    day_msk: "2026-12-12",
    seconds_until_reset: 1200,
    user_context: {{ account_id: 1, context_ready: false }},
    items: [{{
      boss_id: 5,
      boss_name: "Шайба",
      combo_mode: "avtoritetny",
      is_solved: true,
      cost_rubles: 0,
      cost_breakdown: {{}},
      rewards: {{ authority: 4000, length: 19 }},
      steps_labeled: [{{ step: "poison", label: "Яд" }}],
      execution_check: {{
        context_ready: false,
        has_enough_resources: false,
        has_enough_keys: false,
        blocking_reason: "context_unavailable",
        blocking_message: "Проверяем наличие ключей и ресурсов...",
      }},
    }}],
  }}),
  console,
}};
(async () => {{
  vm.runInNewContext(comboCode, sandbox);
  await sandbox.loadComboDaily();
  const out = dom["combo-daily-list"].innerHTML;
  if (!out.includes("Проверяем наличие ключей и ресурсов")) {{
    throw new Error("Expected neutral checking status, got: " + out);
  }}
  if (out.includes("нажмите")) {{
    throw new Error("Found forbidden manual refresh prompt in: " + out);
  }}
  if (!scheduledMs.includes(3000)) {{
    throw new Error("Expected 3000ms auto-retry timer, got: " + JSON.stringify(scheduledMs));
  }}
}})().catch((e) => {{ console.error(e); process.exit(1); }});
'''
    probe_file = tmp_path / "combo_auto_retry_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo auto retry probe failed: {proc.stderr}\n{proc.stdout}"


def test_combo_execution_check_priority_hierarchy():
    """Проверяет единую иерархию blocking_reason в compute_combo_execution_check()."""
    from client.api.combo import compute_combo_execution_check

    shayba_item = {"boss_id": 5, "boss_name": "Шайба", "combo_mode": "avtoritetny", "sequence": ["poison"]}
    hirurg_item = {"boss_id": 11, "boss_name": "Хирург", "combo_mode": "blotnoy", "sequence": ["poison", "gunshot"]}
    press_item = {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "avtoritetny", "sequence": ["poison"]}

    # 1. Активный бой с Прессом -> на Шайбе (нет ключей) и Хирурге (нет ресурсов и ключей) строго battle_already_active
    ctx_press_active = {
        "context_ready": True,
        "rubles": 0,
        "weapons": {"poison": 0, "gunshot": 0, "knife": 0},
        "active_battle": {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "avtoritetny", "has_pending_reward": False},
        "bosses": {
            "5": {"owned_keys": 0, "required_keys": 1, "required_combo_keys": {"avtoritetny": 1}, "daily_wins": 0, "daily_limit": 7},
            "11": {"owned_keys": 0, "required_keys": 1, "required_combo_keys": {"blotnoy": 1}, "daily_wins": 0, "daily_limit": 7},
            "23": {"owned_keys": 0, "required_keys": 1, "required_combo_keys": {"avtoritetny": 1}, "daily_wins": 0, "daily_limit": 7},
        },
    }
    ec_sh = compute_combo_execution_check(shayba_item, ctx_press_active)
    ec_hi = compute_combo_execution_check(hirurg_item, ctx_press_active)
    assert ec_sh["blocking_reason"] == "battle_already_active"
    assert ec_sh["can_execute"] is False
    assert ec_hi["blocking_reason"] == "battle_already_active"
    assert ec_hi["can_execute"] is False

    # 2. Совпадающий активный бой (Пресс, avtoritetny) без ресурсов -> insufficient_resources
    ec_press_no_res = compute_combo_execution_check(press_item, ctx_press_active)
    assert ec_press_no_res["is_same_active_battle"] is True
    assert ec_press_no_res["has_enough_keys"] is True
    assert ec_press_no_res["blocking_reason"] == "insufficient_resources"
    assert ec_press_no_res["can_execute"] is False

    # Совпадающий активный бой с достаточными ресурсами -> can_execute=True, blocking_reason=None
    ctx_press_ready = {
        **ctx_press_active,
        "weapons": {"poison": 3, "gunshot": 1, "knife": 1},
    }
    ec_press_ok = compute_combo_execution_check(press_item, ctx_press_ready)
    assert ec_press_ok["is_same_active_battle"] is True
    assert ec_press_ok["has_enough_keys"] is True
    assert ec_press_ok["blocking_reason"] is None
    assert ec_press_ok["can_execute"] is True

    # 3. Незабранная награда -> pending_reward на всех карточках
    ctx_reward = {
        **ctx_press_ready,
        "active_battle": {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "avtoritetny", "has_pending_reward": True},
    }
    ec_rew = compute_combo_execution_check(press_item, ctx_reward)
    assert ec_rew["blocking_reason"] == "pending_reward"
    assert ec_rew["can_execute"] is False

    # 4. Без активного боя: лимит побед -> ключи -> ресурсы -> готово
    ctx_idle = {
        "context_ready": True,
        "rubles": 100,
        "weapons": {"poison": 5, "gunshot": 5, "knife": 5},
        "active_battle": {"boss_id": 0, "boss_name": "", "combo_mode": "", "has_pending_reward": False},
        "bosses": {
            "5": {"owned_keys": 10, "required_keys": 1, "required_combo_keys": {"avtoritetny": 1}, "daily_wins": 7, "daily_limit": 7},
            "11": {"owned_keys": 0, "required_keys": 1, "required_combo_keys": {"blotnoy": 1}, "daily_wins": 0, "daily_limit": 7},
            "23": {"owned_keys": 10, "required_keys": 1, "required_combo_keys": {"avtoritetny": 1}, "daily_wins": 0, "daily_limit": 7},
        },
    }
    assert compute_combo_execution_check(shayba_item, ctx_idle)["blocking_reason"] == "daily_limit_reached"
    assert compute_combo_execution_check(hirurg_item, ctx_idle)["blocking_reason"] == "insufficient_keys"
    ctx_no_res = {**ctx_idle, "weapons": {"poison": 0, "gunshot": 0, "knife": 0}}
    assert compute_combo_execution_check(press_item, ctx_no_res)["blocking_reason"] == "insufficient_resources"
    ec_ok = compute_combo_execution_check(press_item, ctx_idle)
    assert ec_ok["blocking_reason"] is None
    assert ec_ok["can_execute"] is True


def test_combo_ui_active_battle_banner_and_strict_blocking_reason(tmp_path):
    """Проверяет верхнюю плашку активного боя и строгий выбор текста кнопки по blocking_reason в combo.js."""
    import shutil
    import subprocess
    from pathlib import Path

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not found")

    root = Path(__file__).resolve().parents[1]
    probe_code = f'''
const fs = require("fs");
const vm = require("vm");
const comboCode = fs.readFileSync({str(root / "web" / "static" / "js" / "combo.js")!r}, "utf8");
function makeEl(id) {{
  const cls = new Set(id === "sec-combo" ? ["active"] : []);
  return {{
    id, innerHTML: "", textContent: "", value: "", checked: false, disabled: false,
    style: {{ display: "none" }}, dataset: {{}},
    classList: {{
      add: (c) => cls.add(c),
      remove: (c) => cls.delete(c),
      contains: (c) => cls.has(c),
    }},
    addEventListener(){{}}, querySelectorAll(){{ return []; }}, getAttribute(){{ return null; }},
  }};
}}
const dom = {{
  "combo-active-battle-banner": makeEl("combo-active-battle-banner"),
  "combo-daily-list": makeEl("combo-daily-list"),
  "combo-day-title": makeEl("combo-day-title"),
  "sec-combo": makeEl("sec-combo"),
}};
let currentPayload = null;
const sandbox = {{
  document: {{
    readyState: "complete",
    getElementById: (id) => dom[id] || makeEl(id),
    querySelectorAll: () => [],
    addEventListener(){{}},
  }},
  localStorage: {{ getItem: () => null, setItem(){{}} }},
  escapeHtml: (s) => String(s ?? ""),
  formatNum: (n) => String(n),
  showToast(){{}},
  setInterval: () => 1,
  clearInterval(){{}},
  setTimeout: () => 1,
  clearTimeout(){{}},
  apiFetch: async () => currentPayload,
  console,
}};
(async () => {{
  vm.runInNewContext(comboCode, sandbox);

  // Сценарий 1: активный бой с боссом «Пресс»
  currentPayload = {{
    success: true,
    day_msk: "2026-12-12",
    seconds_until_reset: 1200,
    user_context: {{
      account_id: 1,
      context_ready: true,
      active_battle: {{ boss_id: 23, boss_name: "Пресс", combo_mode: "avtoritetny", has_pending_reward: false }},
    }},
    items: [
      {{
        boss_id: 5,
        boss_name: "Шайба",
        combo_mode: "avtoritetny",
        is_solved: true,
        cost_rubles: 0,
        rewards: {{ authority: 4000, length: 19 }},
        steps_labeled: [{{ step: "poison", label: "Яд" }}],
        execution_check: {{
          has_enough_resources: false,
          has_enough_keys: false,
          blocking_reason: "battle_already_active",
          blocking_message: "Сейчас идет бой с боссом «Пресс»",
        }},
      }},
      {{
        boss_id: 23,
        boss_name: "Пресс",
        combo_mode: "avtoritetny",
        is_solved: true,
        cost_rubles: 0,
        rewards: {{ authority: 15000, length: 24 }},
        steps_labeled: [{{ step: "poison", label: "Яд" }}],
        execution_check: {{
          has_enough_resources: true,
          has_enough_keys: true,
          is_same_active_battle: true,
          can_execute: true,
          blocking_reason: null,
        }},
      }},
    ],
  }};
  await sandbox.loadComboDaily();
  const banner = dom["combo-active-battle-banner"];
  if (banner.style.display === "none" || !banner.innerHTML.includes("Пресс")) {{
    throw new Error("Expected visible active battle banner with Пресс, got: " + banner.style.display + " / " + banner.innerHTML);
  }}
  const html1 = dom["combo-daily-list"].innerHTML;
  if (!html1.includes("Идет другой бой") || !html1.includes("Добить комбо")) {{
    throw new Error("Expected 'Идет другой бой' and 'Добить комбо', got: " + html1);
  }}
  if (html1.includes("Не хватает ресурсов") || html1.includes("Не хватает ключей")) {{
    throw new Error("Must not show resource/key mismatch when battle_already_active: " + html1);
  }}

  // Сценарий 2: нет активного боя
  currentPayload = {{
    success: true,
    day_msk: "2026-12-12",
    seconds_until_reset: 1200,
    user_context: {{
      account_id: 1,
      context_ready: true,
      active_battle: {{ boss_id: 0, boss_name: "", combo_mode: "", has_pending_reward: false }},
    }},
    items: [
      {{
        boss_id: 5,
        boss_name: "Шайба",
        combo_mode: "avtoritetny",
        is_solved: true,
        cost_rubles: 0,
        rewards: {{ authority: 4000, length: 19 }},
        steps_labeled: [{{ step: "poison", label: "Яд" }}],
        execution_check: {{ blocking_reason: "insufficient_keys", blocking_message: "Ключи: нужно 2 (есть 0)" }},
      }},
      {{
        boss_id: 8,
        boss_name: "Бурят",
        combo_mode: "avtoritetny",
        is_solved: true,
        cost_rubles: 0,
        rewards: {{ authority: 8000, length: 20 }},
        steps_labeled: [{{ step: "poison", label: "Яд" }}],
        execution_check: {{ blocking_reason: "daily_limit_reached", daily_wins: 7, daily_limit: 7 }},
      }},
      {{
        boss_id: 11,
        boss_name: "Хирург",
        combo_mode: "blotnoy",
        is_solved: true,
        cost_rubles: 0,
        rewards: {{ authority: 10000, length: 21 }},
        steps_labeled: [{{ step: "poison", label: "Яд" }}],
        execution_check: {{ blocking_reason: null, can_execute: true }},
      }},
    ],
  }};
  await sandbox.loadComboDaily();
  if (banner.style.display !== "none") {{
    throw new Error("Expected hidden banner when no active battle, got: " + banner.style.display);
  }}
  const html2 = dom["combo-daily-list"].innerHTML;
  if (!html2.includes("Не хватает ключей") || !html2.includes("Лимит побед") || !html2.includes("Выполнить комбо")) {{
    throw new Error("Expected key/limit/execute buttons in idle scenario, got: " + html2);
  }}
}})().catch((e) => {{ console.error(e); process.exit(1); }});
'''
    probe_file = tmp_path / "combo_banner_hierarchy_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo banner hierarchy probe failed: {proc.stderr}\n{proc.stdout}"


def test_combo_active_battle_combo_mode_matching_and_completed():
    """Проверяет строгую проверку combo_mode (включая None и combo_completed) в текущем бое."""
    from client.api.combo import compute_combo_execution_check

    cards = {
        "pacansky": {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "pacansky", "sequence": ["poison", "knife"]},
        "blotnoy": {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "blotnoy", "sequence": ["poison", "gunshot"]},
        "avtoritetny": {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "avtoritetny", "sequence": ["poison", "gunshot", "knife"]},
    }
    base_ctx = {
        "context_ready": True,
        "rubles": 100,
        "weapons": {"poison": 56, "gunshot": 122, "knife": 25},
        "bosses": {"23": {"owned_keys": 5, "required_keys": 1, "required_combo_keys": {"pacansky": 1, "blotnoy": 1, "avtoritetny": 1}, "daily_wins": 0, "daily_limit": 7}},
    }

    # 1. Активный бой с Прессом в режиме pacansky -> совпадает только pacansky; blotnoy и avtoritetny заблокированы!
    ctx_pac = {
        **base_ctx,
        "active_battle": {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "pacansky", "combo_completed": False, "combo_revealed_count": 0, "has_pending_reward": False},
    }
    ec_p = compute_combo_execution_check(cards["pacansky"], ctx_pac)
    ec_b = compute_combo_execution_check(cards["blotnoy"], ctx_pac)
    ec_a = compute_combo_execution_check(cards["avtoritetny"], ctx_pac)
    assert ec_p["is_same_active_battle"] is True and ec_p["can_execute"] is True and ec_p["blocking_reason"] is None
    assert ec_b["is_same_active_battle"] is False and ec_b["can_execute"] is False and ec_b["blocking_reason"] == "battle_already_active"
    assert ec_a["is_same_active_battle"] is False and ec_a["can_execute"] is False and ec_a["blocking_reason"] == "battle_already_active"

    # 2. Активный бой с Прессом без режима комбо (combo_mode=None) -> все 3 карточки заблокированы!
    ctx_none = {
        **base_ctx,
        "active_battle": {"boss_id": 23, "boss_name": "Пресс", "combo_mode": None, "combo_completed": False, "combo_revealed_count": 0, "has_pending_reward": False},
    }
    for mode_key, card in cards.items():
        ec = compute_combo_execution_check(card, ctx_none)
        assert ec["is_same_active_battle"] is False, f"{mode_key} must not match when combo_mode is None"
        assert ec["can_execute"] is False
        assert ec["blocking_reason"] == "battle_already_active"

    # 3. Комбо уже выполнено (combo_completed=True) -> combo_already_completed
    ctx_done = {
        **base_ctx,
        "active_battle": {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "pacansky", "combo_completed": True, "combo_revealed_count": 2, "has_pending_reward": False},
    }
    ec_done = compute_combo_execution_check(cards["pacansky"], ctx_done)
    assert ec_done["can_execute"] is False
    assert ec_done["blocking_reason"] == "combo_already_completed"


@pytest.mark.asyncio
async def test_combo_real_weapons_and_melee_cooldowns_parsing(monkeypatch):
    """Проверяет извлечение poison=56, gunshot=122, knife=25 из реальных структур игры, КД рукопашки и оставшиеся шаги."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from client.api.boss import BossAPI
    from client.api.combo import _extract_melee_cooldowns, _extract_weapons_inventory, calculate_combo_cost_rubles, compute_combo_execution_check
    from client.api.player import PlayerAPI
    from core.state_hub import LiveStateHub
    from web.routers import combo as combo_router

    combo_router.invalidate_combo_user_context(109)

    hub = LiveStateHub()
    # Симулируем реальный срез LiveStateHub["boss"] из get_live_boss() (БЕЗ counts и БЕЗ combo!)
    hub.update_slice(
        109,
        "boss",
        {
            "session": {"bossId": 23, "title": "Пресс", "mode": "pacansky"},
            "hasReward": False,
            "weaponStatsEffective": {"poison": 250, "gunshot": 60, "knife": 30},
            "bosses": [
                {
                    "id": 23,
                    "name": "Пресс",
                    "requiredKeysCount": 1,
                    "availableKeys": 4,
                    "dailyWins": 0,
                    "dailyLimit": 7,
                    "modes": {"pacansky": {"keys": 1}},
                    "combos": {"pacansky": {"keys": 1}},
                }
            ],
        },
        source_tag="test",
    )

    p_api = AsyncMock(spec=PlayerAPI)
    p_api.get_me.return_value = {
        "rubles": 100,
        "poisonCount": 56,
        "gunshotCount": 122,
        "knifeCount": 25,
    }

    now_utc = datetime.now(timezone.utc)
    recent_iso = (now_utc - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    b_api = AsyncMock(spec=BossAPI)
    b_api.get_weapons.return_value = {
        "weaponStatsEffective": {"poison": 250, "gunshot": 60, "knife": 30},
        "lastPunchChestTime": recent_iso,
        "punchChestCooldownSec": 28800,
    }
    b_api.get_bootstrap.return_value = {
        "session": {"bossId": 23, "title": "Пресс", "mode": "pacansky"},
        "hasReward": False,
        "combo": {"selectedComboType": "pacansky", "revealed": ["poison", "gunshot"], "required": 4},
    }

    monkeypatch.setattr(combo_router, "_get_hub", lambda aid: hub)
    monkeypatch.setattr(combo_router, "_hub_source_tag", lambda aid: "test")
    monkeypatch.setattr(combo_router, "get_runtime", lambda aid: SimpleNamespace(player_api=p_api, boss_api=b_api))

    async def _no_skip(*a, **kw):
        return False

    monkeypatch.setattr(combo_router, "get_skip_combo_confirm", _no_skip)

    ctx = await combo_router._build_combo_user_context(109)
    assert ctx["context_ready"] is True
    assert ctx["weapons"] == {"poison": 56, "gunshot": 122, "knife": 25}
    assert ctx["active_battle"]["combo_mode"] == "pacansky"
    assert ctx["active_battle"]["combo_revealed_count"] == 2
    assert ctx["melee_cooldowns"]["punchChest"] > 0
    assert ctx["melee_cooldowns"]["kickBalls"] == 0

    # Проверка _extract_melee_cooldowns и калькулятора с КД
    cds = _extract_melee_cooldowns(b_api.get_weapons.return_value, now_epoch=now_utc.timestamp())
    assert cds["punchChest"] > 0
    cost_cd = calculate_combo_cost_rubles(["punchChest", "kickBalls"], melee_cooldowns=cds)
    assert cost_cd["breakdown"]["melee_resets_count"] == 1
    assert cost_cd["total_rubles"] == 3

    # Проверка, что при combo_revealed_count=2 учитываются только оставшиеся шаги sequence[2:]
    ec = compute_combo_execution_check(
        {"boss_id": 23, "boss_name": "Пресс", "combo_mode": "pacansky", "sequence": ["poison", "gunshot", "knife", "punchChest"]},
        ctx,
    )
    assert ec["is_same_active_battle"] is True
    assert ec["can_execute"] is True
    assert ec["required"]["poison"] == 0
    assert ec["required"]["gunshot"] == 0
    assert ec["required"]["knife"] == 1
    assert ec["required"]["melee_resets"] == 1
    assert ec["required"]["rubles"] == 3
    assert _extract_weapons_inventory({"items": [{"key": "poison", "amount": 56}, {"type": "shot", "quantity": 122}, {"id": "finka", "available": 25}]}) == {"poison": 56, "gunshot": 122, "knife": 25}
    combo_router.invalidate_combo_user_context(109)


def test_extract_active_battle_combo_mode_levels_and_default():
    """Проверяет 3-уровневое определение combo_mode в extract_active_battle_info() и разблокировку ровно 1 карточки Пресса."""
    from client.api.combo import compute_combo_execution_check, extract_active_battle_info

    # Уровень 1: явное поле
    ab_exp = extract_active_battle_info({
        "session": {"bossId": 25, "title": "Пресс", "mode": "pacansky"},
        "combo": {"selectedComboType": "avtoritetny", "revealed": ["poison"]},
    })
    assert ab_exp["combo_mode"] == "avtoritetny"
    assert ab_exp["combo_revealed_count"] == 1

    # Уровень 2: по длине combo.total для Пресса (14=pacansky, 18=blotnoy, 25=avtoritetny)
    assert extract_active_battle_info({"session": {"bossId": 25, "title": "Пресс"}, "combo": {"total": 14, "revealed": []}})["combo_mode"] == "pacansky"
    assert extract_active_battle_info({"session": {"bossId": 25, "title": "Пресс"}, "combo": {"total": 18, "revealed": []}})["combo_mode"] == "blotnoy"
    assert extract_active_battle_info({"session": {"bossId": 25, "title": "Пресс"}, "combo": {"total": 25, "revealed": []}})["combo_mode"] == "avtoritetny"

    # Уровень 3: дефолт "pacansky" для комбо-босса (id=25 Пресс), когда ни явного поля, ни total нет
    ab_def = extract_active_battle_info({"session": {"bossId": 25, "title": "Пресс", "mode": "pacansky"}, "hasReward": False})
    assert ab_def["combo_mode"] == "pacansky"

    # Обычный босс без комбо (например id=1 Кирпич) -> combo_mode остается None
    ab_plain = extract_active_battle_info({"session": {"bossId": 1, "title": "Кирпич", "mode": "pacansky"}})
    assert ab_plain["combo_mode"] is None

    # При активном бое с Прессом ровно 1 из 3 карточек имеет is_same_active_battle=True
    ctx = {
        "context_ready": True,
        "rubles": 100,
        "weapons": {"poison": 56, "gunshot": 122, "knife": 25},
        "active_battle": ab_def,
        "bosses": {"25": {"owned_keys": 5, "required_keys": 1, "daily_wins": 0, "daily_limit": 7}},
    }
    matches = [
        compute_combo_execution_check({"boss_id": 25, "boss_name": "Пресс", "combo_mode": m, "sequence": ["poison"]}, ctx)["is_same_active_battle"]
        for m in ("pacansky", "blotnoy", "avtoritetny")
    ]
    assert matches == [True, False, False]


def test_calculate_personal_combo_cost_and_rubles_check():
    """Проверяет динамический расчет personal_cost, экономию и проверку рублей <= melee_reset_rubles."""
    from client.api.combo import calculate_personal_combo_cost, compute_combo_execution_check

    # Пресс Авторитетный: Яд x2 (36), Самопал x4 (20), Финка x4 (16), Сброс КД x11 (33) -> base=105
    seq = (
        ["poison", "poison", "gunshot", "gunshot", "gunshot", "gunshot", "knife", "knife", "knife", "knife"]
        + ["punchChest"] * 12  # 1-й бесплатно + 11 сбросов = 33 руб.
    )

    # 1. Все оружие есть в наличии -> personal_rubles == 33, saved_rubles == 72, rubles=33 хватает!
    ctx_full = {
        "context_ready": True,
        "rubles": 33,
        "weapons": {"poison": 56, "gunshot": 122, "knife": 25},
        "melee_cooldowns": {"punchChest": 0, "kickBalls": 0, "pokeEyes": 0, "kneeEar": 0},
        "active_battle": {"boss_id": 0, "combo_mode": None, "has_pending_reward": False},
        "bosses": {"25": {"owned_keys": 5, "required_keys": 1, "required_combo_keys": {"avtoritetny": 1}, "daily_wins": 0, "daily_limit": 7}},
    }
    pc_full = calculate_personal_combo_cost(seq, ctx_full)
    assert pc_full["available"] is True
    assert pc_full["base_rubles"] == 105
    assert pc_full["personal_rubles"] == 33
    assert pc_full["melee_reset_rubles"] == 33
    assert pc_full["missing_weapons_rubles"] == 0
    assert pc_full["saved_rubles"] == 72
    assert pc_full["weapons_to_spend"] == {"poison": 2, "gunshot": 4, "knife": 4}
    assert pc_full["weapons_missing"] == {"poison": 0, "gunshot": 0, "knife": 0}

    ec_full = compute_combo_execution_check({"boss_id": 25, "boss_name": "Пресс", "combo_mode": "avtoritetny", "sequence": seq}, ctx_full)
    assert ec_full["has_enough_resources"] is True
    assert ec_full["can_execute"] is True
    assert ec_full["personal_cost"]["personal_rubles"] == 33

    # 2. Частичное наличие оружия (1 Яд из 2) -> weapons_to_spend.poison=1, missing.poison=1, +18 руб.
    ctx_part = {**ctx_full, "weapons": {"poison": 1, "gunshot": 4, "knife": 4}}
    pc_part = calculate_personal_combo_cost(seq, ctx_part)
    assert pc_part["weapons_to_spend"]["poison"] == 1
    assert pc_part["weapons_missing"]["poison"] == 1
    assert pc_part["missing_weapons_rubles"] == 18
    assert pc_part["personal_rubles"] == 33 + 18

    # 3. Совпадающий активный бой с revealed=6 -> считаются только оставшиеся шаги sequence[6:]
    pc_rem = calculate_personal_combo_cost(seq, ctx_full, revealed_count=6)
    assert pc_rem["remaining_steps"] == len(seq) - 6
    assert pc_rem["weapons_to_spend"] == {"poison": 0, "gunshot": 0, "knife": 4}


def test_combo_ui_renders_base_and_personal_costs(tmp_path):
    """Проверяет рендер блоков 'Базовые затраты' и 'Твои затраты' в combo.js."""
    import shutil
    import subprocess
    from pathlib import Path

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not found")

    root = Path(__file__).resolve().parents[1]
    probe_code = f'''
const fs = require("fs");
const vm = require("vm");
const comboCode = fs.readFileSync({str(root / "web" / "static" / "js" / "combo.js")!r}, "utf8");
function makeEl(id) {{
  const cls = new Set(id === "sec-combo" ? ["active"] : []);
  return {{
    id, innerHTML: "", textContent: "", value: "", checked: false, disabled: false,
    style: {{ display: "none" }}, dataset: {{}},
    classList: {{ add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c) }},
    addEventListener(){{}}, querySelectorAll(){{ return []; }}, getAttribute(){{ return null; }},
  }};
}}
const dom = {{
  "combo-active-battle-banner": makeEl("combo-active-battle-banner"),
  "combo-daily-list": makeEl("combo-daily-list"),
  "combo-day-title": makeEl("combo-day-title"),
  "sec-combo": makeEl("sec-combo"),
}};
const sandbox = {{
  document: {{ readyState: "complete", getElementById: (id) => dom[id] || makeEl(id), querySelectorAll: () => [], addEventListener(){{}} }},
  localStorage: {{ getItem: () => null, setItem(){{}} }},
  escapeHtml: (s) => String(s ?? ""),
  formatNum: (n) => String(n),
  showToast(){{}},
  setInterval: () => 1, clearInterval(){{}}, setTimeout: () => 1, clearTimeout(){{}},
  apiFetch: async () => ({{
    success: true,
    day_msk: "2026-12-12",
    seconds_until_reset: 1200,
    user_context: {{ account_id: 1, context_ready: true, active_battle: {{ boss_id: 0 }} }},
    items: [{{
      boss_id: 25,
      boss_name: "Пресс",
      combo_mode: "avtoritetny",
      is_solved: true,
      cost_rubles: 105,
      cost_breakdown: {{ poison_count: 2, gunshot_count: 4, knife_count: 4, melee_resets_count: 11 }},
      rewards: {{ authority: 15000, length: 25 }},
      steps_labeled: [{{ step: "poison", label: "Яд" }}],
      personal_cost: {{
        available: true,
        base_rubles: 105,
        personal_rubles: 33,
        saved_rubles: 72,
        melee_resets: 11,
        weapons_to_spend: {{ poison: 2, gunshot: 4, knife: 4 }},
        weapons_missing: {{ poison: 0, gunshot: 0, knife: 0 }},
        remaining_steps: 25,
      }},
      execution_check: {{ blocking_reason: null, can_execute: true }},
    }}],
  }}),
  console,
}};
(async () => {{
  vm.runInNewContext(comboCode, sandbox);
  await sandbox.loadComboDaily();
  const out = dom["combo-daily-list"].innerHTML;
  if (!out.includes("Базовые затраты") || !out.includes("Твои затраты")) {{
    throw new Error("Expected both Базовые затраты and Твои затраты, got: " + out);
  }}
  if (!out.includes("33") || !out.includes("-72 руб.")) {{
    throw new Error("Expected personal rubles 33 and savings -72, got: " + out);
  }}
}})().catch((e) => {{ console.error(e); process.exit(1); }});
'''
    probe_file = tmp_path / "combo_personal_cost_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo personal cost probe failed: {proc.stderr}\n{proc.stdout}"


@pytest.mark.asyncio
async def test_combo_real_boss_keys_via_evaluate_availability_and_multiuser_isolation(monkeypatch):
    """Регрессионный тест: реальный BossAPI.evaluate_bosses_availability() для Хирурга (5 ключей, нужно 3), Шайбы, Пресса и изоляции аккаунтов."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from client.api.boss import BossAPI
    from client.api.combo import compute_combo_execution_check
    from client.api.player import PlayerAPI
    from core.state_hub import LiveStateHub
    from web.routers import combo as combo_router

    combo_router.invalidate_combo_user_context(111)
    combo_router.invalidate_combo_user_context(112)

    raw_bosses = [
        {
            "id": 5,
            "name": "Шайба",
            "requiredKeyBossId": 4,
            "requiredKeyBossName": "Сизый",
            "requiredKeysCount": 1,
            "dailyLimit": 7,
            "combos": {"pacansky": {"keys": 0}, "blotnoy": {"keys": 0}, "avtoritetny": {"keys": 0}},
        },
        {
            "id": 8,
            "name": "Хирург",
            "requiredKeyBossId": 7,
            "requiredKeyBossName": "Дядя Миша",
            "requiredKeysCount": 1,
            "dailyLimit": 7,
            "combos": {"pacansky": {"keys": 0}, "blotnoy": {"keys": 0}, "avtoritetny": {"keys": 10}},
        },
        {
            "id": 25,
            "name": "Пресс",
            "requiredKeyBossId": 8,
            "requiredKeyBossName": "Хирург",
            "requiredKeysCount": 1,
            "dailyLimit": 7,
            "combos": {"pacansky": {"keys": 0}, "blotnoy": {"keys": 0}, "avtoritetny": {"keys": 0}},
        },
    ]

    hub = LiveStateHub()

    def make_rt(aid: int):
        keys_map = {"4": 0, "7": 0, "8": 0} if aid == 111 else {"4": 0, "7": 5, "8": 10}
        p_api = AsyncMock(spec=PlayerAPI)
        p_api.get_me.return_value = {"rubles": 200, "poisonCount": 10, "gunshotCount": 10, "knifeCount": 10}
        b_api = AsyncMock(spec=BossAPI)
        b_api.get_weapons.return_value = {"weaponStatsEffective": {"poison": 250, "gunshot": 60, "knife": 30}}
        b_api.get_bootstrap.return_value = {
            "session": None,
            "hasReward": False,
            "playerStats": {"keys": keys_map, "dailyWins": {}, "dailyBossBattleLimit": 7},
        }
        b_api.get_all_bosses.return_value = [dict(b) for b in raw_bosses]
        return SimpleNamespace(player_api=p_api, boss_api=b_api)

    monkeypatch.setattr(combo_router, "_get_hub", lambda aid: hub)
    monkeypatch.setattr(combo_router, "_hub_source_tag", lambda aid: "test")
    monkeypatch.setattr(combo_router, "get_runtime", make_rt)

    async def _no_skip(*a, **kw):
        return False

    monkeypatch.setattr(combo_router, "get_skip_combo_confirm", _no_skip)

    # Аккаунт 112 (5 ключей на Хирурга, 0 на Шайбу, 10 на Пресса)
    ctx_112 = await combo_router._build_combo_user_context(112)
    assert ctx_112["context_ready"] is True
    assert ctx_112["bosses"]["8"]["owned_keys"] == 5
    assert ctx_112["bosses"]["8"]["required_keys"] == 1

    ec_hir_pac = compute_combo_execution_check({"boss_id": 8, "boss_name": "Хирург", "combo_mode": "pacansky", "sequence": ["poison"]}, ctx_112)
    ec_hir_bl = compute_combo_execution_check({"boss_id": 8, "boss_name": "Хирург", "combo_mode": "blotnoy", "sequence": ["poison"]}, ctx_112)
    ec_hir_avt = compute_combo_execution_check({"boss_id": 8, "boss_name": "Хирург", "combo_mode": "avtoritetny", "sequence": ["poison"]}, ctx_112)
    ec_shayba = compute_combo_execution_check({"boss_id": 5, "boss_name": "Шайба", "combo_mode": "pacansky", "sequence": ["poison"]}, ctx_112)
    ec_press = compute_combo_execution_check({"boss_id": 25, "boss_name": "Пресс", "combo_mode": "pacansky", "sequence": ["poison"]}, ctx_112)

    assert ec_hir_pac["keys_owned"] == 5 and ec_hir_pac["keys_required"] == 1 and ec_hir_pac["has_enough_keys"] is True and ec_hir_pac["blocking_reason"] is None
    assert ec_hir_bl["keys_owned"] == 5 and ec_hir_bl["keys_required"] == 1 and ec_hir_bl["has_enough_keys"] is True and ec_hir_bl["blocking_reason"] is None
    assert ec_hir_avt["keys_owned"] == 5 and ec_hir_avt["keys_required"] == 11 and ec_hir_avt["has_enough_keys"] is False and ec_hir_avt["blocking_reason"] == "insufficient_keys"
    assert ec_shayba["keys_owned"] == 0 and ec_shayba["has_enough_keys"] is False and ec_shayba["blocking_reason"] == "insufficient_keys"
    assert ec_press["keys_owned"] == 10 and ec_press["has_enough_keys"] is True and ec_press["blocking_reason"] is None

    # Изоляция: аккаунт 111 (0 ключей на Хирурга) получает 0, а не 5!
    ctx_111 = await combo_router._build_combo_user_context(111)
    assert ctx_111["bosses"]["8"]["owned_keys"] == 0
    ec_111 = compute_combo_execution_check({"boss_id": 8, "boss_name": "Хирург", "combo_mode": "pacansky", "sequence": ["poison"]}, ctx_111)
    assert ec_111["keys_owned"] == 0 and ec_111["keys_required"] == 1 and ec_111["has_enough_keys"] is False and ec_111["blocking_reason"] == "insufficient_keys"
    assert ec_111["blocking_message"] == "Ключи: нужно 1 (есть 0)"

    # Проверка чтения из теплого LiveStateHub["boss"] после evaluate_bosses_availability()
    combo_router.invalidate_combo_user_context(112)
    evaluated = BossAPI.evaluate_bosses_availability(
        [dict(b) for b in raw_bosses],
        bootstrap={"playerStats": {"keys": {"4": 0, "7": 5, "8": 10}, "dailyWins": {}}},
    )
    hub.update_slice(112, "boss", {"session": None, "hasReward": False, "bosses": evaluated}, source_tag="test")
    ctx_112_hub = await combo_router._build_combo_user_context(112)
    assert ctx_112_hub["bosses"]["8"]["owned_keys"] == 5
    assert ctx_112_hub["bosses"]["8"]["required_keys"] == 1

    combo_router.invalidate_combo_user_context(111)
    combo_router.invalidate_combo_user_context(112)


def test_normalize_combo_rewards_keys_and_tattoo_sets_per_account():
    """Проверяет парсинг ключей, кликабельных сетов наколок (owned/total per-account) и шмота."""
    from client.api.combo import normalize_combo_rewards

    fake_tattoos = [
        {"id": 1001, "setName": 'Комплект "Грехопадение"', "setDescription": "Урон финкой +200", "cardPreviewUrl": "assets/t1.webp"},
        {"id": 1002, "setName": 'Комплект "Грехопадение"', "setDescription": "Урон финкой +200", "cardPreviewUrl": "assets/t2.webp"},
        {"id": 1003, "setName": 'Комплект "Грехопадение"', "setDescription": "Урон финкой +200", "cardPreviewUrl": "assets/t3.webp"},
    ]
    raw_rew = {
        "authority": 6000,
        "currencyChoice": [{"type": "cigarettes", "amount": 6000}, {"type": "rubles", "amount": 10}],
        "stash": {"count": 70},
        "keys": [{"bossId": 8, "bossName": "Хирург", "count": 1}],
        "tattooSets": [{"setId": "grehopadenie", "setName": 'Комплект "Грехопадение"'}],
        "items": [{"kind": "clothing", "id": 55, "name": "Шмот Босса", "count": 1}],
    }

    r_acc1 = normalize_combo_rewards(raw_rew, boss_id=8, boss_name="Хирург", owned_tattoos=[], tattoo_catalog=fake_tattoos)
    assert r_acc1["keys"] == [{"boss_id": 8, "boss_name": "Хирург", "count": 1, "icon": "assets/icons/keys.webp"}]
    assert r_acc1["tattoo_sets"][0]["owned"] == 0 and r_acc1["tattoo_sets"][0]["total"] == 3
    assert r_acc1["items"][0]["name"] == "Шмот Босса"

    r_acc2 = normalize_combo_rewards(raw_rew, boss_id=8, boss_name="Хирург", owned_tattoos=[1001, 1003], tattoo_catalog=fake_tattoos)
    assert r_acc2["tattoo_sets"][0]["owned"] == 2 and r_acc2["tattoo_sets"][0]["total"] == 3


def test_extract_active_battle_combo_completed_variants():
    """Проверяет определение combo_completed=True по всем реальным полям ответа /api/boss/bootstrap."""
    from client.api.combo import compute_combo_execution_check, extract_active_battle_info

    variants = [
        {"session": {"bossId": 8, "title": "Хирург"}, "combo": {"selectedComboType": "avtoritetny", "completed": True}},
        {"session": {"bossId": 8, "title": "Хирург"}, "combo": {"selectedComboType": "avtoritetny", "isCompleted": True}},
        {"session": {"bossId": 8, "title": "Хирург"}, "combo": {"selectedComboType": "avtoritetny", "status": "completed"}},
        {"session": {"bossId": 8, "title": "Хирург"}, "combo": {"selectedComboType": "avtoritetny", "lastOutcome": "completed"}},
        {"session": {"bossId": 8, "title": "Хирург"}, "combo": {"selectedComboType": "avtoritetny", "total": 19, "revealed": ["poison"] * 19}},
        {"session": {"bossId": 8, "title": "Хирург"}, "combo": {"selectedComboType": "avtoritetny", "currentStep": 19, "totalSteps": 19}},
    ]
    for p in variants:
        ab = extract_active_battle_info(p)
        assert ab["combo_completed"] is True, f"Failed for payload: {p}"
        ec = compute_combo_execution_check(
            {"boss_id": 8, "boss_name": "Хирург", "combo_mode": "avtoritetny", "sequence": ["poison"]},
            {"context_ready": True, "rubles": 100, "weapons": {"poison": 10, "gunshot": 10, "knife": 10}, "active_battle": ab, "bosses": {}},
        )
        assert ec["can_execute"] is False
        assert ec["blocking_reason"] == "combo_already_completed"


@pytest.mark.asyncio
async def test_weapon_deltas_after_combo_execution():
    """Проверяет честный расчет отрицательной дневной дельты оружия (current - baseline) после траты в комбо."""
    from datetime import datetime, timedelta, timezone
    from core.database import init_db
    from core.db.snapshots_repo import compute_daily_resource_deltas
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        now_msk = datetime(2026, 12, 12, 12, 0, tzinfo=timezone(timedelta(hours=3)))

        base_res = {
            "authority": 1000, "rubles": 100, "cigarettes": 500, "sugar": 10,
            "soap": 5, "sprats": 5, "stew": 1, "paper": 5, "energy": 50,
            "weapon_poison": 56, "weapon_gunshot": 122, "weapon_knife": 25,
        }
        d0 = await compute_daily_resource_deltas(base_res, now_msk=now_msk, engine=eng, account_id=1)
        assert d0["deltas"]["weapon_poison"] == 0
        assert d0["deltas"]["weapon_gunshot"] == 0
        assert d0["deltas"]["weapon_knife"] == 0

        after_combo = {
            **base_res,
            "weapon_poison": 54, "weapon_gunshot": 119, "weapon_knife": 23,
        }
        d1 = await compute_daily_resource_deltas(after_combo, now_msk=now_msk, engine=eng, account_id=1)
        assert d1["deltas"]["weapon_poison"] == -2
        assert d1["deltas"]["weapon_gunshot"] == -3
        assert d1["deltas"]["weapon_knife"] == -2
    finally:
        await dispose_test_pg_engine(eng)


def test_combo_ui_rewards_confirm_modal_lock_and_already_completed(tmp_path):
    """Проверяет рендер ключей/сетов с примеркой, личные затраты в модалке, блокировку кнопок и 'Уже пробито'."""
    import shutil
    import subprocess
    from pathlib import Path

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not found")

    root = Path(__file__).resolve().parents[1]
    probe_code = f'''
const fs = require("fs");
const vm = require("vm");
const comboCode = fs.readFileSync({str(root / "web" / "static" / "js" / "combo.js")!r}, "utf8");
const previewCalls = [];
const confirmCalls = [];
const btnList = [];
function makeBtn(cls, attrs) {{
  const b = {{
    className: cls,
    disabled: false,
    textContent: attrs.text || "",
    dataset: {{}},
    _listeners: {{}},
    getAttribute: (k) => attrs[k] ?? null,
    addEventListener: (ev, fn) => {{ b._listeners[ev] = fn; }},
  }};
  return b;
}}
const dom = {{
  "combo-active-battle-banner": {{ style: {{ display: "none" }}, classList: {{ add(){{}}, remove(){{}}, contains: () => false }}, innerHTML: "" }},
  "combo-day-title": {{ textContent: "" }},
  "sec-combo": {{ classList: {{ contains: () => true }} }},
  "combo-daily-list": {{
    innerHTML: "",
    querySelectorAll: (sel) => {{
      if (sel === ".combo-reward-tattoo-btn") return [makeBtn("combo-reward-tattoo-btn", {{ "data-set-id": "grehopadenie", "data-set-name": "Грехопадение" }})];
      if (sel === ".btn-combo-execute") return btnList;
      return [];
    }},
  }},
}};
let executeResolve = null;
const sandbox = {{
  document: {{ readyState: "complete", getElementById: (id) => dom[id] || null, querySelectorAll: () => [], addEventListener(){{}} }},
  localStorage: {{ getItem: () => null, setItem(){{}} }},
  escapeHtml: (s) => String(s ?? ""),
  formatNum: (n) => String(n),
  showToast(){{}},
  setInterval: () => 1, clearInterval(){{}}, setTimeout: () => 1, clearTimeout(){{}},
  openItemPreviewModal: (opts) => previewCalls.push(opts),
  showInAppConfirm: async (opts) => {{ confirmCalls.push(opts); return {{ confirmed: true, dontAsk: false }}; }},
  apiFetch: (url) => {{
    if (url === "/combo/execute") {{
      return new Promise((res) => {{ executeResolve = res; }});
    }}
    return Promise.resolve({{
      success: true,
      day_msk: "2026-12-12",
      seconds_until_reset: 1200,
      user_context: {{ account_id: 1, context_ready: true, active_battle: {{ boss_id: 0 }} }},
      items: [
        {{
          boss_id: 8,
          boss_name: "Хирург",
          combo_mode: "avtoritetny",
          is_solved: true,
          cost_rubles: 83,
          cost_breakdown: {{ poison_count: 2, gunshot_count: 3, knife_count: 2, melee_resets_count: 8 }},
          rewards: {{
            authority: 6000,
            keys: [{{ boss_id: 8, boss_name: "Хирург", count: 1 }}],
            tattoo_sets: [{{ id: "grehopadenie", name: "Грехопадение", owned: 0, total: 42, bonus: "+200" }}],
          }},
          steps_labeled: [{{ step: "poison", label: "Яд" }}],
          personal_cost: {{
            available: true, base_rubles: 83, personal_rubles: 24, saved_rubles: 59, melee_resets: 8,
            weapons_to_spend: {{ poison: 2, gunshot: 3, knife: 2 }}, weapons_missing: {{ poison: 0, gunshot: 0, knife: 0 }}, remaining_steps: 19,
          }},
          execution_check: {{ blocking_reason: null, can_execute: true }},
        }},
        {{
          boss_id: 5,
          boss_name: "Шайба",
          combo_mode: "pacansky",
          is_solved: true,
          cost_rubles: 10,
          rewards: {{ authority: 1000 }},
          steps_labeled: [{{ step: "poison", label: "Яд" }}],
          execution_check: {{ blocking_reason: "combo_already_completed", can_execute: false }},
        }},
      ],
    }});
  }},
  console,
}};
(async () => {{
  const b1 = makeBtn("btn-combo-execute", {{ "data-boss-id": "8", "data-cmode": "avtoritetny", "data-cost": "83", text: "Выполнить комбо" }});
  const b2 = makeBtn("btn-combo-execute", {{ "data-boss-id": "6", "data-cmode": "pacansky", "data-cost": "10", text: "Выполнить комбо" }});
  btnList.push(b1, b2);
  vm.runInNewContext(comboCode, sandbox);
  await sandbox.loadComboDaily();
  const html = dom["combo-daily-list"].innerHTML;
  if (!html.includes("Грехопадение (0/42)") || !html.includes("Ключ с босса: Хирург") || !html.includes("Уже пробито")) {{
    throw new Error("Missing expected rewards or 'Уже пробито' in HTML: " + html);
  }}
  // Проверяем клик по сету наколок
  const tBtns = dom["combo-daily-list"].querySelectorAll(".combo-reward-tattoo-btn");
  // Запускаем обработку b1
  const clickPromise = b1._listeners.click();
  await new Promise((r) => setTimeout(r, 0));
  if (!confirmCalls.length || !String(confirmCalls[0].subtitleHtml || "").includes("<strong>24</strong>") || String(confirmCalls[0].subtitleHtml || "").includes("<strong>83</strong>")) {{
    throw new Error("Expected personal_rubles=24 (not 83) in confirm modal subtitleHtml: " + JSON.stringify(confirmCalls));
  }}
  if (!b1.disabled || !b2.disabled) {{
    throw new Error("Expected all combo buttons locked during execution");
  }}
  executeResolve({{ success: true, executed_steps: 19 }});
  await clickPromise;
}})().catch((e) => {{ console.error(e); process.exit(1); }});
'''
    probe_file = tmp_path / "combo_full_ui_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"combo full UI probe failed: {proc.stderr}\n{proc.stdout}"


def test_live_bundle_contract_nested_combo_completed_and_rewards(monkeypatch):
    """Проверяет живые контракты bundle.js: вложенный combo.combo (19/19 completed) и combos[mode].items/rewardSets."""
    from client.api.combo import (
        extract_active_battle_info,
        normalize_combo_rewards,
        compute_combo_execution_check,
    )
    from web.routers.combo import _enrich_combo_items

    # 1. Имитация /api/boss/bootstrap с вложенным combo.combo (как в applyComboState bundle.js)
    revealed_19 = ["poison"] * 19
    live_bootstrap = {
        "state": "active",
        "hasReward": False,
        "session": {"bossId": 8, "title": "Хирург", "mode": "avtoritetny"},
        "combo": {
            "selectedComboType": "avtoritetny",
            "comboRequiredHits": 19,
            "combo": {
                "revealed": revealed_19,
                "lastOutcome": "completed",
            },
        },
    }
    ab = extract_active_battle_info(live_bootstrap)
    assert ab["boss_id"] == 8
    assert ab["combo_mode"] == "avtoritetny"
    assert ab["combo_revealed_count"] == 19
    assert ab["combo_completed"] is True

    ec = compute_combo_execution_check(
        {
            "boss_id": 8,
            "boss_name": "Хирург",
            "combo_mode": "avtoritetny",
            "sequence": ["poison"] * 19,
            "is_solved": True,
        },
        {
            "context_ready": True,
            "rubles": 100,
            "weapons": {"poison": 10, "gunshot": 10, "knife": 10},
            "active_battle": ab,
            "bosses": {"8": {"owned_keys": 5, "required_keys": 1, "daily_wins": 0, "daily_limit": 7}},
        },
    )
    assert ec["blocking_reason"] == "combo_already_completed"
    assert ec["can_execute"] is False

    # 2. Имитация live /api/boss/list: combos.avtoritetny с keys: 1, items: {tattoos: [{id: 13500}]}, rewardSets
    live_combo_raw = {
        "length": 19,
        "authority": 6000,
        "keys": 1,
        "currencyChoice": [{"type": "cigarettes", "amount": 6000}, {"type": "rubles", "amount": 10}],
        "stash": {"icon": "hidesicon", "count": 70},
        "items": {
            "tattoos": [{"id": 13500, "previewUrl": "assets/PrisonV3/Tattoos/bad_angel/P/prev_bad_angel_Zone1.png"}],
            "clothing": [],
            "cameras": [],
        },
    }
    rewards = normalize_combo_rewards(
        live_combo_raw,
        boss_id=8,
        boss_name="Хирург",
        combo_mode="avtoritetny",
        owned_tattoos=[13500],
    )
    assert rewards["keys"] and rewards["keys"][0]["boss_name"] == "Хирург" and rewards["keys"][0]["count"] == 1
    assert any('Грехопадение' in ts["name"] and ts["owned"] == 1 and ts["total"] == 42 for ts in rewards["tattoo_sets"])

    # 3. Обогащение из storage/bosses_catalog.json (когда /api/boss/list недоступен из-за активного боя)
    enriched = _enrich_combo_items(
        [{"boss_id": 8, "boss_name": "Хирург", "combo_mode": "avtoritetny", "sequence": ["poison"] * 19}],
        user_context={"owned_tattoos": []},
    )
    assert len(enriched) == 1
    r_cat = enriched[0]["rewards"]
    assert r_cat["keys"] and r_cat["keys"][0]["boss_name"] == "Хирург" and r_cat["keys"][0]["count"] == 1
    assert any('Грехопадение' in ts["name"] and ts["owned"] == 0 and ts["total"] == 42 for ts in r_cat["tattoo_sets"])







