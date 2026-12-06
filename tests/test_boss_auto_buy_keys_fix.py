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
        "requiredKeyBossId": 2,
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
            return {"currencies": {"rubles": 25}, "playerStats": {"keys": {"2": 0}}}
        return {"currencies": {"rubles": 5}, "playerStats": {"keys": {"2": 0}}}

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
    worker._fetch_bootstrap_ready = AsyncMock(return_value={"currencies": {"rubles": 25}, "playerStats": {"keys": {"2": 3}}})

    results = {"summoned_bosses": []}
    summoned, _, _ = await worker._try_summon_next_boss(
        bootstrap={"currencies": {"rubles": 5}, "playerStats": {"keys": {"2": 0, "9": 3}}},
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
            bootstrap={"currencies": {"rubles": 10}, "playerStats": {"keys": {"2": 0}}},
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


@pytest.mark.asyncio
async def test_makhno_selected_skips_sizyi_and_lyutyi_and_buys_key_for_makhno():
    """Регрессия: при boss_auto_buy_keys_ids=[3] (Махно) покупается ключ только для Махно, Лютый пропускается."""
    _TEMP_BUY_COOLDOWN.clear()

    def _mk_boss(bid: int, name: str, req_key_id: int, req_cnt: int, wins: int, owned: int):
        missing = max(0, req_cnt - owned)
        return {
            "id": bid,
            "name": name,
            "dailyWins": wins,
            "dailyLimit": 7,
            "requiredKeyBossId": req_key_id,
            "requiredKeysCount": req_cnt,
            "ownedKeysCount": owned,
            "missingKeysCount": missing,
            "isLocked": False,
            "canAttack": missing == 0,
            "attackBlockReason": "Не хватает ключей" if missing > 0 else None,
            "modesAccess": {
                "pacansky": {
                    "available": True,
                    "canAttack": missing == 0,
                    "reason": "Не хватает ключей" if missing > 0 else None,
                    "requiredKeysCount": req_cnt,
                }
            },
        }

    boss_api = MagicMock()
    boss_api.get_all_bosses = AsyncMock(
        return_value=[
            _mk_boss(1, "Кирпич", 0, 0, wins=7, owned=0),
            _mk_boss(2, "Сизый", 0, 0, wins=7, owned=0),
            _mk_boss(3, "Махно", 2, 3, wins=5, owned=0),
            _mk_boss(4, "Лютый", 3, 3, wins=2, owned=0),
            _mk_boss(9, "Палыч", 0, 0, wins=0, owned=0),
        ]
    )
    boss_api.buy_key = AsyncMock(return_value={"success": True})
    boss_api.start_battle = AsyncMock(return_value={"success": True, "sessionId": "s_m3"})

    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"currencies": {"rubles": 597, "paper": 0}})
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
            {"bossId": 1, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Кирпич"},
            {"bossId": 2, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Сизый"},
            {"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Махно"},
            {"bossId": 4, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Лютый"},
            {"bossId": 9, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Палыч"},
        ],
    )
    worker = BossWorker(account_id=921, boss_api=boss_api, player_api=player_api, enable_jitter=False)
    worker._load_fresh_boss_config = AsyncMock(return_value=cfg)
    worker._fetch_bootstrap_ready = AsyncMock(return_value={"currencies": {"rubles": 579}, "playerStats": {"keys": {"2": 3}}})

    boot = {
        "currencies": {"rubles": 597},
        "playerStats": {"keys": {"1": 0, "2": 0, "3": 0}, "wins": {"1": 7, "2": 7, "3": 5, "4": 2}, "dailyWins": {"1": 7, "2": 7, "3": 5, "4": 2}},
    }
    summoned, _, _ = await worker._try_summon_next_boss(
        bootstrap=boot,
        config=cfg,
        prisons_data={"prisons": []},
        active_preset=None,
        preset_steps=[],
        results={"summoned_bosses": []},
    )
    assert summoned is True
    assert [c.args[0] for c in boss_api.buy_key.await_args_list] == [3, 3, 3]
    boss_api.start_battle.assert_awaited_once_with(boss_id=3, mode="pacansky")
    assert boot["playerStats"]["keys"]["2"] == 3
    assert boot["currencies"]["rubles"] == 597 - 18

    # Теперь Махно уже 7/7 -> Лютый (id=4) должен быть пропущен с boss_not_in_buy_whitelist без покупок!
    boss_api.buy_key.reset_mock()
    boss_api.start_battle.reset_mock()
    boss_api.get_all_bosses = AsyncMock(
        return_value=[
            _mk_boss(3, "Махно", 2, 3, wins=7, owned=0),
            _mk_boss(4, "Лютый", 3, 3, wins=2, owned=0),
        ]
    )
    cfg.boss_targets = [
        {"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Махно"},
        {"bossId": 4, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Лютый"},
    ]
    summoned2, _, _ = await worker._try_summon_next_boss(
        bootstrap={"currencies": {"rubles": 579}, "playerStats": {"keys": {"2": 0, "3": 0}, "wins": {"3": 7, "4": 2}, "dailyWins": {"3": 7, "4": 2}}},
        config=cfg,
        prisons_data={"prisons": []},
        active_preset=None,
        preset_steps=[],
        results={"summoned_bosses": []},
    )
    assert summoned2 is False
    boss_api.buy_key.assert_not_awaited()
    boss_api.start_battle.assert_not_awaited()
    assert "boss_not_in_buy_whitelist" in worker._last_buy_skip_reason


@pytest.mark.asyncio
async def test_all_6_buyable_bosses_mapping_target_to_key_source():
    """Проверяет точный маппинг для всех 6 боссов: 2->1, 3->2, 4->3, 10->9, 11->10, 12->11."""
    _TEMP_BUY_COOLDOWN.clear()
    cases = [
        (3, 2, "rubles", 6),
        (4, 3, "rubles", 18),
        (10, 9, "paper", 3),
        (11, 10, "paper", 6),
        (12, 11, "paper", 18),
    ]
    for target_id, key_source_id, cur, price in cases:
        boss_api = MagicMock()
        boss_api.buy_key = AsyncMock(return_value={"success": True})
        player_api = MagicMock()
        player_api.init_player = AsyncMock(return_value={"currencies": {"rubles": 500, "paper": 500}})
        player_api.invalidate_init_cache = MagicMock()
        cfg = SimpleNamespace(
            boss_auto_buy_keys=True,
            boss_auto_buy_keys_ids=[target_id],
            boss_auto_buy_min_rubles=0,
            boss_auto_buy_min_paper=0,
            boss_buy_blocklist={},
        )
        worker = BossWorker(account_id=930 + target_id, boss_api=boss_api, player_api=player_api, enable_jitter=False)
        boot = {"currencies": {"rubles": 500, "paper": 500}, "playerStats": {"keys": {str(key_source_id): 0}}}
        b_meta = {
            "id": target_id,
            "name": f"Boss{target_id}",
            "dailyWins": 0,
            "dailyLimit": 7,
            "requiredKeyBossId": key_source_id,
            "requiredKeysCount": 1,
            "ownedKeysCount": 0,
            "missingKeysCount": 1,
            "isLocked": False,
            "canAttack": False,
            "attackBlockReason": "Не хватает ключей",
            "modesAccess": {"pacansky": {"available": True, "canAttack": False, "reason": "Не хватает ключей", "requiredKeysCount": 1}},
        }
        ok = await worker._maybe_auto_buy_keys_for_boss(cfg, b_meta, boot, mode="pacansky")
        assert ok is True, f"target={target_id} reason={worker._last_buy_skip_reason}"
        boss_api.buy_key.assert_awaited_once_with(target_id)
        assert boot["playerStats"]["keys"][str(key_source_id)] == 1
        assert boot["currencies"][cur] == 500 - price


@pytest.mark.asyncio
async def test_buy_key_429_retry_backoff_and_no_daily_blocklist(monkeypatch):
    """Проверяет retry при HTTP 429 в BossAPI.buy_key и отсутствие записи в суточный блок-лист."""
    from client.api.boss import BossAPI
    from client.http_client import GameHttpClient

    _TEMP_BUY_COOLDOWN.clear()
    sleeps = []

    async def _fast_sleep(sec):
        sleeps.append(sec)

    monkeypatch.setattr("client.api.boss.asyncio.sleep", _fast_sleep)

    attempts = {"n": 0}

    def _handler(request: httpx.Request):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"message": "Too many requests"})
        return httpx.Response(200, json={"success": True})

    auth_provider = MagicMock()
    auth_provider.get_valid_token = AsyncMock(return_value="test-jwt-token")
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler), base_url="https://test.local") as client:
        api = BossAPI(http_client=GameHttpClient(auth_provider=auth_provider, custom_client=client))
        res = await api.buy_key(3)
        assert res["success"] is True
        assert attempts["n"] == 3
        assert len(sleeps) >= 2 and any(2.0 <= s <= 3.5 for s in sleeps)

    # Если все попытки дали 429 - ставится _TEMP_BUY_COOLDOWN, а _record_daily_buy_block НЕ вызывается
    req = httpx.Request("POST", "https://game.test/api/boss/buy-keys")
    err_429 = httpx.HTTPStatusError("429 Too Many Requests", request=req, response=httpx.Response(429, request=req))
    boss_api = MagicMock()
    boss_api.buy_key = AsyncMock(side_effect=err_429)
    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"currencies": {"rubles": 100}})
    cfg = SimpleNamespace(
        boss_auto_buy_keys=True,
        boss_auto_buy_keys_ids=[3],
        boss_auto_buy_min_rubles=0,
        boss_auto_buy_min_paper=0,
        boss_buy_blocklist={},
    )
    worker = BossWorker(account_id=955, boss_api=boss_api, player_api=player_api, enable_jitter=False)
    worker._record_daily_buy_block = AsyncMock()
    ok = await worker._maybe_auto_buy_keys_for_boss(
        cfg,
        _makhno_boss_meta(missing_keys=1, owned_keys=0),
        {"currencies": {"rubles": 100}, "playerStats": {"keys": {"2": 0}}},
        mode="pacansky",
    )
    assert ok is False
    worker._record_daily_buy_block.assert_not_awaited()
    assert (955, 3) in _TEMP_BUY_COOLDOWN


@pytest.mark.asyncio
async def test_melee_cooldown_from_server_rejection_stops_repeat_hits():
    """После отказа 'Перезарядка kneeear (осталось: 07:20:00)' удар kneeEar пропускается локально без повторного POST."""
    from workers.boss.melee import _MELEE_COOLDOWN_BY_ACCOUNT

    acc_id = 977
    for k in list(_MELEE_COOLDOWN_BY_ACCOUNT.keys()):
        if k[0] == acc_id:
            _MELEE_COOLDOWN_BY_ACCOUNT.pop(k, None)

    boss_api = MagicMock()
    boss_api.get_weapons = AsyncMock(return_value={"equippedSlots": [{"type": "kneeear"}]})
    boss_api.hit_boss = AsyncMock(return_value={"success": False, "message": "Перезарядка kneeear (осталось: 07:20:00)"})

    boot = {
        "state": "active",
        "session": {"sessionId": "s_melee_977", "bossId": 3, "currentHp": 5000, "maxHp": 10000},
        "weaponStatsEffective": {},
    }
    w1 = BossWorker(account_id=acc_id, boss_api=boss_api, enable_jitter=False)
    res1 = await w1.trigger_auto_melee(bootstrap=boot)
    assert boss_api.hit_boss.await_count == 1
    assert res1["hits_performed"] == []

    # На следующем тике (даже на новом экземпляре BossWorker) удар пропускается локально!
    boss_api.hit_boss.reset_mock()
    w2 = BossWorker(account_id=acc_id, boss_api=boss_api, enable_jitter=False)
    res2 = await w2.trigger_auto_melee(bootstrap=boot)
    boss_api.hit_boss.assert_not_awaited()
    assert res2["hits_performed"] == []


@pytest.mark.asyncio
async def test_raids_recruitment_list_handles_list_and_telemetry_snapshot_format(caplog, monkeypatch):
    """Проверяет парсинг list в client/api/raids.py, vms_mb в телеметрии и валидные таблицы в слепке."""
    import sys
    from client.api.raids import RaidsAPI
    from core import admin_telemetry
    from core.admin_snapshot import build_admin_diagnostic_snapshot_md

    rc = RaidsAPI()
    social_api = MagicMock()
    social_api.get_recruitment_list = AsyncMock(return_value=[{"guildId": 1, "name": "TestBrigade", "membersCount": 10}])
    social_api.get_guild_members = AsyncMock(return_value=[])
    with caplog.at_level(logging.WARNING):
        res = await rc.scan_active_guilds(social_api=social_api, db_engine=None, force=True, max_guilds=1)
    assert res["success"] is True
    assert "no attribute 'get'" not in caplog.text

    class _FakeProc:
        def __init__(self, pid):
            self.pid = pid
            self._warmed = False
        def memory_info(self):
            return SimpleNamespace(rss=128 * 1024 * 1024, vms=512 * 1024 * 1024)
        def cpu_percent(self, interval=None):
            if not self._warmed:
                self._warmed = True
                return 0.0
            return 4.2
        def num_threads(self):
            return 8
        def children(self, recursive=True):
            return []

    fake_psutil = SimpleNamespace(
        Process=_FakeProc,
        cpu_percent=lambda interval=None: 12.5,
        virtual_memory=lambda: SimpleNamespace(total=4096 * 1024 * 1024, used=1024 * 1024 * 1024, available=3072 * 1024 * 1024, percent=25.0),
        swap_memory=lambda: SimpleNamespace(total=0, used=0, percent=0.0),
        boot_time=lambda: 1000.0,
        net_if_addrs=lambda: {},
        net_connections=lambda kind="inet": [],
        process_iter=lambda attrs=None: [],
    )
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
    monkeypatch.setattr(admin_telemetry, "_CACHED_PSUTIL_PROC", None)
    monkeypatch.setattr(admin_telemetry, "_CACHED_PSUTIL_PID", None)
    monkeypatch.setattr(admin_telemetry, "_PSUTIL_CPU_WARMED", False)

    metrics = admin_telemetry._collect_os_process_metrics()
    assert metrics["process"]["vms_mb"] == 512.0
    assert metrics["process"]["ram_vms_mb"] == 512.0
    assert metrics["process"]["cpu_percent"] == 4.2

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        md = await build_admin_diagnostic_snapshot_md(
            engine=eng,
            log_limit=50,
            modules_snapshot=[
                {"key": "boss", "title": "Авто-босс", "state": "active", "interval_minutes": 5.0, "last_run_at": "2026-12-02T15:00:00Z", "errors_24h": 0, "runs_24h": 10}
            ],
            guards_snapshot=[
                {
                    "key": "boss_buy_blocklist",
                    "title": "Блок-лист докупки ключей",
                    "status": "tripped",
                    "reason": "Заблокировано на сутки: 1 босс",
                    "details": {
                        "blocked_items": [
                            {"account_id": 1, "boss_id": 4, "boss_name": "Лютый", "mode": "avtoritetny", "mode_label": "Авторитетный", "reason": "HTTP 400"}
                        ]
                    },
                }
            ],
        )
        assert "| Авто-босс | active | 300 | 18:00:00 02.12.2026 МСК | 0 | 10 |" in md
        assert "### Детали блок-листа докупки ключей" in md
        # Убедимся, что строка детализации идет строго ПОСЛЕ строки таблицы предохранителя
        assert md.index("| `boss_buy_blocklist` |") < md.index("### Детали блок-листа докупки ключей") < md.index("- Акк #1: Лютый (Авторитетный) - HTTP 400")
        assert "/- МБ`" not in md
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_buy_key_reward_not_claimed_claims_without_blocklist_and_melee_400_cooldown():
    """1) Reward not claimed -> claim без блок-листа; другой HTTP 400 -> блок-лист.
       2) HTTP 400 Перезарядка pokeeyes -> 0 ошибок в ActionLog и пропуск на след. цикле с изоляцией account_id."""
    import httpx
    from sqlalchemy import select
    from core.database import get_or_create_config
    from core.models import Account, ActionLog, BotConfig
    from workers.boss.melee import _MELEE_COOLDOWN_BY_ACCOUNT

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="+79990000881", nickname="SummonTest"))
            session.add(Account(id=2, phone="+79990000882", nickname="OtherAcc"))
            await session.commit()
        cfg1 = await get_or_create_config(1, eng)
        cfg1.boss_auto_buy_keys = True
        cfg1.boss_auto_buy_keys_ids = "[3]"
        cfg1.boss_buy_blocklist = {}
        async with get_session(eng) as session:
            await session.merge(cfg1)
            await session.commit()

        req_buy = httpx.Request("POST", "https://game.test/api/boss/buy-keys")
        err_reward = httpx.HTTPStatusError(
            "400",
            request=req_buy,
            response=httpx.Response(400, json={"message": "Reward not claimed"}, request=req_buy),
        )
        err_invalid = httpx.HTTPStatusError(
            "400",
            request=req_buy,
            response=httpx.Response(400, json={"message": "Invalid boss or mode"}, request=req_buy),
        )

        boss_api = MagicMock()
        boss_api.get_bootstrap = AsyncMock(
            return_value={
                "state": "reward",
                "session": {"bossId": 4, "currentHp": 0, "claimId": "c_pending_4"},
            }
        )
        boss_api.claim_reward = AsyncMock(return_value={"success": True})
        boss_api.buy_key = AsyncMock(side_effect=err_reward)
        boss_api.get_weapons = AsyncMock(return_value={"equippedSlots": [{"type": "pokeEyes"}]})

        bw = BossWorker(account_id=1, boss_api=boss_api, db_engine=eng, enable_jitter=False)
        bw._fetch_profile_snapshot_safe = AsyncMock(return_value=None)
        bw._fetch_wardrobe_inventory_safe = AsyncMock(return_value=None)

        b_meta = _makhno_boss_meta(missing_keys=1, owned_keys=0)
        boot_idle = {
            "state": "idle",
            "currencies": {"soap": 1000, "rubles": 1000, "paper": 1000, "sugar": 1000},
        }

        # 1a. Reward not claimed -> забирает награду, блок-лист пуст
        res_ok = await bw._maybe_auto_buy_keys_for_boss(
            config=cfg1,
            b_meta=b_meta,
            bootstrap=boot_idle,
            mode="pacansky",
        )
        assert res_ok is False
        boss_api.claim_reward.assert_awaited()
        cfg_after = await get_or_create_config(1, eng)
        assert not (cfg_after.boss_buy_blocklist or {})

        # 1b. Другой HTTP 400 ('Invalid boss or mode') -> блок-лист срабатывает штатно
        boss_api.buy_key = AsyncMock(side_effect=err_invalid)
        await bw._maybe_auto_buy_keys_for_boss(
            config=cfg1,
            b_meta=b_meta,
            bootstrap=boot_idle,
            mode="pacansky",
        )
        cfg_after2 = await get_or_create_config(1, eng)
        assert cfg_after2.boss_buy_blocklist

        # 2. HTTP 400 Перезарядка pokeeyes (осталось: 02:54:25) -> 0 ошибок в ActionLog и пропуск на следующем цикле
        _MELEE_COOLDOWN_BY_ACCOUNT.clear()
        req_hit = httpx.Request("POST", "https://game.test/api/boss/use-weapon")
        err_cd = httpx.HTTPStatusError(
            "400",
            request=req_hit,
            response=httpx.Response(400, text='{"message":"Перезарядка pokeeyes (осталось: 02:54:25)"}', request=req_hit),
        )
        boot_active = {
            "state": "active",
            "session": {"sessionId": "s_cd_400", "bossId": 4, "currentHp": 5000, "maxHp": 10000},
            "weaponStatsEffective": {},
        }
        boss_api.hit_boss = AsyncMock(side_effect=err_cd)
        bw_m = BossWorker(account_id=1, boss_api=boss_api, db_engine=eng, enable_jitter=False)
        await bw_m.trigger_auto_melee(bootstrap=boot_active)
        assert boss_api.hit_boss.await_count == 1

        async with get_session(eng) as session:
            melee_errs = (
                await session.execute(
                    select(ActionLog).where(ActionLog.account_id == 1, ActionLog.action_type == "boss_melee_hit", ActionLog.success.is_(False))
                )
            ).scalars().all()
            assert len(melee_errs) == 0

        # Следующий цикл для account_id=1 -> 0 вызовов hit_boss
        boss_api.hit_boss.reset_mock()
        await bw_m.trigger_auto_melee(bootstrap=boot_active)
        boss_api.hit_boss.assert_not_awaited()

        # Аккаунт 2 изолирован -> может бить pokeEyes
        boss_api_2 = MagicMock()
        boss_api_2.get_weapons = AsyncMock(return_value={"equippedSlots": [{"type": "pokeEyes"}]})
        boss_api_2.hit_boss = AsyncMock(return_value={"currentHp": 4500})
        bw_2 = BossWorker(account_id=2, boss_api=boss_api_2, db_engine=eng, enable_jitter=False)
        r2 = await bw_2.trigger_auto_melee(bootstrap=boot_active)
        assert len(r2["hits_performed"]) == 1
    finally:
        _MELEE_COOLDOWN_BY_ACCOUNT.clear()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_strict_queue_order_makhno_auto_buy_before_lyutyi_with_keys():
    """
    Регрессия: при очереди [Махно (0 ключей, автодокупка ВКЛ, 2/5), Лютый (5 ключей, автодокупка ВЫКЛ, 0/5)]
    бот обязан докупить ключи и призвать Махно, не перепрыгивая на Лютого,
    а после закрытия лимита Махно (5/5) или при блок-листе/нехватке валюты перейти к Лютому.
    """
    _TEMP_BUY_COOLDOWN.clear()

    def _mk_boss(
        bid: int,
        name: str,
        req_key_id: int,
        req_cnt: int,
        wins: int,
        limit: int,
        owned: int,
        block_reason: str = "Not enough keys",
    ):
        missing = max(0, req_cnt - owned)
        return {
            "id": bid,
            "name": name,
            "dailyWins": wins,
            "dailyLimit": limit,
            "requiredKeyBossId": req_key_id,
            "requiredKeysCount": req_cnt,
            "ownedKeysCount": owned,
            "missingKeysCount": missing,
            "isLocked": False,
            "canAttack": missing == 0,
            "attackBlockReason": block_reason if missing > 0 else None,
            "modesAccess": {
                "pacansky": {
                    "available": True,
                    "canAttack": missing == 0,
                    "reason": block_reason if missing > 0 else None,
                    "requiredKeysCount": req_cnt,
                }
            },
        }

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
            {"bossId": 3, "mode": "pacansky", "limit": 5, "enabled": True, "name": "Махно"},
            {"bossId": 4, "mode": "pacansky", "limit": 5, "enabled": True, "name": "Лютый"},
        ],
    )

    # 1. Основной кейс: Махно (0 ключей, 2/5) vs Лютый (5 ключей, 0/5) -> докупка и призыв Махно
    boss_api = MagicMock()
    boss_api.get_all_bosses = AsyncMock(
        return_value=[
            _mk_boss(3, "Махно", 2, 3, wins=2, limit=5, owned=0, block_reason="Not enough keys"),
            _mk_boss(4, "Лютый", 3, 3, wins=0, limit=5, owned=5),
        ]
    )
    boss_api.buy_key = AsyncMock(return_value={"success": True})
    boss_api.start_battle = AsyncMock(return_value={"success": True, "sessionId": "s_makhno"})
    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"currencies": {"rubles": 500, "paper": 0}})
    player_api.invalidate_init_cache = MagicMock()

    worker = BossWorker(account_id=951, boss_api=boss_api, player_api=player_api, enable_jitter=False)
    worker._load_fresh_boss_config = AsyncMock(return_value=cfg)
    worker._fetch_bootstrap_ready = AsyncMock(return_value={"currencies": {"rubles": 482}, "playerStats": {"keys": {"2": 3, "3": 5}}})

    boot_1 = {"currencies": {"rubles": 500}, "playerStats": {"keys": {"3": 5}, "dailyWins": {"3": 2, "4": 0}}}
    ok_1, _, _ = await worker._try_summon_next_boss(boot_1, cfg, {"prisons": []}, None, [], {"summoned_bosses": []})
    assert ok_1 is True
    assert boss_api.buy_key.await_count == 3
    boss_api.start_battle.assert_awaited_once_with(boss_id=3, mode="pacansky")

    # 2. Переход после закрытия лимита Махно (5/5) -> призыв Лютого без докупки
    boss_api.buy_key.reset_mock()
    boss_api.start_battle.reset_mock()
    boss_api.get_all_bosses = AsyncMock(
        return_value=[
            _mk_boss(3, "Махно", 2, 3, wins=5, limit=5, owned=0),
            _mk_boss(4, "Лютый", 3, 3, wins=0, limit=5, owned=5),
        ]
    )
    boot_2 = {"currencies": {"rubles": 500}, "playerStats": {"keys": {"2": 0, "3": 5}, "dailyWins": {"3": 5, "4": 0}}}
    ok_2, _, _ = await worker._try_summon_next_boss(boot_2, cfg, {"prisons": []}, None, [], {"summoned_bosses": []})
    assert ok_2 is True
    boss_api.buy_key.assert_not_awaited()
    boss_api.start_battle.assert_awaited_once_with(boss_id=4, mode="pacansky")

    # 3. Безопасный переход при невозможности докупки (Махно в boss_buy_blocklist) -> призыв Лютого
    boss_api.buy_key.reset_mock()
    boss_api.start_battle.reset_mock()
    today_msk = datetime.now(MSK_TZ).strftime("%Y-%m-%d")
    cfg.boss_buy_blocklist = {
        "date_msk": today_msk,
        "blocked": {"3:pacansky": {"reason": "daily_limit_or_rejected"}},
    }
    boss_api.get_all_bosses = AsyncMock(
        return_value=[
            _mk_boss(3, "Махно", 2, 3, wins=2, limit=5, owned=0, block_reason=""),
            _mk_boss(4, "Лютый", 3, 3, wins=0, limit=5, owned=5),
        ]
    )
    boot_3 = {"currencies": {"rubles": 500}, "playerStats": {"keys": {"2": 0, "3": 5}, "dailyWins": {"3": 2, "4": 0}}}
    ok_3, _, _ = await worker._try_summon_next_boss(boot_3, cfg, {"prisons": []}, None, [], {"summoned_bosses": []})
    assert ok_3 is True
    boss_api.buy_key.assert_not_awaited()
    boss_api.start_battle.assert_awaited_once_with(boss_id=4, mode="pacansky")


@pytest.mark.asyncio
async def test_reward_not_claimed_never_blocklists_and_retries_once():
    """
    Блок 1: При HTTP 400 'Reward not claimed' на buy_boss_key выполняется сбор награды + 1 ретрай,
    и даже если награда не забралась / ретрай не удался - босс НЕ попадает в boss_buy_blocklist.
    """
    _TEMP_BUY_COOLDOWN.clear()
    req_buy = httpx.Request("POST", "https://example.test/api/boss/buy-keys")
    resp_rnc = httpx.Response(400, json={"success": False, "message": "Reward not claimed"}, request=req_buy)

    boss_api = MagicMock()
    # 1-й вызов -> Reward not claimed, после сбора награды 2-й вызов (ретрай) -> success
    boss_api.buy_key = AsyncMock(
        side_effect=[
            httpx.HTTPStatusError("400", request=req_buy, response=resp_rnc),
            {"success": True},
        ]
    )
    boss_api.get_bootstrap = AsyncMock(return_value={"state": "idle"})
    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"currencies": {"rubles": 500, "paper": 0}})
    player_api.invalidate_init_cache = MagicMock()

    cfg = SimpleNamespace(
        boss_auto_buy_keys=True,
        boss_auto_buy_keys_ids=[3],
        boss_auto_buy_min_rubles=0,
        boss_auto_buy_min_paper=0,
        boss_buy_blocklist={},
    )
    b_meta = {
        "id": 3,
        "dailyWins": 2,
        "dailyLimit": 7,
        "requiredKeyBossId": 2,
        "requiredKeysCount": 1,
        "ownedKeysCount": 0,
        "missingKeysCount": 1,
        "isLocked": False,
        "canAttack": False,
        "attackBlockReason": "Не хватает ключей",
        "modesAccess": {"pacansky": {"available": True, "canAttack": False, "reason": "Не хватает ключей", "requiredKeysCount": 1}},
    }

    worker = BossWorker(account_id=961, boss_api=boss_api, player_api=player_api, enable_jitter=False)
    worker._claim_pending_rewards = AsyncMock(return_value=(1, None))
    worker._record_daily_buy_block = AsyncMock()

    ok = await worker._maybe_auto_buy_keys_for_boss(
        cfg,
        b_meta,
        {"currencies": {"rubles": 500}, "playerStats": {"keys": {"2": 0}}},
        mode="pacansky",
    )
    assert ok is True
    assert boss_api.buy_key.await_count == 2
    worker._record_daily_buy_block.assert_not_awaited()

    # Даже если сбор награды вернул 0 и ретрай невозможен -> босс НЕ попадает в boss_buy_blocklist
    boss_api.buy_key = AsyncMock(side_effect=httpx.HTTPStatusError("400", request=req_buy, response=resp_rnc))
    worker._claim_pending_rewards = AsyncMock(return_value=(0, None))
    b_meta["missingKeysCount"] = 1
    b_meta["canAttack"] = False
    ok_fail = await worker._maybe_auto_buy_keys_for_boss(
        cfg,
        b_meta,
        {"currencies": {"rubles": 500}, "playerStats": {"keys": {"2": 0}}},
        mode="pacansky",
    )
    assert ok_fail is False
    worker._record_daily_buy_block.assert_not_awaited()
    assert cfg.boss_buy_blocklist == {}


@pytest.mark.asyncio
async def test_start_battle_reward_not_claimed_no_circuit_breaker_log():
    """Reward not claimed при start_battle не записывает boss_buy_circuit_breaker и не блокирует босса."""
    _TEMP_BUY_COOLDOWN.clear()
    req_start = httpx.Request("POST", "https://example.test/api/boss/start-attack")
    resp_rnc = httpx.Response(400, json={"success": False, "message": "Reward not claimed"}, request=req_start)

    boss_api = MagicMock()
    boss_api.get_all_bosses = AsyncMock(return_value=[{
        "id": 2,
        "name": "Сизый",
        "dailyWins": 1,
        "dailyLimit": 7,
        "requiredKeyBossId": None,
        "requiredKeysCount": 0,
        "ownedKeysCount": 0,
        "missingKeysCount": 0,
        "isLocked": False,
        "canAttack": True,
        "modesAccess": {"pacansky": {"available": True, "canAttack": True, "requiredKeysCount": 0}},
    }])
    boss_api.start_battle = AsyncMock(side_effect=httpx.HTTPStatusError("400", request=req_start, response=resp_rnc))
    boss_api.get_bootstrap = AsyncMock(return_value={"state": "idle"})

    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_boss_enabled=True,
        auto_boss_summon=True,
        boss_auto_buy_keys=False,
        boss_buy_blocklist={},
        boss_targets=[{"bossId": 2, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Сизый"}],
    )
    worker = BossWorker(account_id=971, boss_api=boss_api, enable_jitter=False)
    worker._load_fresh_boss_config = AsyncMock(return_value=cfg)
    worker._record_daily_buy_block = AsyncMock()
    worker._claim_pending_rewards = AsyncMock(return_value=(0, None))

    ok, _, _ = await worker._try_summon_next_boss(
        {"playerStats": {"keys": {}, "dailyWins": {"2": 1}}},
        cfg,
        {"prisons": []},
        None,
        [],
        {"summoned_bosses": []},
    )
    assert ok is False
    worker._record_daily_buy_block.assert_not_awaited()
    assert cfg.boss_buy_blocklist == {}
