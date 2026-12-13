"""
Многопользовательские E2E-тесты в локальной песочнице (tests/sandbox/) поверх PostgreSQL 18.7
и регрессионные тесты стабилизации (подписка, notifier, ручная атака боссов, админка, UI).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from bot.notifier import TelegramNotifier, clear_blocked_chat, is_chat_blocked
from client.api.player import PlayerAPI
from client.api.social import SocialAPI
from client.auth_provider import AuthProvider
from client.http_client import GameHttpClient
from core.admin_logs import admin_log_buffer
from core.channel_subscription import ChannelSubscriptionService
from core.database import get_session, init_db
from core.module_registry import ModuleRegistry
from core.models import Account, BotConfig, SessionData
from core.version import humanize_release_summary
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from tests.sandbox import FakePrisonGameServer, make_mock_jwt
from web.app import app
from web.auth import verify_admin
from web.deps import get_runtime
from workers.routine_worker import RoutineWorker


async def _build_routine_worker(
    engine,
    server: FakePrisonGameServer,
    account_id: int,
    *,
    is_admin: bool = False,
):
    await ensure_test_account(engine, account_id)
    async with get_session(engine) as session:
        acc = await session.get(Account, account_id)
        acc.role = "superadmin" if is_admin else "user"
        acc.owner_username = "crazy4elovek" if is_admin else f"user_{account_id}"
        session.add(
            SessionData(
                account_id=account_id,
                access_token=make_mock_jwt(account_id),
                refresh_token=f"ref_multi_{account_id}",
            )
        )
        session.add(
            BotConfig(
                account_id=account_id,
                auto_katala=True,
                auto_monthly_tasks=True,
                auto_toilet_paper=True,
                auto_business=False,
                auto_beard=False,
                auto_podogrev=False,
                auto_podogrev_send=False,
                auto_biceps=False,
                auto_spit_balanda=False,
                auto_throw_yeast=False,
                auto_kolsik=False,
            )
        )
        await session.commit()

    client = server.create_http_client(account_id)
    auth = AuthProvider(account_id=account_id, http_client=client, db_engine=engine)
    http_cli = GameHttpClient(auth_provider=auth, custom_client=client, base_url="https://oldprison-prod.luckygem.online")
    p_api = PlayerAPI(http_client=http_cli)
    s_api = SocialAPI(http_client=http_cli)
    worker = RoutineWorker(
        player_api=p_api,
        db_engine=engine,
        account_id=account_id,
        social_api=s_api,
        enable_jitter=False,
    )
    return worker, client


@pytest.mark.asyncio
async def test_multiuser_katala_monthly_toilet_paper_in_sandbox(game_sandbox: FakePrisonGameServer):
    """2 аккаунта (админ + обычный) одновременно в ModuleRegistry: оба играют Каталу, выполняют делюгу и берут бумагу."""
    engine = await create_test_pg_engine()
    await init_db(engine)

    s1 = game_sandbox.add_account(1, user_id=10001, rubles=200, cigarettes=500, paper=10)
    s2 = game_sandbox.add_account(2, user_id=10002, rubles=200, cigarettes=500, paper=10)

    def _player_init_handler(acc, req, body):
        return {
            "userId": acc.user_id,
            "level": 25,
            "authority": 1000,
            "energy": 100,
            "maxEnergy": 100,
            "canClaimToiletPaper": not bool(acc.extra.get("paper_claimed")),
            "currencies": {
                "rubles": acc.rubles,
                "cigarettes": acc.cigarettes,
                "sugar": acc.sugar,
                "paper": acc.paper,
            },
        }

    def _claim_paper_handler(acc, req, body):
        acc.extra["paper_claimed"] = True
        acc.paper += 1
        return {"success": True, "balance": acc.paper}

    def _card_state_handler(acc, req, body):
        played = bool(acc.extra.get("katala_played"))
        return {
            "freeGameAvailable": not played,
            "canPlayFree": not played,
            "freeGamesLeft": 0 if played else 1,
            "level": 25,
        }

    def _card_start_handler(acc, req, body):
        return {"success": True, "cards": [{"rank": "A"}, {"rank": "K"}]}

    def _card_finish_handler(acc, req, body):
        acc.extra["katala_played"] = True
        return {"success": True, "result": {"cigarettes": 10}, "cooldownSec": 86400}

    def _monthly_state_handler(acc, req, body):
        prog = int(acc.extra.get("monthly_prog", 0))
        claimed = list(acc.extra.get("monthly_claimed", []))
        return {
            "global": {
                "year": 2026,
                "month": 12,
                "days": [{"dayId": 1, "action": "StressVictim", "target": 1}],
                "tiers": [{"tier": 1, "required": 1}],
            },
            "user": {
                "activeDayId": 1,
                "days": {"1": {"progress": prog, "completed": prog >= 1}},
                "claimableTiers": [1] if (prog >= 1 and 1 not in claimed) else [],
                "claimedTiers": claimed,
            },
        }

    def _friends_handler(acc, req, body):
        page = int(req.url.params.get("page") or 0)
        if page > 0:
            return {"friends": [], "profiles": [], "hasMore": False}
        return {"friends": [{"userId": 999001, "biceps": 10, "authority": 50}], "profiles": [{"userId": 999001, "biceps": 10, "authority": 50}], "hasMore": False}

    def _interaction_handler(acc, req, body):
        acc.extra["monthly_prog"] = int(acc.extra.get("monthly_prog", 0)) + 1
        return {"success": True, "message": "Вы победили"}

    def _monthly_claim_handler(acc, req, body):
        acc.extra.setdefault("monthly_claimed", []).append(1)
        return {"success": True}

    game_sandbox.register_route("GET", "/api/player/init", _player_init_handler)
    game_sandbox.register_route("POST", "/api/player/init", _player_init_handler)
    game_sandbox.register_route("POST", "/api/daily/toilet-paper", _claim_paper_handler)
    game_sandbox.register_route("GET", "/api/card/state", _card_state_handler)
    game_sandbox.register_route("POST", "/api/card/start", _card_start_handler)
    game_sandbox.register_route("POST", "/api/card/finish", _card_finish_handler)
    game_sandbox.register_route("GET", "/api/monthly/state", _monthly_state_handler)
    game_sandbox.register_route("GET", "/api/friendship/profiles*", _friends_handler)
    game_sandbox.register_route("GET", "/api/friendship/list*", _friends_handler)
    game_sandbox.register_route("POST", "/api/interaction/perform", _interaction_handler)
    game_sandbox.register_route("POST", "/api/monthly/claim", _monthly_claim_handler)

    w1, c1 = await _build_routine_worker(engine, game_sandbox, 1, is_admin=True)
    w2, c2 = await _build_routine_worker(engine, game_sandbox, 2, is_admin=False)
    reg = ModuleRegistry()
    try:
        r1, r2 = await asyncio.gather(
            reg.run_managed("routine", w1.run_cycle, account_id=1, db_engine=engine),
            reg.run_managed("routine", w2.run_cycle, account_id=2, db_engine=engine),
        )
        assert r1["toilet_paper_claimed"] is True
        assert r2["toilet_paper_claimed"] is True
        assert r1["katala_played"] is True
        assert r2["katala_played"] is True
        assert r1["monthly_actions_done"] == 1, f"r1={r1}, reqs={[(r.method, r.path, r.status_code, r.response_json) for r in game_sandbox.get_requests(account_id=1)]}"
        assert r2["monthly_actions_done"] == 1, f"r2={r2}"
        assert s1.rubles == 200 and s2.rubles == 200
        assert s1.paper == 11 and s2.paper == 11
    finally:
        await c1.aclose()
        await c2.aclose()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_manual_boss_start_keys_and_daily_limit_feedback(monkeypatch):
    """Ручная атака босса возвращает понятные ошибки при нехватке ключей и достижении дневного лимита."""
    class _FakeBossApi:
        def __init__(self, boot_payload):
            self._boot = boot_payload

        async def get_bootstrap(self):
            return self._boot

        async def start_battle(self, *a, **kw):
            raise AssertionError("start_battle should not be called when pre-check fails")

    rt = get_runtime(1)
    monkeypatch.setattr(rt, "db_engine", None)
    app.dependency_overrides[verify_admin] = lambda: True
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Не хватает ключей на Махно (bossId=3 требует ключ Сизого 2)
            monkeypatch.setattr(
                rt,
                "boss_api",
                _FakeBossApi({"playerStats": {"keys": {"2": 0}, "dailyWins": {"3": 0}}}),
            )
            r_keys = await client.post("/api/v1/actions/boss/start", json={"bossId": 3, "mode": "pacansky"})
            assert r_keys.status_code == 200
            d_keys = r_keys.json()
            assert d_keys["success"] is False
            assert d_keys["code"] == "insufficient_keys"
            assert "ключ" in d_keys["message"].lower()

            # 2. Достигнут дневной лимит 7/7 на Махно (bossId=3, ключи есть)
            import web.routers.bosses as bosses_router
            bosses_router._MANUAL_BOSS_START_LAST_TS.pop(1, None)
            monkeypatch.setattr(
                rt,
                "boss_api",
                _FakeBossApi({"playerStats": {"keys": {"2": 5}, "dailyWins": {"3": 7}}}),
            )
            r_lim = await client.post("/api/v1/actions/boss/start", json={"bossId": 3, "mode": "pacansky"})
            assert r_lim.status_code == 200
            d_lim = r_lim.json()
            assert d_lim["success"] is False
            assert d_lim["code"] == "daily_limit_reached"
            assert "7/7" in d_lim["message"]
    finally:
        app.dependency_overrides.pop(verify_admin, None)


@pytest.mark.asyncio
async def test_channel_subscription_invalid_participant_and_notifier_blocked(caplog):
    """PARTICIPANT_ID_INVALID изолируется без спама; bot.notifier прекращает ретраи при Forbidden."""
    svc = ChannelSubscriptionService()
    assert await svc.check_member_status(0) == "error"
    assert await svc.check_member_status(-5) == "error"

    class _InvalidBot:
        async def get_chat_member(self, **kwargs):
            raise RuntimeError("Telegram server says - Bad Request: PARTICIPANT_ID_INVALID")

    svc._notify_admin_error = AsyncMock()
    st_inv = await svc.check_member_status(999111222, force=True, bot=_InvalidBot())
    assert st_inv == "error"
    assert svc._notify_admin_error.call_count == 0

    # Notifier: Forbidden -> 1 попытка, кулдаун, clear_blocked_chat снимает блок
    clear_blocked_chat(295205021)

    class _ForbiddenErr(Exception):
        pass

    _ForbiddenErr.__name__ = "TelegramForbiddenError"
    fake_bot = SimpleNamespace(send_message=AsyncMock(side_effect=_ForbiddenErr("Telegram server says - Forbidden: bot was blocked by the user")))
    notifier = TelegramNotifier(bot=fake_bot, admin_id=295205021)
    assert await notifier.notify("Тестовое сообщение") is False
    assert fake_bot.send_message.call_count == 1
    assert is_chat_blocked(295205021) is True

    # Повторный вызов в кулдауне не дергает Telegram API
    assert await notifier.notify("Второе сообщение") is False
    assert fake_bot.send_message.call_count == 1
    clear_blocked_chat(295205021)
    assert is_chat_blocked(295205021) is False


def test_humanize_release_summary_strips_tech_and_admin_logs_1000():
    """humanize_release_summary отфильтровывает техжаргон, а admin_log_buffer отдает 1000 строк."""
    cleaned = humanize_release_summary("Исправлена админка и PostgreSQL | Улучшена работа с боссами")
    assert "админ" not in cleaned.lower()
    assert "postgres" not in cleaned.lower()
    assert "босс" in cleaned.lower()

    fallback = humanize_release_summary("Рефакторинг API и SSE кэша в админке")
    assert "админ" not in fallback.lower()
    assert "api" not in fallback.lower()

    recent = admin_log_buffer.get_recent(limit=1000)
    assert isinstance(recent, list)
