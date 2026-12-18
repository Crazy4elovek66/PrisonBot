import asyncio
import hashlib
import hmac
import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from bot.handlers import bot_context
from core.config import settings
from core.database import (
    get_or_create_config,
    get_session,
    init_db,
    trip_katala_rubles_guard,
)
from tests._frontend_helpers import iter_frontend_js_files
from core.models import Account, AdminAuditLog, BotConfig
from core.module_registry import ModuleRegistry
from core.scheduler import SchedulerController, create_scheduler
from web.app import app
from web.auth import admin_login_rate_limiter
from workers.status_guard_worker import StatusGuardWorker
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def _build_tg_init_data(bot_token: str, user_id: int) -> str:
    params = {
        "auth_date": "1795820000",
        "query_id": "AAEAAAE",
        "user": json.dumps({"id": user_id, "first_name": "Test"}),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    params["hash"] = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(params)


@pytest.mark.asyncio
async def test_admin_auth_cookie_logout_bruteforce_and_acl(tmp_path, monkeypatch):
    db_path = tmp_path / "admin_auth.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000021", nickname="admin_tester"))

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "super_secret_admin_123")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:TEST_BOT_TOKEN")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 777000)
    admin_login_rate_limiter.clear_all()

    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. GET /admin & /admin/
            for route in ("/admin", "/admin/"):
                r = await client.get(route)
                assert r.status_code == 200
                assert "text/html" in r.headers.get("content-type", "")
                assert r.headers.get("cache-control") == "no-store"
                assert "Общак Бот - Админ-панель" in r.text

            # 2. Login with valid token -> HttpOnly SameSite=Strict cookie
            r_login = await client.post("/api/v1/admin/auth/login", json={"token": "super_secret_admin_123"})
            assert r_login.status_code == 200
            set_cookie = r_login.headers.get("set-cookie", "")
            assert "prisonbot_admin_session=" in set_cookie
            assert "HttpOnly" in set_cookie or "httponly" in set_cookie.lower()
            assert "samesite=strict" in set_cookie.lower()

            # 3. /auth/me & /overview work strictly by cookie (no X-Admin-Token)
            r_me = await client.get("/api/v1/admin/auth/me")
            assert r_me.status_code == 200
            assert r_me.json()["actor"] == "cookie_admin"

            r_ov = await client.get("/api/v1/admin/overview")
            assert r_ov.status_code == 200
            assert len(r_ov.json()["modules"]) == 10

            # 4. Logout clears cookie -> subsequent /overview returns 403
            r_out = await client.post("/api/v1/admin/auth/logout")
            assert r_out.status_code == 200
            r_ov_after = await client.get("/api/v1/admin/overview")
            assert r_ov_after.status_code == 403

            # 5. Non-admin Telegram initData gets 403
            foreign_init = _build_tg_init_data("123456:TEST_BOT_TOKEN", user_id=999999)
            r_foreign = await client.get("/api/v1/admin/overview", headers={"X-Telegram-Init-Data": foreign_init})
            assert r_foreign.status_code == 403

            # 6. Brute-force protection: 5 wrong attempts -> 6th returns 429
            admin_login_rate_limiter.clear_all()
            for idx in range(5):
                r_bad = await client.post(
                    "/api/v1/admin/auth/login",
                    json={"token": f"wrong_{idx}"},
                    headers={"X-Forwarded-For": "203.0.113.55"},
                )
                assert r_bad.status_code in (401, 429)
            r_6th = await client.post(
                "/api/v1/admin/auth/login",
                json={"token": "wrong_6"},
                headers={"X-Forwarded-For": "203.0.113.55"},
            )
            assert r_6th.status_code == 429
            assert int(r_6th.headers.get("retry-after", "0")) > 0
    finally:
        admin_login_rate_limiter.clear_all()
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_module_registry_master_switch_guards_and_audit(tmp_path, monkeypatch):
    db_path = tmp_path / "admin_ops.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000022", nickname="ops_tester"))
        session.add(BotConfig(account_id=1, auto_business=True, boss_buy_blocklist={"1": "limit"}))
    await trip_katala_rubles_guard(1, "Test katala guard", engine)

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "ops_token")
    orig_engine = bot_context.db_engine
    orig_sg = getattr(bot_context, "status_guard_worker", None)
    bot_context.db_engine = engine
    mock_sg = MagicMock()
    mock_sg._cooldown_until = 10**12
    bot_context.status_guard_worker = mock_sg

    try:
        headers = {"X-Admin-Token": "ops_token"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Overview has all 9 modules
            r_ov = await client.get("/api/v1/admin/overview", headers=headers)
            assert r_ov.status_code == 200
            keys = {m["key"] for m in r_ov.json()["modules"]}
            assert keys == {
                "routine", "boss", "prison", "social", "friend_outreach",
                "poker", "fartovy", "zaruby", "sled", "status_guard",
            }

            # 2. Toggle routine off -> preserves auto_business, skips ModuleRegistry.run_managed
            r_tog = await client.post("/api/v1/admin/modules/routine/toggle", json={"enabled": False}, headers=headers)
            assert r_tog.status_code == 200
            assert r_tog.json()["admin_enabled"] is False

            cfg = await get_or_create_config(1, engine)
            assert cfg.auto_business is True
            assert "routine" in (cfg.admin_disabled_modules or [])

            reg = ModuleRegistry()
            called = False

            async def _dummy_job():
                nonlocal called
                called = True
                return {"status": "ok"}

            res_skip = await reg.run_managed("routine", _dummy_job, account_id=1, db_engine=engine)
            assert called is False
            assert res_skip == {"status": "skipped", "reason": "disabled_by_admin"}

            # 3. Master switch
            r_ms = await client.post("/api/v1/admin/master-switch", json={"paused": True}, headers=headers)
            assert r_ms.status_code == 200
            assert r_ms.json()["is_paused"] is True

            # 4. Guards snapshot & reset
            r_g = await client.get("/api/v1/admin/guards", headers=headers)
            assert r_g.status_code == 200
            guards = {g["key"]: g for g in r_g.json()["guards"]}
            assert guards["katala_guard"]["status"] == "tripped"
            assert guards["boss_buy_blocklist"]["status"] == "tripped"
            assert guards["status_guard_cooldown"]["status"] == "cooldown"

            r_rst = await client.post("/api/v1/admin/guards/katala_guard/reset", headers=headers)
            assert r_rst.status_code == 200
            guards_after = {g["key"]: g for g in r_rst.json()["guards"]}
            assert guards_after["katala_guard"]["status"] == "ok"

            # 5. Audit log contains actions
            r_aud = await client.get("/api/v1/admin/audit?limit=50", headers=headers)
            assert r_aud.status_code == 200
            actions = [a["action"] for a in r_aud.json()["logs"]]
            assert "module_toggle" in actions
            assert "master_switch" in actions
            assert "guard_reset" in actions
    finally:
        bot_context.db_engine = orig_engine
        bot_context.status_guard_worker = orig_sg
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_status_guard_fixes_night_interval_trigger_and_shutdown(tmp_path, monkeypatch):
    db_path = tmp_path / "sg_fixes.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    msk_now = datetime.now(timezone(timedelta(hours=3)))
    start_h = msk_now.hour
    end_h = (msk_now.hour + 2) % 24
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000023", nickname="sg_fix"))
        session.add(BotConfig(
            account_id=1,
            status_guard_enabled=True,
            status_guard_text="Тест",
            status_guard_interval_minutes=25,
            sleep_mode_enabled=True,
            sleep_start_hour=start_h,
            sleep_end_hour=end_h,
        ))

    player_api = MagicMock()
    player_api.get_status_message = AsyncMock(return_value="Старое")
    sg_worker = StatusGuardWorker(account_id=1, player_api=player_api, db_engine=engine)

    # 1. Night mode skips run_cycle
    res = await sg_worker.run_cycle(force=False)
    assert res == {"status": "skipped", "reason": "night_mode"}

    # 2. create_scheduler uses status_guard_interval_minutes=25 (not 10)
    rw = MagicMock()
    rw.account_id = 1
    scheduler = create_scheduler(
        routine_worker=rw,
        status_guard_worker=sg_worker,
        status_guard_interval_minutes=25,
    )
    job = scheduler.get_job("acc_1_status_guard")
    assert job is not None
    assert int(job.trigger.interval.total_seconds() // 60) == 25

    # 3. SchedulerController.shutdown cancels _immediate_status_guard_task
    ctrl: SchedulerController = scheduler.controller
    dummy_task = asyncio.create_task(asyncio.sleep(10))
    ctrl._immediate_status_guard_task = dummy_task
    ctrl.shutdown()
    await asyncio.sleep(0)
    assert dummy_task.cancelled()

    # 4. PATCH /api/v1/admin/status-guard triggers trigger_status_guard_now on enabled=True
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "sg_tok")
    orig_engine = bot_context.db_engine
    orig_ctrl = getattr(bot_context, "scheduler_controller", None)
    bot_context.db_engine = engine
    mock_ctrl = MagicMock()
    mock_ctrl.trigger_status_guard_now = MagicMock()
    mock_ctrl.reschedule_status_guard = MagicMock()
    bot_context.scheduler_controller = mock_ctrl
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.patch(
                "/api/v1/admin/status-guard",
                json={"enabled": True, "text": "Новая мысль"},
                headers={"X-Admin-Token": "sg_tok"},
            )
            assert r.status_code == 200
            mock_ctrl.trigger_status_guard_now.assert_called_once()
    finally:
        bot_context.db_engine = orig_engine
        bot_context.scheduler_controller = orig_ctrl
        await dispose_test_pg_engine(engine)


def test_admin_static_zero_emoji_and_sw_exclusion():
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u23F0-\u23FF\u2B50\u25B6]")
    for fpath in (
        Path("web/static/admin/index.html"),
        Path("web/static/admin/admin.js"),
        *iter_frontend_js_files(),
    ):
        txt = fpath.read_text(encoding="utf-8")
        assert not emoji_re.findall(txt), f"Найдены emoji в {fpath}: {emoji_re.findall(txt)}"
    sw = Path("web/static/sw.js").read_text(encoding="utf-8")
    assert "/admin" in sw and "/api/v1/admin/" in sw


@pytest.mark.asyncio
async def test_module_registry_24h_counters_from_real_action_types(tmp_path, monkeypatch):
    """Проверяет ненулевые счетчики 24ч в /api/v1/admin/overview по реальным action_type из ActionLog."""
    from core.models import ActionLog

    db_path = tmp_path / "mod_24h.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    now = datetime.utcnow()
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000034", nickname="mod24_tester"))
        session.add_all([
            ActionLog(account_id=1, action_type="boss_melee_hit", endpoint="/api/boss/use-weapon", status_code=200, success=True, created_at=now - timedelta(minutes=10)),
            ActionLog(account_id=1, action_type="boss_melee_hit", endpoint="/api/boss/use-weapon", status_code=400, success=False, created_at=now - timedelta(minutes=9)),
            ActionLog(account_id=1, action_type="collect_podogrev", endpoint="/api/player/podogrev", status_code=200, success=True, created_at=now - timedelta(minutes=8)),
            ActionLog(account_id=1, action_type="auto_harknut", endpoint="/api/player/spit", status_code=200, success=True, created_at=now - timedelta(minutes=7)),
            ActionLog(account_id=1, action_type="prison_work", endpoint="/api/prison/work", status_code=200, success=True, created_at=now - timedelta(minutes=6)),
            ActionLog(account_id=1, action_type="accept_friend", endpoint="/api/friend/accept", status_code=200, success=True, created_at=now - timedelta(minutes=5)),
            ActionLog(account_id=1, action_type="status_guard_enforce", endpoint="/api/player/set-status", status_code=200, success=True, created_at=now - timedelta(minutes=4)),
        ])

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "mod24_tok")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/api/v1/admin/overview", headers={"X-Admin-Token": "mod24_tok"})
            assert r.status_code == 200
            mods = {m["key"]: m for m in r.json()["modules"]}
            assert mods["boss"]["runs_24h"] == 2
            assert mods["boss"]["ok_24h"] == 1
            assert mods["boss"]["errors_24h"] == 1
            assert mods["routine"]["runs_24h"] == 2
            assert mods["prison"]["runs_24h"] == 1
            assert mods["social"]["runs_24h"] == 1
            assert mods["status_guard"]["runs_24h"] == 1
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_admin_status_guard_users_table_db_only_and_rbac(monkeypatch):
    from datetime import datetime, timedelta
    from pathlib import Path
    from core.models import SessionData

    engine = await create_test_pg_engine()
    await init_db(engine)
    now = datetime.utcnow()
    async with get_session(engine) as session:
        a1 = Account(id=1, phone="+79990000101", nickname="AuthAdmin", game_user_id=101, owner_tg_id=501, role="superadmin")
        a2 = Account(id=2, phone="+79990000102", nickname="AuthUser", game_user_id=102, owner_tg_id=502, role="user")
        a3 = Account(id=3, phone="+79990000103", nickname="UnauthUser", game_user_id=103, owner_tg_id=503, role="user")
        session.add_all([a1, a2, a3])
        await session.flush()

        # Только a1 и a2 авторизованы (имеют токены в SessionData)
        session.add_all([
            SessionData(account_id=1, access_token="tok_1"),
            SessionData(account_id=2, refresh_token="ref_2"),
            SessionData(account_id=3, access_token=None, refresh_token=None, init_data=None),
        ])
        session.add_all([
            BotConfig(
                account_id=1,
                thoughts_custom_text="Личный админский",
                thoughts_last_seen_text="Личный админский",
                thoughts_last_checked_at=now - timedelta(minutes=1),
                thoughts_last_applied_at=now - timedelta(minutes=2),
            ),
            BotConfig(
                account_id=2,
                thoughts_custom_text="Фармлю",
                thoughts_short_signature="Качает @obwak_bot",
                thoughts_full_phrase="Хата качается сама, я отдыхаю @obwak_bot",
                thoughts_last_seen_text="Фармлю | Качает @obwak_bot",
                thoughts_last_checked_at=now,
                thoughts_last_applied_at=now - timedelta(minutes=5),
            ),
            BotConfig(
                account_id=3,
                thoughts_last_seen_text="Не должен попасть",
            ),
        ])
        await session.commit()

    from core.status_guard_settings import set_global_status_guard_enabled
    await set_global_status_guard_enabled(True, engine=engine, sync_all_configs=True)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "sg_users_tok")
    orig_engine = bot_context.db_engine
    orig_player_api = bot_context.player_api
    # Гарантируем, что игровой API НЕ вызывается при открытии /api/v1/admin/status-guard
    fake_api = MagicMock()
    fake_api.get_status_message = AsyncMock(side_effect=AssertionError("Game API must not be called"))
    fake_api.get_me = AsyncMock(side_effect=AssertionError("Game API must not be called"))
    bot_context.db_engine = engine
    bot_context.player_api = fake_api
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_unauth = await client.get("/api/v1/admin/status-guard")
            assert r_unauth.status_code in (401, 403)

            r_ok = await client.get("/api/v1/admin/status-guard", headers={"X-Admin-Token": "sg_users_tok"})
            assert r_ok.status_code == 200
            data = r_ok.json()
            assert data["authorized_accounts"] == 2
            users = data["users"]
            assert [u["account_id"] for u in users] == [2, 1]

            u2, u1 = users[0], users[1]
            assert u2["display_name"] == "AuthUser"
            assert u2["exempt"] is False
            assert u2["mode"] == "signature"
            assert u2["current_thought"] == "Фармлю | Качает @obwak_bot"
            assert u2["target_thought"] == "Фармлю | Качает @obwak_bot"
            assert u2["is_synced"] is True
            assert u2["last_checked_at"] is not None

            assert u1["display_name"] == "AuthAdmin"
            assert u1["is_admin"] is True
            assert u1["exempt"] is True
            assert u1["mode"] == "admin"
            assert u1["is_synced"] is True

        fake_api.get_status_message.assert_not_awaited()
        fake_api.get_me.assert_not_awaited()
    finally:
        bot_context.db_engine = orig_engine
        bot_context.player_api = orig_player_api
        await dispose_test_pg_engine(engine)

    root = Path(__file__).resolve().parent.parent
    admin_html = (root / "web" / "static" / "admin" / "index.html").read_text(encoding="utf-8")
    admin_js = (root / "web" / "static" / "admin" / "admin.js").read_text(encoding="utf-8")
    assert 'id="admin-status-guard-users-card"' in admin_html
    assert 'id="sg-users-table"' in admin_html
    assert 'id="sg-users-tbody"' in admin_html
    assert "renderStatusGuardUsersTable" in admin_js
    assert "escapeHtml" in admin_js


@pytest.mark.asyncio
async def test_admin_global_status_guard_switch_syncs_all_and_new_accounts(monkeypatch):
    from core.models import SessionData
    from core.status_guard_settings import get_global_status_guard_enabled

    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        a1 = Account(id=1, phone="+79990000201", nickname="Acc1", role="superadmin")
        a2 = Account(id=2, phone="+79990000202", nickname="Acc2", role="user")
        session.add_all([a1, a2])
        await session.flush()
        session.add_all([
            SessionData(account_id=1, access_token="t1"),
            SessionData(account_id=2, access_token="t2"),
        ])
        session.add_all([
            BotConfig(account_id=1, status_guard_enabled=False),
            BotConfig(account_id=2, status_guard_enabled=False),
        ])
        await session.commit()

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "sg_global_tok")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Включаем глобальный тумблер через POST /api/v1/admin/status-guard
            r_on = await client.post(
                "/api/v1/admin/status-guard",
                headers={"X-Admin-Token": "sg_global_tok"},
                json={"enabled": True},
            )
            assert r_on.status_code == 200
            assert await get_global_status_guard_enabled(engine=engine) is True

            g1 = await client.get("/api/v1/admin/status-guard", headers={"X-Admin-Token": "sg_global_tok"})
            assert g1.status_code == 200
            assert g1.json()["enabled"] is True
            assert g1.json()["enabled_accounts"] == 2

            # 2. Выключаем через POST /api/v1/admin/status-guard
            r_off = await client.post(
                "/api/v1/admin/status-guard",
                headers={"X-Admin-Token": "sg_global_tok"},
                json={"enabled": False},
            )
            assert r_off.status_code == 200
            assert await get_global_status_guard_enabled(engine=engine) is False

            g2 = await client.get("/api/v1/admin/status-guard", headers={"X-Admin-Token": "sg_global_tok"})
            assert g2.status_code == 200
            assert g2.json()["enabled"] is False
            assert g2.json()["enabled_accounts"] == 0
            assert all(u["mode"] == "disabled" and u["guard_enabled"] is False for u in g2.json()["users"])

            # 3. Новый аккаунт, созданный при enabled=False, получает status_guard_enabled=False
            async with get_session(engine) as session:
                a3 = Account(id=3, phone="+79990000203", nickname="Acc3", role="user")
                session.add(a3)
                await session.commit()
            c3 = await get_or_create_config(3, engine)
            assert c3.status_guard_enabled is False
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)


def test_admin_js_render_status_guard_users_table_no_reference_error():
    import json
    import re
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    admin_js = (root / "web" / "static" / "admin" / "admin.js").read_text(encoding="utf-8").replace("\r\n", "\n")

    m_esc = re.search(r"function escapeHtml\(value\) \{[\s\S]*?\n\}", admin_js)
    m_fmt = re.search(r"function fmtMsk\([^\)]*\) \{[\s\S]*?\n\}", admin_js)
    m_fn = re.search(r"function renderStatusGuardUsersTable\(users, authCount\) \{[\s\S]*?\n\}", admin_js)
    assert m_esc and m_fn

    fmt_code = m_fmt.group(0) if m_fmt else "function fmtMsk(v) { return v || '-'; }"
    js_code = (
        m_esc.group(0)
        + "\n"
        + fmt_code
        + "\n"
        + m_fn.group(0)
        + """
const countEl = { textContent: "" };
const tbody = { innerHTML: "" };
global.document = {
  getElementById: (id) => (id === "sg-users-auth-count" ? countEl : id === "sg-users-tbody" ? tbody : null),
};
renderStatusGuardUsersTable([
  {
    account_id: 1,
    display_name: "<script>alert(1)</script>",
    game_user_id: null,
    owner_tg_id: 437225657,
    is_admin: true,
    exempt: true,
    is_paused: false,
    guard_enabled: true,
    mode: "admin",
    current_thought: "<b>Привет</b>",
    target_thought: "<b>Привет</b>",
    is_synced: true,
    last_checked_at: null,
    last_applied_at: null,
  },
  {
    account_id: 2,
    display_name: "Обычный",
    game_user_id: "202",
    owner_tg_id: 999,
    is_admin: false,
    exempt: false,
    is_paused: false,
    guard_enabled: true,
    mode: "signature",
    current_thought: null,
    target_thought: "Качает @obwak_bot",
    is_synced: false,
    last_checked_at: "2026-12-04T10:00:00Z",
    last_applied_at: null,
  },
], 2);
console.log(JSON.stringify({ countText: countEl.textContent, html: tbody.innerHTML }));
"""
    )
    proc = subprocess.run(["node"], input=js_code, capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout.strip())
    assert res["countText"] == "Авторизовано: 2"
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in res["html"]
    assert "<script>alert(1)</script>" not in res["html"]
    assert "&lt;b&gt;Привет&lt;/b&gt;" in res["html"]
    assert "Исключен (Админ)" in res["html"]


@pytest.mark.asyncio
async def test_status_guard_header_counters_and_msk_timezone(monkeypatch):
    from datetime import datetime
    import httpx
    from bot.handlers import bot_context
    from core.config import settings
    from core.db.engine import get_session, init_db
    from core.models import Account, BotConfig, SessionData
    from core.status_guard_settings import set_global_status_guard_enabled
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
    from web.app import create_app

    engine = await create_test_pg_engine()
    app = create_app()
    orig_engine = bot_context.db_engine
    try:
        await init_db(engine)
        await set_global_status_guard_enabled(True, engine=engine, sync_all_configs=False)
        enforced_utc = datetime(2026, 12, 4, 19, 24, 18)
        async with get_session(engine) as session:
            session.add_all([
                Account(id=1, phone="+79990000301", nickname="Кодер", role="superadmin", owner_tg_id=437225657),
                Account(id=2, phone="+79990000302", nickname="wick_mode", role="user", owner_tg_id=888111),
            ])
            await session.flush()
            session.add_all([
                SessionData(account_id=1, access_token="tok_adm"),
                SessionData(account_id=2, access_token="tok_usr"),
            ])
            session.add_all([
                BotConfig(
                    account_id=1,
                    status_guard_enabled=True,
                    status_guard_text="Самые шустрые уже кайфуют @obwak_bot",
                    status_guard_last_observed="B" * 55,
                    thoughts_last_seen_text="B" * 55,
                    thoughts_last_applied_at=enforced_utc,
                    status_guard_last_enforced_at=enforced_utc,
                ),
                BotConfig(
                    account_id=2,
                    status_guard_enabled=True,
                    thoughts_short_signature="@obwak_bot",
                    thoughts_full_phrase="Все по красоте и на автомате @obwak_bot",
                    status_guard_last_observed="Все по красоте и на автомате @obwak_bot",
                    thoughts_last_seen_text="Все по красоте и на автомате @obwak_bot",
                    thoughts_last_applied_at=enforced_utc,
                    status_guard_last_enforced_at=enforced_utc,
                ),
            ])
            await session.commit()

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "sg_cnt_tok")
        bot_context.db_engine = engine
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/api/v1/admin/status-guard", headers={"X-Admin-Token": "sg_cnt_tok"})
            assert r.status_code == 200
            data = r.json()
            assert data["applied_accounts"] == 1
            assert data["lastEnforcedAt"] == "2026-12-04T19:24:18Z"
            adm_u = next(u for u in data["users"] if u["account_id"] == 1)
            assert adm_u["last_applied_at"] == "2026-12-04T19:24:18Z"
            assert adm_u["is_synced"] is False
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_pending_auth_onboarding_status_guard_exclusion_snapshot_and_start_guard(monkeypatch):
    from datetime import datetime
    import httpx
    from bot.handlers import bot_context
    from core.admin_observer import collect_lifecycle_account_counts
    from core.admin_snapshot import build_admin_diagnostic_snapshot_md
    from core.config import settings
    from core.db.engine import get_session, init_db
    from core.models import Account, BotConfig, Notification, SessionData
    from core.runtime_registry import AccountRuntime, AccountRuntimeRegistry
    from core.status_guard_settings import set_global_status_guard_enabled
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
    from web.app import create_app

    engine = await create_test_pg_engine()
    app = create_app()
    orig_engine = bot_context.db_engine
    try:
        await init_db(engine)
        await set_global_status_guard_enabled(True, engine=engine, sync_all_configs=False)
        now_dt = datetime.utcnow()
        async with get_session(engine) as session:
            session.add_all([
                Account(id=1, phone="+79990000401", nickname="Кодер", role="superadmin", owner_tg_id=437225657, status="active", is_active=True),
                Account(id=2, phone="+79990000402", nickname="wick_mode", role="user", owner_tg_id=888222, status="active", is_active=True),
                Account(
                    id=4,
                    phone="tg:6510303508",
                    nickname="Oleg Lavrov",
                    owner_tg_id=6510303508,
                    owner_username="Oleglv24",
                    role="user",
                    status="pending_auth",
                    is_active=True,
                    terms_accepted_at=now_dt,
                    terms_version="v1",
                ),
            ])
            await session.flush()
            session.add_all([
                SessionData(account_id=1, access_token="tok_1"),
                SessionData(account_id=2, access_token="tok_2"),
            ])
            session.add_all([
                BotConfig(account_id=1, status_guard_enabled=True),
                BotConfig(account_id=2, status_guard_enabled=True),
                BotConfig(account_id=4, status_guard_enabled=True),
            ])
            session.add(Notification(account_id=4, category="system", title="Приняты условия", subtitle="v1"))
            await session.commit()

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "pa_test_tok")
        bot_context.db_engine = engine
        headers = {"X-Admin-Token": "pa_test_tok"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. StatusGuard исключает pending_auth #4 из таблицы и из знаменателя (2 из 2, а не 2 из 3)
            r_sg = await client.get("/api/v1/admin/status-guard", headers=headers)
            assert r_sg.status_code == 200
            sg = r_sg.json()
            assert sg["total_accounts"] == 2
            assert sg["authorized_accounts"] == 2
            assert sg["enabled_accounts"] == 2
            assert [u["account_id"] for u in sg["users"]] == [1, 2]

            # 2. /admin/accounts показывает #4 с офертой, но без игровой сессии
            r_acc = await client.get("/api/v1/admin/accounts", headers=headers)
            assert r_acc.status_code == 200
            acc_data = r_acc.json()
            assert acc_data["summary"]["registered_accounts"] == 3
            assert acc_data["summary"]["authorized_accounts"] == 2
            assert acc_data["summary"]["pending_auth_accounts"] == 1
            acc4 = next(a for a in acc_data["accounts"] if a["id"] == 4)
            assert acc4["terms_accepted_at"] is not None
            assert acc4["terms_version"] == "v1"
            assert acc4["has_game_session"] is False

            # 3. Кнопка Старт (resume) для #4 без игровой сессии возвращает понятный 400, а не 500
            r_start = await client.post("/api/v1/admin/accounts/4/action", headers=headers, json={"action": "resume"})
            assert r_start.status_code == 400
            assert "сессии" in r_start.json()["detail"].lower()

            # 4. Журнал пользовательских действий динамически работает для account_id=4
            r_ua = await client.get("/api/v1/admin/audit/user-actions?account_id=4", headers=headers)
            assert r_ua.status_code == 200
            assert len(r_ua.json()["items"]) == 1
            assert r_ua.json()["items"][0]["account_id"] == 4

            # 5. Слепок (.md) и AdminObserver совпадают по счетчикам авторизованных (2)
            reg = AccountRuntimeRegistry()
            reg.register(1, AccountRuntime(account_id=1, db_engine=engine))
            reg.register(2, AccountRuntime(account_id=2, db_engine=engine))
            auth_cnt, act_cnt = await collect_lifecycle_account_counts(db_engine=engine, registry=reg)
            assert auth_cnt == 2 and act_cnt == 2

            md = await build_admin_diagnostic_snapshot_md(engine=engine)
            assert "Аккаунтов всего: `2`" in md

            # 6. После сохранения SessionData для #4 он автоматически появляется в StatusGuard (без рестарта)
            async with get_session(engine) as session:
                session.add(SessionData(account_id=4, init_data="query_id=4&hash=ok"))
                await session.commit()
            r_sg2 = await client.get("/api/v1/admin/status-guard", headers=headers)
            assert r_sg2.status_code == 200
            assert r_sg2.json()["total_accounts"] == 3
            assert r_sg2.json()["authorized_accounts"] == 3
            assert {u["account_id"] for u in r_sg2.json()["users"]} == {1, 2, 4}
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_webapp_open_tracking_admin_format_and_inline_inputs(monkeypatch):
    """Проверяет трекинг last_webapp_open_at (изоляция + throttle), формат админки и CSS инлайн-полей."""
    from datetime import datetime, timezone
    from pathlib import Path
    from httpx import AsyncClient, ASGITransport
    from core.config import settings
    from core.database import init_db, get_session
    from core.db.accounts_repo import touch_webapp_open, _webapp_open_throttle_mono
    from core.models import Account
    from web.app import app
    from bot.handlers import bot_context

    engine = await create_test_pg_engine("webapp_open_admin")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    _webapp_open_throttle_mono.clear()
    try:
        await init_db(engine)
        async with get_session(engine) as session:
            session.add_all([
                Account(id=1, phone="tg_1", owner_tg_id=101, owner_username="u1", role="superadmin", status="active"),
                Account(id=2, phone="tg_2", owner_tg_id=202, owner_username="u2", role="user", status="active"),
            ])
            await session.commit()

        t1 = datetime(2026, 12, 12, 16, 20, tzinfo=timezone.utc)  # 19:20 MSK
        assert await touch_webapp_open(1, opened_at=t1, throttle_sec=60.0, engine=engine) is True
        # Повторный вызов в пределах 60с блокируется throttle
        assert await touch_webapp_open(1, opened_at=t1, throttle_sec=60.0, engine=engine) is False
        # Другой аккаунт изолирован и не заблокирован throttle первого
        assert await touch_webapp_open(2, opened_at=t1, throttle_sec=60.0, engine=engine) is True

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "ci-test-admin-token")
        headers = {"X-Admin-Token": "ci-test-admin-token"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Сбросим #2 в None для проверки формата '-' в админке
            async with get_session(engine) as session:
                acc2 = await session.get(Account, 2)
                acc2.last_webapp_open_at = None
                await session.commit()

            r_acc = await client.get("/api/v1/admin/accounts", headers=headers)
            assert r_acc.status_code == 200
            accs = {a["id"]: a for a in r_acc.json()["accounts"]}
            assert not str(accs[1]["first_login_msk"]).endswith("МСК")
            assert accs[1]["last_webapp_open_msk"] == "12.12.2026 19:20"
            assert accs[2]["last_webapp_open_at"] is None
            assert accs[2]["last_webapp_open_msk"] is None

        admin_js = Path("web/static/admin/admin.js").read_text(encoding="utf-8")
        assert "Первый вход:" in admin_js
        assert "Последнее открытие:" in admin_js

        styles_css = Path("web/static/styles.css").read_text(encoding="utf-8")
        winter_css = Path("web/static/theme_winter.css").read_text(encoding="utf-8")
        for cls in (".input,", ".text-input,", ".combo-search-input,", ".input-sm,", ".text-input-sm"):
            assert cls in styles_css
            assert cls.rstrip(",") in winter_css
    finally:
        _webapp_open_throttle_mono.clear()
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_sprint25_account_classification_overview_and_badge_css(monkeypatch):
    from datetime import datetime, timedelta
    from pathlib import Path
    from httpx import ASGITransport, AsyncClient
    from core.config import settings
    from core.database import get_session, init_db
    from core.db.accounts_repo import get_account_classification_stats
    from core.models import Account, SessionData
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
    from web.app import app
    from bot.handlers import bot_context

    engine = await create_test_pg_engine("sprint25_cls")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    try:
        await init_db(engine)
        now = datetime.utcnow()
        async with get_session(engine) as session:
            session.add_all([
                Account(id=1, phone="tg_1", owner_tg_id=101, role="superadmin", status="active", is_active=True),
                Account(id=2, phone="tg_2", owner_tg_id=102, role="user", status="paused", is_active=True),
                Account(id=3, phone="tg_3", owner_tg_id=103, role="user", status="pending_auth", is_active=True, created_at=now - timedelta(minutes=10)),
                Account(id=4, phone="tg_4", owner_tg_id=104, role="user", status="waitlisted", is_active=False, priority_score=100),
                Account(id=5, phone="tg_5", owner_tg_id=105, role="user", status="waitlisted", is_active=False, priority_score=0),
                SessionData(account_id=1, access_token="tok_1"),
                SessionData(account_id=2, access_token="tok_2"),
            ])
            await session.commit()

        stats = await get_account_classification_stats(engine=engine)
        assert stats["registered_accounts"] == 5
        assert stats["authorized_accounts"] == 2
        assert stats["active_accounts"] == 1
        assert stats["paused_accounts"] == 1
        assert stats["pending_auth_accounts"] == 1
        assert stats["waitlisted_accounts"] == 2

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "ci-test-admin-token")
        headers = {"X-Admin-Token": "ci-test-admin-token"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_ov = await client.get("/api/v1/admin/overview", headers=headers)
            assert r_ov.status_code == 200
            ov = r_ov.json()
            assert ov["accounts_total"] == 5
            assert ov["pending_auth_accounts"] == 1
            assert ov["waitlisted_accounts"] == 2
            assert ov["active_accounts"] == 1
            assert ov["paused_accounts"] == 1
            assert isinstance(ov.get("slots"), dict)

            r_acc = await client.get("/api/v1/admin/accounts", headers=headers)
            assert r_acc.status_code == 200
            accs = {a["id"]: a for a in r_acc.json()["accounts"]}
            assert accs[3]["pending_auth_expires_in_sec"] is not None
            assert 2500 <= accs[3]["pending_auth_expires_in_sec"] <= 3600

        css_txt = Path("web/static/admin/admin.css").read_text(encoding="utf-8")
        assert ".admin-sg-mode-badge" in css_txt
        assert "white-space: nowrap;" in css_txt
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_sprint25_waitlist_closed_loop_cleanup_delete_and_slots_expand(monkeypatch):
    from datetime import datetime, timedelta
    from unittest.mock import AsyncMock
    from httpx import ASGITransport, AsyncClient
    from core.config import settings
    from core.database import get_session, init_db
    from core.db.accounts_repo import cleanup_stale_pending_auth_accounts, get_account_by_id
    from core.models import Account, SessionData
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
    from web.app import app
    from bot.handlers import bot_context

    engine = await create_test_pg_engine("sprint25_waitlist")
    orig_engine = bot_context.db_engine
    orig_bot = getattr(bot_context, "bot", None)
    orig_max_slots = settings.MAX_ACTIVE_USER_SLOTS
    bot_context.db_engine = engine
    fake_bot = AsyncMock()
    bot_context.bot = fake_bot
    monkeypatch.setattr(settings, "WEBAPP_PUBLIC_URL", "https://example.test/app")
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "ci-test-admin-token")
    try:
        await init_db(engine)
        now = datetime.utcnow()
        async with get_session(engine) as session:
            session.add_all([
                Account(id=1, phone="tg_1", owner_tg_id=101, role="superadmin", status="active", is_active=True),
                Account(
                    id=2,
                    phone="tg_2",
                    owner_tg_id=202,
                    role="user",
                    status="pending_auth",
                    is_active=True,
                    terms_accepted_at=None,
                    waitlist_notified_at=now - timedelta(seconds=3700),
                ),
                Account(id=3, phone="tg_3", owner_tg_id=303, role="user", status="waitlisted", is_active=False, priority_score=100, waitlist_joined_at=now - timedelta(minutes=10)),
                Account(id=4, phone="tg_4", owner_tg_id=404, role="user", status="waitlisted", is_active=False, priority_score=50, waitlist_joined_at=now - timedelta(minutes=5)),
                Account(id=5, phone="tg_5", owner_tg_id=505, role="user", status="waitlisted", is_active=False, priority_score=10, waitlist_joined_at=now - timedelta(minutes=1)),
                SessionData(account_id=1, access_token="tok_1"),
            ])
            await session.commit()

        monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 1)

        # 1) cleanup_stale_pending_auth_accounts удаляет #2 (terms_accepted_at=None) и продвигает #3 с уведомлением
        removed = await cleanup_stale_pending_auth_accounts(engine=engine, ttl_seconds=3600, now=now, bot=fake_bot)
        assert [r["id"] for r in removed] == [2]
        acc3 = await get_account_by_id(3, engine=engine)
        assert acc3 is not None and acc3.status == "pending_auth"
        assert acc3.waitlist_notified_at is not None
        assert fake_bot.send_message.await_count == 1
        assert fake_bot.send_message.await_args.kwargs["chat_id"] == 303
        assert fake_bot.send_message.await_args.kwargs["reply_markup"] is not None

        # 2) DELETE /accounts/3 освобождает слот -> продвигается #4 с уведомлением
        headers = {"X-Admin-Token": "ci-test-admin-token"}
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            r_del = await client.delete("/api/v1/admin/accounts/3", headers=headers)
            assert r_del.status_code == 200
            del_body = r_del.json()
            assert len(del_body["promoted_from_waitlist"]) == 1
            assert del_body["promoted_from_waitlist"][0]["id"] == 4
            assert fake_bot.send_message.await_count == 2
            assert fake_bot.send_message.await_args.kwargs["chat_id"] == 404

            # 3) Увеличение лимита слотов с 1 до 3 -> продвигается #5 с уведомлением
            # Предварительно добавим еще одного в очередь (#6), чтобы проверить продвижение сразу двоих
            async with get_session(engine) as session:
                session.add(Account(id=6, phone="tg_6", owner_tg_id=606, role="user", status="waitlisted", is_active=False, priority_score=0, waitlist_joined_at=now))
                await session.commit()

            r_cfg = await client.post("/api/v1/admin/slots/config", json={"max_active_user_slots": 3}, headers=headers)
            assert r_cfg.status_code == 200
            cfg_body = r_cfg.json()
            promoted_ids = [p["id"] for p in cfg_body["promoted_from_waitlist"]]
            assert promoted_ids == [5, 6]
            assert fake_bot.send_message.await_count == 4
    finally:
        settings.MAX_ACTIVE_USER_SLOTS = orig_max_slots
        bot_context.bot = orig_bot
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)
