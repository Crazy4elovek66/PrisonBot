import hashlib
import hmac
import json
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from bot.handlers import bot_context
from client.api.player import MAX_STATUS_MESSAGE_LENGTH, PlayerAPI
from core.config import settings
from core.database import get_or_create_config, get_session, init_db
from core.models import Account, ActionLog, BotConfig
from core.server_health import server_health_monitor
from web.app import app
from workers.status_guard_worker import StatusGuardWorker
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account

ROOT = Path(__file__).resolve().parent.parent


def _build_tg_init_data(user_id: int, bot_token: str) -> str:
    user_json = json.dumps({"id": user_id, "first_name": "Tester"}, separators=(",", ":"))
    params = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": user_json,
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = calc_hash
    return urllib.parse.urlencode(params)


@pytest.mark.asyncio
async def test_player_api_status_message_contract():
    mock_http = AsyncMock()
    resp_ok = MagicMock()
    resp_ok.json.return_value = {"success": True, "statusMessage": "Держу общак"}
    resp_ok.raise_for_status = MagicMock()
    mock_http.post = AsyncMock(return_value=resp_ok)

    api = PlayerAPI(http_client=mock_http)
    res = await api.update_status_message("  Держу\nобщак  ")
    assert res["statusMessage"] == "Держу общак"
    mock_http.post.assert_awaited_once_with("/api/player/set-status", json={"text": "Держу общак"})

    with pytest.raises(ValueError):
        await api.update_status_message("x" * (MAX_STATUS_MESSAGE_LENGTH + 1))


@pytest.mark.asyncio
async def test_status_guard_worker_lifecycle(tmp_path, monkeypatch):
    db_path = tmp_path / "sg_worker.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000001", nickname="test"))

    async with get_session(engine) as session:
        cfg = await get_or_create_config(1, engine)
        assert cfg.status_guard_enabled is False

    player_api = AsyncMock()
    player_api.get_status_message = AsyncMock(return_value="Чужая мысль")
    player_api.update_status_message = AsyncMock(return_value={"success": True, "statusMessage": "Моя мысль"})
    state_hub = MagicMock()

    worker = StatusGuardWorker(account_id=1, player_api=player_api, db_engine=engine, state_hub=state_hub)

    # 1. Disabled -> skipped
    res_disabled = await worker.run_cycle()
    assert res_disabled["reason"] == "disabled"
    player_api.get_status_message.assert_not_awaited()

    # Enable & set target
    async with get_session(engine) as session:
        from sqlalchemy import update
        await session.execute(
            update(BotConfig)
            .where(BotConfig.account_id == 1)
            .values(status_guard_enabled=True, status_guard_text="Моя мысль", is_paused=True)
        )

    # 2. Paused -> skipped
    res_paused = await worker.run_cycle()
    assert res_paused["reason"] == "paused"

    # Unpause
    async with get_session(engine) as session:
        from sqlalchemy import update
        await session.execute(update(BotConfig).where(BotConfig.account_id == 1).values(is_paused=False))

    # 3. Maintenance -> skipped
    with monkeypatch.context() as mp:
        mp.setattr(type(server_health_monitor), "is_maintenance", property(lambda self: True))
        res_maint = await worker.run_cycle()
        assert res_maint["reason"] == "maintenance"

    # 4. Mismatch -> enforces and logs ActionLog + notifies StateHub
    res_enforced = await worker.run_cycle()
    assert res_enforced["status"] == "ok"
    assert res_enforced["enforced"] is True
    player_api.update_status_message.assert_awaited_once_with("Моя мысль")
    state_hub.notify_mutation.assert_called_once()

    async with get_session(engine) as session:
        logs = (await session.execute(select(ActionLog).where(ActionLog.action_type == "status_guard_enforce"))).scalars().all()
        assert len(logs) == 1
        assert logs[0].details["target"] == "Моя мысль"

    # 5. Match -> does not call update_status_message again
    player_api.get_status_message = AsyncMock(return_value="Моя мысль")
    player_api.update_status_message.reset_mock()
    res_match = await worker.run_cycle()
    assert res_match["status"] == "ok"
    assert res_match["enforced"] is False
    player_api.update_status_message.assert_not_awaited()

    # 6. Error -> sets cooldown >= 120s
    player_api.get_status_message = AsyncMock(side_effect=RuntimeError("boom"))
    res_err = await worker.run_cycle()
    assert res_err["status"] == "error"
    res_cd = await worker.run_cycle()
    assert res_cd["reason"] == "cooldown"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_admin_status_guard_endpoints_and_acl(tmp_path, monkeypatch):
    db_path = tmp_path / "sg_api.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000001", nickname="test"))

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_admin_token")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:TEST_BOT_TOKEN")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 999001)

    orig_engine = bot_context.db_engine
    orig_player_api = bot_context.player_api
    orig_sg_worker = getattr(bot_context, "status_guard_worker", None)

    mock_player_api = AsyncMock()
    mock_player_api.get_status_message = AsyncMock(return_value="Игровая мысль")
    mock_player_api.update_status_message = AsyncMock(return_value={"success": True, "statusMessage": "Новая мысль"})

    bot_context.db_engine = engine
    bot_context.player_api = mock_player_api
    bot_context.status_guard_worker = StatusGuardWorker(account_id=1, player_api=mock_player_api, db_engine=engine)

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            admin_headers = {"X-Admin-Token": "test_admin_token"}

            # 1. Admin gets is_admin=True in /state
            st_admin = await client.get("/api/v1/state?force=true", headers=admin_headers)
            assert st_admin.status_code == 200
            assert st_admin.json()["is_admin"] is True

            # 2. Non-admin (when ADMIN_TG_ID=0, validate_telegram_init_data passes verify_admin,
            #    but is_admin_request MUST return False because ADMIN_TG_ID <= 0!)
            monkeypatch.setattr(settings, "ADMIN_TG_ID", 0)
            non_admin_init = _build_tg_init_data(12345, settings.TG_BOT_TOKEN)
            non_admin_headers = {"X-Telegram-Init-Data": non_admin_init}

            st_user = await client.get("/api/v1/state?force=true", headers=non_admin_headers)
            assert st_user.status_code == 200
            assert st_user.json()["is_admin"] is False

            # Non-admin MUST receive 403 on all /admin/status-guard* endpoints
            assert (await client.get("/api/v1/admin/status-guard", headers=non_admin_headers)).status_code == 403
            assert (await client.patch("/api/v1/admin/status-guard", json={"enabled": True}, headers=non_admin_headers)).status_code == 403
            assert (await client.post("/api/v1/admin/status-guard/sync", headers=non_admin_headers)).status_code == 403
            assert (await client.post("/api/v1/admin/status-guard/apply", json={"text": "x"}, headers=non_admin_headers)).status_code == 403

            # 3. Validation: > 55 chars or invalid interval -> 422
            bad_len = await client.patch(
                "/api/v1/admin/status-guard",
                json={"text": "a" * 56},
                headers=admin_headers,
            )
            assert bad_len.status_code == 422

            bad_iv = await client.patch(
                "/api/v1/admin/status-guard",
                json={"intervalMinutes": 0},
                headers=admin_headers,
            )
            assert bad_iv.status_code == 422

            # 4. Valid PATCH + sync + apply
            patch_res = await client.patch(
                "/api/v1/admin/status-guard",
                json={"enabled": True, "text": "Новая мысль", "intervalMinutes": 15},
                headers=admin_headers,
            )
            assert patch_res.status_code == 200
            assert patch_res.json()["enabled"] is True
            assert patch_res.json()["text"] == "Новая мысль"
            assert patch_res.json()["intervalMinutes"] == 15

            sync_res = await client.post("/api/v1/admin/status-guard/sync", headers=admin_headers)
            assert sync_res.status_code == 200
            assert sync_res.json()["observed"] == "Игровая мысль"

            apply_res = await client.post("/api/v1/admin/status-guard/apply", json={"text": "Новая мысль"}, headers=admin_headers)
            assert apply_res.status_code == 200
            assert apply_res.json()["applied"] == "Новая мысль"
    finally:
        bot_context.db_engine = orig_engine
        bot_context.player_api = orig_player_api
        bot_context.status_guard_worker = orig_sg_worker
        await dispose_test_pg_engine(engine)


def test_ui_fixes_and_favicons():
    static_dir = ROOT / "web" / "static"
    index_html = (static_dir / "index.html").read_text(encoding="utf-8")
    styles_css = (static_dir / "styles.css").read_text(encoding="utf-8")

    # 1. Title & Favicons
    assert "<title>PrisonBot - Панель управления</title>" in index_html
    assert "favicon.svg" in index_html
    assert (static_dir / "assets" / "icons" / "favicon.svg").exists()
    assert (static_dir / "assets" / "icons" / "favicon-16x16.png").exists()
    assert (static_dir / "assets" / "icons" / "favicon-32x32.png").exists()
    assert (static_dir / "assets" / "icons" / "apple-touch-icon.png").exists()
    assert (static_dir / "favicon.ico").exists()

    # 2. Bell icon properly closed and visible
    bell_start = index_html.index('id="btn-bell"')
    bell_end = index_html.index("</button>", bell_start)
    bell_block = index_html[bell_start:bell_end]
    assert "</span>" in bell_block
    assert bell_block.count("<span") == bell_block.count("</span>")
    assert 'width="18" height="18"' in bell_block

    # 3. Drawer has no close button
    drawer_start = index_html.index('<aside id="drawer"')
    drawer_end = index_html.index("</aside>", drawer_start)
    assert "btn-drawer-close" not in index_html[drawer_start:drawer_end]

    # 4. Modal close buttons & centering CSS
    assert "modal-close" in index_html
    assert ".modal-close" in styles_css
    assert "justify-content: center;" in styles_css
    assert "align-items: center;" in styles_css

    # 5. Weapon damage badge & status beacon
    assert "weapon-dmg-badge" in index_html
    assert "clamp(13px, 1.5vw, 17px)" in styles_css
    assert "tabular-nums" in styles_css
    for cls in ("status-beacon", "is-active", "is-paused", "is-sleeping", "is-error"):
        assert cls in styles_css

    # 6. Admin status guard card moved to isolated /admin SPA
    admin_html = (static_dir / "admin" / "index.html").read_text(encoding="utf-8")
    assert 'id="admin-status-guard-card"' in admin_html
    assert 'id="admin-status-guard-card"' not in index_html
