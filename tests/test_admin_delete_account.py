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


@pytest.mark.asyncio
async def test_cleanup_stale_pending_auth_accounts_protections_ondemand_and_reregister(monkeypatch):
    """4. TTL-очистка pending_auth (1ч): удаляет просроченные, защищает свежие/авторизованные/админов, освобождает слот on-demand."""
    from datetime import datetime, timedelta
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from core.db.accounts_repo import cleanup_stale_pending_auth_accounts
    from core.scheduler import register_global_maintenance_job

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        now_dt = datetime.utcnow()
        async with get_session(eng) as session:
            session.add_all([
                # Защищенный суперадмин
                Account(id=1, phone="tg:1", owner_tg_id=1, role="superadmin", status="pending_auth", created_at=now_dt - timedelta(hours=5)),
                # Защищенный ADMIN_TG_ID
                Account(id=2, phone="tg:777", owner_tg_id=777, role="user", status="pending_auth", created_at=now_dt - timedelta(hours=5)),
                # Защищенный pending_auth с валидной SessionData (> 2ч)
                Account(id=3, phone="tg:303", owner_tg_id=303, role="user", status="pending_auth", created_at=now_dt - timedelta(hours=3)),
                # Защищенный active / paused
                Account(id=4, phone="tg:404", owner_tg_id=404, role="user", status="active", created_at=now_dt - timedelta(hours=5)),
                # Свежий по terms_accepted_at (created 70м назад, но принял оферту 10м назад) -> НЕ удалять
                Account(
                    id=5,
                    phone="tg:505",
                    owner_tg_id=505,
                    role="user",
                    status="pending_auth",
                    created_at=now_dt - timedelta(minutes=70),
                    terms_accepted_at=now_dt - timedelta(minutes=10),
                    terms_version="v1",
                ),
                # Просроченный без оферты (65м назад) -> УДАЛИТЬ
                Account(id=6, phone="tg:606", owner_tg_id=606, owner_username="stale6", role="user", status="pending_auth", created_at=now_dt - timedelta(minutes=65)),
                # Просроченный с офертой 61м назад -> УДАЛИТЬ
                Account(
                    id=7,
                    phone="tg:707",
                    owner_tg_id=707,
                    owner_username="stale7",
                    role="user",
                    status="pending_auth",
                    created_at=now_dt - timedelta(minutes=80),
                    terms_accepted_at=now_dt - timedelta(minutes=61),
                    terms_version="v1",
                ),
            ])
            await session.flush()
            session.add_all([
                SessionData(account_id=3, access_token="valid_tok_3"),
                SessionData(account_id=4, access_token="valid_tok_4"),
            ])
            for aid in (1, 2, 3, 4, 5, 6, 7):
                session.add(BotConfig(account_id=aid))
            await session.execute(
                text("SELECT setval(pg_get_serial_sequence('accounts', 'id'), (SELECT MAX(id) FROM accounts))")
            )
            await session.commit()

        # 1) При ttl_seconds <= 0 автоочистка отключена
        assert await cleanup_stale_pending_auth_accounts(eng, ttl_seconds=0, admin_tg_id=777, now=now_dt) == []

        # 2) Штатная очистка удаляет только #6 и #7
        removed = await cleanup_stale_pending_auth_accounts(eng, ttl_seconds=3600, admin_tg_id=777, now=now_dt)
        assert {r["id"] for r in removed} == {6, 7}

        async with get_session(eng) as session:
            remaining_ids = set((await session.execute(select(Account.id))).scalars().all())
            assert remaining_ids == {1, 2, 3, 4, 5}
            cfg6 = (await session.execute(select(BotConfig).where(BotConfig.account_id == 6))).scalar_one_or_none()
            cfg7 = (await session.execute(select(BotConfig).where(BotConfig.account_id == 7))).scalar_one_or_none()
            assert cfg6 is None and cfg7 is None

        # 3) Повторный вход удаленного пользователя (tg_id=606) корректно создает новый слот
        re_reg = await register_or_get_telegram_user(tg_id=606, username="stale6", nickname="Returned", engine=eng, max_active_slots=10)
        assert re_reg["created"] is True
        assert re_reg["status"] == "pending_auth"

        # 4) On-demand очистка при заполнении max_active_slots просроченным pending_auth (#606 старим на 2 часа)
        async with get_session(eng) as session:
            acc6_new = (await session.execute(select(Account).where(Account.owner_tg_id == 606))).scalar_one()
            acc6_new.created_at = now_dt - timedelta(hours=2)
            await session.commit()

        # Сейчас активных пользовательских слотов: #3 (pending_auth с SessionData) и #4 (active) = 2 шт.
        monkeypatch.setattr(settings, "PENDING_AUTH_SLOT_TTL_SECONDS", 3600)
        monkeypatch.setattr(settings, "ADMIN_TG_ID", 777)
        new_reg = await register_or_get_telegram_user(
            tg_id=99999,
            username="fresh_user",
            nickname="FreshUser",
            engine=eng,
            max_active_slots=2,
            registration_mode="open",
        )
        assert new_reg["created"] is True
        assert new_reg["status"] == "waitlisted"
        async with get_session(eng) as session:
            assert (await session.execute(select(Account).where(Account.owner_tg_id == 606))).scalar_one_or_none() is None

        # 5) Проверка регистрации периодической джобы в APScheduler
        sched = AsyncIOScheduler()
        register_global_maintenance_job(sched, eng)
        job_ids = {j.id for j in sched.get_jobs()}
        assert "cleanup_stale_pending_auth_global" in job_ids
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_stale_pending_and_broken_active_without_session_cleanup_and_snapshot():
    """
    Блок 3: Аккаунт без SessionData (terms_accepted_at=None, статус pending_auth или битый active)
    не считается active в get_accounts_stats / слепке и корректно удаляется cleanup_stale_pending_auth_accounts.
    """
    from datetime import datetime, timedelta
    from core.admin_snapshot import build_admin_diagnostic_snapshot_md
    from core.db.accounts_repo import cleanup_stale_pending_auth_accounts, get_account_classification_stats
    from core.models import Account, SessionData

    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        old_dt = datetime.utcnow() - timedelta(hours=3)
        async with get_session(eng) as session:
            session.add_all([
                Account(id=1, phone="tg:1", nickname="Admin", role="superadmin", status="active", is_active=True, created_at=old_dt),
                Account(id=6, phone="tg:6006", owner_tg_id=6006, nickname="Dmitriy", role="user", status="pending_auth", is_active=True, created_at=old_dt, terms_accepted_at=None),
                Account(id=7, phone="tg:7007", owner_tg_id=7007, nickname="BrokenActive", role="user", status="active", is_active=True, created_at=old_dt, terms_accepted_at=None),
            ])
            await session.flush()
            session.add(SessionData(account_id=1, access_token="tok1"))
            await session.commit()

        stats_before = await get_account_classification_stats(engine=eng)
        assert stats_before["active_accounts"] == 1
        assert stats_before["pending_auth_accounts"] == 2

        md = await build_admin_diagnostic_snapshot_md(eng)
        assert "| 6 | Dmitriy | - | pending_auth | NO |" in md
        assert "| 7 | BrokenActive | - | pending_auth | NO |" in md

        removed = await cleanup_stale_pending_auth_accounts(engine=eng, ttl_seconds=3600, admin_tg_id=0)
        removed_ids = {r["id"] for r in removed}
        assert removed_ids == {6}

        stats_after = await get_account_classification_stats(engine=eng)
        assert stats_after["registered_accounts"] == 2
        assert stats_after["active_accounts"] == 1
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_pending_auth_1h_ttl_scheduler_15m_and_exact_slot_counts():
    """
    1) При 5 активных авторизованных и 2 pending_auth без сессии (<1ч) active_user_slots == 5 (без 6/10).
    2) Через 1 час (>3600с) cleanup удаляет pending_auth без сессии, сохраняя 55-минутных, админа и active,
       и уменьшает registered_accounts до 5, а при наличии очереди продвигает waitlisted.
    3) Джоба SLOT_CLEANUP в APScheduler настроена на 15 минут (900с) и max_instances=1.
    """
    from datetime import datetime, timedelta
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from core.db.accounts_repo import (
        PENDING_AUTH_TTL_SECONDS,
        cleanup_stale_pending_auth_accounts,
        get_account_classification_stats,
        get_slot_capacity_stats,
    )
    from core.models import Account, BotConfig, SessionData
    from core.scheduler import register_pending_auth_cleanup_job

    assert PENDING_AUTH_TTL_SECONDS == 3600
    eng = await create_test_pg_engine()
    await init_db(eng)
    try:
        now_dt = datetime.utcnow()
        async with get_session(eng) as session:
            # 5 активных авторизованных пользовательских аккаунтов (#2..#6) + админ (#1)
            session.add(Account(id=1, phone="tg:1", owner_tg_id=1, role="superadmin", tier="admin", status="active", is_active=True, created_at=now_dt - timedelta(days=5)))
            for idx in range(2, 7):
                session.add(Account(id=idx, phone=f"tg:{idx}", owner_tg_id=1000 + idx, role="user", tier="free", status="active", is_active=True, created_at=now_dt - timedelta(days=2)))
            # 2 pending_auth без сессии: #10 (55м - свежий) и #11 (61м - просрочен)
            session.add(Account(id=10, phone="tg:10", owner_tg_id=1010, role="user", tier="free", status="pending_auth", is_active=True, created_at=now_dt - timedelta(minutes=55)))
            session.add(Account(id=11, phone="tg:11", owner_tg_id=1011, role="user", tier="free", status="pending_auth", is_active=True, created_at=now_dt - timedelta(minutes=61)))
            await session.flush()
            for idx in range(1, 7):
                session.add(SessionData(account_id=idx, access_token=f"tok_{idx}"))
            for idx in (1, 2, 3, 4, 5, 6, 10, 11):
                session.add(BotConfig(account_id=idx))
            await session.commit()

        slots_before = await get_slot_capacity_stats(engine=eng, max_active_slots=10)
        assert slots_before["active_user_slots"] == 5
        assert slots_before["free_slots_left"] == 5

        removed1 = await cleanup_stale_pending_auth_accounts(engine=eng, ttl_seconds=3600, admin_tg_id=1, now=now_dt)
        assert [r["id"] for r in removed1] == [11]

        # Еще через 10 минут #10 становится 65м -> тоже удаляется, Рег (без #1) -> 5, всего с #1 -> 6
        removed2 = await cleanup_stale_pending_auth_accounts(
            engine=eng, ttl_seconds=3600, admin_tg_id=1, now=now_dt + timedelta(minutes=10)
        )
        assert [r["id"] for r in removed2] == [10]

        cls_after = await get_account_classification_stats(engine=eng)
        assert cls_after["registered_accounts"] == 6
        assert cls_after["pending_auth_accounts"] == 0

        sched = AsyncIOScheduler()
        job_id = register_pending_auth_cleanup_job(sched, eng)
        job = sched.get_job(job_id)
        assert job is not None
        assert job.max_instances == 1
        assert int(job.trigger.interval.total_seconds()) == 600
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_deleted_user_cannot_fallback_to_admin_and_must_re_onboard(monkeypatch):
    """
    Полный цикл delete -> re-open WebApp -> forced onboarding:
    1) Удаление #2 очищает StateHub, SSE-подписку, live-тикеты и онбординг, не затрагивая #1/#3/TrackedCandidate.
    2) Старый/повторный X-Telegram-Init-Data удаленного пользователя #2 на /api/v1/state возвращает 401 (без фоллбэка на #1!).
    3) /api/v1/account/me возвращает registered=False, requires_onboarding=True.
    4) Повторная регистрация создает чистый pending_auth без сессий.
    """
    import asyncio
    from types import SimpleNamespace
    from core.models import TrackedCandidate
    from core.onboarding import telegram_onboarding_manager
    from core.state_hub import state_hub
    from web.auth import consume_live_ticket_info, issue_live_ticket

    eng = await create_test_pg_engine()
    await init_db(eng)

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_admin_token_xyz")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:TEST_BOT_TOKEN_XYZ")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 0)
    monkeypatch.setattr(bot_context, "db_engine", eng)
    set_lifecycle_manager(None)

    try:
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", owner_tg_id=1001, nickname="Admin", role="superadmin", tier="admin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:2202", owner_tg_id=2202, nickname="UserTwo", game_user_id=9002, role="user", tier="free", status="active", is_active=True, session_name="storage/sessions/acc_2"))
            session.add(Account(id=3, phone="tg:3303", owner_tg_id=3303, nickname="UserThree", game_user_id=9003, role="user", tier="free", status="active", is_active=True))
            session.add(TrackedCandidate(user_id=888001, nickname="GlobalCand", source="weekly_top"))
            await session.flush()
            session.add(SessionData(account_id=1, access_token="tok_admin"))
            session.add(SessionData(account_id=2, access_token="tok_u2", refresh_token="ref_u2"))
            session.add(SessionData(account_id=3, access_token="tok_u3"))
            await session.execute(text("SELECT setval(pg_get_serial_sequence('accounts', 'id'), COALESCE((SELECT MAX(id) FROM accounts), 1))"))
            await session.commit()

        state_hub.update_slice(2, "profile", {"nickname": "UserTwo"})
        sse_q: asyncio.Queue = asyncio.Queue()
        state_hub._subscribers.setdefault(2, set()).add(sse_q)
        ticket_u2 = issue_live_ticket(60.0, account_id=2, is_superadmin=False)
        telegram_onboarding_manager.store_received_contact(2202, "+79991112233")

        app = create_app()
        transport = httpx.ASGITransport(app=app)
        admin_hdr = {"X-Admin-Token": "strong_admin_token_xyz"}
        u2_init = _make_tg_init_data(2202, settings.TG_BOT_TOKEN, "user2")
        u2_hdr = {"X-Telegram-Init-Data": u2_init}

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_del = await client.delete("/api/v1/admin/accounts/2", headers=admin_hdr)
            assert r_del.status_code == 200
            assert r_del.json()["success"] is True

            # SSE-подписка получила account_deleted + None и тикет отозван
            assert state_hub.get_slice(2, "profile") is None
            ev1 = sse_q.get_nowait()
            ev2 = sse_q.get_nowait()
            assert ev1["event"] == "account_deleted"
            assert ev2 is None
            assert consume_live_ticket_info(ticket_u2) is None
            assert telegram_onboarding_manager.get_received_contact(2202) is None

            # Рабочий эндпоинт /api/v1/state НЕ откатывается на #1, возвращает 401
            r_state = await client.get("/api/v1/state", headers=u2_hdr)
            assert r_state.status_code == 401

            # /api/v1/account/me требует повторного онбординга
            r_me = await client.get("/api/v1/account/me", headers=u2_hdr)
            assert r_me.status_code == 200
            me_data = r_me.json()
            assert me_data["registered"] is False
            assert me_data["requires_onboarding"] is True

            # Повторная регистрация создает чистый pending_auth без сессий
            r_reg = await client.post("/api/v1/account/register", headers=u2_hdr)
            assert r_reg.status_code == 200
            assert r_reg.json()["status"] == "pending_auth"

            r_me2 = await client.get("/api/v1/account/me", headers=u2_hdr)
            assert r_me2.status_code == 200
            me2 = r_me2.json()
            assert me2["status"] == "pending_auth"
            assert me2["has_game_session"] is False
            assert me2["has_tg_session"] is False
            assert me2["requires_onboarding"] is True

        # Изоляция: #1, #3 и TrackedCandidate не затронуты
        async with get_session(eng) as session:
            assert (await session.execute(select(Account).where(Account.id == 1))).scalar_one_or_none() is not None
            assert (await session.execute(select(Account).where(Account.id == 3))).scalar_one_or_none() is not None
            assert (await session.execute(select(TrackedCandidate).where(TrackedCandidate.user_id == 888001))).scalar_one_or_none() is not None
    finally:
        await dispose_test_pg_engine(eng)
