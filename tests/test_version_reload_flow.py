"""Тесты кнопки принудительной перезагрузки при выходе новой версии (Hard Reload в WebView и браузере)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "web" / "static"


def test_update_banner_button_markup_and_bindings():
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    pr_js = (STATIC_DIR / "js" / "profile_routine.js").read_text(encoding="utf-8")
    games_js = (STATIC_DIR / "js" / "games_ui.js").read_text(encoding="utf-8")

    assert 'id="ui-update-banner"' in index_html
    assert 'id="btn-ui-update-apply"' in index_html
    assert "async function forceHardReloadApp(" in pr_js
    assert "window.forceHardReloadApp = forceHardReloadApp" in pr_js
    assert "window.applyUiUpdateNow = applyUiUpdateNow" in pr_js
    assert "btn-ui-update-apply" in pr_js
    assert "btn-ui-update-apply" in games_js


def test_force_hard_reload_app_in_node_with_hanging_and_throwing_caches():
    if not shutil.which("node"):
        pytest.skip("node binary not installed")

    for js_file in [STATIC_DIR / "app.js", *sorted((STATIC_DIR / "js").glob("*.js"))]:
        chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, f"node --check failed for {js_file}: {chk.stderr}"

    node_script = r"""
    const fs = require("fs");
    const assert = require("assert");
    const code = fs.readFileSync("web/static/js/profile_routine.js", "utf8").replace(/\r\n/g, "\n");
    const fnStart = code.indexOf("let _hardReloadInProgress = false;");
    const fnEnd = code.indexOf("function openSleepSettings()");
    assert.ok(fnStart !== -1 && fnEnd > fnStart, "forceHardReloadApp block not found");
    const reloadSnippet = code.slice(fnStart, fnEnd);

    async function runScenario(cachesImpl) {
      const btn = {
        disabled: false,
        textContent: "Перезагрузить",
        dataset: {},
        addEventListener: (ev, fn) => { btn._click = fn; },
      };
      const banner = { dataset: { serverFrontendHash: "hash_new_999" } };
      let sseStopped = false;
      const replacedUrls = [];
      const doc = {
        readyState: "complete",
        getElementById: (id) => {
          if (id === "btn-ui-update-apply") return btn;
          if (id === "ui-update-banner") return banner;
          return null;
        },
        addEventListener: () => {},
      };
      const win = {
        location: {
          href: "https://example.com/prison/?foo=1#tgWebAppData=user%3D123&tgWebAppVersion=7.0",
          hash: "#tgWebAppData=user%3D123&tgWebAppVersion=7.0",
          replace: (u) => replacedUrls.push(u),
          reload: () => {},
        },
        caches: cachesImpl,
        liveSyncClient: { stop: () => { sseStopped = true; } },
        getTelegramInitData: () => "user=123",
      };
      const nav = {
        serviceWorker: {
          getRegistration: () => new Promise(() => {}),
        },
      };

      const fn = new Function(
        "window",
        "document",
        "navigator",
        "caches",
        "URL",
        "setTimeout",
        "_initialFrontendHash",
        "_writeUiReloadGuard",
        `${reloadSnippet}; return { forceHardReloadApp };`
      );
      fn(
        win,
        doc,
        nav,
        cachesImpl,
        URL,
        setTimeout,
        "hash_old_111",
        () => {}
      );

      const t0 = Date.now();
      await btn._click();
      const elapsed = Date.now() - t0;

      assert.strictEqual(btn.disabled, true);
      assert.strictEqual(btn.textContent, "Обновляем...");
      assert.strictEqual(sseStopped, true);
      assert.strictEqual(replacedUrls.length, 1);
      assert.ok(elapsed <= 550, `Expected <= 550ms timeout, got ${elapsed}ms`);

      const parsed = new URL(replacedUrls[0]);
      assert.ok(parsed.searchParams.get("_r"), "Missing _r cache-buster");
      assert.strictEqual(parsed.searchParams.get("foo"), "1");
      assert.strictEqual(parsed.searchParams.get("_v"), "hash_new_999");
      assert.strictEqual(parsed.hash, "#tgWebAppData=user%3D123&tgWebAppVersion=7.0");
    }

    (async () => {
      // 1. caches.keys() выбрасывает SecurityError
      await runScenario({
        keys: async () => {
          const err = new Error("SecurityError");
          err.name = "SecurityError";
          throw err;
        },
      });
      // 2. caches.keys() и serviceWorker.getRegistration() зависают навсегда
      await runScenario({
        keys: () => new Promise(() => {}),
      });
    })().catch((e) => {
      console.error(e);
      process.exit(1);
    });
    """
    proc = subprocess.run(
        ["node"],
        input=node_script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node forceHardReloadApp test failed: {proc.stderr or proc.stdout}"


def test_index_html_returns_strict_no_store_headers():
    from web.app import create_app

    app = create_app()
    with TestClient(app) as client:
        for path in ("/", "/prison/"):
            resp = client.get(path)
            assert resp.status_code == 200
            cc = resp.headers.get("cache-control", "").lower()
            assert "no-store" in cc
            assert "no-cache" in cc
            assert resp.headers.get("pragma", "").lower() == "no-cache"
            assert resp.headers.get("expires") == "0"
