"""Phase 2D verification tests: modular frontend architecture, VM load, and proxy caching."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from core.version import get_client_asset_version
from tests._frontend_helpers import JS_MODULES_DIR, ROOT, STATIC_DIR, iter_frontend_js_files

EXPECTED_MODULES = [
    "notifications.js",
    "live_sse.js",
    "onboarding.js",
    "profile_routine.js",
    "bosses_prisons.js",
    "friends.js",
    "wardrobe.js",
    "fitting_room.js",
    "boss_menu_presets.js",
    "raids.js",
    "games_ui.js",
]


def test_phase2d_module_files_and_line_budget():
    app_js = STATIC_DIR / "app.js"
    assert app_js.exists()
    app_lines = len(app_js.read_text(encoding="utf-8").splitlines())
    assert app_lines < 1200, f"app.js too large: {app_lines} lines"

    for name in EXPECTED_MODULES:
        mod_path = JS_MODULES_DIR / name
        assert mod_path.exists(), f"Missing module: {mod_path}"
        assert len(mod_path.read_text(encoding="utf-8").splitlines()) > 10

    for js_file in [*iter_frontend_js_files(), STATIC_DIR / "sw.js"]:
        proc = subprocess.run(
            ["node", "--check", str(js_file)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {js_file}: {proc.stderr}"


def test_phase2d_index_html_script_order_and_versions():
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    sw_js = (STATIC_DIR / "sw.js").read_text(encoding="utf-8")

    asset_ver = get_client_asset_version()
    assert asset_ver == "20261207_03"
    assert f'const ASSET_VERSION = "{asset_ver}";' in app_js
    assert "prisonbot-assets-v83" in sw_js

    scripts = re.findall(r'<script\s+src="([^"]+)"\s*></script>', index_html)
    expected_app = f"app.js?v={asset_ver}"
    assert expected_app in scripts
    app_idx = scripts.index(expected_app)

    expected_mod_srcs = [f"js/{name}?v={asset_ver}" for name in EXPECTED_MODULES]
    actual_after_app = scripts[app_idx + 1 : app_idx + 1 + len(expected_mod_srcs)]
    assert actual_after_app == expected_mod_srcs
    assert len(scripts) == len(set(scripts)), "Duplicate <script> tags found in index.html"


def test_phase2d_node_vm_sequential_load():
    js_paths = [
        (STATIC_DIR / "app.js").as_posix(),
        *((JS_MODULES_DIR / name).as_posix() for name in EXPECTED_MODULES),
    ]
    node_script = f"""
const fs = require('fs');
const vm = require('vm');
function makeEl(id) {{
  return {{
    id: id || '', style: {{}}, dataset: {{}}, className: '', textContent: '', innerHTML: '', value: '', checked: false, disabled: false,
    classList: {{ add: () => {{}}, remove: () => {{}}, toggle: () => {{}}, contains: () => false }},
    addEventListener: () => {{}}, removeEventListener: () => {{}},
    setAttribute: () => {{}}, getAttribute: () => null, removeAttribute: () => {{}},
    appendChild: () => {{}}, querySelector: () => null, querySelectorAll: () => [],
    closest: () => null, focus: () => {{}},
  }};
}}
const sandbox = {{
  console, Map, Set, Array, Object, Number, String, Boolean, JSON, Math, Promise, Date, RegExp, Error,
  parseInt, parseFloat, isNaN, isFinite, encodeURIComponent, decodeURIComponent,
  URL, URLSearchParams, Intl, AbortController,
  setTimeout: () => 0, clearTimeout: () => {{}}, setInterval: () => 0, clearInterval: () => {{}},
  requestAnimationFrame: (cb) => 0, cancelAnimationFrame: () => {{}},
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  sessionStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  navigator: {{ userAgent: 'node', serviceWorker: {{ register: async () => ({{}}) }} }},
  location: {{ search: '', pathname: '/', hostname: 'localhost', origin: 'http://localhost', href: 'http://localhost/' }},
  Telegram: {{ WebApp: {{ ready: () => {{}}, expand: () => {{}}, initData: '', initDataUnsafe: {{}} }} }},
  addEventListener: () => {{}}, removeEventListener: () => {{}},
  document: {{
    readyState: 'loading',
    body: makeEl('body'),
    documentElement: makeEl('html'),
    getElementById: (id) => makeEl(id),
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(tag),
    addEventListener: () => {{}},
  }},
  fetch: async () => ({{ ok: true, status: 200, json: async () => ({{}}), text: async () => '' }}),
  EventSource: function() {{ this.close = () => {{}}; }},
  ResizeObserver: function() {{ this.observe = () => {{}}; this.disconnect = () => {{}}; }},
  IntersectionObserver: function() {{ this.observe = () => {{}}; this.disconnect = () => {{}}; }},
}};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
for (const p of {json.dumps(js_paths)}) {{
  vm.runInContext(fs.readFileSync(p, 'utf8'), sandbox, {{ filename: p }});
}}
const required = [
  'applyStateData',
  'loadNotifications',
  'tickAllTimers',
  'renderAppVersionBadge',
  'renderBossData',
  'renderFriendsSummaryData',
  'renderWardrobe',
  'normalizeAssetRelPath',
  'getBossDisplayName',
  'initRaidsSection',
  'formatGreenMatchTimer',
  'isWardrobePreviewableReward',
];
for (const fn of required) {{
  if (typeof sandbox[fn] !== 'function') {{
    throw new Error('Missing global function: ' + fn);
  }}
}}
if (!sandbox.isWardrobePreviewableReward({{ kind: 'tattoo', tattooId: 1 }})) {{
  throw new Error('isWardrobePreviewableReward tattoo failed');
}}
if (sandbox.isWardrobePreviewableReward({{ kind: 'stashed_gear', id: 1 }})) {{
  throw new Error('isWardrobePreviewableReward stashed_gear must be false');
}}
console.log('PHASE2D_VM_OK');
"""
    proc = subprocess.run(["node"], input=node_script, capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, f"Node VM load failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "PHASE2D_VM_OK" in proc.stdout


def test_phase2d_web_app_serves_modules_and_proxy_headers():
    from web.app import create_app

    app = create_app()
    with TestClient(app) as client:
        res_root = client.get("/")
        assert res_root.status_code == 200
        assert "app.js?v=" in res_root.text
        for name in EXPECTED_MODULES:
            assert f"js/{name}?v=" in res_root.text

        res_proxy_root = client.get("/", headers={"X-Forwarded-Prefix": "/prison"})
        assert res_proxy_root.status_code == 200
        assert '"/prison/static/assets/' in res_proxy_root.text

        for url in ("/js/profile_routine.js", "/static/js/profile_routine.js"):
            r = client.get(url, headers={"X-Forwarded-Prefix": "/prison"})
            assert r.status_code == 200
            assert "no-cache" in r.headers.get("cache-control", "")
            assert "X-Forwarded-Prefix" in r.headers.get("vary", "")


def test_friends_audit_clickable_column_sort_js():
    """Проверяет кликабельную сортировку по колонкам (Сумм. урон, Ср. урон, Бои % конв, Неактивен) в friends.js."""
    import subprocess
    from pathlib import Path

    js_path = Path(__file__).resolve().parents[1] / "web" / "static" / "js" / "friends.js"
    js_text = js_path.read_text(encoding="utf-8")
    start_idx = js_text.index("let currentAuditSort =")
    end_idx = js_text.index("function updateAuditSelectionButtons(")
    snippet = js_text[start_idx:end_idx]

    script = f"""
const localStorage = {{ _m: {{}}, getItem(k) {{ return this._m[k] || null; }}, setItem(k, v) {{ this._m[k] = String(v); }} }};
const document = {{ querySelectorAll() {{ return []; }}, getElementById() {{ return null; }} }};
{snippet}
const sample = [
  {{ userId: 1, nickname: 'A', status: 'active', totalDamageToMyBosses: 1000, avgDamage: 200, conversionPct: 20, daysInactive: 2 }},
  {{ userId: 2, nickname: 'B', status: 'active', totalDamageToMyBosses: 9000, avgDamage: 900, conversionPct: 80, daysInactive: 10 }},
  {{ userId: 3, nickname: 'C', status: 'active', totalDamageToMyBosses: 500, avgDamage: 500, conversionPct: 50, daysInactive: 1 }},
];

toggleAuditColumnSort('total_damage');
let r1 = filterAndSortAuditFriends(sample, 'all', '', currentAuditSort, currentAuditSortDir);
if (r1.map(x => x.userId).join(',') !== '2,1,3') throw new Error('total_damage desc failed: ' + r1.map(x => x.userId));

toggleAuditColumnSort('total_damage');
let r2 = filterAndSortAuditFriends(sample, 'all', '', currentAuditSort, currentAuditSortDir);
if (r2.map(x => x.userId).join(',') !== '3,1,2') throw new Error('total_damage asc failed: ' + r2.map(x => x.userId));

toggleAuditColumnSort('avg_damage');
let r3 = filterAndSortAuditFriends(sample, 'all', '', currentAuditSort, currentAuditSortDir);
if (r3.map(x => x.userId).join(',') !== '2,3,1') throw new Error('avg_damage desc failed');

toggleAuditColumnSort('conversion');
let r4 = filterAndSortAuditFriends(sample, 'all', '', currentAuditSort, currentAuditSortDir);
if (r4.map(x => x.userId).join(',') !== '2,3,1') throw new Error('conversion desc failed');

toggleAuditColumnSort('inactive');
let r5 = filterAndSortAuditFriends(sample, 'all', '', currentAuditSort, currentAuditSortDir);
if (r5.map(x => x.userId).join(',') !== '2,1,3') throw new Error('inactive desc failed');

console.log('AUDIT_SORT_OK');
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, check=True)
    assert "AUDIT_SORT_OK" in res.stdout


def test_fitting_room_clothing_zone_zindex_shoes_under_pants():
    """Проверяет, что z-index зоны 7 (обувь) строго меньше зоны 5 (штаны) спереди и со спины."""
    src = Path("web/static/js/fitting_room.js").read_text(encoding="utf-8")
    assert "sortClothingZoneEntries(clothingBackZones)" in src
    assert "getClothingZoneZIndex" in src

    script = """
const fs = require("fs");
const code = fs.readFileSync("web/static/js/fitting_room.js", "utf-8");
const mOrder = code.match(/clothingZoneZIndex:\\s*\\{[^}]+\\}/);
if (!mOrder) throw new Error("clothingZoneZIndex not found");
const FITTING_CONFIG = eval("({" + mOrder[0] + "})");
function getClothingZoneZIndex(zone) {
  const k = Number(String(zone ?? "").replace(/\\D+/g, ""));
  return (FITTING_CONFIG.clothingZoneZIndex && FITTING_CONFIG.clothingZoneZIndex[k]) ?? 0;
}
function sortClothingZoneEntries(zonesMap) {
  return Object.entries(zonesMap || {}).sort(
    ([za], [zb]) => getClothingZoneZIndex(za) - getClothingZoneZIndex(zb)
  );
}
if (!(getClothingZoneZIndex(7) < getClothingZoneZIndex(5))) {
  throw new Error("Zone 7 (shoes) must be strictly below Zone 5 (pants)");
}
if (!(getClothingZoneZIndex(5) < getClothingZoneZIndex(4))) {
  throw new Error("Zone 5 (pants) must be strictly below Zone 4 (jacket)");
}
const sorted = sortClothingZoneEntries({ "1": "hat", "4": "jacket", "5": "pants", "7": "shoes" }).map(([k]) => k);
if (sorted.join(",") !== "7,5,4,1") {
  throw new Error("Unexpected sorted order: " + sorted.join(","));
}
console.log("ZINDEX_ORDER_OK");
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, check=True)
    assert "ZINDEX_ORDER_OK" in res.stdout


def test_fitting_room_resolves_new_boss_clothing_sets_without_legacy_collision():
    """Проверяет резолв Механика (Ява), Трёхочкового (Беня) и Этапированного (Кощей) по itemIds без подмены."""
    script = """
const fs = require("fs");
const code = fs.readFileSync("web/static/js/fitting_room.js", "utf-8");
const start = code.indexOf("function normalizeSetName(");
const end = code.indexOf("let fittingRenderToken = 0;");
if (start < 0 || end < 0) throw new Error("Helpers not found in fitting_room.js");
const helpers = code.slice(start, end);

// Имитация wardrobeData с коллизией 'Механик' (старый Кусто 286..290 vs новый Ява 606..608)
const wardrobeData = {
  sets: {
    regular: {
      tattoos: [],
      clothing: [
        {
          setName: 'Комплект "Механик"',
          sourceText: 'Можно получить за убийство "Кусто" в авторитетном режиме',
          parts: [
            { id: 286, zone: 1, imageUrl: 'assets/PrisonV3/Clotch/newClothMain/4/C/_Zone1.png', imageBackUrl: '' },
            { id: 287, zone: 4, imageUrl: 'assets/PrisonV3/Clotch/newClothMain/4/C/_Zone4.png', imageBackUrl: '' },
          ],
        },
        {
          setName: 'Комплект "Механик"',
          sourceText: 'Можно получить за убийство "Ява" в пацанском режиме',
          parts: [
            { id: 606, zone: 4, imageUrl: 'assets/PrisonV3/Clotch/avtoservis/C/avtoservis_zone4.png', imageBackUrl: 'assets/PrisonV3/Clotch/avtoservis/C/avtoservis_zone4_back.png' },
            { id: 607, zone: 5, imageUrl: 'assets/PrisonV3/Clotch/avtoservis/C/avtoservis_zone5.png', imageBackUrl: 'assets/PrisonV3/Clotch/avtoservis/C/avtoservis_zone5_back.png' },
            { id: 608, zone: 7, imageUrl: 'assets/PrisonV3/Clotch/avtoservis/C/avtoservis_zone7.png', imageBackUrl: 'assets/PrisonV3/Clotch/avtoservis/C/avtoservis_zone7_back.png' },
          ],
        },
        {
          setName: 'Комплект "Трёхочковый"',
          sourceText: 'Можно получить за убийство "Беня" в пацанском режиме',
          parts: [
            { id: 609, zone: 4, imageUrl: 'assets/PrisonV3/Clotch/turyaga_67/C/turyaga_67_zone4.png', imageBackUrl: 'assets/PrisonV3/Clotch/turyaga_67/C/turyaga_67_zone4_back.png' },
            { id: 610, zone: 5, imageUrl: 'assets/PrisonV3/Clotch/turyaga_67/C/turyaga_67_zone5.png', imageBackUrl: 'assets/PrisonV3/Clotch/turyaga_67/C/turyaga_67_zone5_back.png' },
            { id: 611, zone: 7, imageUrl: 'assets/PrisonV3/Clotch/turyaga_67/C/turyaga_67_zone7.png', imageBackUrl: 'assets/PrisonV3/Clotch/turyaga_67/C/turyaga_67_zone7_back.png' },
          ],
        },
        {
          setName: 'Комплект "Этапированный"',
          sourceText: 'Можно получить за убийство "Кощей" в пацанском режиме',
          parts: [
            { id: 612, zone: 4, imageUrl: 'assets/PrisonV3/Clotch/berdyansk_98/C/berdyansk_98_zone4.png', imageBackUrl: 'assets/PrisonV3/Clotch/berdyansk_98/C/berdyansk_98_zone4_back.png' },
            { id: 613, zone: 5, imageUrl: 'assets/PrisonV3/Clotch/berdyansk_98/C/berdyansk_98_zone5.png', imageBackUrl: 'assets/PrisonV3/Clotch/berdyansk_98/C/berdyansk_98_zone5_back.png' },
            { id: 614, zone: 7, imageUrl: 'assets/PrisonV3/Clotch/berdyansk_98/C/berdyansk_98_zone7.png', imageBackUrl: 'assets/PrisonV3/Clotch/berdyansk_98/C/berdyansk_98_zone7_back.png' },
          ],
        },
      ],
    },
  },
};
eval(helpers);

const mechParts = resolveLootClothingParts({ kind: 'clothing_set', name: 'Комплект "Механик"', modeItemIds: [606, 607, 608] }, { name: 'Ява' });
if (mechParts.length !== 3 || !mechParts[0].imageUrl.includes('avtoservis')) {
  throw new Error('Yava Mechanic collided with legacy Mechanic: ' + JSON.stringify(mechParts));
}
const trehParts = resolveLootClothingParts({ kind: 'clothing_set', name: 'Комплект "Трёхочковый"', modeItemIds: [609, 610, 611] }, { name: 'Беня' });
if (trehParts.length !== 3 || !trehParts.every(p => p.imageUrl.includes('turyaga_67') && p.imageBackUrl.includes('turyaga_67'))) {
  throw new Error('Trehochkovy resolve failed: ' + JSON.stringify(trehParts));
}
const etapParts = resolveLootClothingParts({ kind: 'clothing_set', name: 'Комплект "Этапированный"', modeItemIds: [612, 613, 614] }, { name: 'Кощей' });
if (etapParts.length !== 3 || !etapParts.every(p => p.imageUrl.includes('berdyansk_98') && p.imageBackUrl.includes('berdyansk_98'))) {
  throw new Error('Etapirovanny resolve failed: ' + JSON.stringify(etapParts));
}
console.log("NEW_SETS_RESOLVE_OK");
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, check=True)
    assert "NEW_SETS_RESOLVE_OK" in res.stdout


def test_resolve_player_avatar_url_blocks_relative_404_and_caches_failures(tmp_path):
    """Проверяет нормализацию URL аватарок, блокировку голых <id>.png и prison/avatars/..., кэш битых URL и loading='lazy'."""
    import shutil
    import subprocess
    from pathlib import Path

    node_bin = shutil.which("node")
    assert node_bin, "Node.js is required"

    friends_js = Path("web/static/js/friends.js").read_text(encoding="utf-8")
    raids_js = Path("web/static/js/raids.js").read_text(encoding="utf-8")
    assert 'loading="lazy"' in friends_js
    assert 'decoding="async"' in friends_js
    assert "resolvePlayerAvatarUrl" in friends_js
    assert "handlePlayerAvatarError" in friends_js
    assert "resolvePlayerAvatarUrl" in raids_js
    assert "handlePlayerAvatarError" in raids_js

    probe_code = r'''
const fs = require("fs");
const vm = require("vm");

const appCode = fs.readFileSync("web/static/app.js", "utf8").replace(/\r\n?/g, "\n");
const startIdx = appCode.indexOf("const _failedAvatarUrls = new Set();");
const endIdx = appCode.indexOf("function gameIcon(");
if (startIdx === -1 || endIdx === -1 || endIdx <= startIdx) {
  throw new Error("Avatar helpers block not found in app.js");
}
const snippets = appCode.slice(startIdx, endIdx);

const sandbox = {
  Set,
  encodeURIComponent,
  resolveAppAssetUrl: (u) => (u.startsWith("/") ? u : "/" + u),
};

vm.runInNewContext(snippets, sandbox);

for (const bad of ["", null, undefined, "8668683578.png", "9000000000521527_1796665945511.png", "prison/avatars/866010160.png", "avatars/123.png"]) {
  const out = sandbox.resolvePlayerAvatarUrl(bad);
  if (out !== "") throw new Error("Expected empty fallback for " + JSON.stringify(bad) + ", got: " + out);
}

const okHttps = sandbox.resolvePlayerAvatarUrl("https://cdn.example.com/avatar.png");
if (okHttps !== "https://cdn.example.com/avatar.png") throw new Error("Unexpected https url: " + okHttps);

const okProxy = sandbox.resolvePlayerAvatarUrl("/api/v1/assets/proxy?path=avatars/1.png");
if (okProxy !== "/api/v1/assets/proxy?path=avatars/1.png") throw new Error("Unexpected proxy url: " + okProxy);

const fakeImg = {
  dataset: { avatarSrc: okHttps },
  src: okHttps,
  style: {},
  onerror: () => {},
  getAttribute: () => okHttps,
  nextElementSibling: null,
};
sandbox.handlePlayerAvatarError(fakeImg, okHttps, "И");
if (!fakeImg.src.startsWith("data:image/svg+xml")) throw new Error("Expected svg fallback after error");
if (fakeImg.onerror !== null) throw new Error("Expected onerror cleared");
if (sandbox.resolvePlayerAvatarUrl(okHttps) !== "") throw new Error("Expected failed url cached and suppressed");
'''
    probe_file = tmp_path / "avatar_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"Avatar probe failed: {proc.stderr}\n{proc.stdout}"


def test_boss_menu_presets_renders_full_list_after_gastroler_and_combo_mode(tmp_path):
    """Проверяет, что renderBossMenuList не обрывается после #4 Гастролёр и рендерит выбор режима комбо."""
    import shutil
    import subprocess
    from pathlib import Path

    node_bin = shutil.which("node")
    assert node_bin

    html = Path("web/static/index.html").read_text(encoding="utf-8")
    css = Path("web/static/styles.css").read_text(encoding="utf-8")
    assert 'data-bcat="queued"' in html
    assert 'id="btn-toggle-strategy-expand"' in html
    assert ".boss-category-tabs" in css and "flex-shrink: 0" in css

    probe_code = r'''
const fs = require("fs");
const vm = require("vm");

const code = fs.readFileSync("web/static/js/boss_menu_presets.js", "utf8").replace(/\r\n?/g, "\n");

function makeEl(id) {
  return {
    id,
    innerHTML: "",
    textContent: "",
    style: {},
    classList: { add: () => {}, remove: () => {}, toggle: () => false, contains: () => false },
    addEventListener: () => {},
    querySelector: () => null,
    querySelectorAll: () => [],
    appendChild: function(child) { this._children.push(child); },
    _children: [],
  };
}

const dom = {
  "boss-menu-list": makeEl("boss-menu-list"),
  "boss-modal-strategy-chain": makeEl("boss-modal-strategy-chain"),
  "boss-modal-strategy-title": makeEl("boss-modal-strategy-title"),
  "boss-menu-header-badge": makeEl("boss-menu-header-badge"),
  "boss-cat-queued-count": makeEl("boss-cat-queued-count"),
};

const sandbox = {
  document: {
    getElementById: (id) => dom[id] || null,
    querySelectorAll: () => [],
    querySelector: () => null,
    createElement: (tag) => ({
      tagName: tag.toUpperCase(),
      className: "",
      dataset: {},
      style: {},
      innerHTML: "",
      classList: { add: () => {}, remove: () => {} },
      querySelector: () => ({ addEventListener: () => {}, value: "" }),
      querySelectorAll: () => [],
      addEventListener: () => {},
    }),
  },
  window: {},
  Map,
  Set,
  ASSET_VERSION: "20261207_03",
  escapeHtml: (s) => String(s ?? ""),
  formatNum: (n) => String(n ?? 0),
  resolveAppAssetUrl: (u) => u,
  renderUiIcon: () => "",
  botConfig: { boss_targets: [{ bossId: 5, mode: "pacansky", combo_mode: "blotnoy", limit: 7, enabled: true }] },
  console,
};

sandbox.__testBosses = [
  { id: 4, name: "Гастролёр", categoryId: 1, sortOrder: 3, modes: { pacansky: { hp: 1000 } } },
  { id: 5, name: "Шайба", categoryId: 1, sortOrder: 4, dailyLimit: 7, modes: { pacansky: { hp: 5000 } }, auto_combo_badge: { enabled: true, quota: 3, done: 0, reserved: 3 } },
  { id: 6, name: "Бурят", categoryId: 1, sortOrder: 5, modes: { pacansky: { hp: 9000 } } },
  { id: 60, name: "Кощей", categoryId: 4, sortOrder: 59, modes: { pacansky: { hp: 50000 } } },
];
sandbox.__testTargets = [{ bossId: 5, mode: "pacansky", limit: 7, enabled: true }];
vm.runInNewContext(
  code + "\nbossCatalog = __testBosses; bossTargetsWorkingCopy = __testTargets; renderBossMenuList();",
  sandbox
);

const renderedIds = dom["boss-menu-list"]._children.map((c) => Number(c.dataset.bossId));
if (renderedIds.length !== 4 || !renderedIds.includes(5) || !renderedIds.includes(60)) {
  throw new Error("Expected all 4 bosses rendered after Gastroler, got: " + JSON.stringify(renderedIds));
}
const shaybaHtml = dom["boss-menu-list"]._children[1].innerHTML;
if (shaybaHtml.includes("boss-combo-mode-select")) {
  throw new Error("Old broken boss-combo-mode-select must be removed");
}
if (!shaybaHtml.includes("auto-combo-reserve-badge") || !shaybaHtml.includes("Авто-комбо: бронь 3 из 7")) {
  throw new Error("Expected auto-combo-reserve-badge for Shayba");
}
'''
    probe_file = tmp_path / "boss_menu_probe.js"
    probe_file.write_text(probe_code, encoding="utf-8")
    proc = subprocess.run([node_bin, str(probe_file)], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"Boss menu probe failed: {proc.stderr}\n{proc.stdout}"


@pytest.mark.asyncio
async def test_boss_catalog_per_account_ttl_cache_and_isolation(monkeypatch):
    """Повторный GET /api/v1/bosses/catalog для того же аккаунта берется из кэша, для другого аккаунта изолирован."""
    from types import SimpleNamespace
    from web.deps import _flight_cache
    from web.routers import bosses as bosses_router
    from web.routers import profile as profile_router

    calls = {1: 0, 2: 0}

    def make_rt(acc_id: int):
        async def fake_all_bosses():
            calls[acc_id] += 1
            return [{"id": 5, "name": f"Шайба_{acc_id}", "categoryId": 1, "modes": {"pacansky": {"hp": 100}}}]

        return SimpleNamespace(
            boss_api=SimpleNamespace(
                get_all_bosses=fake_all_bosses,
                get_bootstrap=AsyncMock(return_value={"playerStats": {"keys": {}, "wins": {}, "dailyWins": {}}}),
            ),
            prison_api=None,
            player_api=None,
        )

    _flight_cache.invalidate("boss_catalog_full:1", "boss_catalog_full:2")
    monkeypatch.setattr(profile_router, "get_runtime", make_rt)

    r1_a = await bosses_router.get_bosses_catalog(account_id=1)
    r1_b = await bosses_router.get_bosses_catalog(account_id=1)
    r2_a = await bosses_router.get_bosses_catalog(account_id=2)

    assert calls[1] == 1
    assert calls[2] == 1
    assert r1_a["bosses"][0]["name"] == "Шайба_1"
    assert r1_b["bosses"][0]["name"] == "Шайба_1"
    assert r2_a["bosses"][0]["name"] == "Шайба_2"

    _flight_cache.invalidate("boss_catalog_full:1")
    await bosses_router.get_bosses_catalog(account_id=1)
    assert calls[1] == 2


