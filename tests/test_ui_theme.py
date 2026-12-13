import re
import subprocess
from pathlib import Path
from fastapi.testclient import TestClient
from web.app import create_app
from tests._frontend_helpers import read_all_frontend_js


def test_ui_theme_index_and_static_delivery():
    app = create_app()
    client = TestClient(app)

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert 'data-theme", "concrete-copper"' in html
    assert "prisonbot_ui_theme" not in html
    assert "theme_concrete_copper.css?v=" in html
    assert "styles.css?v=" in html
    assert 'id="pb-metal-defs"' in html
    assert 'cc-brand-prison">Общак</span>' in html
    assert 'cc-brand-bot">Бот</span>' in html
    assert "cc-header-stamp" in html
    assert "cc-barbed-wire" in html
    assert 'id="btn-theme-quick-toggle"' not in html
    assert 'data-theme-choice="stock"' not in html
    assert 'id="ui-update-banner"' in html
    assert 'id="settings-sleep-section"' in html
    assert 'id="hud-status-badge"' in html and 'role="button"' in html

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
    assert "prisonbot-assets-v83" in sw
    assert "SKIP_WAITING" in sw


def test_seamless_telegram_chrome_and_scrollbar():
    index_html = Path("web/static/index.html").read_text(encoding="utf-8")
    app_js = Path("web/static/app.js").read_text(encoding="utf-8")
    theme_css = Path("web/static/theme_concrete_copper.css").read_text(encoding="utf-8")
    styles_css = Path("web/static/styles.css").read_text(encoding="utf-8")

    assert '<meta name="theme-color" content="#0e0e0f">' in index_html
    assert "viewport-fit=cover" in index_html
    for token in ("setHeaderColor", "setBackgroundColor", "setBottomBarColor", "disableVerticalSwipes"):
        assert token in index_html
        assert token in app_js
    assert "isMobileTelegramPlatform" in index_html
    assert "isMobileTelegramPlatform" in app_js
    assert "themeChanged" in app_js
    assert "viewportChanged" in app_js
    assert "syncTelegramViewport" in app_js
    assert "scrollbar-width: thin" in theme_css
    assert "overflow-x: clip;" in theme_css
    assert "overflow-x: clip;" in styles_css
    assert "overscroll-behavior-y: none" not in theme_css
    assert "overscroll-behavior-y: none" not in styles_css
    assert "white-space: normal;" in styles_css
    assert "white-space: normal;" in theme_css
    assert "max-width: 100%;" in styles_css
    assert "max-width: 100%;" in theme_css
    assert "flex-shrink: 0;" in styles_css
    assert "flex-shrink: 0;" in theme_css


def test_ui_theme_js_runtime_switching():
    js = read_all_frontend_js()
    assert "UI_THEME_STORAGE_KEY" not in js
    games_ui_js = Path("web/static/js/games_ui.js").read_text(encoding="utf-8")
    idx = games_ui_js.index("function initConcreteCopperUi()")
    theme_block = games_ui_js[idx:]

    script = f"""
let currentAttr = null;
const document = {{
  readyState: 'complete',
  documentElement: {{
    setAttribute: (k, v) => {{ if (k === 'data-theme') currentAttr = v; }},
    getAttribute: (k) => (k === 'data-theme' ? currentAttr : null),
  }},
  getElementById: () => null,
}};
const window = {{}};

{theme_block}

if (currentAttr !== 'concrete-copper') {{
  throw new Error('Default theme must always be concrete-copper');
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

    js = read_all_frontend_js()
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
    split_block = js[start:]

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
    js = read_all_frontend_js()
    start = js.index("function _cleanStashedGearLabel(") if "function _cleanStashedGearLabel(" in js else js.index("function isDropItemPreviewable(")
    # Extract renderNotificationCard / buildNotificationCard block containing _cleanStashedGearLabel
    fn_idx = js.index("function _cleanStashedGearLabel(")
    block_start = js.rfind("function ", 0, fn_idx)
    block_end = js.index("clickableDrops.forEach(", fn_idx) + 180
    card_block = js[block_start:block_end]

    script = f"""
function escapeHtml(s) {{ return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }}
function gameIcon(k, a, c) {{ return '<img src="/static/assets/icons/' + k + '.webp" class="' + (c || '') + '" alt="' + (a || '') + '">'; }}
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
function gameIcon(k, a, c) {{ return '<img src="/static/assets/icons/' + k + '.webp" class="' + (c || '') + '" alt="' + (a || '') + '">'; }}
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


def test_html_no_empty_buttons_valid_svgs_and_assets():
    """Статический аудит index.html и app.js: нет пустых кнопок, битых SVG, битых путей ассетов и Emoji."""
    html = Path("web/static/index.html").read_text(encoding="utf-8")
    js = read_all_frontend_js()

    # 1. Все <button> в index.html непустые
    for m in re.finditer(r"<button([^>]*)>(.*?)</button>", html, re.S | re.I):
        body = re.sub(r"<span[^>]*>\s*</span>", "", m.group(2)).strip()
        assert body, f"Пустая кнопка в index.html: {m.group(0)[:120]}"

    # 2. Все <svg> в index.html имеют viewBox и геометрические примитивы
    for m in re.finditer(r"<svg([^>]*)>(.*?)</svg>", html, re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        if "pb-metal-defs" in attrs:
            continue
        assert "viewBox" in attrs, f"SVG без viewBox в index.html: {m.group(0)[:120]}"
        assert re.search(r"<(path|circle|rect|line|polyline|polygon|use)\b", body, re.I), (
            f"SVG без фигур в index.html: {m.group(0)[:120]}"
        )

    # 3. В app.js нет пустых <button></button>
    assert not re.search(r"<button[^>]*>\s*</button>", js, re.I), "Найдена пустая <button></button> в app.js"

    # 4. Все ссылки assets/icons/... реально существуют на диске
    disk_icons = {p.name for p in Path("web/static/assets/icons").glob("*")}
    for fname, src in (("index.html", html), ("app.js", js)):
        for m in re.finditer(r"assets/icons/([a-zA-Z0-9_.-]+\.(?:webp|png|svg|ico))", src):
            assert m.group(1) in disk_icons, f"Битый путь иконки в {fname}: {m.group(0)}"

    # 5. Ноль Unicode Emoji (включая ▶) вне #drawer в index.html и во всем app.js
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u23F0-\u23FF\u2B50\u25B6]")
    m_drawer = re.search(r'<aside id="drawer"[\s\S]*?</aside>', html)
    assert m_drawer
    outside_drawer = html[:m_drawer.start()] + html[m_drawer.end():]
    assert not emoji_re.findall(outside_drawer), f"Emoji в index.html: {emoji_re.findall(outside_drawer)}"
    assert not emoji_re.findall(js), f"Emoji в app.js: {emoji_re.findall(js)}"


def test_ui_svg_registry_and_friends_audit_buttons_node():
    """Node-тест реестра UI_SVG_ICONS, fallback-защиты и рендера кнопок в блоке аудита друзей."""
    js = read_all_frontend_js()

    icon_start = js.index("const ASSET_VERSION =")
    icon_end = js.index("function getAppBasePrefix(")
    icon_block = js[icon_start:icon_end]

    audit_start = js.index("function getAuditStatusMeta(")
    audit_end = js.index("async function loadFriendsAudit(")
    audit_block = js[audit_start:audit_end]

    script = f"""
function escapeHtml(s) {{ return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }}
function gameIcon(k, a, c) {{ return '<img src="/static/assets/icons/' + k + '.webp" class="' + (c || '') + '" alt="' + (a || '') + '">'; }}
function formatNum(n) {{ return String(n ?? 0); }}
function setTextIfChanged(el, v) {{ if (el) el.textContent = String(v ?? ''); }}
function resolveAppAssetUrl(u) {{ return u; }}
function getAuditSelectedIds() {{ return new Set(); }}
const auditSelectedIds = new Set();
let auditAllFriends = [];
let currentAuditFilter = 'all';
let currentAuditSearch = '';
let currentAuditSort = 'damage_desc';
const liveSlices = {{ data: {{}} }};
function updateAuditSelectionButtons() {{}}
function toggleFriendWhitelist() {{ return Promise.resolve(); }}
function removeSingleAuditFriend() {{ return Promise.resolve(); }}

function makeEl(tag) {{
  const el = {{
    tagName: (tag || 'DIV').toUpperCase(),
    _innerHTML: '',
    textContent: '',
    className: '',
    style: {{}},
    attrs: {{}},
    children: [],
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] || null; }},
    addEventListener() {{}},
    appendChild(c) {{ this.children.push(c); return c; }},
    querySelector(sel) {{
      if (sel.startsWith('.')) {{
        const cls = sel.slice(1);
        const m = this._innerHTML.match(new RegExp('<[^>]+class="[^"]*\\\\b' + cls + '\\\\b[^"]*"[^>]*>', 'i'));
        if (!this._subEls) this._subEls = {{}};
        if (!this._subEls[cls]) this._subEls[cls] = makeEl('SPAN');
        return this._subEls[cls];
      }}
      return null;
    }},
    set innerHTML(v) {{ this._innerHTML = String(v); this.children = []; }},
    get innerHTML() {{ return this._innerHTML; }},
  }};
  return el;
}}

const listEl = makeEl('DIV');
const summaryEl = makeEl('DIV');
const document = {{
  getElementById: (id) => {{
    if (id === 'friends-audit-list') return listEl;
    if (id === 'friends-audit-summary') return summaryEl;
    return makeEl('DIV');
  }},
  createElement: (tag) => makeEl(tag),
}};
function reconcileKeyedList(container, items, keyFn, sigFn, createFn, patchFn) {{
  container.children = [];
  items.forEach((it) => {{
    const card = createFn(it);
    patchFn(card, it);
    container.appendChild(card);
  }});
}}

{icon_block}
{audit_block}

// 1. Все ключи UI_SVG_ICONS возвращают валидный <svg>
for (const key of Object.keys(UI_SVG_ICONS)) {{
  const svg = renderUiSvgIcon(key);
  if (!svg.includes('viewBox="0 0 24 24"') || !/<(path|circle|rect|line|polyline|polygon)\\b/.test(svg)) {{
    throw new Error('Invalid SVG for key: ' + key);
  }}
}}
// 2. Fallback для неизвестного ключа
const origWarn = console.warn;
let warned = false;
console.warn = () => {{ warned = true; }};
const fb = renderUiSvgIcon('__unknown_icon_xyz__');
console.warn = origWarn;
if (!warned || !fb.includes('viewBox="0 0 24 24"') || !fb.includes('<circle')) {{
  throw new Error('Fallback SVG failed');
}}

// 3. Рендер карточек аудита друзей (обычный новичок wick_mode и друг в белом списке)
renderFriendsAuditData({{
  summary: {{ total: 2, active: 1, inactive: 0, candidates: 0, whitelisted: 1 }},
  friends: [
    {{ userId: 9000000000497706, nickname: 'wick_mode', level: 1, authority: 60, totalDamageToMyBosses: 0, avgDamage: 0, bossHitsCount: 0, daysInactive: 0, status: 'newbie_protected', isWhitelisted: false }},
    {{ userId: 123456, nickname: 'bro_wl', level: 12, authority: 5000, totalDamageToMyBosses: 1000, avgDamage: 500, bossHitsCount: 2, daysInactive: 1, status: 'active', isWhitelisted: true }},
  ],
}});
if (listEl.children.length !== 2) throw new Error('Expected 2 rendered friend cards');
for (const card of listEl.children) {{
  const wlBtn = card.querySelector('.btn-toggle-whitelist');
  const delBtn = card.querySelector('.btn-audit-remove-one');
  const metaEl = card.querySelector('.fa-meta');
  if (!wlBtn.innerHTML.includes('<svg') || !wlBtn.innerHTML.includes('viewBox="0 0 24 24"')) {{
    throw new Error('Whitelist button missing SVG: ' + wlBtn.innerHTML);
  }}
  if (!delBtn.innerHTML.includes('<svg') || !delBtn.innerHTML.includes('viewBox="0 0 24 24"')) {{
    throw new Error('Delete button missing SVG: ' + delBtn.innerHTML);
  }}
  if (!wlBtn.getAttribute('aria-label') || !delBtn.getAttribute('aria-label')) {{
    throw new Error('Missing aria-label on audit action buttons');
  }}
  if (!metaEl.innerHTML.includes('authority.webp')) {{
    throw new Error('Missing authority icon in fa-meta: ' + metaEl.innerHTML);
  }}
}}
console.log('AUDIT_ICONS_OK');
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "AUDIT_ICONS_OK" in res.stdout


def test_stashed_gear_non_clickable_and_mobile_weapons_css():
    """Проверяет строгую некликабельность stashed_gear/stash и адаптивную верстку платного оружия."""
    app_js = read_all_frontend_js()
    fn_start = app_js.index("function isWardrobePreviewableReward(")
    fn_end = app_js.index("function proxyAssetUrl(")
    fn_code = app_js[fn_start:fn_end]

    script = f"""
{fn_code}
if (isWardrobePreviewableReward({{ kind: 'stashed_gear', name: 'Шайтан' }}) !== false) throw new Error('stashed_gear must not be previewable');
if (isWardrobePreviewableReward({{ kind: 'stash', name: 'Нычка' }}) !== false) throw new Error('stash must not be previewable');
if (isWardrobePreviewableReward({{ kind: 'currency', name: 'Рубли' }}) !== false) throw new Error('currency must not be previewable');
if (isWardrobePreviewableReward({{ kind: 'tattoo', id: 1 }}) !== true) throw new Error('tattoo must be previewable');
if (isWardrobePreviewableReward({{ kind: 'clothing_set', id: 2 }}) !== true) throw new Error('clothing_set must be previewable');
if (isWardrobePreviewableReward({{ kind: 'camera', id: 33 }}) !== true) throw new Error('camera must be previewable');
console.log('PREVIEW_GUARD_OK');
"""
    proc = subprocess.run(["node"], input=script, capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, f"Node preview guard failed: {proc.stderr or proc.stdout}"
    assert "PREVIEW_GUARD_OK" in proc.stdout

    styles_css = Path("web/static/styles.css").read_text(encoding="utf-8")
    assert "repeat(3, minmax(0, 1fr))" in styles_css
    assert "@media (max-width: 480px)" in styles_css
    assert "boss-loot-item-chip-clickable" in styles_css
    assert "overflow-x: hidden" in styles_css


def test_desktop_app_container_centered_and_not_overridden():
    """Проверяет, что на ПК главный контейнер .app-container ограничен max-width: 900px и отцентрирован."""
    styles_css = Path("web/static/styles.css").read_text(encoding="utf-8")
    assert "max-width: 900px;" in styles_css
    assert "margin: 0 auto;" in styles_css
    # Вне @media правило .app-container не должно быть в одном списке с max-width: 100%
    assert ".app-container,\n.section-pane" not in styles_css
    assert "@media (max-width: 768px)" in styles_css


def test_sidebar_stamp_absolute_and_header_overflow_hidden():
    """Штамп в шапке сайдбара позиционирован абсолютно внутри контейнера с position: relative и overflow: hidden."""
    import re

    styles_css = Path("web/static/styles.css").read_text(encoding="utf-8")
    cc_css = Path("web/static/theme_concrete_copper.css").read_text(encoding="utf-8")

    m_drawer = re.search(r"\.drawer\s*\{([^}]*)\}", styles_css)
    assert m_drawer and "overflow: hidden;" in m_drawer.group(1)

    m_dh = re.search(r"\.drawer-header\s*\{([^}]*)\}", styles_css)
    assert m_dh and "position: relative;" in m_dh.group(1) and "overflow: hidden;" in m_dh.group(1)

    m_stamp = re.search(r"\.cc-header-stamp\s*\{([^}]*)\}", styles_css)
    assert m_stamp and "position: absolute;" in m_stamp.group(1) and "pointer-events: none;" in m_stamp.group(1)

    m_cc_dh = re.search(r'html\[data-theme="concrete-copper"\]\s*\.drawer-header\s*\{([^}]*)\}', cc_css)
    assert m_cc_dh and "overflow: hidden;" in m_cc_dh.group(1) and "position: relative;" in m_cc_dh.group(1)

    m_cc_brand = re.search(r'html\[data-theme="concrete-copper"\]\s*\.drawer-brand\s*\{([^}]*)\}', cc_css)
    assert m_cc_brand and "min-width: 0;" in m_cc_brand.group(1) and "padding-right:" in m_cc_brand.group(1)

    m_cc_stamp = re.search(r'html\[data-theme="concrete-copper"\]\s*\.cc-header-stamp\s*\{([^}]*)\}', cc_css)
    assert m_cc_stamp and "position: absolute;" in m_cc_stamp.group(1) and "pointer-events: none;" in m_cc_stamp.group(1)


def test_tg_channel_icon_and_header_link():
    """Проверяет оптимизированную webp-иконку канала с альфа-каналом и кликабельную ссылку в шапке WebApp."""
    from PIL import Image

    icon_path = Path("web/static/assets/icons/tg_channel.webp")
    assert icon_path.exists()
    assert icon_path.stat().st_size < 50 * 1024

    im = Image.open(icon_path)
    assert im.mode == "RGBA"
    w, h = im.size
    assert w == h and 64 <= w <= 160
    assert im.getpixel((0, 0))[3] == 0
    assert im.getpixel((w - 1, 0))[3] == 0
    assert im.getpixel((0, h - 1))[3] == 0
    assert im.getpixel((w - 1, h - 1))[3] == 0

    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert 'id="hud-tg-channel-link"' in html
    assert 'href="https://t.me/obwak_channel"' in html
    assert 'rel="noopener noreferrer"' in html
    assert 'assets/icons/tg_channel.webp' in html

    pr_js = Path("web/static/js/profile_routine.js").read_text(encoding="utf-8")
    assert "hud-tg-channel-link" in pr_js
    assert "openTelegramLink" in pr_js


