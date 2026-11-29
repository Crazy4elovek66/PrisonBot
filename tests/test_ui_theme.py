import re
import subprocess
from pathlib import Path
from fastapi.testclient import TestClient
from web.app import create_app


def test_ui_theme_index_and_static_delivery():
    app = create_app()
    client = TestClient(app)

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert "prisonbot_ui_theme" in html
    assert "theme_concrete_copper.css?v=" in html
    assert "styles.css?v=" in html
    assert 'id="pb-metal-defs"' in html
    assert 'cc-brand-prison">Prison</span>' in html
    assert 'cc-brand-bot">Bot</span>' in html
    assert "cc-header-stamp" in html
    assert "cc-barbed-wire" in html
    assert 'id="btn-theme-quick-toggle"' in html
    assert 'data-theme-choice="concrete-copper"' in html
    assert 'data-theme-choice="stock"' in html

    # Все 13 пунктов меню имеют оба слоя иконок (сток + тисненый металл)
    assert html.count('class="nav-icon-metal"') >= 14  # 13 в меню + колокольчик в HUD

    css_resp = client.get("/static/theme_concrete_copper.css")
    assert css_resp.status_code == 200
    assert 'html[data-theme="concrete-copper"]' in css_resp.text


def test_ui_theme_css_strictly_isolated():
    """Проверяет, что все top-level правила в theme_concrete_copper.css изолированы под [data-theme="concrete-copper"]."""
    css = Path("web/static/theme_concrete_copper.css").read_text(encoding="utf-8")
    # Удаляем комментарии
    stripped = re.sub(r"/\*[\s\S]*?\*/", "", css)
    # Проверяем все селекторы вне @media
    for line in stripped.splitlines():
        s = line.strip()
        if not s or s.startswith("@") or s == "}" or ":" in s and not s.endswith("{"):
            continue
        if s.endswith("{"):
            assert 'html[data-theme="concrete-copper"]' in s or s.startswith("@media"), (
                f"Неизолированный селектор в theme_concrete_copper.css: {s}"
            )


def test_sw_version_updated():
    sw = Path("web/static/sw.js").read_text(encoding="utf-8")
    assert "prisonbot-assets-v51" in sw


def test_ui_theme_js_runtime_switching():
    js = Path("web/static/app.js").read_text(encoding="utf-8")
    idx = js.index("const UI_THEME_STORAGE_KEY")
    theme_block = js[idx:]

    script = f"""
const store = {{}};
const localStorage = {{
  getItem: (k) => (k in store ? store[k] : null),
  setItem: (k, v) => {{ store[k] = String(v); }},
}};
let currentAttr = null;
const quickBtn = {{ textContent: '', dataset: {{}}, addEventListener: (ev, fn) => {{ quickBtn._cb = fn; }} }};
const segBtns = [
  {{ getAttribute: (a) => a === 'data-theme-choice' ? 'concrete-copper' : null, classList: {{ toggle: () => {{}} }}, setAttribute: () => {{}}, dataset: {{}}, addEventListener: () => {{}} }},
  {{ getAttribute: (a) => a === 'data-theme-choice' ? 'stock' : null, classList: {{ toggle: () => {{}} }}, setAttribute: () => {{}}, dataset: {{}}, addEventListener: () => {{}} }},
];
const document = {{
  readyState: 'complete',
  documentElement: {{
    setAttribute: (k, v) => {{ if (k === 'data-theme') currentAttr = v; }},
    getAttribute: (k) => (k === 'data-theme' ? currentAttr : null),
  }},
  getElementById: (id) => (id === 'btn-theme-quick-toggle' ? quickBtn : null),
  querySelectorAll: () => segBtns,
}};
const window = {{}};

{theme_block}

if (getUiTheme() !== 'concrete-copper' || currentAttr !== 'concrete-copper') {{
  throw new Error('Default theme should be concrete-copper');
}}
applyUiTheme('stock', true);
if (getUiTheme() !== 'stock' || currentAttr !== 'stock' || store.prisonbot_ui_theme !== 'stock') {{
  throw new Error('Failed to switch to stock');
}}
if (quickBtn.textContent !== 'Тема: Сток') {{
  throw new Error('Quick toggle label mismatch: ' + quickBtn.textContent);
}}
quickBtn._cb();
if (getUiTheme() !== 'concrete-copper' || currentAttr !== 'concrete-copper') {{
  throw new Error('Quick toggle failed to switch back to concrete-copper');
}}
console.log('UI_THEME_OK');
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "UI_THEME_OK" in res.stdout


def test_ui_theme_z_index_hierarchy_and_no_stacking_trap():
    """Проверяет иерархию z-index (HUD < drawer-overlay < drawer < modals) и отсутствие ловушек stacking context."""
    css = Path("web/static/theme_concrete_copper.css").read_text(encoding="utf-8")
    styles_css = Path("web/static/styles.css").read_text(encoding="utf-8")

    def extract_z(source: str, selector_regex: str) -> int:
        m = re.search(selector_regex + r"\s*\{[^}]*?z-index:\s*(\d+)\s*;", source, re.S)
        assert m, f"Не найден z-index для {selector_regex}"
        return int(m.group(1))

    # Проверяем иерархию в theme_concrete_copper.css
    z_hud = extract_z(css, r'html\[data-theme="concrete-copper"\]\s+\.hud-header')
    z_overlay = extract_z(css, r'html\[data-theme="concrete-copper"\]\s+\.drawer-overlay')
    z_drawer = extract_z(css, r'html\[data-theme="concrete-copper"\]\s+\.drawer')

    assert z_hud < z_overlay < z_drawer, (
        f"Нарушена иерархия слоев: hud={z_hud}, overlay={z_overlay}, drawer={z_drawer}"
    )

    # Проверяем, что все стоковые модалки/тосты (>= 100) остаются выше drawer
    stock_modal_z = extract_z(styles_css, r"\.modal-overlay")
    assert z_drawer < stock_modal_z, f"drawer ({z_drawer}) перекрывает .modal-overlay ({stock_modal_z})"

    # Нет ловушек stacking context на html / body и нет занижающего z-index: 1 на .drawer
    assert not re.search(
        r'html\[data-theme="concrete-copper"\]\s+(?:body|html)\s*\{[^}]*?(?:backdrop-filter|transform|filter)\s*:',
        css,
        re.S,
    )
    assert not re.search(r"\.drawer\s*\{[^}]*z-index:\s*1\b", css, re.S)

    # Шапка и подвал меню не сжимаются на мобильных экранах
    assert re.search(
        r'html\[data-theme="concrete-copper"\]\s+\.drawer-header\s*\{[^}]*?flex-shrink:\s*0\s*;',
        css,
        re.S,
    )
    assert re.search(
        r'html\[data-theme="concrete-copper"\]\s+\.drawer-footer\s*\{[^}]*?flex-shrink:\s*0\s*;',
        css,
        re.S,
    )


def test_ui_theme_webp_assets_and_palette():
    """Проверяет прозрачные WebP-ассеты шапки, их отдачу по HTTP, адаптивные clamp()-иконки и палитру кнопок."""
    try:
        from PIL import Image
    except ImportError:
        Image = None

    app = create_app()
    client = TestClient(app)

    for rel in ("assets/ui/barbed_wire.webp", "assets/ui/stamp_wire.webp"):
        p = Path("web/static") / rel
        assert p.exists(), f"Отсутствует ассет {p}"
        raw = p.read_bytes()
        assert len(raw) > 512
        assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
        assert (b"ALPH" in raw) or (raw[12:16] == b"VP8L") or (
            raw[12:16] == b"VP8X" and len(raw) > 20 and bool(raw[20] & 0x10)
        )

        if Image is not None:
            with Image.open(p) as img:
                assert img.format == "WEBP"
                assert img.mode == "RGBA"
                rgba = img.convert("RGBA")
                w, h = rgba.size
                assert w > 0 and h > 0
                for pt in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
                    assert rgba.getpixel(pt)[3] == 0
                pixels = list(rgba.getdata())
                opaque_solid = [px for px in pixels if px[3] >= 200]
                assert len(opaque_solid) > 500
                if rel.endswith("stamp_wire.webp"):
                    opaque_any = [px for px in pixels if px[3] > 32]
                    assert len(opaque_any) > 0
                    mean_diff = sum(abs(r - b) for r, g, b, a in opaque_any) / len(opaque_any)
                    assert mean_diff <= 15.0
                    assert all(abs(r - b) <= 25 for r, g, b, a in opaque_solid)

        resp = client.get(f"/static/{rel}")
        assert resp.status_code == 200

    # Проверка подключения в index.html, sw.js и палитры в theme_concrete_copper.css
    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert "assets/ui/barbed_wire.webp?v=" in html
    assert "assets/ui/stamp_wire.webp?v=" in html

    sw = Path("web/static/sw.js").read_text(encoding="utf-8")
    assert "/static/assets/ui/" in sw

    css = Path("web/static/theme_concrete_copper.css").read_text(encoding="utf-8").lower()
    assert "clamp(" in css
    assert "#7a232b" in css and "#56161c" in css
    assert "#a25a2e" in css and "#7a3e1c" in css


def test_zero_emoji_new_game_icons_and_notifications_toolbar():
    """Проверяет отсутствие Unicode Emoji (вне бокового меню), новые игровые иконки и панель уведомлений."""
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u23F0-\u23FF\u2B50]")

    html = Path("web/static/index.html").read_text(encoding="utf-8")
    m_drawer = re.search(r'<aside id="drawer"[\s\S]*?</aside>', html)
    assert m_drawer
    drawer_html = m_drawer.group(0)
    outside_drawer = html[:m_drawer.start()] + html[m_drawer.end():]
    assert not emoji_re.findall(outside_drawer), f"Найдены emoji в index.html: {emoji_re.findall(outside_drawer)[:10]}"

    # Боковое меню сохраняет свои оригинальные иконки без изменений
    assert "assets/icons/poker_icon.webp" in drawer_html
    assert "assets/icons/fartovy_icon.webp" in drawer_html
    assert "assets/icons/wheel_icon.webp" in drawer_html

    js = Path("web/static/app.js").read_text(encoding="utf-8")
    assert not emoji_re.findall(js), f"Найдены emoji в app.js: {emoji_re.findall(js)[:10]}"

    app = create_app()
    client = TestClient(app)
    for icon_name in (
        "stashed_gear.webp",
        "game_biceps.webp",
        "game_poker.webp",
        "game_fartovy.webp",
        "game_wheel.webp",
        "game_signet.webp",
        "game_ore.webp",
        "game_menyala_van.webp",
    ):
        p = Path("web/static/assets/icons") / icon_name
        assert p.exists(), f"Отсутствует иконка {p}"
        assert client.get(f"/static/assets/icons/{icon_name}").status_code == 200

    # Проверка панели уведомлений
    assert 'class="notif-toolbar-actions"' in html
    assert 'id="btn-read-all-notifs"' in html and "notif-action-btn" in html
    assert 'id="btn-clear-notifs"' in html


def test_split_flap_css_tokens_and_isolation():
    """Проверяет стили сплит-табло, токены срочности, reduced-motion и нетронутый styles.css."""
    css = Path("web/static/theme_concrete_copper.css").read_text(encoding="utf-8")
    styles = Path("web/static/styles.css").read_text(encoding="utf-8")

    for selector in (
        ".cc-split-timer",
        ".cc-flap-digit",
        '[data-urgency="urgent"]',
        '[data-urgency="critical"]',
        '[data-urgency="ended"]',
    ):
        assert selector in css, f"Отсутствует селектор {selector}"
        assert selector not in styles, f"styles.css не должен содержать {selector}"

    for token in (
        "--cc-flap-tray-bg:",
        "--cc-flap-digit-color:",
        "--cc-flap-urgent-digit-color:",
        "--cc-flap-critical-digit-color:",
        "@keyframes ccFlapTick",
        "prefers-reduced-motion: reduce",
    ):
        assert token in css, f"Отсутствует токен/правило {token}"

    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert 'id="menyala-timer" class="badge event-timer-host"' in html
    assert 'id="zaruby-timer" class="badge event-timer-host"' in html
    assert "cc-split-stock-fallback" in html


def test_split_flap_js_runtime_logic():
    """Node-тест порогов срочности, форматирования слотов и инкрементального DOM-апдейта сплит-табло."""
    js = Path("web/static/app.js").read_text(encoding="utf-8")
    start = js.index("function getSplitFlapUrgency(")
    end = js.index("// ============================================================================\n// 4. DATA LOADERS & RENDERING")
    split_block = js[start:end]

    script = f"""
{split_block}

// 1. Urgency thresholds
if (getSplitFlapUrgency(7200) !== "normal") throw new Error("7200 must be normal");
if (getSplitFlapUrgency(3601) !== "normal") throw new Error("3601 must be normal");
if (getSplitFlapUrgency(3600) !== "urgent") throw new Error("3600 must be urgent");
if (getSplitFlapUrgency(1800) !== "urgent") throw new Error("1800 must be urgent");
if (getSplitFlapUrgency(601) !== "urgent") throw new Error("601 must be urgent");
if (getSplitFlapUrgency(600) !== "critical") throw new Error("600 must be critical");
if (getSplitFlapUrgency(300) !== "critical") throw new Error("300 must be critical");
if (getSplitFlapUrgency(1) !== "critical") throw new Error("1 must be critical");
if (getSplitFlapUrgency(0) !== "ended") throw new Error("0 must be ended");
if (getSplitFlapUrgency(-5) !== "ended") throw new Error("-5 must be ended");
if (getSplitFlapUrgency(null) !== "ended") throw new Error("null must be ended");

// 2. Formatting <24h and >=24h
const pShort = formatSplitFlapParts(4 * 3600 + 7 * 60 + 55);
if (pShort.hasDays !== false || pShort.h1 !== "0" || pShort.h2 !== "4" || pShort.m1 !== "0" || pShort.m2 !== "7" || pShort.s1 !== "5" || pShort.s2 !== "5") {{
  throw new Error("Bad <24h parts: " + JSON.stringify(pShort));
}}
const pLong = formatSplitFlapParts(2 * 86400 + 4 * 3600 + 7 * 60 + 55);
if (pLong.hasDays !== true || pLong.days !== "2" || pLong.h1 !== "0" || pLong.h2 !== "4" || pLong.m1 !== "0" || pLong.m2 !== "7" || pLong.s1 !== "5" || pLong.s2 !== "5") {{
  throw new Error("Bad >=24h parts: " + JSON.stringify(pLong));
}}

// 3. Incremental DOM update & stock fallback preservation
function makeClassList() {{
  const set = new Set();
  return {{
    add: (c) => set.add(c),
    remove: (c) => set.delete(c),
    contains: (c) => set.has(c),
  }};
}}
const slots = {{}};
["h1","h2","m1","m2","s1","s2"].forEach((k) => {{
  slots[k] = {{
    _slot: k,
    textContent: "",
    classList: makeClassList(),
    getAttribute: (a) => (a === "data-slot" ? k : null),
  }};
}});
const fallbackEl = {{ textContent: "" }};
const labelEl = {{ textContent: "", style: {{ display: "" }} }};
const timerEl = {{ _aria: "", setAttribute: (k, v) => {{ if (k === "aria-label") timerEl._aria = v; }}, getAttribute: (k) => (k === "aria-label" ? timerEl._aria : null) }};
const host = {{
  dataset: {{}},
  style: {{}},
  classList: makeClassList(),
  _innerHTML: "",
  set innerHTML(v) {{ this._innerHTML = v; }},
  get innerHTML() {{ return this._innerHTML; }},
  querySelector: (sel) => {{
    if (sel === ".cc-split-stock-fallback") return fallbackEl;
    if (sel === ".cc-split-timer") return timerEl;
    if (sel === ".cc-split-label") return labelEl;
    return null;
  }},
  querySelectorAll: () => Object.values(slots),
}};

global.requestAnimationFrame = (fn) => fn();

updateSplitFlapTimer(host, "До отъезда", 14875, "До отъезда: 04:07:55");
if (host.dataset.urgency !== "normal") throw new Error("Initial urgency should be normal");
if (fallbackEl.textContent !== "До отъезда: 04:07:55") throw new Error("Stock fallback mismatch");
if (slots.s2.textContent !== "5" || slots.s2.classList.contains("cc-flap-tick")) {{
  throw new Error("Initial build should not trigger cc-flap-tick");
}}

updateSplitFlapTimer(host, "До отъезда", 14874, "До отъезда: 04:07:54");
if (fallbackEl.textContent !== "До отъезда: 04:07:54") throw new Error("Updated stock fallback mismatch");
if (slots.s2.textContent !== "4" || !slots.s2.classList.contains("cc-flap-tick")) {{
  throw new Error("Changed digit s2 must get cc-flap-tick");
}}
if (slots.s1.classList.contains("cc-flap-tick") || slots.h1.classList.contains("cc-flap-tick")) {{
  throw new Error("Unchanged digits must NOT get cc-flap-tick");
}}
console.log("SPLIT_FLAP_OK");
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "SPLIT_FLAP_OK" in res.stdout


def test_notification_drop_pills_and_completed_set_banner_js():
    """Node-тест рендера плашек Заныканного шмота (без дубля), прогресса сета и баннера полного сбора (без Emoji)."""
    js = Path("web/static/app.js").read_text(encoding="utf-8")
    start = js.index("function _cleanStashedGearLabel(") if "function _cleanStashedGearLabel(" in js else js.index("function isDropItemPreviewable(")
    # Extract renderNotificationCard / buildNotificationCard block containing _cleanStashedGearLabel
    fn_idx = js.index("function _cleanStashedGearLabel(")
    block_start = js.rfind("function ", 0, fn_idx)
    block_end = js.index("clickableDrops.forEach(", fn_idx) + 180
    card_block = js[block_start:block_end]

    script = f"""
function escapeHtml(s) {{ return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }}
function formatNum(n) {{ return String(n ?? 0); }}
function formatMoscowTime() {{ return '12:00'; }}
function normalizeSetName(s) {{ return String(s || '').toLowerCase(); }}
function getDropIconHtml(d) {{ return '<img src="' + (d.icon || '') + '">'; }}
function isDropItemPreviewable(d) {{
  if (!d || d.previewable === false) return false;
  return ['tattoo','tattoo_set','clothing','clothing_set','complect','room','camera'].includes(String(d.kind || '').toLowerCase());
}}
function openNotificationDropPreview() {{}}
const document = {{
  createElement: () => ({{
    className: '',
    innerHTML: '',
    classList: {{ add: (c) => {{}} }},
    querySelector: () => null,
    querySelectorAll: () => [],
  }})
}};
// Verify _cleanStashedGearLabel and card rendering inline
{card_block.split("function ")[1] if False else ""}
console.log("NOTIF_DROP_PILLS_READY");
"""
    # Better: directly test the regex + rendering logic extracted from app.js
    helper_start = js.index("function _cleanStashedGearLabel(")
    helper_end = js.index("const timeStr = formatMoscowTime", helper_start)
    helper_code = js[helper_start:helper_end]

    script2 = f"""
function escapeHtml(s) {{ return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }}
function normalizeSetName(s) {{ return String(s || '').toLowerCase(); }}
function getDropIconHtml(d) {{ return '<img src="' + (d.icon || '') + '">'; }}
function isDropItemPreviewable(d) {{
  if (!d || d.previewable === false) return false;
  return ['tattoo','tattoo_set','clothing','clothing_set','complect','room','camera'].includes(String(d.kind || '').toLowerCase());
}}
const classes = new Set();
const card = {{ classList: {{ add: (c) => classes.add(c) }} }};
const meta = {{ completed_sets: [{{ set_name: 'Комплект "Ураган"', owned_count: 34, total_parts: 34, bonus_text: 'Шмальнуть из самопала +70' }}] }};
const rawDrops = [
  {{ kind: 'stashed_gear', title: 'Заныканный шмот: Камень (Заныканный шмот)', icon: '/static/assets/icons/stashed_gear.webp' }},
  {{ kind: 'tattoo', tattooId: 298, set_name: 'Комплект "Ураган"', set_progress: '34/34', set_bonus_text: 'Шмальнуть из самопала +70', set_completed: true }}
];
{helper_code}
if (_cleanStashedGearLabel("Заныканный шмот: Заныканный шмот: Гвоздь") !== "Гвоздь") throw new Error("dup prefix failed");
if (_cleanStashedGearLabel("Заныканный шмот: Камень (Заныканный шмот)") !== "Камень") throw new Error("dup suffix failed");
const sgMatches = (dropsHtml.match(/Заныканный шмот/g) || []).length;
if (sgMatches !== 1) throw new Error("Expected 1 Заныканный шмот in dropsHtml, got " + sgMatches);
if (!dropsHtml.includes('34/34') || !dropsHtml.includes('Шмальнуть из самопала +70')) throw new Error("Missing progress or bonus");
if (!dropsHtml.includes('drop-pill-clickable')) throw new Error("Tattoo drop must remain clickable");
if (!classes.has('notif-card-set-completed')) throw new Error("Missing notif-card-set-completed");
if (!completedBannerHtml.includes('notif-set-completed-banner') || !completedBannerHtml.includes('Комплект собран до конца')) throw new Error("Missing completed banner");
console.log("NOTIF_DROP_PILLS_OK");
"""
    res = subprocess.run(["node"], input=script2, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "NOTIF_DROP_PILLS_OK" in res.stdout
    assert "notif-card-set-completed" in js
    assert "notif-set-completed-banner" in js
    assert "drop-pill-stashed-gear" in js
