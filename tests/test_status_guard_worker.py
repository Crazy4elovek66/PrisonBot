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
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000001", nickname="test", owner_tg_id=12345))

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
    player_api.update_status_message.assert_awaited_once_with(
        "Моя мысль",
        source="status_guard_worker",
        account_id=1,
    )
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
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000001", nickname="test", owner_tg_id=12345))

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_admin_token")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:TEST_BOT_TOKEN")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 999001)

    orig_engine = bot_context.db_engine
    orig_player_api = bot_context.player_api
    orig_sg_worker = getattr(bot_context, "status_guard_worker", None)

    mock_state = {"msg": "Игровая мысль"}
    mock_player_api = AsyncMock()
    mock_player_api.get_status_message = AsyncMock(side_effect=lambda force=False: mock_state["msg"])
    def _mock_set(t, **kw):
        mock_state["msg"] = t
        return {"success": True, "statusMessage": t}
    mock_player_api.update_status_message = AsyncMock(side_effect=_mock_set)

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
    assert "<title>Общак Бот - Панель управления</title>" in index_html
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

    # 7. Client Thoughts settings card present in index.html without admin leaks
    assert 'id="thoughts-settings-card"' in index_html
    assert 'id="thoughts-custom-input"' in index_html
    assert 'id="thoughts-live-preview"' in index_html
    assert 'id="thoughts-char-counter"' in index_html


@pytest.mark.asyncio
async def test_three_level_thoughts_modes_auto_transition_and_api(monkeypatch):
    from datetime import datetime
    from sqlalchemy import update
    from core.config import (
        ADMIN_DEFAULT_THOUGHT,
        FULL_THOUGHT_PHRASES,
        SHORT_THOUGHT_SIGNATURES,
        THOUGHTS_MAX_LEN,
        THOUGHTS_SEPARATOR,
    )
    from workers.status_guard_worker import (
        build_target_thoughts,
        get_user_thoughts_max_len,
    )
    from web.app import create_app
    from fastapi.testclient import TestClient

    # 1. Проверка чистых функций и лимита 55 символов
    assert get_user_thoughts_max_len(True, "Качает @obwak_bot") == 55
    for sig in SHORT_THOUGHT_SIGNATURES:
        max_u = get_user_thoughts_max_len(False, sig)
        assert 32 <= max_u <= 35
        built = build_target_thoughts(
            is_admin=False,
            custom_text="А" * 50,
            short_signature=sig,
            full_phrase=FULL_THOUGHT_PHRASES[0],
        )
        assert len(built) <= THOUGHTS_MAX_LEN
        assert built.endswith(THOUGHTS_SEPARATOR + sig)

    assert build_target_thoughts(
        is_admin=True,
        custom_text="",
        short_signature="Качает @obwak_bot",
        full_phrase=FULL_THOUGHT_PHRASES[0],
        admin_default=ADMIN_DEFAULT_THOUGHT,
    ) == ADMIN_DEFAULT_THOUGHT

    engine = await create_test_pg_engine()
    await init_db(engine)
    await init_db(engine)
    try:
        async with get_session(engine) as session:
            adm_acc = Account(
                phone="+79990008801",
                nickname="AdminAcc",
                role="superadmin",
                terms_accepted_at=datetime.utcnow(),
                terms_version="v1",
            )
            usr_acc = Account(
                phone="+79990008802",
                nickname="UserAcc",
                role="user",
                terms_accepted_at=datetime.utcnow(),
                terms_version="v1",
            )
            session.add_all([adm_acc, usr_acc])
            await session.flush()
            adm_id = adm_acc.id
            usr_id = usr_acc.id
            await session.commit()

        from core.status_guard_settings import set_global_status_guard_enabled
        await get_or_create_config(adm_id, engine)
        await get_or_create_config(usr_id, engine)

        # 1.5 Выключенный глобальный режим (enabled=False): 0 записей в игру для админа и обычного пользователя
        await set_global_status_guard_enabled(False, engine=engine, sync_all_configs=True)
        off_adm_api = AsyncMock()
        off_adm_api.get_status_message = AsyncMock(return_value="Любой текст")
        off_adm_api.update_status_message = AsyncMock()
        off_usr_api = AsyncMock()
        off_usr_api.get_status_message = AsyncMock(return_value="")
        off_usr_api.update_status_message = AsyncMock()
        r_off_adm = await StatusGuardWorker(account_id=adm_id, player_api=off_adm_api, db_engine=engine).run_cycle()
        r_off_usr = await StatusGuardWorker(account_id=usr_id, player_api=off_usr_api, db_engine=engine).run_cycle()
        assert r_off_adm == {"status": "skipped", "reason": "disabled"}
        assert r_off_usr == {"status": "skipped", "reason": "disabled"}
        off_adm_api.update_status_message.assert_not_awaited()
        off_usr_api.update_status_message.assert_not_awaited()

        # PATCH /api/v1/thoughts при enabled=False -> чистый текст до 55 символов без @obwak_bot
        from core.runtime_registry import runtime_registry
        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "thoughts_off_tok")
        monkeypatch.setattr(bot_context, "db_engine", engine)
        monkeypatch.setattr(bot_context, "player_api", off_usr_api)
        monkeypatch.setattr(bot_context, "status_guard_worker", None)
        monkeypatch.setattr(runtime_registry.get_or_create(usr_id), "player_api", off_usr_api)
        monkeypatch.setattr(runtime_registry.get_or_create(usr_id), "db_engine", engine)
        with TestClient(create_app()) as off_client:
            r_off_patch = off_client.patch(
                f"/api/v1/thoughts?account_id={usr_id}",
                headers={"X-Admin-Token": "thoughts_off_tok"},
                json={"custom_text": "Д" * 52},
            )
            assert r_off_patch.status_code == 200
            th_off = r_off_patch.json()["thoughts"]
            assert th_off["guard_enabled"] is False
            assert th_off["max_user_len"] == 55
            assert th_off["effective_preview"] == "Д" * 52
            assert "@obwak_bot" not in th_off["effective_preview"]
            off_usr_api.update_status_message.assert_awaited_once_with(
                "Д" * 52,
                source="thoughts_patch",
                account_id=usr_id,
            )

        # Сбрасываем custom_text и включаем глобальный режим (enabled=True)
        async with get_session(engine) as session:
            await session.execute(update(BotConfig).where(BotConfig.account_id == usr_id).values(thoughts_custom_text=""))
            await session.commit()
        await set_global_status_guard_enabled(True, engine=engine, sync_all_configs=True)

        # 2. Админский аккаунт (role="superadmin") и аккаунт с owner_tg_id=437225657 -> 0 записей в игру (admin_exempt),
        # но пассивное чтение обновляет thoughts_last_seen_text, status_guard_last_observed и thoughts_last_checked_at
        adm_api = AsyncMock()
        adm_api.get_status_message = AsyncMock(return_value="Личная мысль админа")
        adm_api.update_status_message = AsyncMock()
        adm_worker = StatusGuardWorker(account_id=adm_id, player_api=adm_api, db_engine=engine, write_cooldown_sec=0.0)
        res_adm = await adm_worker.run_cycle()
        assert res_adm["status"] == "skipped" and res_adm["reason"] == "admin_exempt"
        assert res_adm["observed"] == "Личная мысль админа"
        adm_api.update_status_message.assert_not_awaited()
        adm_cfg_after = await get_or_create_config(adm_id, engine)
        assert adm_cfg_after.thoughts_last_seen_text == "Личная мысль админа"
        assert adm_cfg_after.status_guard_last_observed == "Личная мысль админа"
        assert adm_cfg_after.thoughts_last_checked_at is not None

        async with get_session(engine) as session:
            tg_adm = Account(
                phone="+79990008803",
                nickname="TgExemptAcc",
                role="user",
                owner_tg_id=437225657,
                terms_accepted_at=datetime.utcnow(),
                terms_version="v1",
            )
            session.add(tg_adm)
            await session.flush()
            tg_adm_id = tg_adm.id
            await session.commit()
        await get_or_create_config(tg_adm_id, engine)
        tg_adm_api = AsyncMock()
        tg_adm_api.get_status_message = AsyncMock(return_value="Мысль TG-админа")
        tg_adm_api.update_status_message = AsyncMock()
        res_tg_adm = await StatusGuardWorker(account_id=tg_adm_id, player_api=tg_adm_api, db_engine=engine).run_cycle()
        assert res_tg_adm["status"] == "skipped" and res_tg_adm["reason"] == "admin_exempt"
        assert res_tg_adm["observed"] == "Мысль TG-админа"
        tg_adm_api.update_status_message.assert_not_awaited()

        # 3. Обычный аккаунт с пустым текстом -> Уровень 3 (полная фраза из пула)
        usr_api = AsyncMock()
        usr_api.get_status_message = AsyncMock(return_value="")
        usr_api.update_status_message = AsyncMock(side_effect=lambda t, **kw: {"success": True, "statusMessage": t})
        usr_worker = StatusGuardWorker(account_id=usr_id, player_api=usr_api, db_engine=engine, write_cooldown_sec=60.0)
        res_u1 = await usr_worker.run_cycle()
        assert res_u1["status"] == "ok" and res_u1["enforced"] is True
        assert res_u1["target"] in FULL_THOUGHT_PHRASES
        assert len(res_u1["target"]) <= 55

        # Идемпотентность: при совпадении статуса в игре set_status не вызывается, но пассивные поля обновляются
        usr_api.update_status_message.reset_mock()
        usr_api.get_status_message = AsyncMock(return_value=res_u1["target"])
        res_u_same = await usr_worker.run_cycle()
        assert res_u_same["status"] == "ok" and res_u_same["enforced"] is False
        usr_api.update_status_message.assert_not_awaited()
        async with get_session(engine) as session:
            u_cfg = await get_or_create_config(usr_id, engine)
            assert u_cfg.thoughts_last_seen_text == res_u1["target"]
            assert u_cfg.thoughts_last_checked_at is not None
            assert u_cfg.thoughts_last_applied_at is not None

        # Защита от лишних записей: write_cooldown откладывает повторную запись раньше 60с
        usr_api.get_status_message = AsyncMock(return_value="Пишу в игре сам")
        res_u_cd = await usr_worker.run_cycle()
        assert res_u_cd["status"] == "skipped" and res_u_cd["reason"] == "write_cooldown"
        usr_api.update_status_message.assert_not_awaited()

        # Сбрасываем cooldown и проверяем автопереход Уровень 3 -> Уровень 2
        usr_worker._last_write_mono = 0.0
        res_u2 = await usr_worker.run_cycle()
        assert res_u2["status"] == "ok" and res_u2["enforced"] is True
        assert res_u2["target"].startswith("Пишу в игре сам | ")
        assert len(res_u2["target"]) <= 55

        # 429 Backoff без падения цикла
        usr_worker._last_write_mono = 0.0
        usr_api.get_status_message = AsyncMock(side_effect=RuntimeError("HTTP 429 Too Many Requests"))
        res_429 = await usr_worker.run_cycle()
        assert res_429["status"] == "error"
        assert res_429["backoff_sec"] >= 180.0
        res_skip_backoff = await usr_worker.run_cycle()
        assert res_skip_backoff["status"] == "skipped" and res_skip_backoff["reason"] == "cooldown"

        # 4. API PATCH /api/v1/thoughts с динамическим лимитом
        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "thoughts_api_token")
        monkeypatch.setattr(bot_context, "db_engine", engine)
        monkeypatch.setattr(bot_context, "player_api", None)
        monkeypatch.setattr(bot_context, "status_guard_worker", None)

        test_app = create_app()
        with TestClient(test_app) as client:
            r_usr = client.patch(
                f"/api/v1/thoughts?account_id={usr_id}",
                headers={"X-Admin-Token": "thoughts_api_token"},
                json={"custom_text": "Б" * 50},
            )
            assert r_usr.status_code == 200
            th_usr = r_usr.json()["thoughts"]
            assert th_usr["guard_enabled"] is True
            assert th_usr["mode"] == "custom"
            assert 32 <= th_usr["max_user_len"] <= 35
            assert len(th_usr["custom_text"]) == th_usr["max_user_len"]
            assert len(th_usr["effective_preview"]) <= 55

            r_adm = client.patch(
                f"/api/v1/thoughts?account_id={adm_id}",
                headers={"X-Admin-Token": "thoughts_api_token"},
                json={"custom_text": "В" * 60},
            )
            assert r_adm.status_code == 200
            th_adm = r_adm.json()["thoughts"]
            assert th_adm["mode"] == "admin"
            assert th_adm["max_user_len"] == 55
            assert len(th_adm["custom_text"]) == 55
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_admin_status_guard_manual_apply_and_migration_cleans_garbage(monkeypatch):
    """
    1. is_account_admin корректно распознает int/str owner_tg_id и роли admin/ADMIN/superadmin.
    2. _migrate_cleanup_garbage_status_texts сбрасывает 'B'*55 и 'В'*55, сохраняя нормальные мысли.
    3. POST /api/v1/admin/status-guard/apply вручную применяет мысль админа (без влияния на обычных пользователей)
       и синхронизирует верхнее поле last_observed с таблицей users.
    4. POST /api/v1/admin/status-guard/sync обновляет last_observed и thoughts_last_seen_text / thoughts_last_checked_at.
    """
    from datetime import datetime
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from sqlalchemy import select, update
    from core.config import settings
    from core.db.engine import get_session
    from core.db.migrations import _migrate_cleanup_garbage_status_texts
    from core.models import Account, BotConfig, SessionData
    from core.runtime_registry import runtime_registry
    from web.app import create_app
    from workers.status_guard_worker import is_account_admin

    assert is_account_admin(SimpleNamespace(role="admin", owner_tg_id=None)) is True
    assert is_account_admin(SimpleNamespace(role="ADMIN", owner_tg_id=None)) is True
    assert is_account_admin(SimpleNamespace(role="superadmin", owner_tg_id=None)) is True
    assert is_account_admin(SimpleNamespace(role="user", owner_tg_id=437225657)) is True
    assert is_account_admin(SimpleNamespace(role="user", owner_tg_id="437225657")) is True
    assert is_account_admin(SimpleNamespace(role="user", owner_tg_id=123456789)) is False

    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        async with get_session(engine) as session:
            adm = Account(
                phone="+79990009901",
                nickname="Кодер",
                role="admin",
                owner_tg_id=437225657,
                terms_accepted_at=datetime.utcnow(),
                terms_version="v1",
            )
            usr = Account(
                phone="+79990009902",
                nickname="Обычный",
                role="user",
                owner_tg_id=111222333,
                terms_accepted_at=datetime.utcnow(),
                terms_version="v1",
            )
            session.add_all([adm, usr])
            await session.flush()
            adm_id, usr_id = adm.id, usr.id
            session.add_all([
                SessionData(account_id=adm_id, access_token="adm_tok"),
                SessionData(account_id=usr_id, access_token="usr_tok"),
            ])
            await session.commit()

        await get_or_create_config(adm_id, engine)
        await get_or_create_config(usr_id, engine)
        async with get_session(engine) as session:
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == adm_id)
                .values(
                    status_guard_text="B" * 55,
                    thoughts_custom_text="В" * 55,
                    thoughts_last_seen_text="B" * 55,
                    status_guard_last_observed="В" * 55,
                )
            )
            await session.execute(
                update(BotConfig)
                .where(BotConfig.account_id == usr_id)
                .values(
                    status_guard_text="Нормальный статус",
                    thoughts_custom_text="Моя мысль",
                    thoughts_last_seen_text="Моя мысль",
                    status_guard_last_observed="Моя мысль",
                )
            )
            await session.commit()

        async with engine.begin() as conn:
            await conn.run_sync(_migrate_cleanup_garbage_status_texts)

        async with get_session(engine) as session:
            adm_after = (await session.execute(select(BotConfig).where(BotConfig.account_id == adm_id))).scalar_one()
            usr_after = (await session.execute(select(BotConfig).where(BotConfig.account_id == usr_id))).scalar_one()
            assert adm_after.status_guard_text == ""
            assert adm_after.thoughts_custom_text == ""
            assert adm_after.thoughts_last_seen_text in (None, "")
            assert adm_after.status_guard_last_observed in (None, "")
            assert usr_after.status_guard_text == "Нормальный статус"
            assert usr_after.thoughts_custom_text == "Моя мысль"
            assert usr_after.thoughts_last_seen_text == "Моя мысль"
            assert usr_after.status_guard_last_observed == "Моя мысль"

        # POST /api/v1/admin/status-guard/apply вручную применяет мысль админа и синхронизирует /admin
        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "adm_apply_tok")
        monkeypatch.setattr(bot_context, "db_engine", engine)
        adm_state = {"msg": "Ручная мысль админа"}
        adm_api = AsyncMock()
        adm_api.update_status_message = AsyncMock(
            side_effect=lambda t, **kw: {"success": True, "statusMessage": t}
        )
        adm_api.get_status_message = AsyncMock(side_effect=lambda force=False: adm_state["msg"])
        monkeypatch.setattr(bot_context, "player_api", adm_api)
        monkeypatch.setattr(bot_context, "status_guard_worker", None)
        monkeypatch.setattr(runtime_registry.get_or_create(adm_id), "player_api", adm_api)
        monkeypatch.setattr(runtime_registry.get_or_create(adm_id), "db_engine", engine)

        with TestClient(create_app()) as client:
            r_apply = client.post(
                f"/api/v1/admin/status-guard/apply?account_id={adm_id}",
                headers={"X-Admin-Token": "adm_apply_tok"},
                json={"text": "Ручная мысль админа"},
            )
            assert r_apply.status_code == 200
            body = r_apply.json()
            assert body["success"] is True
            assert body["verified"] is True
            assert body["applied"] == "Ручная мысль админа"
            assert body["lastObserved"] == "Ручная мысль админа"
            assert body["last_observed"] == "Ручная мысль админа"
            adm_api.update_status_message.assert_awaited_once_with(
                "Ручная мысль админа",
                source="admin_manual_apply",
                account_id=adm_id,
            )

            # Обычный пользователь не затронут
            usr_check = await get_or_create_config(usr_id, engine)
            assert usr_check.thoughts_custom_text == "Моя мысль"
            assert usr_check.status_guard_text == "Нормальный статус"

            # GET /api/v1/admin/status-guard возвращает одинаковый текст в last_observed и строке админа в users
            r_get = client.get(
                f"/api/v1/admin/status-guard?account_id={adm_id}",
                headers={"X-Admin-Token": "adm_apply_tok"},
            )
            assert r_get.status_code == 200
            sg_json = r_get.json()
            adm_row = next(u for u in sg_json["users"] if u["account_id"] == adm_id)
            assert sg_json["last_observed"] == "Ручная мысль админа"
            assert sg_json["lastObserved"] == "Ручная мысль админа"
            assert adm_row["current_thought"] == "Ручная мысль админа"
            assert adm_row["in_game_text"] == "Ручная мысль админа"
            assert adm_row["last_checked_at"] is not None

            # Кнопка «Считать из игры» синхронно обновляет оба блока
            adm_state["msg"] = "Считано из игры вручную"
            r_sync = client.post(
                f"/api/v1/admin/status-guard/sync?account_id={adm_id}",
                headers={"X-Admin-Token": "adm_apply_tok"},
            )
            assert r_sync.status_code == 200
            assert r_sync.json()["observed"] == "Считано из игры вручную"
            assert r_sync.json()["lastObserved"] == "Считано из игры вручную"

            r_get2 = client.get(
                f"/api/v1/admin/status-guard?account_id={adm_id}",
                headers={"X-Admin-Token": "adm_apply_tok"},
            )
            assert r_get2.status_code == 200
            sg_json2 = r_get2.json()
            adm_row2 = next(u for u in sg_json2["users"] if u["account_id"] == adm_id)
            assert sg_json2["last_observed"] == "Считано из игры вручную"
            assert adm_row2["current_thought"] == "Считано из игры вручную"
            assert adm_row2["in_game_text"] == "Считано из игры вручную"
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_player_api_rejects_garbage_status_and_server_rejection():
    mock_http = AsyncMock()
    api = PlayerAPI(http_client=mock_http)

    for garbage in ("B" * 55, "A" * 20, "1" * 15, "B " * 20):
        with pytest.raises(ValueError, match="synthetic/garbage"):
            await api.update_status_message(garbage, source="test", account_id=1)
    mock_http.post.assert_not_awaited()

    resp_fail = MagicMock()
    resp_fail.status_code = 200
    resp_fail.raise_for_status = MagicMock()
    resp_fail.json.return_value = {"success": False, "message": "Denied"}
    mock_http.post = AsyncMock(return_value=resp_fail)
    with pytest.raises(RuntimeError, match="Denied"):
        await api.update_status_message("Нормальная мысль", source="test", account_id=1)


@pytest.mark.asyncio
async def test_admin_manual_apply_post_verification_mismatch_keeps_applied_at_untouched(monkeypatch):
    from fastapi.testclient import TestClient
    from bot.handlers import bot_context
    from core.config import settings
    from core.runtime_registry import runtime_registry
    from web.app import create_app

    engine = await create_test_pg_engine()
    try:
        await init_db(engine)
        async with get_session(engine) as session:
            session.add(Account(id=1, phone="+79990000999", nickname="Coder", role="superadmin", owner_tg_id=437225657))
            session.add(BotConfig(account_id=1, status_guard_enabled=True, status_guard_text="Целевая мысль"))
            await session.commit()

        adm_api = AsyncMock()
        adm_api.update_status_message = AsyncMock(return_value={"success": True, "statusMessage": "Целевая мысль"})
        adm_api.get_status_message = AsyncMock(return_value="B" * 55)

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "verify_fail_tok")
        monkeypatch.setattr(bot_context, "db_engine", engine)
        monkeypatch.setattr(bot_context, "player_api", adm_api)
        monkeypatch.setattr(bot_context, "status_guard_worker", None)
        monkeypatch.setattr(runtime_registry.get_or_create(1), "player_api", adm_api)
        monkeypatch.setattr(runtime_registry.get_or_create(1), "db_engine", engine)

        with TestClient(create_app()) as client:
            r = client.post(
                "/api/v1/admin/status-guard/apply?account_id=1",
                headers={"X-Admin-Token": "verify_fail_tok"},
                json={"text": "Целевая мысль"},
            )
            assert r.status_code == 502
            body = r.json()
            assert body["verified"] is False
            assert body["observed"] == "B" * 55
            assert "Игра не сохранила новую мысль" in body["detail"]

        cfg_after = await get_or_create_config(1, engine)
        assert cfg_after.thoughts_last_applied_at is None
        assert cfg_after.status_guard_last_enforced_at is None
        assert cfg_after.thoughts_last_seen_text == "B" * 55
        assert cfg_after.status_guard_last_observed == "B" * 55
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_status_guard_runs_for_all_authorized_accounts_and_bulk_sync(monkeypatch):
    """
    Блок 2: StatusGuardWorker работает для всех авторизованных аккаунтов (#1, #3, #5) при global_enabled=True,
    а POST /api/v1/admin/status-guard/sync считывает мысль для всех авторизованных аккаунтов.
    """
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from core.models import Account, BotConfig, SessionData
    from core.status_guard_settings import set_global_status_guard_enabled, invalidate_status_guard_cache
    from web.admin_routes import admin_router, require_admin

    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_status_guard_cache()
    try:
        async with get_session(engine) as session:
            session.add_all([
                Account(id=1, phone="tg:1", nickname="Admin", role="superadmin", status="active", is_active=True),
                Account(id=3, phone="tg:3", nickname="Samurai", role="user", status="active", is_active=True),
                Account(id=5, phone="tg:5", nickname="Adidas", role="user", status="active", is_active=True),
            ])
            await session.flush()
            session.add_all([
                SessionData(account_id=1, access_token="tok1"),
                SessionData(account_id=3, access_token="tok3"),
                SessionData(account_id=5, access_token="tok5"),
                # Имитация конфига нового аккаунта, созданного со status_guard_enabled=False
                BotConfig(account_id=3, status_guard_enabled=False, status_guard_text="Мысль #3"),
                BotConfig(account_id=5, status_guard_enabled=False, status_guard_text="Мысль #5"),
            ])
            await session.commit()

        await set_global_status_guard_enabled(True, engine=engine, sync_all_configs=False)

        api_5 = AsyncMock()
        api_5.get_status_message = AsyncMock(return_value="Чужая")
        api_5.update_status_message = AsyncMock(return_value={"success": True, "statusMessage": "Мысль #5"})
        w5 = StatusGuardWorker(account_id=5, player_api=api_5, db_engine=engine)
        res_5 = await w5.run_cycle()
        assert res_5["status"] == "ok"
        api_5.update_status_message.assert_awaited_once_with("Мысль #5", source="status_guard_worker", account_id=5)

        # Проверяем массовый /api/v1/admin/status-guard/sync по всем авторизованным аккаунтам
        rt_map = {
            1: SimpleNamespace(account_id=1, status_guard_worker=None, player_api=SimpleNamespace(get_status_message=AsyncMock(return_value="Мысль админа"))),
            3: SimpleNamespace(account_id=3, status_guard_worker=None, player_api=SimpleNamespace(get_status_message=AsyncMock(return_value="Актуальная #3"))),
            5: SimpleNamespace(account_id=5, status_guard_worker=None, player_api=SimpleNamespace(get_status_message=AsyncMock(return_value="Актуальная #5"))),
        }
        from core.runtime_registry import runtime_registry
        monkeypatch.setattr(runtime_registry, "get", lambda aid, fallback_default=False: rt_map.get(int(aid)))
        monkeypatch.setattr("web.admin_routes._get_engine", lambda: engine)

        app = FastAPI()
        app.dependency_overrides[require_admin] = lambda: SimpleNamespace(account_id=1, is_superadmin=True, role="superadmin")
        app.include_router(admin_router)

        with TestClient(app) as client:
            resp = client.post("/api/v1/admin/status-guard/sync")
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert data["synced_count"] == 3
            assert {x["account_id"] for x in data["synced_accounts"]} == {1, 3, 5}

        async with get_session(engine) as session:
            c3 = (await session.execute(select(BotConfig).where(BotConfig.account_id == 3))).scalar_one()
            c5 = (await session.execute(select(BotConfig).where(BotConfig.account_id == 5))).scalar_one()
            assert c3.status_guard_last_observed == "Актуальная #3"
            assert c5.status_guard_last_observed == "Актуальная #5"
            assert c3.thoughts_last_checked_at is not None
            assert c5.thoughts_last_checked_at is not None
    finally:
        invalidate_status_guard_cache()
        await dispose_test_pg_engine(engine)
