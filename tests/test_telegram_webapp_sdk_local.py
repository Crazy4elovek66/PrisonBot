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


def test_index_html_loads_local_sdk_before_app_js():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert "https://telegram.org/js/telegram-web-app.js" not in html
    local_idx = html.find("js/telegram-web-app.js")
    app_idx = html.find("app.js")
    assert local_idx != -1, "Local js/telegram-web-app.js script tag not found in index.html"
    assert app_idx != -1, "app.js script tag not found in index.html"
    assert local_idx < app_idx, "telegram-web-app.js must be loaded strictly before app.js"


def test_get_telegram_init_data_declared_and_used():
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    live_sse_js = (STATIC_DIR / "js" / "live_sse.js").read_text(encoding="utf-8")
    onboarding_js = (STATIC_DIR / "js" / "onboarding.js").read_text(encoding="utf-8")

    assert "function getTelegramInitData()" in app_js
    assert "window.getTelegramInitData = getTelegramInitData" in app_js
    assert "const tgInitData = getTelegramInitData();" in app_js
    assert "const hasTgInit = Boolean(getTelegramInitData());" in app_js
    assert "window.getTelegramInitData" in live_sse_js
    assert "window.getTelegramInitData" in onboarding_js


def test_get_telegram_init_data_runtime_fallbacks_in_node():
    if not shutil.which("node"):
        pytest.skip("node binary not installed")

    for js_file in (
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
    const code = fs.readFileSync("web/static/app.js", "utf8").replace(/\r\n/g, "\n");
    const m = code.match(/function getTelegramInitData\(\) \{[\s\S]*?\n\}\nwindow\.getTelegramInitData = getTelegramInitData;/);
    assert(m, "Could not extract getTelegramInitData()");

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
      const fn = new Function("window", "URLSearchParams", `${m[0]}; return getTelegramInitData();`);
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
