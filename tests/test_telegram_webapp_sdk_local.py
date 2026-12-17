"""Тесты локального хостинга Telegram WebApp SDK и резервного чтения initData."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "web" / "static"


def test_local_telegram_webapp_sdk_exists_and_valid():
    sdk_path = STATIC_DIR / "js" / "telegram-web-app.js"
    assert sdk_path.is_file(), "Missing local web/static/js/telegram-web-app.js"
    raw = sdk_path.read_text(encoding="utf-8")
    assert len(raw.encode("utf-8")) > 10 * 1024
    assert "Telegram" in raw
    assert "WebApp" in raw
    assert "tgWebAppData" in raw


def test_index_html_loads_local_sdk_and_init_helper_before_app_js():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert "https://telegram.org/js/telegram-web-app.js" not in html
    sdk_idx = html.find('src="js/telegram-web-app.js')
    init_idx = html.find('src="js/telegram_init.js')
    app_idx = html.find('src="app.js')
    assert sdk_idx != -1, "Local js/telegram-web-app.js script tag not found in index.html"
    assert init_idx != -1, "Local js/telegram_init.js script tag not found in index.html"
    assert app_idx != -1, "app.js script tag not found in index.html"
    assert sdk_idx < init_idx < app_idx, "Expected load order: telegram-web-app.js -> telegram_init.js -> app.js"


def test_get_telegram_init_data_declared_and_used():
    init_js = (STATIC_DIR / "js" / "telegram_init.js").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    live_sse_js = (STATIC_DIR / "js" / "live_sse.js").read_text(encoding="utf-8")
    onboarding_js = (STATIC_DIR / "js" / "onboarding.js").read_text(encoding="utf-8")

    assert "function getTelegramInitData()" in init_js
    assert "window.getTelegramInitData = getTelegramInitData" in init_js
    assert "function getTelegramInitData()" not in app_js
    assert "window.getTelegramInitData" in app_js
    assert "window.getTelegramInitData" in live_sse_js
    assert "window.getTelegramInitData" in onboarding_js


def test_get_telegram_init_data_runtime_fallbacks_in_node():
    if not shutil.which("node"):
        pytest.skip("node binary not installed")

    for js_file in (
        STATIC_DIR / "js" / "telegram_init.js",
        STATIC_DIR / "app.js",
        STATIC_DIR / "js" / "live_sse.js",
        STATIC_DIR / "js" / "onboarding.js",
        STATIC_DIR / "js" / "telegram-web-app.js",
    ):
        chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, f"Syntax error in {js_file}: {chk.stderr}"

    node_script = r"""
    const fs = require("fs");
    const assert = require("assert");
    const code = fs.readFileSync("web/static/js/telegram_init.js", "utf8").replace(/\r\n/g, "\n");

    function runWithEnv(tgInit, hashStr, sessionJson) {
      const ctx = {
        window: {
          Telegram: tgInit !== undefined ? { WebApp: { initData: tgInit } } : undefined,
          location: { hash: hashStr || "" },
          sessionStorage: {
            getItem: (k) => (k === "__telegram__initParams" ? sessionJson : null),
          },
        },
        URLSearchParams,
      };
      const fn = new Function("window", "URLSearchParams", `${code}; return window.getTelegramInitData();`);
      return fn(ctx.window, ctx.URLSearchParams);
    }

    assert.strictEqual(runWithEnv("direct_init=1", "#tgWebAppData=hash_init%3D2", null), "direct_init=1");
    assert.strictEqual(runWithEnv("", "#tgWebAppData=hash_init%3D2&tgWebAppVersion=7.0", null), "hash_init=2");
    assert.strictEqual(
      runWithEnv(undefined, "", JSON.stringify({ tgWebAppData: "storage_init=3" })),
      "storage_init=3"
    );
    assert.strictEqual(runWithEnv("", "", null), "");
    """
    proc = subprocess.run(
        ["node"],
        input=node_script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node runtime fallback test failed: {proc.stderr or proc.stdout}"


def test_telegram_init_data_persists_backup_and_detects_context():
    if not shutil.which("node"):
        pytest.skip("node binary not installed")

    node_script = r"""
    const fs = require("fs");
    const assert = require("assert");
    const code = fs.readFileSync("web/static/js/telegram_init.js", "utf8").replace(/\r\n/g, "\n");

    const store = {};
    const win = {
      Telegram: { WebApp: { initData: "", platform: "ios" } },
      location: { hash: "#tgWebAppData=query_id%3D1%26user%3D%257B%2522id%2522%253A123%257D%26auth_date%3D1700000000%26hash%3Dabc", search: "" },
      sessionStorage: {
        getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
        setItem: (k, v) => { store[k] = String(v); },
      },
      navigator: { userAgent: "Mozilla/5.0 (iPhone)" },
    };

    const fn = new Function("window", "URLSearchParams", `${code}; return { init: window.getTelegramInitData(), isTg: window.isTelegramMiniAppContext() };`);
    const res1 = fn(win, URLSearchParams);
    assert.strictEqual(res1.isTg, true);
    assert.ok(res1.init.includes("query_id=1"));
    assert.strictEqual(store["__obwak_tg_init_data"], res1.init);

    // После перезагрузки без хэша и без Telegram.WebApp.initData восстанавливается из __obwak_tg_init_data
    win.location.hash = "#main";
    const res2 = fn(win, URLSearchParams);
    assert.strictEqual(res2.init, res1.init);
    assert.strictEqual(res2.isTg, true);
    """
    proc = subprocess.run(
        ["node"],
        input=node_script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node backup/context test failed: {proc.stderr or proc.stdout}"


def test_profile_routine_preserves_hash_and_app_js_does_not_clobber_tg_hash():
    pr_js = (STATIC_DIR / "js" / "profile_routine.js").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "nextUrl.hash = window.location.hash;" in pr_js
    assert 'includes("tgWebAppData=")' in app_js
