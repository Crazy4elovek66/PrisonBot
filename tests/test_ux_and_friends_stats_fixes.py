import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from bot.handlers import bot_context
from core.config import settings
from core.db import get_session, init_db
from core.models import Account
from core.runtime_registry import AccountRuntime, runtime_registry
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from tests.test_admin_delete_account import _make_tg_init_data
from web.app import create_app


@pytest.mark.asyncio
async def test_offer_required_strictly_before_auth_methods(monkeypatch):
    """Новый пользователь видит offer_accepted=False, не может стартовать вход до accept-offer."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_admin_token_xyz")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:TEST_BOT_TOKEN_XYZ")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 999999)
    monkeypatch.setattr(bot_context, "db_engine", eng)

    try:
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", owner_tg_id=999999, role="superadmin", tier="admin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:4402", owner_tg_id=4402, role="user", tier="free", status="pending_auth", is_active=True, terms_accepted_at=None))
            await session.commit()

        app = create_app()
        u2_hdr = {"X-Telegram-Init-Data": _make_tg_init_data(4402, settings.TG_BOT_TOKEN, "offer_user")}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_me = await client.get("/api/v1/account/me", headers=u2_hdr)
            assert r_me.status_code == 200
            me = r_me.json()
            assert me["offer_accepted"] is False
            assert me["onboarding_step"] == "offer"

            # Попытка начать вход до принятия оферты блокируется 403
            r_phone = await client.post("/api/v1/onboarding/phone/start", json={"phone": "+79991112233"}, headers=u2_hdr)
            assert r_phone.status_code == 403
            assert r_phone.json()["code"] == "offer_required"

            r_qr = await client.post("/api/v1/account/connect/tg/qr/start", headers=u2_hdr)
            assert r_qr.status_code == 403

            # Принятие оферты открывает шаг выбора способа входа
            r_acc = await client.post("/api/v1/account/accept-offer", json={}, headers=u2_hdr)
            assert r_acc.status_code == 200
            assert r_acc.json()["offer_accepted"] is True

            r_me2 = await client.get("/api/v1/account/me", headers=u2_hdr)
            assert r_me2.status_code == 200
            assert r_me2.json()["offer_accepted"] is True
            assert r_me2.json()["onboarding_step"] == "choose_method"
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_concurrent_friends_stats_no_integrity_error(monkeypatch):
    """5 параллельных GET /api/v1/friends/stats на новом аккаунте завершаются 200 OK без IntegrityError."""
    eng = await create_test_pg_engine()
    await init_db(eng)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_admin_token_xyz")
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", "123456:TEST_BOT_TOKEN_XYZ")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 999999)
    monkeypatch.setattr(bot_context, "db_engine", eng)
    runtime_registry._runtimes.pop(2, None)

    try:
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", owner_tg_id=999999, role="superadmin", tier="admin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:5502", owner_tg_id=5502, role="user", tier="free", status="active", is_active=True))
            await session.commit()

        mock_social = MagicMock()
        mock_social.get_all_friend_profiles = AsyncMock(return_value=[
            {"userId": 10001, "nickname": "Друг1", "authority": 5000, "level": 10},
            {"userId": 10002, "nickname": "Друг2", "authority": 8000, "level": 12},
        ])
        mock_boss = MagicMock()
        mock_boss.get_active_boss = AsyncMock(return_value={})

        rt2 = AccountRuntime(account_id=2, db_engine=eng)
        rt2.social_api = mock_social
        rt2.boss_api = mock_boss
        runtime_registry.register(2, rt2)

        app = create_app()
        u2_hdr = {"X-Telegram-Init-Data": _make_tg_init_data(5502, settings.TG_BOT_TOKEN, "u5502")}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            responses = await asyncio.gather(
                *[client.get("/api/v1/friends/stats?force=true", headers=u2_hdr) for _ in range(5)]
            )
        for resp in responses:
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert len(data["friends"]) == 2
    finally:
        runtime_registry._runtimes.pop(2, None)
        await dispose_test_pg_engine(eng)


def test_ios_scroll_css_and_boss_menu_optimistic_debounce_contracts():
    """Проверяет отсутствие content-visibility: auto, компактность ротации и дебаунс + защиту SSE в Меню боссов."""
    for css_path in (
        Path("web/static/styles.css"),
        Path("web/static/theme_concrete_copper.css"),
        Path("web/static/theme_winter.css"),
    ):
        css = css_path.read_text(encoding="utf-8")
        assert "content-visibility: auto" not in css

    styles_css = Path("web/static/styles.css").read_text(encoding="utf-8")
    assert "#boss-modal-strategy-panel" in styles_css
    assert "max-height: 110px" in styles_css
    assert "touch-action: manipulation" in styles_css

    boss_js = Path("web/static/js/boss_menu_presets.js").read_text(encoding="utf-8")
    assert "syncBossMenuCardsInPlace()" in boss_js
    assert "debounceMs: 400" in boss_js
    assert "isBossMenuEditing" in boss_js

    sse_js = Path("web/static/js/live_sse.js").read_text(encoding="utf-8")
    assert "isBossMenuEditing" in sse_js
