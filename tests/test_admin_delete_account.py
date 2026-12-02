"""Тесты полного удаления пользователя в /admin: каскад БД, защита суперадмина, изоляция и Path Traversal."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlencode

import httpx
import pytest
from sqlalchemy import select, text

from bot.handlers import bot_context
from core.config import settings
from core.crypto import encrypt_secret
from core.db import (
    _last_known_resources,
    ensure_daily_resource_baseline,
    ensure_primary_admin_account,
    get_or_create_config,
    get_session,
    init_db,
    mark_katala_free_played_today,
    register_or_get_telegram_user,
    upsert_monthly_tasks,
)
from core.models import (
    Account,
    ActionLog,
    AdminAuditLog,
    BotConfig,
    KatalaGuardState,
    Notification,
    PlayerSnapshot,
    SessionData,
)
from core.runtime_registry import set_lifecycle_manager
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.admin_routes import remove_account_session_files
from web.app import create_app


def _make_tg_init_data(tg_id: int, bot_token: str, username: str = "player") -> str:
    user_json = json.dumps({"id": tg_id, "first_name": "Test", "username": username}, separators=(",", ":"))
    pairs = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": user_json,
    }
    data_check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    pairs["hash"] = sig
    return urlencode(pairs)


@pytest.mark.asyncio
async def test_admin_delete_account_auth_and_superadmin_protection(monkeypatch):
    """1. Авторизация, защита account_id=1 / role=superadmin (400) и 404 для несуществующего."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    bot_token = "123456:TEST_DEL_AUTH"
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", bot_token)
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 900001)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "del_admin_secret")
    monkeypatch.setattr(bot_context, "db_engine", eng, raising=False)

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    try:
        await ensure_primary_admin_account(engine=eng)
        async with get_session(eng) as session:
            session.add(Account(id=2, phone="tg:2002", owner_tg_id=2002, role="user", status="active", is_active=True))
            session.add(Account(id=99, phone="tg:9099", owner_tg_id=9099, role="superadmin", status="active", is_active=True))
            await session.commit()

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Без админ-токена / обычный юзер -> 401/403
            r_no = await client.delete("/api/v1/admin/accounts/2")
            assert r_no.status_code in (401, 403)
            r_user = await client.delete(
                "/api/v1/admin/accounts/2",
                headers={"X-Telegram-Init-Data": _make_tg_init_data(2002, bot_token, "u2")},
            )
            assert r_user.status_code in (401, 403)

            adm_h = {"X-Admin-Token": "del_admin_secret"}
            # Суперадмин id=1 -> 400
            r_sa1 = await client.delete("/api/v1/admin/accounts/1", headers=adm_h)
            assert r_sa1.status_code == 400

            # Другой superadmin id=99 -> 400
            r_sa99 = await client.delete("/api/v1/admin/accounts/99", headers=adm_h)
            assert r_sa99.status_code == 400

            # Несуществующий -> 404
            r_404 = await client.delete("/api/v1/admin/accounts/99999", headers=adm_h)
            assert r_404.status_code == 404

            # Проверяем, что #1 остался в БД
            async with get_session(eng) as session:
                acc1 = (await session.execute(select(Account).where(Account.id == 1))).scalar_one_or_none()
                assert acc1 is not None
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_admin_delete_account_e2e_cascade_isolation_and_reregister(tmp_path, monkeypatch):
    """2. Полный E2E цикл удаления account_id=2, сохранность #1, очистка файлов сессии и повторная регистрация."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    bot_token = "123456:TEST_DEL_E2E"
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", bot_token)
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 900001)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "del_e2e_secret")
    monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 5)
    monkeypatch.setattr(settings, "REGISTRATION_MODE", "open")
    monkeypatch.setattr(bot_context, "db_engine", eng, raising=False)

    # Подменяем PROJECT_ROOT для безопасной проверки удаления файлов сессии
    monkeypatch.setattr("core.db.engine.PROJECT_ROOT", tmp_path)
    sessions_dir = tmp_path / "storage" / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    acc2_sess = sessions_dir / "acc_2.session"
    acc2_sess.write_text("dummy_session", encoding="utf-8")
    decoy_user_sess = tmp_path / "storage" / "user_session.session"
    decoy_user_sess.write_text("admin_session_do_not_touch", encoding="utf-8")

    fake_mgr = MagicMock()
    fake_mgr._runtimes = {2: object()}
    fake_mgr.stop_account = AsyncMock(side_effect=lambda aid: fake_mgr._runtimes.pop(aid, None))
    set_lifecycle_manager(fake_mgr)

    cancel_mock = AsyncMock()
    monkeypatch.setattr("core.onboarding.telegram_onboarding_manager.cancel_flow", cancel_mock)

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    try:
        await ensure_primary_admin_account(engine=eng)
        await get_or_create_config(1, engine=eng)
        async with get_session(eng) as session:
            session.add(
                Account(
                    id=2,
                    phone="tg:5502",
                    owner_tg_id=5502,
                    owner_username="victim",
                    nickname="VictimHero",
                    role="user",
                    status="active",
                    session_name="storage/sessions/acc_2",
                    is_active=True,
                )
            )
            await session.flush()
            for aid in (1, 2):
                session.add(SessionData(account_id=aid, access_token=encrypt_secret(f"tok_{aid}"), access_exp=999999))
                session.add(PlayerSnapshot(account_id=aid, level=10 + aid, cigarettes=100 * aid))
                session.add(Notification(account_id=aid, category="other", title=f"N{aid}", subtitle="msg"))
                session.add(ActionLog(account_id=aid, action_type="test", endpoint="/test", status_code=200, success=True))
            await session.commit()

        await get_or_create_config(2, engine=eng)
        await mark_katala_free_played_today(1, "2026-12-02", engine=eng)
        await mark_katala_free_played_today(2, "2026-12-02", engine=eng)
        await ensure_daily_resource_baseline(
            "2026-12-02",
            {"cigarettes": 100, "sugar": 20, "rubles": 5, "paper": 10, "soap": 2, "stew": 1},
            engine=eng,
            account_id=1,
        )
        await ensure_daily_resource_baseline(
            "2026-12-02",
            {"cigarettes": 200, "sugar": 40, "rubles": 10, "paper": 20, "soap": 4, "stew": 2},
            engine=eng,
            account_id=2,
        )
        await upsert_monthly_tasks(
            "2026-12",
            [{"day_num": 2, "title": "Task", "target": 10, "progress": 5, "status": "active"}],
            engine=eng,
            account_id=1,
        )
        await upsert_monthly_tasks(
            "2026-12",
            [{"day_num": 2, "title": "Task", "target": 10, "progress": 7, "status": "active"}],
            engine=eng,
            account_id=2,
        )

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            adm_h = {"X-Admin-Token": "del_e2e_secret"}
            r_del = await client.delete("/api/v1/admin/accounts/2", headers=adm_h)
            assert r_del.status_code == 200
            data = r_del.json()
            assert data["success"] is True
            assert data["deleted_account_id"] == 2
            assert data["session_files_removed"] >= 1
            assert data["deleted_rows"] >= 6

            fake_mgr.stop_account.assert_awaited_once_with(2)
            cancel_mock.assert_awaited_once_with(2)
            assert 2 not in _last_known_resources
            assert not acc2_sess.exists()
            assert decoy_user_sess.exists()

            async with get_session(eng) as session:
                assert (await session.execute(select(Account).where(Account.id == 2))).scalar_one_or_none() is None
                assert (await session.execute(select(SessionData).where(SessionData.account_id == 2))).scalar_one_or_none() is None
                assert (await session.execute(select(BotConfig).where(BotConfig.account_id == 2))).scalar_one_or_none() is None
                assert (await session.execute(select(PlayerSnapshot).where(PlayerSnapshot.account_id == 2))).scalar_one_or_none() is None
                assert (await session.execute(select(Notification).where(Notification.account_id == 2))).scalar_one_or_none() is None
                assert (await session.execute(select(ActionLog).where(ActionLog.account_id == 2))).scalar_one_or_none() is None
                assert (await session.execute(select(KatalaGuardState).where(KatalaGuardState.account_id == 2))).scalar_one_or_none() is None

                raw_d2 = (await session.execute(text("SELECT COUNT(*) FROM daily_resource_snapshots WHERE account_id = 2"))).scalar()
                raw_m2 = (await session.execute(text("SELECT COUNT(*) FROM monthly_tasks_schedule WHERE account_id = 2"))).scalar()
                assert raw_d2 == 0 and raw_m2 == 0

                # Строки аккаунта #1 полностью сохранены
                assert (await session.execute(select(Account).where(Account.id == 1))).scalar_one_or_none() is not None
                assert (await session.execute(select(SessionData).where(SessionData.account_id == 1))).scalar_one_or_none() is not None
                assert (await session.execute(text("SELECT COUNT(*) FROM daily_resource_snapshots WHERE account_id = 1"))).scalar() == 1
                assert (await session.execute(text("SELECT COUNT(*) FROM monthly_tasks_schedule WHERE account_id = 1"))).scalar() == 1

                # Аудит-лог записан
                audit = (
                    await session.execute(
                        select(AdminAuditLog).where(
                            AdminAuditLog.action == "account_delete",
                            AdminAuditLog.target == "account:2",
                        )
                    )
                ).scalar_one_or_none()
                assert audit is not None

        # Повторная регистрация того же owner_tg_id=5502 создает новый чистый аккаунт
        reg_again = await register_or_get_telegram_user(tg_id=5502, username="victim", nickname="VictimHero", engine=eng)
        assert reg_again["created"] is True
        assert reg_again["status"] == "pending_auth"
    finally:
        set_lifecycle_manager(None)
        await dispose_test_pg_engine(eng)


def test_remove_account_session_files_path_traversal_protection(tmp_path, monkeypatch):
    """3. Защита от Path Traversal: ../user_session и /etc/passwd не удаляются."""
    monkeypatch.setattr("core.db.engine.PROJECT_ROOT", tmp_path)
    (tmp_path / "storage" / "sessions").mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "storage" / "user_session.session"
    outside.write_text("keep_me", encoding="utf-8")

    removed_rel = remove_account_session_files(2, "../user_session")
    removed_abs = remove_account_session_files(2, "/etc/passwd")
    assert removed_rel == []
    assert removed_abs == []
    assert outside.exists()
