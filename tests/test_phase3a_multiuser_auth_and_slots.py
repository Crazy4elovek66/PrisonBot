"""Тесты Фазы 3А: многопользовательские аккаунты, слоты, лист ожидания, TenantScopedAPIRoute и публичный /start."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.parse
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from bot.filters import AdminOnlyFilter
from bot.handlers import bot_context, cmd_public_start, format_public_start_reply
from core.config import settings
from core.database import (
    ensure_primary_admin_account,
    get_account_by_id,
    get_or_create_config,
    get_slot_capacity_stats,
    get_waitlist_position,
    init_db,
    promote_next_from_waitlist,
    register_or_get_telegram_user,
    reset_engine_cache,
    update_account_status,
    upgrade_account_tier_and_priority,
)
from core.models import Account, BotConfig
from core.runtime_registry import runtime_registry
from web.app import create_app
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def _make_tg_init_data(user_id: int, bot_token: str, *, username: str = "", first_name: str = "Player") -> str:
    user_payload = json.dumps(
        {"id": int(user_id), "first_name": first_name, "username": username or f"user_{user_id}"},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    params = {
        "auth_date": str(int(time.time())),
        "query_id": f"q_{user_id}",
        "user": user_payload,
    }
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    params["hash"] = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(params)


@pytest.mark.asyncio
async def test_phase3a_idempotent_accounts_migration_and_primary_admin(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy_accounts.db"
    engine = await create_test_pg_engine(isolated_schema=True)

    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE accounts (
                    id SERIAL PRIMARY KEY,
                    game_user_id BIGINT,
                    nickname VARCHAR(100),
                    phone VARCHAR(50) NOT NULL UNIQUE,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
        )
        await conn.execute(
            text("INSERT INTO accounts (id, nickname, phone, is_active) VALUES (1, 'Owner', '+79990000001', TRUE);")
        )
        await conn.execute(
            text("SELECT setval(pg_get_serial_sequence('accounts', 'id'), 1, true);")
        )

    await init_db(engine)
    await init_db(engine)

    from core.db.migrations import _get_columns
    async with engine.connect() as conn:
        col_names = await conn.run_sync(_get_columns, "accounts")

    expected_cols = {
        "owner_tg_id",
        "owner_username",
        "role",
        "status",
        "tier",
        "priority_score",
        "proxy_url",
        "session_name",
        "expires_at",
        "waitlist_joined_at",
        "waitlist_notified_at",
    }
    assert expected_cols.issubset(col_names)

    monkeypatch.setattr(settings, "ADMIN_TG_ID", 777001)
    admin_acc = await ensure_primary_admin_account(engine=engine)
    assert admin_acc.id == 1
    assert admin_acc.owner_tg_id == 777001
    assert admin_acc.role == "superadmin"
    assert admin_acc.status == "active"
    assert admin_acc.tier == "admin"
    assert admin_acc.priority_score == 1000
    assert admin_acc.phone == "+79990000001"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_phase3a_open_registration_slots_waitlist_and_priority_promotion(tmp_path, monkeypatch):
    db_path = tmp_path / "slots_waitlist.db"
    engine = await create_test_pg_engine(isolated_schema=True)
    await init_db(engine)

    monkeypatch.setattr(settings, "ADMIN_TG_ID", 999999)
    monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 2)
    monkeypatch.setattr(settings, "REGISTRATION_MODE", "open")
    monkeypatch.setattr(settings, "WAITLIST_ENABLED", True)

    await ensure_primary_admin_account(engine=engine)

    # Игрок A -> слот 1 (после активации занимает слот)
    res_a = await register_or_get_telegram_user(1001, username="player_a", nickname="Player A", engine=engine)
    assert res_a["created"] is True
    assert res_a["status"] == "pending_auth"
    assert res_a["slots"]["active_user_slots"] == 1
    await update_account_status(res_a["account_id"], "active", engine=engine)

    # Игрок B -> последний слот 2 (после активации занимает слот)
    res_b = await register_or_get_telegram_user(1002, username="player_b", nickname="Player B", engine=engine)
    assert res_b["created"] is True
    assert res_b["status"] == "pending_auth"
    await update_account_status(res_b["account_id"], "active", engine=engine)

    # Игроки C и D -> лист ожидания (позиции 1 и 2)
    res_c = await register_or_get_telegram_user(1003, username="player_c", nickname="Player C", engine=engine)
    res_d = await register_or_get_telegram_user(1004, username="player_d", nickname="Player D", engine=engine)
    assert res_c["status"] == "waitlisted"
    assert res_c["waitlist_position"] == 1
    assert res_d["status"] == "waitlisted"
    assert res_d["waitlist_position"] == 2
    assert res_d["slots"]["waitlist_count"] == 2
    assert res_d["slots"]["total_registered_users"] == 5

    # Идемпотентность повторного вызова для C
    res_c_again = await register_or_get_telegram_user(1003, username="player_c_new", engine=engine)
    assert res_c_again["created"] is False
    assert res_c_again["account_id"] == res_c["account_id"]
    assert res_c_again["waitlist_position"] == 1

    # Повышение приоритета D -> D поднимается на позицию 1 перед C (2)
    await upgrade_account_tier_and_priority(res_d["account_id"], tier="paid", priority_score=100, engine=engine)
    assert await get_waitlist_position(res_d["account_id"], engine=engine) == 1
    assert await get_waitlist_position(res_c["account_id"], engine=engine) == 2

    # Перевод B в suspended освобождает 1 слот -> promote продвигает именно D
    await update_account_status(res_b["account_id"], "suspended", engine=engine)
    promoted = await promote_next_from_waitlist(engine=engine)
    assert promoted is not None
    assert promoted.id == res_d["account_id"]
    assert promoted.status == "pending_auth"
    assert promoted.waitlist_notified_at is not None

    # Закрытая регистрация не создает запись для нового пользователя
    monkeypatch.setattr(settings, "REGISTRATION_MODE", "closed")
    res_e = await register_or_get_telegram_user(1005, username="player_e", engine=engine)
    assert res_e["registration_closed"] is True
    assert res_e["account_id"] is None
    assert res_e["status"] == "closed"

    await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_phase3a_account_api_and_strict_tenant_isolation_and_sse(tmp_path, monkeypatch):
    db_path = tmp_path / "tenant_isolation.db"
    engine = await create_test_pg_engine(isolated_schema=True)
    await init_db(engine)

    bot_token = "123456:TEST_PHASE3A_BOT_TOKEN"
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", bot_token)
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 900001)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_phase3a_admin_token")
    monkeypatch.setattr(settings, "DEBUG", True)
    monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 1)
    monkeypatch.setattr(settings, "REGISTRATION_MODE", "open")
    monkeypatch.setattr(settings, "WAITLIST_ENABLED", True)

    monkeypatch.setattr(bot_context, "db_engine", engine, raising=False)
    monkeypatch.setattr(bot_context, "player_api", None, raising=False)
    monkeypatch.setattr(bot_context, "boss_api", None, raising=False)
    monkeypatch.setattr(bot_context, "prison_api", None, raising=False)
    monkeypatch.setattr(bot_context, "social_api", None, raising=False)
    monkeypatch.setattr(bot_context, "poker_api", None, raising=False)
    monkeypatch.setattr(bot_context, "fartovy_api", None, raising=False)
    monkeypatch.setattr(bot_context, "wheel_api", None, raising=False)
    monkeypatch.setattr(bot_context, "zaruby_api", None, raising=False)
    monkeypatch.setattr(runtime_registry, "_runtimes", {})

    await ensure_primary_admin_account(engine=engine)
    cfg1 = await get_or_create_config(1, engine=engine)
    assert cfg1.account_id == 1

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            init_user2 = _make_tg_init_data(2002, bot_token, username="tenant2")
            init_user3 = _make_tg_init_data(2003, bot_token, username="tenant3")
            init_admin = _make_tg_init_data(900001, bot_token, username="superadmin")

            # 1. Новый пользователь -> /account/me возвращает registered=False
            r_me = await client.get("/api/v1/account/me", headers={"X-Telegram-Init-Data": init_user2})
            assert r_me.status_code == 200
            me_data = r_me.json()
            assert me_data["registered"] is False
            assert me_data["slots"]["free_slots_left"] == 1

            # 2. Саморегистрация пользователя 2 -> занимает слот (account_id=2, pending_auth)
            r_reg2 = await client.post("/api/v1/account/register", headers={"X-Telegram-Init-Data": init_user2})
            assert r_reg2.status_code == 200
            reg2 = r_reg2.json()
            assert reg2["registered"] is True
            assert reg2["account_id"] == 2
            assert reg2["status"] == "pending_auth"

            # Переводим аккаунт 2 в active для полноты проверки
            await update_account_status(2, "active", engine=engine)

            # Настраиваем разные конфиги для 1 и 2, чтобы проверить изоляцию
            r_p1 = await client.patch(
                "/api/v1/config?account_id=1",
                json={"prison_min_energy": 11},
                headers={"X-Admin-Token": "strong_phase3a_admin_token"},
            )
            assert r_p1.status_code == 200
            r_p2 = await client.patch(
                "/api/v1/config?account_id=2",
                json={"prison_min_energy": 22},
                headers={"X-Admin-Token": "strong_phase3a_admin_token"},
            )
            assert r_p2.status_code == 200

            # 3. Пользователь 2 без ?account_id получает строго свои данные (account_id=2)
            r_cfg2 = await client.get("/api/v1/config", headers={"X-Telegram-Init-Data": init_user2})
            assert r_cfg2.status_code == 200
            cfg2_json = r_cfg2.json()
            assert cfg2_json["config"]["prison_min_energy"] == 22

            # 4. Попытка подставить чужой account_id=1 -> 403 Forbidden
            r_cross_cfg = await client.get("/api/v1/config?account_id=1", headers={"X-Telegram-Init-Data": init_user2})
            assert r_cross_cfg.status_code == 403

            r_cross_notif = await client.get(
                "/api/v1/notifications?account_id=1", headers={"X-Telegram-Init-Data": init_user2}
            )
            assert r_cross_notif.status_code == 403

            # 5. SSE-тикет жестко привязан к account_id=2
            r_ticket = await client.post("/api/v1/live/ticket", headers={"X-Telegram-Init-Data": init_user2})
            assert r_ticket.status_code == 200
            ticket_val = r_ticket.json()["ticket"]
            assert r_ticket.json()["account_id"] == 2

            r_sse_cross = await client.get(f"/api/v1/live/stream?ticket={ticket_val}&account_id=1&once=true")
            assert r_sse_cross.status_code == 403

            # 6. Обычный пользователь не имеет доступа к /api/v1/admin/overview
            r_adm_forbidden = await client.get("/api/v1/admin/overview", headers={"X-Telegram-Init-Data": init_user2})
            assert r_adm_forbidden.status_code == 403

            # 7. Пользователь 3 попадает в лист ожидания -> /account/me 200, /config 403
            r_reg3 = await client.post("/api/v1/account/register", headers={"X-Telegram-Init-Data": init_user3})
            assert r_reg3.status_code == 200
            assert r_reg3.json()["status"] == "waitlisted"
            assert r_reg3.json()["waitlist_position"] == 1

            r_me3 = await client.get("/api/v1/account/me", headers={"X-Telegram-Init-Data": init_user3})
            assert r_me3.status_code == 200
            assert r_me3.json()["waitlist_position"] == 1

            r_cfg3 = await client.get("/api/v1/config", headers={"X-Telegram-Init-Data": init_user3})
            assert r_cfg3.status_code == 403

            # 8. Суперадмин (через X-Telegram-Init-Data или X-Admin-Token) имеет доступ к обоим аккаунтам
            r_sup1 = await client.get("/api/v1/config?account_id=1", headers={"X-Telegram-Init-Data": init_admin})
            r_sup2 = await client.get("/api/v1/config?account_id=2", headers={"X-Telegram-Init-Data": init_admin})
            assert r_sup1.status_code == 200 and r_sup1.json()["config"]["prison_min_energy"] == 11
            assert r_sup2.status_code == 200 and r_sup2.json()["config"]["prison_min_energy"] == 22
    finally:
        reset_engine_cache()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_phase3a_public_start_handler_and_admin_filter_preserved(tmp_path, monkeypatch):
    db_path = tmp_path / "public_start.db"
    engine = await create_test_pg_engine(isolated_schema=True)
    await init_db(engine)

    monkeypatch.setattr(settings, "ADMIN_TG_ID", 555000)
    monkeypatch.setattr(settings, "MAX_ACTIVE_USER_SLOTS", 1)
    monkeypatch.setattr(settings, "REGISTRATION_MODE", "open")
    monkeypatch.setattr(settings, "WAITLIST_ENABLED", True)
    monkeypatch.setattr(settings, "WEBAPP_PUBLIC_URL", "https://example.test/prison/")
    monkeypatch.setattr(bot_context, "db_engine", engine, raising=False)

    # AdminOnlyFilter по-прежнему пропускает только ADMIN_TG_ID
    flt = AdminOnlyFilter()
    assert await flt(SimpleNamespace(from_user=SimpleNamespace(id=555000))) is True
    assert await flt(SimpleNamespace(from_user=SimpleNamespace(id=3001))) is False

    # Сценарий 1: выдан слот + кнопка WebApp
    msg1 = SimpleNamespace(
        from_user=SimpleNamespace(id=3001, username="p1", full_name="Player One", first_name="Player"),
        answer=AsyncMock(),
    )
    await cmd_public_start(msg1)
    msg1.answer.assert_awaited_once()
    text1 = msg1.answer.call_args.args[0]
    kb1 = msg1.answer.call_args.kwargs["reply_markup"]
    assert "Общак Бот" in text1
    assert kb1 is not None
    assert kb1.inline_keyboard[0][0].text == "Открыть Общак"

    # Активируем пользователя 3001, чтобы слот 1/1 стал занят
    from core.db.accounts_repo import register_or_get_telegram_user
    reg1 = await register_or_get_telegram_user(3001, engine=engine)
    await update_account_status(reg1["account_id"], "active", engine=engine)

    # Сценарий 2: лист ожидания #1
    msg2 = SimpleNamespace(
        from_user=SimpleNamespace(id=3002, username="p2", full_name="Player Two", first_name="Player"),
        answer=AsyncMock(),
    )
    await cmd_public_start(msg2)
    msg2.answer.assert_awaited_once()
    text2 = msg2.answer.call_args.args[0]
    assert "позицию #1" in text2
    assert msg2.answer.call_args.kwargs["reply_markup"] is None

    # Сценарий 3 и 4: закрытая регистрация и заблокированный аккаунт
    closed_text, closed_kb = format_public_start_reply(None, slots={}, registration_closed=True)
    assert "закрыта" in closed_text
    assert closed_kb is None

    suspended_acc = Account(id=99, phone="tg:99", role="user", status="suspended", tier="free", priority_score=0)
    susp_text, susp_kb = format_public_start_reply(suspended_acc, slots={})
    assert "ограничен" in susp_text
    assert susp_kb is None

    await dispose_test_pg_engine(engine)
