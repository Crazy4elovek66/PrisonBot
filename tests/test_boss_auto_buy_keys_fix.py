import logging
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from bot.handlers import bot_context
from core.config import MSK_TZ, settings
from core.database import get_session, init_db
from core.models import BotConfig
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from web.app import app
from workers.boss.summon import _TEMP_BUY_COOLDOWN
from workers.boss_worker import BossWorker


def _makhno_boss_meta(missing_keys: int = 3, owned_keys: int = 0) -> dict:
    return {
        "id": 3,
        "name": "Махно",
        "dailyWins": 5,
        "dailyLimit": 7,
        "requiredKeyBossId": 3,
        "requiredKeysCount": 3,
        "ownedKeysCount": owned_keys,
        "missingKeysCount": missing_keys,
        "isLocked": False,
        "canAttack": missing_keys == 0,
        "attackBlockReason": "Не хватает ключей" if missing_keys > 0 else None,
        "modesAccess": {
            "pacansky": {
                "available": True,
                "canAttack": missing_keys == 0,
                "reason": "Не хватает ключей" if missing_keys > 0 else None,
                "requiredKeysCount": 3,
            }
        },
    }


@pytest.mark.asyncio
async def test_makhno_auto_buy_uses_fresh_balance_after_reward_and_summons():
    _TEMP_BUY_COOLDOWN.clear()
    boss_api = MagicMock()
    boss_api.get_all_bosses = AsyncMock(
        return_value=[
            _makhno_boss_meta(missing_keys=3, owned_keys=0),
            {
                "id": 10,
                "name": "Пресс",
                "dailyWins": 0,
                "dailyLimit": 7,
                "requiredKeyBossId": 9,
                "requiredKeysCount": 3,
                "ownedKeysCount": 3,
                "missingKeysCount": 0,
                "isLocked": False,
                "canAttack": True,
                "modesAccess": {"pacansky": {"available": True, "canAttack": True}},
            },
        ]
    )
    boss_api.buy_key = AsyncMock(return_value={"success": True})
    boss_api.start_battle = AsyncMock(return_value={"success": True, "sessionId": "s_makhno"})

    player_api = MagicMock()

    async def _init_player(force: bool = False):
        if force:
            return {"currencies": {"rubles": 25}, "playerStats": {"keys": {"3": 0}}}
        return {"currencies": {"rubles": 5}, "playerStats": {"keys": {"3": 0}}}

    player_api.init_player = AsyncMock(side_effect=_init_player)
    player_api.invalidate_init_cache = MagicMock()

    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_boss_enabled=True,
        auto_boss_summon=True,
        boss_auto_buy_keys=True,
        boss_auto_buy_keys_ids=[3],
        boss_auto_buy_min_rubles=0,
        boss_auto_buy_min_paper=0,
        boss_buy_blocklist={},
        boss_targets=[
            {"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Махно"},
            {"bossId": 10, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Пресс"},
        ],
    )
    worker = BossWorker(account_id=911, boss_api=boss_api, player_api=player_api, enable_jitter=False)
    worker._load_fresh_boss_config = AsyncMock(return_value=cfg)
    worker._fetch_bootstrap_ready = AsyncMock(return_value={"currencies": {"rubles": 25}, "playerStats": {"keys": {"3": 3}}})

    results = {"summoned_bosses": []}
    summoned, _, _ = await worker._try_summon_next_boss(
        bootstrap={"currencies": {"rubles": 5}, "playerStats": {"keys": {"3": 0, "9": 3}}},
        config=cfg,
        prisons_data={"prisons": []},
        active_preset=None,
        preset_steps=[],
        results=results,
    )
    assert summoned is True
    assert boss_api.buy_key.await_count == 3
    boss_api.start_battle.assert_awaited_once_with(boss_id=3, mode="pacansky")


@pytest.mark.asyncio
async def test_makhno_insufficient_funds_logs_exact_reason_and_does_not_blocklist(caplog):
    _TEMP_BUY_COOLDOWN.clear()
    boss_api = MagicMock()
    boss_api.get_all_bosses = AsyncMock(return_value=[_makhno_boss_meta(missing_keys=3, owned_keys=0)])
    boss_api.buy_key = AsyncMock()

    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"currencies": {"rubles": 10}})

    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_boss_enabled=True,
        auto_boss_summon=True,
        boss_auto_buy_keys=True,
        boss_auto_buy_keys_ids=[3],
        boss_auto_buy_min_rubles=0,
        boss_auto_buy_min_paper=0,
        boss_buy_blocklist={},
        boss_targets=[{"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Махно"}],
    )
    worker = BossWorker(account_id=912, boss_api=boss_api, player_api=player_api, enable_jitter=False)
    worker._load_fresh_boss_config = AsyncMock(return_value=cfg)
    worker._record_daily_buy_block = AsyncMock()

    with caplog.at_level(logging.INFO, logger="workers.boss_worker"):
        summoned, _, _ = await worker._try_summon_next_boss(
            bootstrap={"currencies": {"rubles": 10}, "playerStats": {"keys": {"3": 0}}},
            config=cfg,
            prisons_data={"prisons": []},
            active_preset=None,
            preset_steps=[],
            results={"summoned_bosses": []},
        )
    assert summoned is False
    boss_api.buy_key.assert_not_awaited()
    worker._record_daily_buy_block.assert_not_awaited()
    assert "insufficient_funds (currency=rubles, have=10, need=18, reserve=0)" in caplog.text


@pytest.mark.asyncio
async def test_transient_buy_error_sets_temp_cooldown_while_contract_error_blocklists():
    _TEMP_BUY_COOLDOWN.clear()
    boss_api = MagicMock()
    boss_api.buy_key = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"currencies": {"rubles": 50}})

    cfg = SimpleNamespace(
        boss_auto_buy_keys=True,
        boss_auto_buy_keys_ids=[3],
        boss_auto_buy_min_rubles=0,
        boss_auto_buy_min_paper=0,
        boss_buy_blocklist={},
    )
    worker = BossWorker(account_id=913, boss_api=boss_api, player_api=player_api, enable_jitter=False)
    worker._record_daily_buy_block = AsyncMock()

    b_meta = _makhno_boss_meta(missing_keys=3, owned_keys=0)
    ok1 = await worker._maybe_auto_buy_keys_for_boss(
        cfg,
        b_meta,
        {"currencies": {"rubles": 50}, "playerStats": {"keys": {"3": 0}}},
        mode="pacansky",
        user_limit=7,
    )
    assert ok1 is False
    worker._record_daily_buy_block.assert_not_awaited()
    assert (913, 3) in _TEMP_BUY_COOLDOWN
    assert "temp_buy_cooldown" in worker._last_buy_skip_reason

    # Жесткая ошибка контракта -> запись в суточный блок-лист
    _TEMP_BUY_COOLDOWN.clear()
    boss_api.buy_key = AsyncMock(return_value={"success": False, "message": "price_mismatch"})
    ok2 = await worker._maybe_auto_buy_keys_for_boss(
        cfg,
        b_meta,
        {"currencies": {"rubles": 50}, "playerStats": {"keys": {"3": 0}}},
        mode="pacansky",
        user_limit=7,
    )
    assert ok2 is False
    worker._record_daily_buy_block.assert_awaited_once()


@pytest.mark.asyncio
async def test_admin_guards_boss_buy_blocklist_details_and_psutil_in_requirements(monkeypatch):
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await ensure_test_account(eng, 1, nickname="AdminAcc")
        today_msk = datetime.now(MSK_TZ).strftime("%Y-%m-%d")

        async with get_session(eng) as session:
            session.add(
                BotConfig(
                    account_id=1,
                    boss_buy_blocklist={
                        "date_msk": today_msk,
                        "blocked": {
                            "4:avtoritetny": {"reason": "price_mismatch", "at": "2026-12-02T16:00:00+03:00"}
                        },
                    },
                )
            )
            await session.commit()

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_bl_token")
        bot_context.db_engine = eng
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/api/v1/admin/guards", headers={"X-Admin-Token": "test_bl_token"})
            assert r.status_code == 200
            bl_guard = next(g for g in r.json()["guards"] if g["key"] == "boss_buy_blocklist")
            assert bl_guard["status"] == "tripped"
            items = bl_guard["details"]["blocked_items"]
            assert len(items) == 1
            assert items[0]["boss_id"] == 4
            assert items[0]["boss_name"] == "Лютый"
            assert items[0]["reason"] == "price_mismatch"
    finally:
        bot_context.db_engine = None
        await dispose_test_pg_engine(eng)

    req_txt = (Path(__file__).resolve().parent.parent / "requirements.txt").read_text(encoding="utf-8")
    assert "psutil>=" in req_txt
