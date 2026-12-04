import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from client.api.boss import check_boss_attack_eligibility
from core.config import MSK_TZ
from core.database import get_or_create_config, get_session, init_db
from core.drop_parser import DropParser
from core.models import Account, BotConfig
from workers.boss_worker import BossWorker
from tests._frontend_helpers import read_all_frontend_js
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account

ROOT = Path(__file__).resolve().parent.parent


def test_stashed_gear_parsing_and_reclassification():
    # 1. Raw boss/claim with stashGearDrops, stashGearReward, rewards[type=stashgear], and stash
    raw_claim = {
        "bossId": 4,
        "bossName": "Лютый",
        "mode": "pacansky",
        "stashGearDrops": [{"id": 701, "name": "Штаны в изоленте", "qty": 1}],
        "rewards": {
            "cigarettes": 500,
            "items": [
                {"type": "stashgear", "partId": 88, "name": "Заточка из нычки", "amount": 1},
            ],
            "collectionDrop": [{"itemId": 101, "name": "Фикс"}],
        },
    }
    parsed = DropParser.parse_boss_claim(raw_claim)
    drops = parsed["drops"]

    stashed = [d for d in drops if d["kind"] == "stashed_gear"]
    stashes = [d for d in drops if d["kind"] == "stash"]

    assert len(stashed) >= 2
    for sg in stashed:
        assert sg["kind"] == "stashed_gear"
        assert sg["icon"] == "/static/assets/icons/stashed_gear.webp"
        assert sg["previewable"] is False
        assert "нычк" not in sg["title"].lower() or "из нычки" in sg["title"].lower()

    assert len(stashes) == 1
    assert stashes[0]["kind"] == "stash"
    assert stashes[0]["icon"] == "/static/assets/icons/stash.webp"
    assert stashes[0]["previewable"] is False

    # 2. Legacy DB record wrongly stored as kind="stash" with stashed_gear title/partId
    legacy_db_drops = [
        {"kind": "stash", "type": "stash", "title": "Нычка: Заныканный шмот: Куртка", "partId": 12, "previewable": True},
        {"kind": "clothing_set", "type": "clothing_set", "clothingId": 55, "title": "Куртка блатного"},
    ]
    reclassified = DropParser.reclassify_drop_items(legacy_db_drops)
    assert reclassified[0]["kind"] == "stashed_gear"
    assert reclassified[0]["icon"] == "/static/assets/icons/stashed_gear.webp"
    assert reclassified[0]["previewable"] is False
    assert not reclassified[0]["title"].lower().startswith("нычка:")
    assert reclassified[1]["previewable"] is True


def test_js_drop_previewable_whitelist_node():
    app_js = read_all_frontend_js()
    idx_start = app_js.index("function isDropItemPreviewable(item)")
    idx_end = app_js.index("window.isDropItemPreviewable = isDropItemPreviewable;") + len("window.isDropItemPreviewable = isDropItemPreviewable;")
    fn_block = app_js[idx_start:idx_end]

    script = f"""
globalThis.window = {{}};
{fn_block}
if (isDropItemPreviewable({{ kind: "stashed_gear", itemId: 10 }}) !== false) throw new Error("stashed_gear must not be previewable");
if (isDropItemPreviewable({{ kind: "stash", itemId: 11 }}) !== false) throw new Error("stash must not be previewable");
if (isDropItemPreviewable({{ kind: "clothing_set", clothingId: 55, previewable: false }}) !== false) throw new Error("explicit previewable=false must be respected");
if (isDropItemPreviewable({{ kind: "clothing_set", clothingId: 55, icon: "/static/assets/icons/stashed_gear.webp" }}) !== false) throw new Error("stashed_gear.webp must never be previewable");
if (isDropItemPreviewable({{ kind: "clothing_set", clothingId: 55 }}) !== true) throw new Error("clothing_set with clothingId must be previewable");
if (isDropItemPreviewable({{ kind: "tattoo_set", tattooId: 77 }}) !== true) throw new Error("tattoo_set with tattooId must be previewable");
if (isDropItemPreviewable({{ kind: "camera", cameraId: 3 }}) !== true) throw new Error("camera with cameraId must be previewable");
console.log("OK_DROP_PREVIEW_WHITELIST");
"""
    proc = subprocess.run(["node"], input=script, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node failed: {proc.stderr or proc.stdout}"
    assert "OK_DROP_PREVIEW_WHITELIST" in proc.stdout


def test_check_boss_attack_eligibility_cases():
    now_msk = datetime(2026, 11, 29, 15, 0, tzinfo=MSK_TZ)

    # Fail-closed on missing info
    assert check_boss_attack_eligibility(None, "pacansky", now_msk=now_msk)[0] is False
    assert check_boss_attack_eligibility({}, "pacansky", now_msk=now_msk)[0] is False
    assert check_boss_attack_eligibility({"id": 2}, "pacansky", now_msk=now_msk)[0] is False

    # Daily limit reached
    boss_at_limit = {
        "id": 2,
        "dailyLimit": 7,
        "dailyWins": 7,
        "dailyAttacks": 7,
        "canAttack": False,
        "attackBlockReason": "Не хватает ключей",
    }
    ok, reason = check_boss_attack_eligibility(boss_at_limit, "pacansky", now_msk=now_msk)
    assert ok is False
    assert "daily_limit" in reason

    # Mode unavailable / limit
    boss_mode_blocked = {
        "id": 2,
        "dailyLimit": 7,
        "dailyWins": 1,
        "modesAccess": {"odin": {"available": False, "canAttack": False, "reason": "Режим недоступен"}},
    }
    ok2, _ = check_boss_attack_eligibility(boss_mode_blocked, "odin", now_msk=now_msk)
    assert ok2 is False

    # Circuit breaker blocklist (same MSK day vs next MSK day)
    reg = {"date_msk": "2026-11-29", "blocked": {"2:pacansky": {"reason": "limit"}}}
    boss_ok = {"id": 2, "dailyLimit": 7, "dailyWins": 1, "canAttack": True}
    assert check_boss_attack_eligibility(boss_ok, "pacansky", now_msk=now_msk, blocked_registry=reg)[0] is False
    next_day = datetime(2026, 11, 30, 0, 5, tzinfo=MSK_TZ)
    assert check_boss_attack_eligibility(boss_ok, "pacansky", now_msk=next_day, blocked_registry=reg)[0] is True


def _make_worker(engine, boss_api, player_api):
    return BossWorker(
        account_id=1,
        boss_api=boss_api,
        player_api=player_api,
        db_engine=engine,
    )


@pytest.mark.asyncio
async def test_boss_worker_zero_waste_key_guard_all_cases(tmp_path):
    db_path = tmp_path / "boss_guard.db"
    engine = await create_test_pg_engine()
    await init_db(engine)

    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000002", nickname="guard_tester"))

    cfg = await get_or_create_config(1, engine)
    cfg.auto_boss_enabled = True
    cfg.auto_boss_summon = True
    cfg.boss_auto_buy_keys = True
    cfg.boss_auto_buy_keys_ids = "[2, 3]"
    cfg.boss_auto_buy_min_rubles = 0

    def _mock_player(rubles: int):
        p = AsyncMock()
        p.init_player = AsyncMock(return_value={"currencies": {"rubles": rubles, "paper": 100}})
        p.invalidate_init_cache = MagicMock()
        return p

    # Case 1: Boss 2 at daily limit, Boss 3 available with keys -> buy_key NOT called, Boss 3 summoned
    boss_api = AsyncMock()
    boss_api.buy_key = AsyncMock(return_value={"success": True})
    boss_api.start_battle = AsyncMock(return_value={"success": True})
    boss_api.evaluate_bosses = MagicMock(return_value=[
        {"id": 2, "name": "Сизый", "dailyLimit": 7, "dailyWins": 7, "missingKeysCount": 1, "requiredKeyBossId": 2, "canAttack": False, "modesAccess": {"pacansky": {"available": True, "canAttack": False, "reason": "Достигнут дневной лимит"}}},
        {"id": 3, "name": "Махно", "dailyLimit": 7, "dailyWins": 1, "missingKeysCount": 0, "canAttack": True, "modesAccess": {"pacansky": {"available": True, "canAttack": True}}},
    ])
    worker = _make_worker(engine, boss_api, _mock_player(500))
    worker._fetch_evaluated_bosses = AsyncMock(return_value={b["id"]: b for b in boss_api.evaluate_bosses()})
    worker._fetch_bootstrap_ready = AsyncMock(return_value={"currencies": {"rubles": 500}})

    cfg.boss_targets = [
        {"bossId": 2, "mode": "pacansky", "limit": 7, "enabled": True},
        {"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True},
    ]
    worker._load_fresh_boss_config = AsyncMock(return_value=cfg)

    summoned, _, _ = await worker._try_summon_next_boss({"currencies": {"rubles": 500}}, cfg, None, None, [], {"summoned_bosses": []})
    assert summoned is True
    boss_api.buy_key.assert_not_awaited()
    boss_api.start_battle.assert_awaited_once_with(boss_id=3, mode="pacansky")

    # Case 2 & 3: Mode limit/unavailable + fail-closed unknown boss -> buy_key NOT called
    boss_api.buy_key.reset_mock()
    boss_api.start_battle.reset_mock()
    cfg.boss_targets = [{"bossId": 2, "mode": "blotnoy", "limit": 7, "enabled": True}]
    worker._fetch_evaluated_bosses = AsyncMock(return_value={
        2: {"id": 2, "dailyLimit": 7, "dailyWins": 1, "missingKeysCount": 1, "requiredKeyBossId": 2, "modesAccess": {"blotnoy": {"available": False, "canAttack": False, "reason": "Лимит режима"}}}
    })
    summoned2, _, _ = await worker._try_summon_next_boss({"currencies": {"rubles": 500}}, cfg, None, None, [], {"summoned_bosses": []})
    assert summoned2 is False
    boss_api.buy_key.assert_not_awaited()

    # Case 4: All-or-Nothing insufficient rubles (need 5 * 6 = 30 rub, balance 20) -> buy_key NOT called
    boss_api.buy_key.reset_mock()
    cfg.boss_targets = [{"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True}]
    worker._player_api_2 = _mock_player(20)
    worker.player_api = worker._player_api_2
    worker._fetch_evaluated_bosses = AsyncMock(return_value={
        3: {"id": 3, "dailyLimit": 7, "dailyWins": 0, "missingKeysCount": 5, "requiredKeyBossId": 3, "canAttack": False, "attackBlockReason": "Не хватает ключей", "modesAccess": {"pacansky": {"available": True, "canAttack": False, "reason": "Не хватает ключей"}}}
    })
    summoned4, _, _ = await worker._try_summon_next_boss({"currencies": {"rubles": 20}}, cfg, None, None, [], {"summoned_bosses": []})
    assert summoned4 is False
    boss_api.buy_key.assert_not_awaited()

    # Case 5: Circuit Breaker after unexpected start_battle limit error -> persisted across worker recreation
    boss_api.buy_key.reset_mock()
    boss_api.start_battle = AsyncMock(side_effect=RuntimeError("Достигнут дневной лимит"))
    worker.player_api = _mock_player(500)
    worker._fetch_evaluated_bosses = AsyncMock(return_value={
        3: {"id": 3, "dailyLimit": 7, "dailyWins": 0, "missingKeysCount": 1, "requiredKeyBossId": 2, "requiredKeysCount": 1, "canAttack": False, "attackBlockReason": "Не хватает ключей", "modesAccess": {"pacansky": {"available": True, "canAttack": False, "reason": "Не хватает ключей", "requiredKeysCount": 1}}}
    })
    cfg.boss_targets = [{"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True}]
    await worker._try_summon_next_boss({"currencies": {"rubles": 500}}, cfg, None, None, [], {"summoned_bosses": []})
    assert boss_api.buy_key.await_count == 1  # bought once before unexpected rejection

    # Recreate worker, reload config from DB -> buy_key MUST NOT be called!
    boss_api.buy_key.reset_mock()
    fresh_cfg = await get_or_create_config(1, engine)
    fresh_cfg.auto_boss_enabled = True
    fresh_cfg.auto_boss_summon = True
    fresh_cfg.boss_auto_buy_keys = True
    fresh_cfg.boss_auto_buy_keys_ids = "[3]"
    fresh_cfg.boss_targets = [{"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True}]
    worker2 = _make_worker(engine, boss_api, _mock_player(500))
    worker2._load_fresh_boss_config = AsyncMock(return_value=fresh_cfg)
    worker2._fetch_evaluated_bosses = AsyncMock(return_value={
        3: {"id": 3, "dailyLimit": 7, "dailyWins": 0, "missingKeysCount": 1, "requiredKeyBossId": 2, "requiredKeysCount": 1, "canAttack": False, "attackBlockReason": "Не хватает ключей", "modesAccess": {"pacansky": {"available": True, "canAttack": False, "reason": "Не хватает ключей", "requiredKeysCount": 1}}}
    })
    await worker2._try_summon_next_boss({"currencies": {"rubles": 500}}, fresh_cfg, None, None, [], {"summoned_bosses": []})
    boss_api.buy_key.assert_not_awaited()

    # Case 6: Normal eligible boss (missing=2, price=6, rubles=100) -> buys strictly 2 keys and starts battle
    boss_api.buy_key.reset_mock()
    boss_api.start_battle = AsyncMock(return_value={"success": True})
    fresh_cfg.boss_buy_blocklist = {}
    worker2._fetch_evaluated_bosses = AsyncMock(return_value={
        3: {"id": 3, "dailyLimit": 7, "dailyWins": 1, "missingKeysCount": 2, "requiredKeyBossId": 2, "requiredKeysCount": 2, "canAttack": False, "attackBlockReason": "Не хватает ключей", "modesAccess": {"pacansky": {"available": True, "canAttack": False, "reason": "Не хватает ключей", "requiredKeysCount": 2}}}
    })
    worker2._fetch_bootstrap_ready = AsyncMock(return_value={"currencies": {"rubles": 88}})
    summoned6, _, _ = await worker2._try_summon_next_boss({"currencies": {"rubles": 100}}, fresh_cfg, None, None, [], {"summoned_bosses": []})
    assert summoned6 is True
    assert boss_api.buy_key.await_count == 2
    boss_api.start_battle.assert_awaited_once_with(boss_id=3, mode="pacansky")

    await dispose_test_pg_engine(engine)


def test_set_catalog_index_progress_and_stashed_gear_dedup():
    """Проверяет SetCatalogIndex на реальном каталоге, прогресс X/N, эффекты и очистку дублей Заныканного шмота."""
    from core.drop_parser import (
        DropParser,
        SetCatalogIndex,
        clean_stashed_gear_name,
        enrich_drops_with_set_progress,
    )

    idx = SetCatalogIndex.get_instance()
    uragan = idx.tattoo_sets.get('Комплект "Ураган"')
    assert uragan is not None
    assert uragan["total_parts"] == 34
    assert "Шмальнуть из самопала +70" in uragan["bonus_text"]

    mafia = idx.clothing_sets.get("Мафия")
    assert mafia is not None
    assert mafia["total_parts"] == 5
    assert "Подкинуть яда +50" in mafia["bonus_text"]

    # Частичный сбор тату (13 собрано + выпадает 14-я часть из 34)
    uragan_ids = sorted(uragan["part_ids"])
    owned_13 = set(uragan_ids[:13])
    dropped_14_id = uragan_ids[13]
    partial_drops = enrich_drops_with_set_progress(
        [{"kind": "tattoo", "tattooId": dropped_14_id, "zone": 30, "title": 'Комплект "Ураган": Спина (зона 30)', "subtitle": "Часть комплекта (34 шт.)"}],
        owned_tattoo_ids=owned_13,
    )
    assert len(partial_drops) == 1
    pd = partial_drops[0]
    assert pd["owned_count"] == 14
    assert pd["total_parts"] == 34
    assert pd["set_progress"] == "14/34"
    assert pd["set_completed"] is False
    assert "Шмальнуть из самопала +70" in pd["set_bonus_text"]
    assert "(зона 30)" not in pd["display_name"]
    assert "Часть комплекта" not in pd["display_name"]
    assert pd["tattooId"] == dropped_14_id
    assert pd["previewable"] is True

    # Полный сбор тату (33 собрано + выпадает 34-я)
    owned_33 = set(uragan_ids[:33])
    dropped_34_id = uragan_ids[33]
    full_drops = enrich_drops_with_set_progress(
        [{"kind": "tattoo", "tattooId": dropped_34_id}],
        owned_tattoo_ids=owned_33,
    )
    assert full_drops[0]["owned_count"] == 34
    assert full_drops[0]["set_progress"] == "34/34"
    assert full_drops[0]["set_completed"] is True

    # Полный сбор комплекта одежды (4 собрано + выпадает 5-я)
    mafia_ids = sorted(mafia["part_ids"])
    full_cl = enrich_drops_with_set_progress(
        [{"kind": "clothing", "clothingId": mafia_ids[4]}],
        owned_clothing_ids=set(mafia_ids[:4]),
    )
    assert full_cl[0]["owned_count"] == 5
    assert full_cl[0]["total_parts"] == 5
    assert full_cl[0]["set_progress"] == "5/5"
    assert full_cl[0]["set_completed"] is True
    assert "Подкинуть яда +50" in full_cl[0]["set_bonus_text"]

    # Очистка дублирования Заныканного шмота
    assert clean_stashed_gear_name("Заныканный шмот: Гвоздь") == "Гвоздь"
    assert clean_stashed_gear_name("Заныканный шмот: Заныканный шмот: Гвоздь") == "Гвоздь"
    assert clean_stashed_gear_name("Заныканный шмот: Камень (Заныканный шмот)") == "Камень"

    norm_sg = DropParser.normalize_drop_item({"kind": "stashed_gear", "title": "Заныканный шмот: Камень (Заныканный шмот)"})
    assert norm_sg["kind"] == "stashed_gear"
    assert norm_sg["name"] == "Камень"
    assert norm_sg["title"] == "Камень"
    assert norm_sg["previewable"] is False


def test_telegram_formatting_set_progress_completed_block_and_no_gear_dup():
    """Проверяет формат Telegram: нет дубля Заныканного шмота, прогресс X/N, блок полного сбора строго в конце."""
    from workers.boss_worker import format_boss_outcome_telegram_message

    # 1. Неполный сбор + Заныканный шмот
    msg_partial = format_boss_outcome_telegram_message(
        victories=[{
            "boss_name": "Раис",
            "mode": "pacansky",
            "rewards": [{"currency": "sugar", "label": "Сахар", "amount": 500}],
            "drops": [
                {
                    "kind": "tattoo",
                    "display_name": 'Комплект "Ураган" 14/34 - Шмальнуть из самопала +70',
                    "set_name": 'Комплект "Ураган"',
                    "owned_count": 14,
                    "total_parts": 34,
                    "set_bonus_text": "Шмальнуть из самопала +70",
                    "set_completed": False,
                },
                {"kind": "stashed_gear", "title": "Заныканный шмот: Гвоздь"},
            ],
            "duration_sec": 125,
            "duration_formatted": "00:02:05",
        }],
        defeats=[],
    )
    assert "Заныканный шмот: Заныканный шмот" not in msg_partial
    assert "🎒 Заныканный шмот: Гвоздь" in msg_partial
    assert '🧩 Наколки: Комплект "Ураган" 14/34 - Шмальнуть из самопала +70' in msg_partial
    assert "КОМПЛЕКТ СОБРАН ДО КОНЦА" not in msg_partial

    # 2. Полный сбор -> блок строго в самом конце после Бой продлился:
    msg_full = format_boss_outcome_telegram_message(
        victories=[{
            "boss_name": "Раис",
            "mode": "pacansky",
            "rewards": [{"currency": "sugar", "label": "Сахар", "amount": 500}],
            "drops": [
                {
                    "kind": "tattoo",
                    "display_name": 'Комплект "Ураган" 34/34 - Шмальнуть из самопала +70',
                    "set_name": 'Комплект "Ураган"',
                    "owned_count": 34,
                    "total_parts": 34,
                    "set_bonus_text": "Шмальнуть из самопала +70",
                    "set_completed": True,
                },
            ],
            "completed_sets": [{
                "set_id": 'Комплект "Ураган"',
                "set_name": 'Комплект "Ураган"',
                "owned_count": 34,
                "total_parts": 34,
                "bonus_text": "Шмальнуть из самопала +70",
                "kind": "tattoo",
            }],
            "duration_sec": 125,
            "duration_formatted": "00:02:05",
        }],
        defeats=[],
    )
    assert "🏆 <b>КОМПЛЕКТ СОБРАН ДО КОНЦА!</b>" in msg_full
    assert msg_full.index("⏱️ Бой продлился: 00:02:05") < msg_full.index("🏆 <b>КОМПЛЕКТ СОБРАН ДО КОНЦА!</b>")
    assert '✨ <b>Комплект "Ураган" (34/34)</b> - Шмальнуть из самопала +70' in msg_full


@pytest.mark.asyncio
async def test_api_notifications_cleans_legacy_stashed_gear_duplicate(tmp_path, monkeypatch):
    """Проверяет, что GET /api/v1/notifications убирает дубль (Заныканный шмот) у старых записей из БД."""
    import httpx
    from sqlalchemy.ext.asyncio import create_async_engine
    from core.config import settings
    from core.database import init_db, get_session
    from core.models import Account, Notification
    from bot.handlers import bot_context
    from web.app import app

    db_path = tmp_path / "notif_legacy_sg.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000011", nickname="sg_tester"))
        session.add(Notification(
            account_id=1,
            category="bosses",
            title="Победа над боссом: Кирпич (Пацанский)",
            rewards=[{"currency": "sugar", "label": "Сахар", "amount": 100}],
            drops=[{"kind": "stashed_gear", "title": "Заныканный шмот: Камень (Заныканный шмот)", "subtitle": "Заныканный шмот"}],
            meta_json={"boss_id": 1, "outcome": "victory"},
        ))

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_admin_token")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/v1/notifications", headers={"X-Admin-Token": "test_admin_token"})
            assert resp.status_code == 200
            notifs = resp.json().get("notifications") or []
            assert len(notifs) == 1
            dr = notifs[0]["drops"][0]
            assert dr["name"] == "Камень"
            assert dr["previewable"] is False
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)
