"""Sprint 3 tests: crypto keyring, service scanner #30, Telethon reliability, slots/waitlist, web security."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from core import admin_logs, crypto
from core.config import settings
from core.models import Account
from core.db.engine import get_session
from core.models import Account, SessionData


@asynccontextmanager
async def _with_test_db():
    from core.db import engine as db_eng_mod
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine

    db_eng_mod.reset_engine_cache()
    eng = await create_test_pg_engine()
    prev_eng = db_eng_mod._engine
    prev_sf = db_eng_mod._session_factory
    db_eng_mod._engine = eng
    db_eng_mod._session_factory = None
    await db_eng_mod.init_db(eng)
    try:
        yield eng
    finally:
        db_eng_mod._engine = prev_eng
        db_eng_mod._session_factory = prev_sf
        db_eng_mod.reset_engine_cache()
        await dispose_test_pg_engine(eng)


# ---------------------------------------------------------------------------
# Group 1: Cryptography & Keyring (P0-4, A7)
# ---------------------------------------------------------------------------


def test_crypto_multifernet_rotation_and_legacy_fallback(monkeypatch):
    key_old = Fernet.generate_key().decode("ascii")
    key_new = Fernet.generate_key().decode("ascii")

    # 1. Encrypt with old key
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", key_old)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_PREVIOUS_KEYS", "")
    monkeypatch.setattr(settings, "SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK", False)

    ct_old = crypto.encrypt_secret("my-secret-token")
    assert ct_old.startswith(crypto.ENC_PREFIX)
    assert crypto.is_encrypted_with_primary(ct_old)

    # 2. Rotate primary key -> old key in PREVIOUS_KEYS -> decrypts & re-encrypts
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", key_new)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_PREVIOUS_KEYS", key_old)
    assert crypto.decrypt_secret(ct_old) == "my-secret-token"
    assert not crypto.is_encrypted_with_primary(ct_old)

    ct_new = crypto.reencrypt_secret(ct_old)
    assert ct_new.startswith(crypto.ENC_PREFIX)
    assert crypto.is_encrypted_with_primary(ct_new)
    assert crypto.decrypt_secret(ct_new) == "my-secret-token"

    # 3. Legacy WEB_ADMIN_TOKEN fallback (read-only opt-in)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "legacy-admin-secret-xyz")
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_PREVIOUS_KEYS", "")
    legacy_fernet = Fernet(crypto._derive_fernet_key("prisonbot-fallback-v1:legacy-admin-secret-xyz"))
    ct_legacy = crypto.ENC_PREFIX + legacy_fernet.encrypt(b"legacy-payload").decode("ascii")

    monkeypatch.setattr(settings, "SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK", False)
    assert crypto.decrypt_secret(ct_legacy) is None

    monkeypatch.setattr(settings, "SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK", True)
    assert crypto.decrypt_secret(ct_legacy) == "legacy-payload"


def test_validate_secrets_config_fail_fast_in_prod(monkeypatch):
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", "")
    monkeypatch.setattr(settings, "WEB_COOKIE_SECRET", "valid-cookie-secret-123456")
    with pytest.raises(RuntimeError, match="SECRETS_ENCRYPTION_KEY"):
        crypto.validate_secrets_config()

    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", "change_me_secret_key")
    with pytest.raises(RuntimeError, match="SECRETS_ENCRYPTION_KEY"):
        crypto.validate_secrets_config()

    # Ephemeral key allowed when DEBUG=True
    monkeypatch.setattr(settings, "DEBUG", True)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", "")
    crypto._EPHEMERAL_DEV_KEY = None
    ct = crypto.encrypt_secret("dev-only")
    assert crypto.decrypt_secret(ct) == "dev-only"


def test_admin_cookie_secret_requires_explicit_web_cookie_secret_in_prod(monkeypatch):
    from web import auth as web_auth

    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "ALLOW_INSECURE_DEFAULT_TOKEN", False)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(settings, "WEB_COOKIE_SECRET", "local")
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "admin-tok-xyz")
    with pytest.raises(ValueError, match="WEB_COOKIE_SECRET"):
        web_auth._admin_cookie_secret()

    monkeypatch.setattr(settings, "WEB_COOKIE_SECRET", settings.SECRETS_ENCRYPTION_KEY)
    with pytest.raises(ValueError, match="WEB_COOKIE_SECRET"):
        web_auth._admin_cookie_secret()

    monkeypatch.setattr(settings, "WEB_COOKIE_SECRET", "dedicated-cookie-secret-999")
    assert web_auth._admin_cookie_secret() == b"dedicated-cookie-secret-999"


@pytest.mark.asyncio
async def test_rotate_secrets_in_db_dry_run_and_commit(monkeypatch):
    from scripts.rotate_secrets_key import rotate_secrets_in_db

    key_old = Fernet.generate_key().decode("ascii")
    key_new = Fernet.generate_key().decode("ascii")

    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", key_old)
    monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_PREVIOUS_KEYS", "")
    monkeypatch.setattr(settings, "SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK", False)

    enc_jwt = crypto.encrypt_secret("jwt-val-1")
    enc_ref = crypto.encrypt_secret("ref-val-1")
    enc_tg = crypto.encrypt_secret("tg-sess-1")
    enc_proxy = crypto.encrypt_secret("socks5://u:p@1.2.3.4:1080")

    async with _with_test_db() as db_engine:
        async with get_session() as db:
            acc = Account(
                nickname="rot_acc",
                phone="tg:880001",
                owner_tg_id=880001,
                proxy_url=enc_proxy,
                is_active=True,
                status="active",
            )
            db.add(acc)
            await db.flush()
            sess = SessionData(
                account_id=acc.id,
                access_token=enc_jwt,
                refresh_token=enc_ref,
                init_data=enc_tg,
            )
            db.add(sess)
            await db.commit()
            acc_id = acc.id
            sess_id = sess.id

        # Switch to new primary + old previous
        monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_KEY", key_new)
        monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_PREVIOUS_KEYS", key_old)

        dry_stats = await rotate_secrets_in_db(db_engine=db_engine, dry_run=True)
        assert dry_stats["rotated"] == 4
        assert dry_stats["failed"] == 0

        # Dry run must not mutate DB
        async with get_session() as db:
            acc_db = await db.get(Account, acc_id)
            sess_db = await db.get(SessionData, sess_id)
            assert sess_db.access_token == enc_jwt
            assert acc_db.proxy_url == enc_proxy

        real_stats = await rotate_secrets_in_db(db_engine=db_engine, dry_run=False)
        assert real_stats["rotated"] == 4
        assert real_stats["failed"] == 0

        # After dropping previous key, all 4 fields must decrypt with key_new alone
        monkeypatch.setattr(settings, "SECRETS_ENCRYPTION_PREVIOUS_KEYS", "")
        async with get_session() as db:
            acc_db = await db.get(Account, acc_id)
            sess_db = await db.get(SessionData, sess_id)
            assert crypto.decrypt_secret(sess_db.access_token) == "jwt-val-1"
            assert crypto.decrypt_secret(sess_db.refresh_token) == "ref-val-1"
            assert crypto.decrypt_secret(sess_db.init_data) == "tg-sess-1"
            assert crypto.decrypt_secret(acc_db.proxy_url) == "socks5://u:p@1.2.3.4:1080"


# ---------------------------------------------------------------------------
# Group 2: Service Scanner #30 & Single Connect (A7)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scanners_strictly_use_service_account_30_and_single_connect(monkeypatch):
    from telegram import combo_chat_scanner, raid_channel_scanner

    monkeypatch.setattr(settings, "SERVICE_SCANNER_ACCOUNT_ID", 30)
    monkeypatch.setattr(settings, "TG_API_ID", 12345)
    monkeypatch.setattr(settings, "TG_API_HASH", "hash")

    async with _with_test_db() as eng:
        # Insert client account #1 only -> combo scanner must NOT fall back to it
        async with get_session() as db:
            db.add(Account(id=1, nickname="client1", phone="tg:1001", is_active=True, status="active", role="user", session_name="client1_sess"))
            await db.commit()

        records = await combo_chat_scanner._get_candidate_session_records(eng)
        assert records == []

        # Insert service account #30 -> only #30 is returned
        async with get_session() as db:
            db.add(
                Account(
                    id=30,
                    nickname="service30",
                    phone="tg:3030",
                    is_active=True,
                    status="active",
                    role="user",
                    session_name="service30_sess",
                    proxy_url="socks5://u:p@127.0.0.1:9050",
                )
            )
            db.add(SessionData(account_id=30, init_data="init30"))
            await db.commit()

        records = await combo_chat_scanner._get_candidate_session_records(eng)
        assert len(records) == 1
        assert records[0][0] == 30

        # Verify raid_channel_scanner uses managed_telegram_client once (no double connect)
        connect_calls = []

        @asynccontextmanager
        async def _fake_managed(session_string=None, session_path=None, proxy_url=None, account_id=None):
            connect_calls.append((account_id, proxy_url))
            mock_tg = MagicMock()
            mock_tg.get_entity = AsyncMock(side_effect=RuntimeError("stop-after-connect"))
            yield mock_tg

        with patch("telegram.session_manager.managed_telegram_client", side_effect=_fake_managed):
            scanner = raid_channel_scanner.RaidChannelScanner()
            res = await scanner.scan_channels(["@test_raid_ch"], eng, MagicMock(rate_guard=None))
            assert res == {} or isinstance(res, dict)
            assert len(connect_calls) <= 1
            if connect_calls:
                assert connect_calls[0][0] == 30


@pytest.mark.asyncio
async def test_combo_scanner_force_does_not_bypass_floodwait_cooldown(monkeypatch):
    from telegram import combo_chat_scanner

    today_msk = datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d")
    future_ts = time.monotonic() + 1200.0
    monkeypatch.setitem(combo_chat_scanner._LAST_SEEN_STATE, "day_msk", today_msk)
    monkeypatch.setitem(combo_chat_scanner._LAST_SEEN_STATE, "flood_wait_until", future_ts)

    res = await combo_chat_scanner.scan_combo_chat_today(MagicMock(), force=True)
    assert res["success"] is False
    assert res["reason"] == "flood_wait_cooldown"


# ---------------------------------------------------------------------------
# Group 3: Telethon Reliability & Proxying (P0-1, P1-2, B5)
# ---------------------------------------------------------------------------


def test_parse_telethon_proxy_and_masking(caplog):
    from telegram import session_manager

    assert session_manager.parse_telethon_proxy(None) is None
    assert session_manager.parse_telethon_proxy("") is None

    parsed_socks = session_manager.parse_telethon_proxy("socks5://user1:supersecret@10.0.0.2:1080")
    assert parsed_socks is not None
    assert parsed_socks["addr"] == "10.0.0.2"
    assert parsed_socks["port"] == 1080
    assert parsed_socks["username"] == "user1"
    assert parsed_socks["password"] == "supersecret"

    parsed_http = session_manager.parse_telethon_proxy("http://u:p@proxy.local:8080")
    assert parsed_http is not None
    assert parsed_http["port"] == 8080

    with caplog.at_level(logging.WARNING):
        bad = session_manager.parse_telethon_proxy("ftp://u:secret_pw@badhost:21")
        assert bad is None
    assert "secret_pw" not in caplog.text


@pytest.mark.asyncio
async def test_managed_telegram_client_disconnects_on_error_and_serializes_same_session():
    from telegram import session_manager

    events = []

    class _FakeClient:
        def __init__(self, label):
            self.label = label
            self.disconnected = False

        async def connect(self):
            events.append(f"connect:{self.label}")

        def is_connected(self):
            return not self.disconnected

        async def disconnect(self):
            self.disconnected = True
            events.append(f"disconnect:{self.label}")

    fake_c1 = _FakeClient("c1")
    fake_c2 = _FakeClient("c2")
    clients = iter([fake_c1, fake_c2])

    with (
        patch.object(session_manager, "get_telegram_client", side_effect=lambda **kw: next(clients)),
        patch.object(session_manager, "register_telethon_client"),
        patch.object(session_manager, "unregister_telethon_client"),
    ):
        # 1. Disconnect guaranteed on exception
        with pytest.raises(ValueError, match="boom"):
            async with session_manager.managed_telegram_client(session_string="same-sess"):
                raise ValueError("boom")
        assert fake_c1.disconnected is True

        # 2. Same session serialized by lock
        fake_c3 = _FakeClient("c3")
        clients = iter([fake_c2, fake_c3])

        async def _worker(tag):
            async with session_manager.managed_telegram_client(session_string="shared-sess"):
                events.append(f"inside:{tag}")
                await asyncio.sleep(0.02)
                events.append(f"exit:{tag}")

        await asyncio.gather(_worker("A"), _worker("B"))
        # First worker must exit before second connects
        idx_exit_a = events.index("exit:A")
        idx_inside_b = events.index("inside:B")
        assert idx_exit_a < idx_inside_b


@pytest.mark.asyncio
async def test_fetch_fresh_init_data_floodwait_and_revoked_session(monkeypatch):
    from telethon.errors import FloodWaitError, SessionRevokedError
    from telegram import webview

    webview._SESSION_FLOOD_WAIT_UNTIL.clear()

    # 1. FloodWaitError preserves full duration and quarantines session
    err = FloodWaitError(request=None, capture=0)
    err.seconds = 900

    @asynccontextmanager
    async def _managed_flood(**kwargs):
        mock_c = MagicMock()
        mock_c.is_user_authorized = AsyncMock(side_effect=err)
        yield mock_c

    monkeypatch.setattr(settings, "TG_API_ID", 123)
    monkeypatch.setattr(settings, "TG_API_HASH", "abc")

    extractor = webview.WebViewExtractor()
    with patch("telegram.webview.managed_telegram_client", side_effect=_managed_flood):
        with pytest.raises(webview.TelegramFloodWaitError) as exc_info:
            await extractor.fetch_fresh_init_data(
                session_string="flood-sess-1", proxy_url="socks5://u:p@1.2.3.4:1080", account_id=77
            )
        assert exc_info.value.seconds >= 900

    # Immediate second call fails fast from quarantine without connecting
    with pytest.raises(webview.TelegramFloodWaitError):
        await extractor.fetch_fresh_init_data(session_string="flood-sess-1", account_id=77)

    # 2. SessionRevokedError marks needs_reauth without --init-session text
    @asynccontextmanager
    async def _managed_revoked(**kwargs):
        mock_c = MagicMock()
        mock_c.is_user_authorized = AsyncMock(side_effect=SessionRevokedError(request=None))
        yield mock_c

    webview._SESSION_NEEDS_REAUTH.clear()
    with patch("telegram.webview.managed_telegram_client", side_effect=_managed_revoked):
        with pytest.raises(webview.TelegramSessionNotAuthorizedError) as rev_exc:
            await extractor.fetch_fresh_init_data(session_string="revoked-sess-1", account_id=88)
        assert "--init-session" not in str(rev_exc.value)
        assert "needs_reauth" in str(rev_exc.value)
        assert any("88" in k for k in webview._SESSION_NEEDS_REAUTH)


# ---------------------------------------------------------------------------
# Group 4: Slots, Waitlist & Duplicate game_user_id (B1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slots_count_active_pending_auth_and_enforce_waitlist_only(monkeypatch):
    from core.db.accounts_repo import _compute_slots_in_session, register_or_get_telegram_user

    monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 2)
    now = datetime.utcnow()
    async with _with_test_db() as eng:
        async with get_session() as db:
            # 1 active + 1 fresh pending_auth = 2 occupied slots
            db.add(Account(nickname="a1", phone="tg:910001", owner_tg_id=910001, is_active=True, status="active", role="user", terms_accepted_at=now))
            db.add(
                Account(
                    nickname="p1",
                    phone="tg:910002",
                    owner_tg_id=910002,
                    is_active=False,
                    status="pending_auth",
                    role="user",
                    created_at=now,
                    terms_accepted_at=now,
                )
            )
            await db.commit()

            slots = await _compute_slots_in_session(db)
            assert slots["active_user_slots"] == 2
            assert slots["free_slots_left"] == 0

        # waitlist_only mode must keep user waitlisted even if slots free up
        monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 10)
        monkeypatch.setattr(settings, "REGISTRATION_MODE", "waitlist_only")
        res = await register_or_get_telegram_user(tg_id=910003, username="waiter3", engine=eng)
        assert res["status"] == "waitlisted"
        assert res["waitlist_position"] >= 1


@pytest.mark.asyncio
async def test_finalize_account_connection_rejects_duplicate_game_user_id():
    from core.onboarding import OnboardingError, _finalize_account_connection

    async with _with_test_db() as eng:
        async with get_session() as db:
            db.add(
                Account(
                    nickname="owner1",
                    phone="tg:920001",
                    owner_tg_id=920001,
                    game_user_id=999999,
                    is_active=True,
                    status="active",
                    role="user",
                )
            )
            acc2 = Account(
                nickname="claimant2",
                phone="tg:920002",
                owner_tg_id=920002,
                is_active=False,
                status="pending_auth",
                role="user",
            )
            db.add(acc2)
            await db.commit()
            acc2_id = acc2.id

        with patch("core.onboarding.settings.MAX_ACTIVE_USER_SLOTS", 50):
            with pytest.raises(OnboardingError) as exc_info:
                await _finalize_account_connection(
                    acc2_id,
                    {
                        "access_token": "jwt-dup",
                        "refresh_token": "ref-dup",
                        "access_exp": int(datetime.now(timezone.utc).timestamp()) + 3600,
                        "game_user_id": 999999,
                        "nickname": "Duplicate",
                        "init_data": "user=%7B%22id%22%3A920002%7D",
                    },
                    db_engine=eng,
                    lifecycle_manager=None,
                )
            assert "уже подключен" in str(exc_info.value) or "already" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Group 5: Web Security (P1-6, P0-2, B12, S2)
# ---------------------------------------------------------------------------


def test_js_xss_escaping_in_fitting_wardrobe_onboarding():
    node_script = r"""
    const fs = require("fs");
    const assert = require("assert");

    function isRegexStart(code, slashIdx) {
      let j = slashIdx - 1;
      while (j >= 0 && /\s/.test(code[j])) j--;
      if (j < 0) return true;
      const prev = code[j];
      if ("([\{,;:=!&|?+-*/%~^<>".includes(prev)) return true;
      const tail = code.slice(Math.max(0, j - 15), j + 1);
      return /\b(return|typeof|void|delete|throw|case|in|instanceof|new|else|yield|await)$/.test(tail);
    }

    function extractBalancedFunction(source, fnName) {
      const normalized = source.replace(/\r\n/g, "\n");
      const declRe = new RegExp(`function\\s+${fnName}\\s*\\([^)]*\\)\\s*\\{`);
      const match = declRe.exec(normalized);
      if (match) {
        let depth = 0;
        let state = "code"; // code | single | double | template | line_comment | block_comment | regex
        let inRegexClass = false;
        const startIdx = match.index;
        const braceStart = startIdx + match[0].length - 1;

        for (let i = braceStart; i < normalized.length; i++) {
          const ch = normalized[i];
          const next = normalized[i + 1] || "";

          if (state === "line_comment") {
            if (ch === "\n") state = "code";
            continue;
          }
          if (state === "block_comment") {
            if (ch === "*" && next === "/") {
              state = "code";
              i++;
            }
            continue;
          }
          if (state === "single" || state === "double" || state === "template") {
            if (ch === "\\") {
              i++;
              continue;
            }
            if ((state === "single" && ch === "'") || (state === "double" && ch === '"') || (state === "template" && ch === "`")) {
              state = "code";
            }
            continue;
          }
          if (state === "regex") {
            if (ch === "\\") {
              i++;
              continue;
            }
            if (ch === "[") {
              inRegexClass = true;
              continue;
            }
            if (ch === "]") {
              inRegexClass = false;
              continue;
            }
            if (ch === "/" && !inRegexClass) {
              state = "code";
              while (i + 1 < normalized.length && /[a-zA-Z]/.test(normalized[i + 1])) i++;
            }
            continue;
          }

          // state === "code"
          if (ch === "/" && next === "/") {
            state = "line_comment";
            i++;
            continue;
          }
          if (ch === "/" && next === "*") {
            state = "block_comment";
            i++;
            continue;
          }
          if (ch === "'") {
            state = "single";
            continue;
          }
          if (ch === '"') {
            state = "double";
            continue;
          }
          if (ch === "`") {
            state = "template";
            continue;
          }
          if (ch === "/" && isRegexStart(normalized, i)) {
            state = "regex";
            inRegexClass = false;
            continue;
          }
          if (ch === "{") depth++;
          else if (ch === "}") {
            depth--;
            if (depth === 0) {
              return normalized.slice(startIdx, i + 1);
            }
          }
        }
      }
      const arrowRe = new RegExp(`(?:const|let|var)\\s+${fnName}\\s*=\\s*([^;]+);`);
      const arrowMatch = arrowRe.exec(normalized);
      assert(arrowMatch, `Missing ${fnName}`);
      return `(${arrowMatch[1]})`;
    }

    function loadEscapeFn(file, fnName) {
      const raw = fs.readFileSync(file, "utf8");
      const fnLf = extractBalancedFunction(raw.replace(/\r\n/g, "\n"), fnName);
      const fnCrlf = extractBalancedFunction(raw.replace(/\r?\n/g, "\r\n"), fnName);
      assert.strictEqual(fnLf, fnCrlf, `LF/CRLF mismatch for ${fnName} in ${file}`);
      assert(fnLf.length > 0 && fnLf.length < 1000, `Unexpected extracted length (${fnLf.length}) for ${fnName} in ${file}`);
      return new Function(`return (${fnLf})`)();
    }

    // Synthetic check: regexes with quotes, char classes, and comments must not break brace balancing
    const synthetic = `
      function _testEsc(v) {
        // comment with } and "
        /* block comment with { and ' */
        return String(v ?? "")
          .replace(/["/\\[]/g, "&quot;")
          .replace(/'/g, "&#39;");
      }
      function _trailing() { return 1; }
    `;
    const extractedSyn = extractBalancedFunction(synthetic, "_testEsc");
    assert(extractedSyn.length > 0 && extractedSyn.length < 300, "Synthetic extraction swallowed trailing code");
    assert(!extractedSyn.includes("_trailing"), "Synthetic extraction leaked into next function");

    const escFr = loadEscapeFn("web/static/js/fitting_room.js", "_escFr");
    const escW = loadEscapeFn("web/static/js/wardrobe.js", "_escW");
    const escOb = loadEscapeFn("web/static/js/onboarding.js", "_obEscapeHtml");

    const payload = `<img src=x onerror="alert(1)"> & 'test'`;
    for (const fn of [escFr, escW, escOb]) {
      const out = fn(payload);
      assert(!out.includes("<img"), "Unescaped <img");
      assert(!out.includes("<"), "Unescaped <");
      assert(out.includes("&lt;img"), "Expected &lt;img");
      assert(out.includes("&gt;"), "Expected &gt;");
      assert(out.includes("&amp;"), "Expected &amp;");
      assert(out.includes("&quot;"), "Expected &quot;");
    }
    """
    proc = subprocess.run(
        ["node"],
        input=node_script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node XSS check failed: {proc.stderr or proc.stdout}"


def test_sanitize_log_message_masks_secrets_and_phones():
    raw = (
        "Proxy failed socks5://user1:SuperPass99@10.2.3.4:1080 "
        "for +79991234567 session_string='1BVtsOH0Bu...' "
        "SECRETS_ENCRYPTION_KEY=abcDEF123"
    )
    cleaned = admin_logs.sanitize_log_message(raw)
    assert "SuperPass99" not in cleaned
    assert "+79991234567" not in cleaned
    assert "1BVtsOH0Bu" not in cleaned
    assert "abcDEF123" not in cleaned


def test_rate_limiter_returns_429_and_admin_cookie_origin_check(monkeypatch):
    from web.app import app
    from web import auth as web_auth

    web_auth.onboarding_rate_limiter.clear()
    web_auth.api_post_rate_limiter.clear()


def test_rate_limiter_nginx_real_ip_and_tg_id_bucket_isolation(monkeypatch):
    import hashlib
    import hmac as std_hmac
    import urllib.parse
    from web.app import app
    from web import auth as web_auth

    web_auth.onboarding_rate_limiter.clear()
    web_auth.api_post_rate_limiter.clear()
    monkeypatch.setattr(settings, "API_RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "API_ONBOARDING_RATE_LIMIT_PER_MIN", 2)
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "127.0.0.1,::1,testclient")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:TEST_BOT_TOKEN_SECRET")
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "admin-rate-limit-secret-123")
    monkeypatch.setattr(settings, "DEBUG", True)

    with TestClient(app) as client:
        # User A behind Nginx (X-Real-IP: 203.0.113.10) exhausts limit
        assert client.get("/api/v1/onboarding/me", headers={"X-Real-IP": "203.0.113.10"}).status_code != 429
        assert client.get("/api/v1/onboarding/me", headers={"X-Real-IP": "203.0.113.10"}).status_code != 429
        resp_a3 = client.get("/api/v1/onboarding/me", headers={"X-Real-IP": "203.0.113.10"})
        assert resp_a3.status_code == 429
        assert "Retry-After" in resp_a3.headers

        # User B behind the same Nginx proxy (X-Real-IP: 203.0.113.11) is NOT blocked
        resp_b1 = client.get("/api/v1/onboarding/me", headers={"X-Real-IP": "203.0.113.11"})
        assert resp_b1.status_code != 429

    # Valid Telegram initData isolates buckets by tg_id even from the same IP
    def _signed_init(uid: int) -> str:
        params = {
            "auth_date": str(int(time.time())),
            "query_id": f"q_{uid}",
            "user": json.dumps({"id": uid, "username": f"u_{uid}"}, separators=(",", ":")),
        }
        dcs = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        sk = std_hmac.new(b"WebAppData", settings.TG_BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        params["hash"] = std_hmac.new(sk, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
        return urllib.parse.urlencode(params)

    req_u1 = MagicMock(client=MagicMock(host="127.0.0.1"), cookies={}, headers={"x-telegram-init-data": _signed_init(1001)})
    req_u2 = MagicMock(client=MagicMock(host="127.0.0.1"), cookies={}, headers={"x-telegram-init-data": _signed_init(1002)})
    req_adm = MagicMock(client=MagicMock(host="127.0.0.1"), cookies={}, headers={"x-admin-token": "admin-rate-limit-secret-123"})

    k1, l1 = web_auth.get_rate_limit_bucket_key(req_u1, category="post", base_limit=60)
    k2, l2 = web_auth.get_rate_limit_bucket_key(req_u2, category="post", base_limit=60)
    ka, la = web_auth.get_rate_limit_bucket_key(req_adm, category="post", base_limit=60)

    assert k1 == "post:tg:1001" and l1 == 60
    assert k2 == "post:tg:1002" and l2 == 60
    assert ka.startswith("post:admin:") and la >= 300
    monkeypatch.setattr(settings, "API_RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "API_ONBOARDING_RATE_LIMIT_PER_MIN", 3)
    monkeypatch.setattr(settings, "DEBUG", True)
    monkeypatch.setattr(settings, "WEB_COOKIE_SECRET", "test-cookie-secret-xyz")

    with TestClient(app) as client:
        # 1. Onboarding rate-limit returns 429 after 3 requests
        statuses = [client.get("/api/v1/onboarding/me").status_code for _ in range(4)]
        assert statuses[-1] == 429

        # 2. Cookie-authenticated mutating admin POST with mismatched Origin is rejected
        cookie_val = web_auth.create_admin_session_cookie()
        client.cookies.set(web_auth.ADMIN_SESSION_COOKIE_NAME, cookie_val)
        resp_bad = client.post(
            "/api/v1/admin/master-switch",
            json={"enabled": True},
            headers={"Origin": "https://evil.example.com", "Host": "localhost:8000"},
        )
        assert resp_bad.status_code == 403

    web_auth.onboarding_rate_limiter.clear()
    web_auth.api_post_rate_limiter.clear()


def test_rate_limiter_nginx_real_ip_and_tg_id_bucket_isolation(monkeypatch):
    import hashlib
    import hmac as std_hmac
    import urllib.parse
    from web.app import app
    from web import auth as web_auth

    web_auth.onboarding_rate_limiter.clear()
    web_auth.api_post_rate_limiter.clear()
    monkeypatch.setattr(settings, "API_RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "API_ONBOARDING_RATE_LIMIT_PER_MIN", 2)
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", "127.0.0.1,::1,testclient")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:TEST_BOT_TOKEN_SECRET")
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "admin-rate-limit-secret-123")
    monkeypatch.setattr(settings, "DEBUG", True)

    with TestClient(app) as client:
        # User A behind Nginx (X-Real-IP: 203.0.113.10) exhausts limit
        assert client.get("/api/v1/onboarding/me", headers={"X-Real-IP": "203.0.113.10"}).status_code != 429
        assert client.get("/api/v1/onboarding/me", headers={"X-Real-IP": "203.0.113.10"}).status_code != 429
        resp_a3 = client.get("/api/v1/onboarding/me", headers={"X-Real-IP": "203.0.113.10"})
        assert resp_a3.status_code == 429
        assert "Retry-After" in resp_a3.headers

        # User B behind the same Nginx proxy (X-Real-IP: 203.0.113.11) is NOT blocked
        resp_b1 = client.get("/api/v1/onboarding/me", headers={"X-Real-IP": "203.0.113.11"})
        assert resp_b1.status_code != 429

    # Valid Telegram initData isolates buckets by tg_id even from the same IP
    def _signed_init(uid: int) -> str:
        params = {
            "auth_date": str(int(time.time())),
            "query_id": f"q_{uid}",
            "user": json.dumps({"id": uid, "username": f"u_{uid}"}, separators=(",", ":")),
        }
        dcs = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        sk = std_hmac.new(b"WebAppData", settings.TG_BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        params["hash"] = std_hmac.new(sk, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
        return urllib.parse.urlencode(params)

    req_u1 = MagicMock(client=MagicMock(host="127.0.0.1"), cookies={}, headers={"x-telegram-init-data": _signed_init(1001)})
    req_u2 = MagicMock(client=MagicMock(host="127.0.0.1"), cookies={}, headers={"x-telegram-init-data": _signed_init(1002)})
    req_adm = MagicMock(client=MagicMock(host="127.0.0.1"), cookies={}, headers={"x-admin-token": "admin-rate-limit-secret-123"})

    k1, l1 = web_auth.get_rate_limit_bucket_key(req_u1, category="post", base_limit=60)
    k2, l2 = web_auth.get_rate_limit_bucket_key(req_u2, category="post", base_limit=60)
    ka, la = web_auth.get_rate_limit_bucket_key(req_adm, category="post", base_limit=60)

    assert k1 == "post:tg:1001" and l1 == 60
    assert k2 == "post:tg:1002" and l2 == 60
    assert ka.startswith("post:admin:") and la >= 300


@pytest.mark.asyncio
async def test_demo_grant_expiry_detected_by_stream_check(monkeypatch):
    from web.routers.system import stream_live_state
    from web.auth import AuthPrincipal

    calls = {"n": 0}

    async def _fake_get_active_demo_grant(tg_id: int):
        calls["n"] += 1
        return None  # Expired / revoked

    # Force immediate periodic check by advancing time.monotonic on second call
    mono_vals = iter([100.0, 120.0, 120.0])
    monkeypatch.setattr("web.routers.system.time.monotonic", lambda: next(mono_vals, 120.0))

    fake_req = MagicMock()
    fake_req.is_disconnected = AsyncMock(return_value=False)
    fake_req.state = SimpleNamespace(
        principal=AuthPrincipal(
            actor_type="demo",
            is_superadmin=False,
            tg_id=930001,
            account_id=1,
            account_status="active",
            role="demo",
            tier="demo",
            is_demo=True,
        ),
        sse_ticket_info=None,
    )

    with patch("core.demo_access.get_active_demo_grant", side_effect=_fake_get_active_demo_grant):
        resp = await stream_live_state(request=fake_req, account_id=1, once=False)
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, str) else chunk.decode("utf-8"))
            if "demo_expired" in chunks[-1]:
                break

    joined = "".join(chunks)
    assert "event: demo_expired" in joined
    assert "demo_revoked_or_expired" in joined
    assert calls["n"] >= 1
