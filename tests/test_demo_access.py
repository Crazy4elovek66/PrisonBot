from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import urllib.parse

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from core.config import settings
from core.database import get_or_create_config, get_session, init_db
from core.demo_access import (
    get_active_demo_grant,
    grant_demo_access,
    list_active_demo_grants,
    revoke_demo_access,
)
from core.models import Account, DemoAccessGrant
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import create_app


def _make_tg_init_data(bot_token: str, user_id: int, username: str = "demo_guest") -> str:
    user_json = json.dumps({"id": int(user_id), "first_name": "Guest", "username": username}, separators=(",", ":"))
    auth_date = str(int(datetime.now(timezone.utc).timestamp()))
    params = {"auth_date": auth_date, "user": user_json}
    data_check_string = "\n".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    hash_hex = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = hash_hex
    return urllib.parse.urlencode(params)


@pytest.mark.asyncio
async def test_demo_grant_lifecycle_upsert_expiry_and_revoke():
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)

        # 1. Grant with TTL
        g1 = await grant_demo_access(
            telegram_id=9001001,
            ttl_hours=12,
            donor_account_id=30,
            note="Партнер по звездам",
            created_by=777,
            engine=eng,
        )
        assert g1.telegram_id == 9001001
        assert g1.donor_account_id == 30
        assert g1.is_active is True
        assert g1.expires_at is not None
        assert g1.note == "Партнер по звездам"

        active = await get_active_demo_grant(9001001, engine=eng)
        assert active is not None and active.telegram_id == 9001001

        # 2. Upsert with ttl_hours=0 (unlimited)
        g2 = await grant_demo_access(
            telegram_id=9001001,
            ttl_hours=0,
            donor_account_id=31,
            note="Обновленный доступ",
            engine=eng,
        )
        assert g2.is_active is True
        assert g2.expires_at is None
        assert g2.donor_account_id == 31

        # 3. Grant expired in the past -> excluded from active
        await grant_demo_access(telegram_id=9001002, ttl_hours=24, note="Истекший", engine=eng)
        async with get_session(eng) as session:
            row_exp = (
                await session.execute(select(DemoAccessGrant).where(DemoAccessGrant.telegram_id == 9001002))
            ).scalar_one()
            row_exp.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
            await session.commit()

        assert await get_active_demo_grant(9001002, engine=eng) is None
        active_list = await list_active_demo_grants(engine=eng)
        active_ids = [r.telegram_id for r in active_list]
        assert 9001001 in active_ids
        assert 9001002 not in active_ids

        # 4. Instant revoke
        assert await revoke_demo_access(9001001, engine=eng) is True
        assert await get_active_demo_grant(9001001, engine=eng) is None
        assert await revoke_demo_access(9001001, engine=eng) is False
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_demo_webapp_readonly_admin_block_priority_and_revoke(monkeypatch):
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        bot_token = "123456:TEST_DEMO_BOT_TOKEN"
        monkeypatch.setattr(settings, "TG_BOT_TOKEN", bot_token)
        monkeypatch.setattr(settings, "ADMIN_TG_ID", 555000)
        monkeypatch.setattr(settings, "DEMO_DEFAULT_ACCOUNT_ID", 30)

        from bot.handlers import bot_context
        from core.runtime_registry import AccountRuntime, runtime_registry

        monkeypatch.setattr(bot_context, "db_engine", eng)

        # Create donor account id=30 and own account for tg_id=888002
        async with get_session(eng) as session:
            session.add(Account(id=30, phone="+70000000030", nickname="obwak_bot", role="user", status="active", tier="pro"))
            session.add(Account(id=31, owner_tg_id=888002, phone="+70000000031", nickname="OwnUser", role="user", status="active", tier="free"))
            await session.commit()
        await get_or_create_config(30, eng)
        await get_or_create_config(31, eng)

        rt30 = AccountRuntime(account_id=30, db_engine=eng)
        monkeypatch.setitem(runtime_registry._runtimes, 30, rt30)

        # Grant demo access to guest tg_id=888001 (no own account) and to tg_id=888002 (has own account)
        await grant_demo_access(888001, ttl_hours=24, donor_account_id=30, note="Partner", engine=eng)
        await grant_demo_access(888002, ttl_hours=24, donor_account_id=30, note="OwnHasPriority", engine=eng)

        guest_init = _make_tg_init_data(bot_token, 888001, "partner_guest")
        own_init = _make_tg_init_data(bot_token, 888002, "own_user")

        app = create_app()
        with TestClient(app) as client:
            # 1. GET /account/me & /config & /version as demo guest
            r_me = client.get("/api/v1/account/me", headers={"X-Telegram-Init-Data": guest_init})
            assert r_me.status_code == 200
            me_data = r_me.json()
            assert me_data["is_demo"] is True
            assert me_data["account_id"] == 30
            assert me_data["requires_onboarding"] is False
            assert me_data["has_tg_session"] is False

            r_cfg = client.get("/api/v1/config", headers={"X-Telegram-Init-Data": guest_init})
            assert r_cfg.status_code == 200

            r_ver = client.get("/api/v1/version", headers={"X-Telegram-Init-Data": guest_init})
            assert r_ver.status_code == 200
            assert r_ver.json()["is_demo"] is True

            # 2. POST /live/ticket allowed in whitelist
            r_tick = client.post("/api/v1/live/ticket", headers={"X-Telegram-Init-Data": guest_init})
            assert r_tick.status_code == 200

            # 3. Mutations blocked with 403
            for method, path, payload in (
                ("POST", "/api/v1/config", {"auto_boss_enabled": True}),
                ("PUT", "/api/v1/config", {"auto_boss_enabled": True}),
                ("PATCH", "/api/v1/config", {"auto_boss_enabled": True}),
                ("DELETE", "/api/v1/bosses/presets/1", None),
                ("POST", "/api/v1/action/boss/attack", {}),
            ):
                resp = client.request(method, path, json=payload, headers={"X-Telegram-Init-Data": guest_init})
                assert resp.status_code == 403, f"Expected 403 for {method} {path}, got {resp.status_code}"
                assert "Демо-режим" in resp.json().get("detail", "")

            # 4. Admin GET endpoints blocked with 403
            r_adm = client.get("/api/v1/admin/stats", headers={"X-Telegram-Init-Data": guest_init})
            assert r_adm.status_code == 403

            # 5. Own active account has priority over demo_access_grants
            r_own = client.get("/api/v1/account/me", headers={"X-Telegram-Init-Data": own_init})
            assert r_own.status_code == 200
            own_data = r_own.json()
            assert own_data["is_demo"] is False
            assert own_data["account_id"] == 31

            # 6. Instant revocation -> next GET rejected
            assert await revoke_demo_access(888001, engine=eng) is True
            r_revoked = client.get("/api/v1/config", headers={"X-Telegram-Init-Data": guest_init})
            assert r_revoked.status_code in (401, 403)
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_bot_demo_commands_and_start_guest_flow(monkeypatch):
    from bot.handlers import bot_context, cmd_demo_add, cmd_demo_del, cmd_demo_list, cmd_start

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        monkeypatch.setattr(bot_context, "db_engine", eng)
        monkeypatch.setattr(settings, "ADMIN_TG_ID", 555000)
        monkeypatch.setattr(settings, "WEBAPP_PUBLIC_URL", "https://example.com/prison")

        answers = []

        def _make_msg(text: str, uid: int):
            async def _answer(txt, **kwargs):
                answers.append((txt, kwargs))
            return SimpleNamespace(
                text=text,
                from_user=SimpleNamespace(id=uid, first_name="Tester", full_name="Tester", username="tester"),
                answer=_answer,
            )

        await cmd_demo_add(_make_msg("/demo_add 777111 24 Партнер", 555000))
        assert "Демо-доступ выдан" in answers[-1][0]
        assert "777111" in answers[-1][0]

        await cmd_demo_list(_make_msg("/demo_list", 555000))
        assert "777111" in answers[-1][0]

        # /start as demo guest without own account -> guest greeting + WebApp button, no pending_auth account created
        await cmd_start(_make_msg("/start", 777111))
        assert "гостевом демо-режиме" in answers[-1][0]
        assert answers[-1][1].get("reply_markup") is not None

        await cmd_demo_del(_make_msg("/demo_del 777111", 555000))
        assert "отозван" in answers[-1][0]
    finally:
        await dispose_test_pg_engine(eng)
