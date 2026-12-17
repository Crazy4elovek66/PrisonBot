"""Тесты совместимости модалок со старым Android/iOS WebView и блокировки фонового скролла."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "web" / "static"


def test_css_dvh_svh_always_have_vh_or_percent_fallback():
    css_files = sorted(STATIC_DIR.glob("*.css"))
    assert css_files, "No CSS files found in web/static"

    rule_block_re = re.compile(r"\{([^{}]*)\}", re.DOTALL)
    for css_path in css_files:
        text = css_path.read_text(encoding="utf-8")
        for m in rule_block_re.finditer(text):
            block = m.group(1)
            lines = [ln.strip() for ln in block.splitlines() if ln.strip() and not ln.strip().startswith("/*")]
            for idx, ln in enumerate(lines):
                dm = re.match(r"^(max-height|min-height|height)\s*:\s*[^;]*(dvh|svh|lvh)\b", ln, re.IGNORECASE)
                if dm:
                    prop = dm.group(1).lower()
                    prev_lines = lines[:idx]
                    has_fallback = any(
                        re.match(rf"^{re.escape(prop)}\s*:\s*[^;]*(vh|%)\b", pl, re.IGNORECASE)
                        for pl in prev_lines
                    )
                    assert has_fallback, f"{css_path.name}: '{ln}' missing preceding {prop} fallback in vh/%"


def test_css_modal_scroll_and_checkbox_contracts():
    styles = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    assert "html.modal-open" in styles
    assert "body.modal-open" in styles
    assert "overscroll-behavior: none" in styles
    assert "overscroll-behavior: contain" in styles

    boss_list_m = re.search(r"\.boss-menu-list\s*\{([^}]*)\}", styles, re.DOTALL)
    assert boss_list_m is not None
    boss_list_css = boss_list_m.group(1)
    assert "min-height: 0" in boss_list_css
    assert "overflow-y: auto" in boss_list_css
    assert "touch-action: pan-y" in boss_list_css
    assert "-webkit-overflow-scrolling: touch" in boss_list_css
    assert "touch-action: none" not in boss_list_css

    modal_body_m = re.search(r"\.modal-body,\s*\.version-modal-body\s*\{([^}]*)\}", styles, re.DOTALL)
    assert modal_body_m is not None
    assert "min-height: 0" in modal_body_m.group(1)
    assert "overflow-y: auto" in modal_body_m.group(1)
    assert "touch-action: pan-y" in modal_body_m.group(1)

    boss_item_m = re.search(r"\.boss-menu-item\s*\{([^}]*)\}", styles, re.DOTALL)
    if boss_item_m:
        assert "touch-action: none" not in boss_item_m.group(1)

    chk_m = re.search(r"\.boss-queue-toggle\s*\{([^}]*)\}", styles, re.DOTALL)
    assert chk_m is not None
    assert "appearance: none" in chk_m.group(1)


def test_boss_menu_scroll_reset_and_sse_guard():
    bmp = (STATIC_DIR / "js" / "boss_menu_presets.js").read_text(encoding="utf-8")
    sse = (STATIC_DIR / "js" / "live_sse.js").read_text(encoding="utf-8")
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

    assert "listEl.scrollTop = 0" in bmp
    assert "syncModalScrollLock" in bmp
    assert "isBossMenuEditing()" in sse
    assert 'src="js/modal_scroll_lock.js' in index_html


def test_modal_scroll_lock_has_no_dangerous_global_patterns():
    msl = (STATIC_DIR / "js" / "modal_scroll_lock.js").read_text(encoding="utf-8")
    assert 'document.addEventListener("touchmove"' not in msl
    assert 'doc.addEventListener("touchmove"' not in msl
    assert 'position = "fixed"' not in msl
    assert "position: fixed" not in msl


def test_modal_scroll_lock_runtime_in_node():
    if not shutil.which("node"):
        pytest.skip("node binary not installed")

    for rel in (
        "app.js",
        "js/bosses_prisons.js",
        "js/boss_menu_presets.js",
        "js/live_sse.js",
        "js/modal_scroll_lock.js",
    ):
        chk = subprocess.run(["node", "--check", str(STATIC_DIR / rel)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, f"node --check failed for {rel}: {chk.stderr}"

    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    # Проверяем все реальные оверлеи из index.html на старте страницы
    assert 'id="drawer-overlay" class="drawer-overlay"' in index_html
    assert 'id="modal-boss-menu" class="modal-overlay" style="display: none;"' in index_html

    node_script = r"""
    const fs = require("fs");
    const assert = require("assert");
    const code = fs.readFileSync("web/static/js/modal_scroll_lock.js", "utf8").replace(/\r\n/g, "\n");

    function makeClassList(initial = []) {
      const s = new Set(initial);
      return {
        add: (c) => s.add(c),
        remove: (c) => s.delete(c),
        toggle: (c, force) => {
          if (force === undefined) {
            if (s.has(c)) { s.delete(c); return false; }
            s.add(c); return true;
          }
          if (force) s.add(c); else s.delete(c);
          return Boolean(force);
        },
        contains: (c) => s.has(c),
      };
    }

    function makeOverlay(id, cls, styleObj) {
      const listeners = {};
      return {
        id,
        className: cls,
        classList: makeClassList(cls.split(/\s+/).filter(Boolean)),
        style: Object.assign({}, styleObj),
        hasAttribute: () => false,
        getBoundingClientRect: () => ({ width: 390, height: 844 }),
        addEventListener: (ev, fn) => { listeners[ev] = fn; },
        _listeners: listeners,
      };
    }

    // Реальное стартовое состояние оверлеев из index.html + styles.css:
    // #drawer-overlay имеет display: block, но opacity: 0 и pointer-events: none!
    const drawerOverlay = makeOverlay("drawer-overlay", "drawer-overlay", {
      display: "block",
      visibility: "visible",
      opacity: "0",
      pointerEvents: "none",
    });
    const modal1 = makeOverlay("modal-boss-menu", "modal-overlay", {
      display: "none",
      visibility: "visible",
      opacity: "1",
      pointerEvents: "auto",
    });
    const modal2 = makeOverlay("modal-inapp-confirm", "modal-overlay", {
      display: "none",
      visibility: "visible",
      opacity: "1",
      pointerEvents: "auto",
    });
    const bossList = {
      nodeType: 1,
      className: "boss-menu-list",
      style: { overflowY: "auto" },
      scrollHeight: 1200,
      clientHeight: 400,
      scrollTop: 50,
      parentElement: modal1,
    };
    const cardHeader = {
      nodeType: 1,
      className: "boss-modal-header",
      style: {},
      parentElement: modal1,
    };

    const docListeners = {};
    const docEl = { classList: makeClassList(), scrollTop: 0 };
    const bodyEl = { classList: makeClassList(), style: {} };
    const win = {
      scrollY: 320,
      document: {
        readyState: "complete",
        documentElement: docEl,
        body: bodyEl,
        querySelectorAll: () => [drawerOverlay, modal1, modal2],
        addEventListener: (ev, fn) => { docListeners[ev] = fn; },
      },
      getComputedStyle: (el) => el.style || {},
    };

    const fn = new Function("window", "setTimeout", `${code}; return window.ModalScrollLock;`);
    const ctrl = fn(win, setTimeout);

    // 0. На старте скролл НЕ заблокирован, даже несмотря на #drawer-overlay (opacity: 0, pointer-events: none)
    assert.strictEqual(ctrl.getVisibleOverlays().length, 0);
    assert.strictEqual(ctrl.isLocked(), false);
    assert.strictEqual(docEl.classList.contains("modal-open"), false);
    assert.strictEqual(bodyEl.classList.contains("modal-open"), false);
    assert.notStrictEqual(bodyEl.style.position, "fixed");
    assert.strictEqual(docListeners.touchmove, undefined);

    // 1. Открытие реально видимой модалки включает modal-open (без body.style.position = fixed)
    modal1.style.display = "flex";
    ctrl.sync();
    assert.strictEqual(ctrl.getVisibleOverlays().length, 1);
    assert.strictEqual(ctrl.isLocked(), true);
    assert.strictEqual(docEl.classList.contains("modal-open"), true);
    assert.strictEqual(bodyEl.classList.contains("modal-open"), true);
    assert.notStrictEqual(bodyEl.style.position, "fixed");

    // 2. Открытие второй модалки поверх первой и закрытие одной сохраняет modal-open
    modal2.style.display = "flex";
    ctrl.sync();
    modal2.style.display = "none";
    ctrl.sync();
    assert.strictEqual(ctrl.isLocked(), true);
    assert.strictEqual(bodyEl.classList.contains("modal-open"), true);

    // 3. touchmove на подложке/шапке самого оверлея блокируется, а внутри boss-menu-list разрешен
    let preventedBackdrop = false;
    modal1._listeners.touchmove({
      target: cardHeader,
      touches: [{ clientY: 180 }],
      preventDefault: () => { preventedBackdrop = true; },
    });
    assert.strictEqual(preventedBackdrop, true);

    let preventedList = false;
    modal1._listeners.touchmove({
      target: bossList,
      touches: [{ clientY: 180 }],
      preventDefault: () => { preventedList = true; },
    });
    assert.strictEqual(preventedList, false);

    // 4. Закрытие последней модалки полностью снимает modal-open
    modal1.style.display = "none";
    ctrl.sync();
    assert.strictEqual(ctrl.getVisibleOverlays().length, 0);
    assert.strictEqual(ctrl.isLocked(), false);
    assert.strictEqual(docEl.classList.contains("modal-open"), false);
    assert.strictEqual(bodyEl.classList.contains("modal-open"), false);
    """
    proc = subprocess.run(
        ["node"],
        input=node_script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node modal_scroll_lock test failed: {proc.stderr or proc.stdout}"
