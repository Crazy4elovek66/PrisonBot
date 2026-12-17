import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.version import format_version_date_msk, get_client_asset_version, normalize_version_payload


def test_version_date_format_and_legacy_normalization():
    assert format_version_date_msk("2026-12-02T07:19:19Z") == "02.12.2026 10:19 МСК"
    assert format_version_date_msk("02,12,2026 10.19.19 МСК") == "02.12.2026 10:19 МСК"
    norm = normalize_version_payload({
        "version": "3.8.0",
        "deployed_at": "2026-12-02T07:19:19Z",
        "history": [
            {"version": "3.8.0", "date": "2026-12-02T07:19:19Z", "summary": "A"},
            {"version": "3.7.9", "date": "01,12,2026 23.05.44 МСК", "summary": "B"},
        ],
    })
    assert norm["deployed_at_msk"] == "02.12.2026 10:19 МСК"
    assert [h["date_msk"] for h in norm["history"]] == [
        "02.12.2026 10:19 МСК",
        "01.12.2026 23:05 МСК",
    ]


@pytest.mark.asyncio
async def test_version_endpoint_history_limit_by_role(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from web.routers import system as sys_router

    history = [
        {"version": f"3.8.{i}", "type": "patch", "date": "2026-12-02T07:00:00Z", "summary": f"S{i}"}
        for i in range(6)
    ]
    fake_ver = {
        "version": "3.8.5",
        "deployed_at": "2026-12-02T07:00:00Z",
        "deployed_at_msk": "02.12.2026 10:00 МСК",
        "history": history,
    }
    monkeypatch.setattr("core.version.get_version_info", lambda: dict(fake_ver))

    app = FastAPI()
    app.include_router(sys_router.router, prefix="/api/v1")

    async def _as_user(req):
        return SimpleNamespace(is_superadmin=False, account_id=2, role="user")

    monkeypatch.setattr(sys_router, "resolve_auth_principal", _as_user)
    with TestClient(app) as client:
        r_user = client.get("/api/v1/version")
        assert r_user.status_code == 200
        d_user = r_user.json()
        assert len(d_user["history"]) == 4
        assert d_user["history_truncated"] is True
        assert d_user["history_total"] == 6

    async def _as_admin(req):
        return SimpleNamespace(is_superadmin=True, account_id=1, role="superadmin")

    monkeypatch.setattr(sys_router, "resolve_auth_principal", _as_admin)
    with TestClient(app) as client:
        r_adm = client.get("/api/v1/version")
        assert r_adm.status_code == 200
        d_adm = r_adm.json()
        assert len(d_adm["history"]) == 6
        assert d_adm["history_truncated"] is False


@pytest.mark.asyncio
async def test_goat_bonus_single_tg_notification_per_round():
    from workers.fartovy_worker import FartovyWorker, _MEM_GOAT_NOTIFIED

    _MEM_GOAT_NOTIFIED.pop(901, None)
    notifier = MagicMock()
    notifier.notify = AsyncMock(return_value=True)

    fartovy_api = MagicMock()
    # First call: goat bonus active; second call after opening box: inactive
    fartovy_api.get_state = AsyncMock(
        side_effect=[
            {"bonusActive": True, "bonusBoxesRemaining": 2, "bonusType": "goat", "freeSpinsLeft": 0, "greenMatches": 0},
            {"bonusActive": False, "bonusBoxesRemaining": 0, "freeSpinsLeft": 0, "greenMatches": 0},
        ]
    )
    fartovy_api.open_bonus_box = AsyncMock(return_value={"win": 500})

    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_fartovy_enabled=True,
        tg_fartovy_goat_bonus=True,
        fartovy_goat_bonus_notified=False,
    )
    worker = FartovyWorker(
        account_id=901,
        fartovy_api=fartovy_api,
        notifier=notifier,
        enable_jitter=False,
    )
    await worker.run_cycle(config=cfg)
    assert notifier.notify.await_count == 1
    assert _MEM_GOAT_NOTIFIED.get(901) is False


@pytest.mark.asyncio
async def test_prison_tg_notification_only_on_full_circle(monkeypatch):
    from workers.prison_worker import PrisonWorker

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    monkeypatch.setattr(PrisonWorker, "DEFAULT_MAX_RUNS", 2)

    notifier = MagicMock()
    notifier.notify = AsyncMock(return_value=True)

    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"energy": 20, "maxEnergy": 100})

    prison_api = MagicMock()
    prison_api.get_all_prisons = AsyncMock(return_value={"prisons": [{"id": 1, "name": "Бутырка"}]})
    prison_api.get_prison_state = AsyncMock(return_value={"dayCurrentCheckpoint": 0, "dayRuns": 0})
    prison_api.get_prison_checkpoints = AsyncMock(return_value=[{"energy": 10}])

    # Case 1: intermediate work (runCompleted=False) -> no TG notification
    prison_api.do_prison_work = AsyncMock(return_value={"energy": 10, "runCompleted": False, "checkpointCompleted": True})
    prison_api.claim_checkpoints = AsyncMock(return_value={})

    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_prison=True,
        auto_masters=False,
        prison_target_id=1,
        prison_prefer_night=False,
        prison_min_energy=0,
        tg_notify_prisons=True,
    )
    monkeypatch.setattr("workers.prison_worker.get_or_create_config", AsyncMock(return_value=cfg))
    worker = PrisonWorker(
        account_id=902,
        prison_api=prison_api,
        player_api=player_api,
        notifier=notifier,
        enable_jitter=False,
    )
    worker.max_iterations = 2
    worker._load_fresh_config = AsyncMock(return_value=cfg)
    await worker.drain_all_energy(prison_id=1, mode="day", source="auto")
    assert notifier.notify.await_count == 0

    # Case 2: full circle (runCompleted=True) -> 1 TG notification
    prison_api.do_prison_work = AsyncMock(return_value={"energy": 0, "runCompleted": True, "checkpointCompleted": False})
    await worker.drain_all_energy(prison_id=1, mode="day", source="auto")
    assert notifier.notify.await_count == 1


@pytest.mark.asyncio
async def test_podogrev_tg_notification_progress_and_no_zero(monkeypatch):
    from workers.routine_worker import RoutineWorker

    notifier = MagicMock()
    notifier.notify = AsyncMock(return_value=True)

    api = MagicMock()
    api.init_player = AsyncMock(return_value={"player": {"energy": 10, "maxEnergy": 100}, "currencies": {}})
    api.collect_all_podogrev = AsyncMock(
        return_value={"appliedEnergy": 12, "dailyCount": 14, "dailyLimit": 50}
    )

    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_toilet_paper=False,
        auto_business=False,
        auto_beard=False,
        auto_podogrev=True,
        auto_podogrev_send=False,
        auto_katala=False,
        auto_biceps=False,
        auto_spit_balanda=False,
        auto_throw_yeast=False,
        auto_monthly_tasks=False,
        auto_kolsik=False,
        auto_prison=False,
        auto_masters=False,
    )
    monkeypatch.setattr("workers.routine_worker.get_or_create_config", AsyncMock(return_value=cfg))
    worker = RoutineWorker(account_id=903, player_api=api, notifier=notifier, enable_jitter=False)
    await worker.run_cycle()
    assert notifier.notify.await_count == 1
    msg = notifier.notify.await_args.args[0]
    assert "+12 энергии (14/50)" in msg

    # Zero energy -> no TG notification
    notifier.notify.reset_mock()
    api.collect_all_podogrev = AsyncMock(return_value={"appliedEnergy": 0, "claimed": 0})
    await worker.run_cycle()
    assert notifier.notify.await_count == 0


@pytest.mark.asyncio
async def test_hierarchical_obshak_friend_auto_accept(monkeypatch):
    from workers.social_worker import SocialWorker

    social_api = MagicMock()
    social_api.get_enriched_friend_requests = AsyncMock(
        return_value=[
            {"userId": 101, "nickname": "NoObshak", "vpiTier": None},
            {"userId": 102, "nickname": "PacanUser", "vpiTier": "pacan"},
            {"userId": 103, "nickname": "BlatUser", "vpiTier": "blat"},
            {"userId": 104, "nickname": "VorUser", "vpiTier": "vor"},
        ]
    )
    social_api.accept_friend = AsyncMock(return_value={"success": True})

    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_friends=True,
        auto_events=False,
        auto_gifts=False,
        auto_monthly_tasks=False,
        auto_friend_outreach=False,
        auto_friend_cleanup=False,
        friend_accept_all=True,
        friend_require_obshak=True,
        friend_min_obshak_type="blat",
        friend_filter_mode="and",
        friend_min_level=0,
        friend_min_authority=0,
        friend_min_biceps=0,
        friend_min_talents=0,
        friend_min_poison_damage=0,
        friend_min_total_damage=0,
        friend_auto_decline_below=False,
    )
    monkeypatch.setattr("workers.social_worker.get_or_create_config", AsyncMock(return_value=cfg))
    worker = SocialWorker(account_id=904, social_api=social_api, enable_jitter=False)
    res = await worker.run_cycle()
    accepted_calls = [c.args[0] for c in social_api.accept_friend.await_args_list]
    assert accepted_calls == [103, 104]
    assert res.get("friends_accepted") == 2


@pytest.mark.asyncio
async def test_boss_queue_strict_order_with_owned_keys_bypassing_buy_blocklist():
    from workers.boss_worker import BossWorker

    boss_api = MagicMock()
    boss_api.get_all_bosses = AsyncMock(
        return_value=[
            {
                "id": 3,
                "name": "Махно",
                "dailyWins": 3,
                "dailyLimit": 7,
                "requiredKeyBossId": 2,
                "requiredKeysCount": 3,
                "ownedKeysCount": 3,
                "missingKeysCount": 0,
                "isLocked": False,
                "canAttack": True,
                "modesAccess": {"pacansky": {"available": True, "canAttack": True}},
            },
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
    boss_api.start_battle = AsyncMock(return_value={"success": True, "sessionId": "s3"})

    player_api = MagicMock()
    player_api.init_player = AsyncMock(return_value={"playerStats": {"keys": {"2": 3, "9": 3}}, "currencies": {}})

    from core.config import MSK_TZ
    from datetime import datetime
    today_msk = datetime.now(MSK_TZ).strftime("%Y-%m-%d")

    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_boss_enabled=True,
        auto_boss_summon=True,
        boss_auto_buy_keys=False,
        boss_buy_blocklist={"date_msk": today_msk, "blocked": {"3:pacansky": {"reason": "old_buy_err"}}},
        boss_targets=[
            {"bossId": 3, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Махно"},
            {"bossId": 10, "mode": "pacansky", "limit": 7, "enabled": True, "name": "Пресс"},
        ],
    )
    worker = BossWorker(account_id=905, boss_api=boss_api, player_api=player_api, enable_jitter=False)
    worker._load_fresh_boss_config = AsyncMock(return_value=cfg)
    worker._fetch_bootstrap_ready = AsyncMock(return_value={"playerStats": {"keys": {"2": 3, "9": 3}}})

    results = {"summoned_bosses": []}
    summoned, _, _ = await worker._try_summon_next_boss(
        bootstrap={"playerStats": {"keys": {"2": 3, "9": 3}}},
        config=cfg,
        prisons_data={"prisons": []},
        active_preset=None,
        preset_steps=[],
        results=results,
    )
    assert summoned is True
    boss_api.start_battle.assert_awaited_once_with(boss_id=3, mode="pacansky")


def test_boss_modal_strategy_panel_no_scroll_and_assets_bumped():
    root = Path(__file__).resolve().parent.parent
    styles = (root / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    start = styles.index(".boss-strategy-panel {")
    end = styles.index("}", start)
    block = styles[start:end]
    assert "max-height" not in block
    assert "overflow-y" not in block
    assert get_client_asset_version() == "20261207_03"
    assert 'ASSET_CACHE_NAME = "prisonbot-assets-v83"' in (root / "web" / "static" / "sw.js").read_text(encoding="utf-8")
