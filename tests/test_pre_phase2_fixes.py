import asyncio
import gzip
import json
import subprocess
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import create_async_engine

from bot.handlers import bot_context
from client.http_client import GameHttpClient
from core.config import settings
from core.database import get_session, init_db
from core.drop_parser import DropParser
from core.models import Account, BotConfig, Notification
from core.state_hub import LiveStateHub
from web.app import app
from web.routes import _flight_cache
from workers.boss_worker import BossWorker, format_boss_outcome_telegram_message
from tests._frontend_helpers import read_all_frontend_js
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _isolate_state():
    snapshot = dict(bot_context.__dict__)
    _flight_cache.invalidate()
    try:
        yield
    finally:
        bot_context.__dict__.clear()
        bot_context.__dict__.update(snapshot)
        _flight_cache.invalidate()


@pytest.mark.asyncio
async def test_singleflight_gzip_clone_decodes_cleanly():
    payload = gzip.compress(json.dumps({"ok": True, "boss": "Раиса"}).encode("utf-8"))
    calls = {"count": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        await asyncio.sleep(0.02)
        return httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            content=payload,
        )

    mock_auth = MagicMock()
    mock_auth.get_valid_token = AsyncMock(return_value="tok_123")
    mock_http = httpx.AsyncClient(base_url="https://test.local", transport=httpx.MockTransport(handler))
    cli = GameHttpClient(auth_provider=mock_auth, base_url="https://test.local", custom_client=mock_http, enable_rate_limiter=False)

    try:
        r1, r2 = await asyncio.gather(cli.get("/api/boss/bootstrap"), cli.get("/api/boss/bootstrap"))
        assert calls["count"] == 1
        assert r1.json() == {"ok": True, "boss": "Раиса"}
        assert r2.json() == {"ok": True, "boss": "Раиса"}
    finally:
        await mock_http.aclose()


def test_victory_telegram_message_no_duplicate_sets_or_stashed_gear():
    vic = {
        "boss_name": "Супермен",
        "mode": "pacansky",
        "rewards": [
            {"currency": "sugar", "label": "Сахар", "amount": 500},
            {"currency": "shproty", "label": "Шпроты", "amount": 3},
            {"currency": "authority", "label": "Авторитет", "amount": 500},
            {"currency": "keys", "label": "Ключи", "amount": 1},
        ],
        "drops": [
            {
                "kind": "clothing",
                "display_name": 'Комплект "Супермен" 1/3 - Подкинуть яда +45',
            },
            {
                "kind": "tattoo",
                "display_name": 'Комплект "Чикано" 1/34 - Урон +10',
            },
            {
                "kind": "stashed_gear",
                "item_name": "Лезвие",
            },
        ],
    }
    msg = format_boss_outcome_telegram_message([vic], [])
    reward_line = next(line for line in msg.splitlines() if line.startswith("🔥 Награды:"))
    assert "Сахар +500" in reward_line
    assert "Шпроты +3" in reward_line
    assert "Авторитет +500" in reward_line
    assert "Ключи +1" in reward_line
    assert 'Комплект "Супермен"' not in reward_line
    assert "Заныканный шмот: Лезвие" not in reward_line
    assert msg.count('👕 Шмот комплекта: Комплект "Супермен" 1/3 - Подкинуть яда +45') == 1
    assert msg.count("🎒 Заныканный шмот: Лезвие") == 1


@pytest.mark.asyncio
async def test_notifications_preserve_historical_set_progress_and_stash_normalize(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_test_token_123")
    monkeypatch.setattr(settings, "DEBUG", False)
    db_path = tmp_path / "hist_prog.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+70001112233", nickname="Hero"))
        session.add(BotConfig(account_id=1))
        for prog_n, tid in ((14, 298), (15, 299), (16, 300)):
            session.add(
                Notification(
                    account_id=1,
                    category="bosses",
                    title="Победа над боссом: Раиса",
                    drops=[
                        {
                            "kind": "tattoo",
                            "type": "tattoo",
                            "tattooId": tid,
                            "id": tid,
                            "set_id": "Ураган",
                            "set_name": "Ураган",
                            "owned_count": prog_n,
                            "total_parts": 34,
                            "set_progress": f"{prog_n}/34",
                            "display_name": f"Ураган {prog_n}/34",
                        }
                    ],
                )
            )

    mock_player_api = MagicMock()
    # Current inventory has 19 parts of Hurricane, must NOT overwrite historical 14/34, 15/34, 16/34
    mock_player_api.get_wardrobe_inventory = AsyncMock(
        return_value={"ownedTattoos": list(range(298, 316)) + [773], "ownedClothing": [], "ownedCameras": []}
    )
    bot_context.db_engine = engine
    bot_context.player_api = mock_player_api

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/v1/notifications?limit=10", headers={"X-Admin-Token": "strong_test_token_123"})
            assert resp.status_code == 200
            items = resp.json()["notifications"]
            progress_vals = sorted(it["drops"][0]["set_progress"] for it in items)
            assert progress_vals == ["14/34", "15/34", "16/34"]
    finally:
        await dispose_test_pg_engine(engine)

    stash_norm = DropParser.normalize_drop_item({"kind": "stash", "title": "Нычка"})
    assert stash_norm["kind"] == "stash"
    assert stash_norm["previewable"] is False


def test_app_js_fitting_room_previewable_contract():
    app_js_text = read_all_frontend_js()
    assert "isWardrobePreviewableReward(previewData.item, previewData.kind || previewData.type" in app_js_text

    import re as _re
    m1 = _re.search(r"function isWardrobePreviewableReward\([\s\S]*?\r?\n\}", app_js_text)
    m2 = _re.search(r"function isDropItemPreviewable\([\s\S]*?\r?\n\}", app_js_text)
    assert m1 and m2
    script = (
        m1.group(0)
        + "\n"
        + m2.group(0)
        + "\n"
        + r"""
const res = {
  tattooFallback: isWardrobePreviewableReward({ id: 298, name: "Ураган", zone: 2 }, "tattoos"),
  clothFallback: isWardrobePreviewableReward({ id: 13, name: "Куртка", zone: 4 }, "clothing"),
  stashedGear: isWardrobePreviewableReward({ kind: "stashed_gear", name: "Гвоздь" }),
  stash: isWardrobePreviewableReward({ kind: "stash", name: "Нычка" }),
  dropTattoo: isDropItemPreviewable({ kind: "tattoo", setName: "Ураган", tattooId: 298 }),
  dropStash: isDropItemPreviewable({ kind: "stash", id: 1, title: "Нычка" }),
  dropGear: isDropItemPreviewable({ kind: "stashed_gear", id: 2, name: "Гвоздь" }),
};
process.stdout.write(JSON.stringify(res));
"""
    )
    proc = subprocess.run(["node", "-"], input=script, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", check=True)
    res = json.loads(proc.stdout.strip())
    assert res["tattooFallback"] is True
    assert res["clothFallback"] is True
    assert res["stashedGear"] is False
    assert res["stash"] is False
    assert res["dropTattoo"] is True
    assert res["dropStash"] is False
    assert res["dropGear"] is False


@pytest.mark.asyncio
async def test_manual_melee_hit_starts_timer_and_updates_live_boss(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_test_token_123")
    monkeypatch.setattr(settings, "DEBUG", False)
    db_path = tmp_path / "melee_hit.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    mock_boss_api = MagicMock()
    mock_boss_api.hit_boss = AsyncMock(return_value={"success": True, "currentHp": 49500})
    mock_boss_api.get_bootstrap = AsyncMock(
        return_value={"state": "active", "session": {"bossId": 1, "currentHp": 49500, "maxHp": 50000}}
    )
    # Simulate delayed/empty weapons endpoint right after hit
    mock_boss_api.get_weapons = AsyncMock(return_value={"punchChestCooldownSec": 28800})
    mock_boss_api.get_all_bosses = AsyncMock(return_value=[{"id": 1, "name": "Кирпич"}])

    worker = BossWorker(account_id=1, boss_api=mock_boss_api, db_engine=engine, enable_jitter=False, state_hub=LiveStateHub())
    bot_context.db_engine = engine
    bot_context.boss_api = mock_boss_api
    bot_context.boss_worker = worker
    bot_context.prison_api = None
    bot_context.player_api = None

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            before_ts = time.time()
            hit_resp = await client.post(
                "/api/v1/actions/boss/hit",
                json={"weapon": "punchChest", "count": 1},
                headers={"X-Admin-Token": "strong_test_token_123"},
            )
            assert hit_resp.status_code == 200
            h_data = hit_resp.json()
            assert h_data.get("hitTimestamp")
            assert h_data["meleeTimestamps"]["lastPunchChestTime"] == h_data["hitTimestamp"]
            assert worker.melee_ready_at["punchChest"] > before_ts + 60.0

            live_resp = await client.get("/api/v1/live/boss", headers={"X-Admin-Token": "strong_test_token_123"})
            assert live_resp.status_code == 200
            assert live_resp.json()["meleeTimestamps"]["lastPunchChestTime"] is not None
    finally:
        await dispose_test_pg_engine(engine)


def test_new_routine_icons_rgba_transparent_and_referenced():
    for fname in ("spit_balanda.webp", "throw_yeast.webp"):
        p = ROOT / "web" / "static" / "assets" / "icons" / fname
        assert p.exists(), f"Missing {p}"
        img = Image.open(p)
        assert img.mode == "RGBA"
        assert img.getpixel((0, 0))[3] == 0
        assert img.getpixel((img.width - 1, img.height - 1))[3] == 0

    index_html = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert "spit_balanda.webp?v=20261207_02" in index_html
    assert "throw_yeast.webp?v=20261207_02" in index_html


@pytest.mark.asyncio
async def test_boss_queue_jit_keys_and_anti_drain_circuit_breaker(tmp_path):
    db_path = tmp_path / "jit_keys.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+70001112233", nickname="Hero"))
        session.add(
            BotConfig(
                account_id=1,
                is_paused=False,
                auto_boss_enabled=True,
                auto_boss_summon=True,
                boss_auto_buy_keys=True,
                boss_auto_buy_keys_ids="[3]",
                boss_targets=[
                    {"bossId": 59, "mode": "pacansky", "limit": 7},
                    {"bossId": 3, "mode": "pacansky", "limit": 7},
                ],
            )
        )

    mock_player_api = MagicMock()
    mock_player_api.init_player = AsyncMock(return_value={"currencies": {"rubles": 500, "paper": 500}})

    mock_boss_api = MagicMock()
    mock_boss_api.get_weapons = AsyncMock(return_value={})
    mock_boss_api.buy_key = AsyncMock(return_value={"success": True})
    mock_boss_api.start_battle = AsyncMock(return_value={"success": True, "session": {"sessionId": "s_new", "bossId": 1, "currentHp": 1000}})

    worker = BossWorker(
        account_id=1,
        boss_api=mock_boss_api,
        player_api=mock_player_api,
        db_engine=engine,
        enable_jitter=False,
        state_hub=LiveStateHub(),
    )

    try:
        # 1. dailyWins=2/7, missingKeysCount=0 -> attacks without buying keys
        mock_boss_api.get_bootstrap = AsyncMock(return_value={"state": "none", "playerStats": {"keys": {"1": 2}}})
        mock_boss_api.get_all_bosses = AsyncMock(
            return_value=[
                {"id": 59, "name": "Кирпич", "requiredKeyBossId": 59, "requiredKeysCount": 1, "dailyWins": 2, "dailyLimit": 7},
                {"id": 2, "name": "Сизый", "requiredKeyBossId": 2, "requiredKeysCount": 1, "dailyWins": 0, "dailyLimit": 7},
            ]
        )
        summoned, _, _ = await worker._try_summon_next_boss(
            bootstrap={"state": "none", "playerStats": {"keys": {"59": 2}}},
            config=None,
            prisons_data={"prisons": []},
            active_preset=None,
            preset_steps=[],
            results={"summoned_bosses": [], "errors": []},
        )
        assert summoned is True
        assert mock_boss_api.buy_key.await_count == 0
        mock_boss_api.start_battle.assert_awaited_once_with(boss_id=59, mode="pacansky")

        # 2. dailyWins=2/7, missingKeysCount=3 on buyable boss 3 -> buys exactly 3 keys and immediately calls start_battle
        mock_boss_api.buy_key.reset_mock()
        mock_boss_api.start_battle.reset_mock()
        mock_boss_api.get_all_bosses = AsyncMock(
            return_value=[
                {"id": 59, "name": "Кирпич", "requiredKeyBossId": 59, "requiredKeysCount": 1, "dailyWins": 7, "dailyLimit": 7},
                {"id": 3, "name": "Махно", "requiredKeyBossId": 2, "requiredKeysCount": 3, "dailyWins": 2, "dailyLimit": 7},
            ]
        )
        summoned2, _, _ = await worker._try_summon_next_boss(
            bootstrap={"state": "none", "playerStats": {"keys": {"59": 0, "2": 0}, "dailyWins": {"59": 7, "3": 2}}},
            config=None,
            prisons_data={"prisons": []},
            active_preset=None,
            preset_steps=[],
            results={"summoned_bosses": [], "errors": []},
        )
        assert summoned2 is True
        assert mock_boss_api.buy_key.await_count == 3
        mock_boss_api.start_battle.assert_awaited_once_with(boss_id=3, mode="pacansky")

        # 3. dailyWins=7/7 on boss 59 -> 0 buys for boss 59, skips to boss 3 (0 buys if has keys)
        mock_boss_api.buy_key.reset_mock()
        mock_boss_api.start_battle.reset_mock()
        mock_boss_api.get_all_bosses = AsyncMock(
            return_value=[
                {"id": 59, "name": "Кирпич", "requiredKeyBossId": 59, "requiredKeysCount": 1, "dailyWins": 7, "dailyLimit": 7},
                {"id": 3, "name": "Махно", "requiredKeyBossId": 2, "requiredKeysCount": 1, "dailyWins": 1, "dailyLimit": 7},
            ]
        )
        summoned3, _, _ = await worker._try_summon_next_boss(
            bootstrap={"state": "none", "playerStats": {"keys": {"59": 0, "2": 1}, "dailyWins": {"59": 7, "3": 1}}},
            config=None,
            prisons_data={"prisons": []},
            active_preset=None,
            preset_steps=[],
            results={"summoned_bosses": [], "errors": []},
        )
        assert summoned3 is True
        assert mock_boss_api.buy_key.await_count == 0
        mock_boss_api.start_battle.assert_awaited_once_with(boss_id=3, mode="pacansky")

        # 4. start_battle fails after buying 1 key -> Anti-Drain Guard blocks repeat buy on next call
        mock_boss_api.buy_key.reset_mock()
        mock_boss_api.start_battle = AsyncMock(side_effect=RuntimeError("start_rejected"))
        mock_boss_api.get_all_bosses = AsyncMock(
            return_value=[
                {"id": 59, "name": "Кирпич", "requiredKeyBossId": 59, "requiredKeysCount": 1, "dailyWins": 7, "dailyLimit": 7},
                {"id": 3, "name": "Махно", "requiredKeyBossId": 2, "requiredKeysCount": 1, "dailyWins": 2, "dailyLimit": 7},
            ]
        )
        await worker._try_summon_next_boss(
            bootstrap={"state": "none", "playerStats": {"keys": {"1": 0, "2": 0}, "dailyWins": {"59": 7, "3": 2}}},
            config=None,
            prisons_data={"prisons": []},
            active_preset=None,
            preset_steps=[],
            results={"summoned_bosses": [], "errors": []},
        )
        assert mock_boss_api.buy_key.await_count == 1

        # Next tick: Circuit Breaker blocks buying again!
        mock_boss_api.buy_key.reset_mock()
        await worker._try_summon_next_boss(
            bootstrap={"state": "none", "playerStats": {"keys": {"1": 0, "2": 0}, "dailyWins": {"59": 7, "3": 2}}},
            config=None,
            prisons_data={"prisons": []},
            active_preset=None,
            preset_steps=[],
            results={"summoned_bosses": [], "errors": []},
        )
        assert mock_boss_api.buy_key.await_count == 0
    finally:
        await dispose_test_pg_engine(engine)
