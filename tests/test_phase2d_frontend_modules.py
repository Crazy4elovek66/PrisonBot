"""Phase 2D verification tests: modular frontend architecture, VM load, and proxy caching."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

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
    assert asset_ver == "20261203_02"
    assert f'const ASSET_VERSION = "{asset_ver}";' in app_js
    assert "prisonbot-assets-v66" in sw_js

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
