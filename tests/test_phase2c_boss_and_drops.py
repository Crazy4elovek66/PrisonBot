from datetime import datetime, timezone
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import core.drop_parser as legacy_dp
import core.drops as drops_pkg
import workers.boss as boss_pkg
import workers.boss_worker as legacy_bw


def test_drop_parser_facade_size_identity_and_methods():
    lines = Path(legacy_dp.__file__).read_text(encoding="utf-8").splitlines()
    assert len(lines) < 120

    symbols = [
        "DropParser",
        "SetCatalogIndex",
        "enrich_drops_with_set_progress",
        "CURRENCY_LABELS",
        "MODE_TITLES",
        "is_stashed_gear_item",
        "clean_stashed_gear_name",
        "resolve_zone_label",
        "format_set_bonus_text",
    ]
    for name in symbols:
        assert getattr(legacy_dp, name) is getattr(drops_pkg, name), f"Identity mismatch for {name}"

    expected_drop_methods = [
        "load_cosmetic_catalog",
        "_build_cosmetic_drop",
        "load_collection_catalog",
        "update_collection_cache",
        "normalize_drop_item",
        "reclassify_drop_items",
        "enrich_drop",
        "enrich_drops_with_set_progress",
        "enrich_drops",
        "merge_inventory_diff_drops",
        "_resolve_boss_name",
        "_normalize_currency",
        "format_boss_mode",
        "format_boss_rewards_lines",
        "format_boss_rewards_inline",
        "format_space_num",
        "format_hp_percent",
        "parse_boss_claim",
        "parse_boss_defeat",
        "parse_prison_work",
        "parse_business_collect",
        "parse_kolsik_roll",
        "parse_monthly_claim",
        "parse_other",
        "save_notification",
    ]
    for m_name in expected_drop_methods:
        assert hasattr(legacy_dp.DropParser, m_name), f"Missing DropParser.{m_name}"
        assert callable(getattr(legacy_dp.DropParser, m_name))
    assert callable(legacy_dp.DropParser.clean_stashed_gear_name)


def test_boss_worker_orchestrator_size_identity_and_all_51_methods():
    lines = Path(legacy_bw.__file__).read_text(encoding="utf-8").splitlines()
    assert len(lines) < 650

    symbols = [
        "format_boss_outcome_telegram_message",
        "MELEE_CONFIG",
        "MODE_ALIASES",
        "compute_melee_weapon_cooldowns",
        "compute_adaptive_battle_poll_interval",
        "resolve_catalog_boss_max_hp",
        "resolve_defeat_boss_hp",
        "_extract_fight_session_key",
        "_extract_fight_started_at",
        "_normalize_boss_mode",
    ]
    for name in symbols:
        assert getattr(legacy_bw, name) is getattr(boss_pkg, name), f"Identity mismatch for {name}"

    expected_51_methods = [
        "__init__",
        "_reset_melee_fight_state",
        "_schedule_melee_wakeup",
        "_save_live_battle_snapshot",
        "_load_live_battle_snapshot",
        "_clear_live_battle_snapshot",
        "_jitter",
        "_transition_pause",
        "_log_action",
        "_extract_battle",
        "_normalize_boss_target",
        "_load_fresh_boss_config",
        "watch_active_battle_tick",
        "_store_bootstrap_cache",
        "invalidate_bootstrap_cache",
        "_get_reusable_active_bootstrap",
        "_fetch_bootstrap_ready",
        "_fetch_prisons_safe",
        "_fetch_evaluated_bosses",
        "record_friends_damage",
        "_resolve_boss_name",
        "_count_total_steps",
        "_publish_presets_slice",
        "on_boss_fight_finished",
        "trigger_auto_melee",
        "_load_active_preset",
        "_advance_preset_step",
        "check_scheduled_presets",
        "_claim_pending_rewards",
        "_is_claim_not_ready",
        "_claim_reward_with_retry",
        "_fetch_wardrobe_inventory_safe",
        "_extract_wardrobe_sets",
        "_merge_wardrobe_diff_drops",
        "_fetch_profile_snapshot_safe",
        "_extract_profile_resources",
        "_merge_profile_delta_rewards",
        "_record_battle_start",
        "_save_active_boss_context",
        "_load_active_boss_context",
        "_clear_active_boss_context",
        "_resolve_battle_duration",
        "_apply_catalog_fallback_rewards",
        "classify_boss_outcome",
        "_parse_auto_buy_keys_ids",
        "_get_daily_buy_blocklist",
        "_record_daily_buy_block",
        "_is_business_start_rejection",
        "_maybe_auto_buy_keys_for_boss",
        "_try_summon_next_boss",
        "run_cycle",
    ]
    assert len(expected_51_methods) == 51
    for m_name in expected_51_methods:
        member = inspect.getattr_static(legacy_bw.BossWorker, m_name, None)
        assert member is not None, f"Missing BossWorker.{m_name}"
    assert inspect.getattr_static(legacy_bw.BossWorker, "execute_ready_melee_hits", None) is not None


@pytest.mark.asyncio
async def test_boss_worker_monkeypatch_compatibility(monkeypatch):
    api_mock = SimpleNamespace(
        get_bootstrap=AsyncMock(
            return_value={
                "state": "active",
                "session": {"bossId": 1, "currentHp": 500, "maxHp": 1000, "sessionId": "s1"},
            }
        )
    )
    worker = legacy_bw.BossWorker(account_id=1, boss_api=api_mock, db_engine=object(), enable_jitter=False)
    worker._load_fresh_boss_config = AsyncMock(return_value=SimpleNamespace(sleep_mode_enabled=True, is_paused=False))

    monkeypatch.setattr("workers.boss_worker.is_night_mode_active", lambda _cfg: True)
    tick_night = await worker.watch_active_battle_tick()
    assert tick_night["active"] is True
    assert tick_night["needs_action"] is False

    fake_mon = SimpleNamespace(is_maintenance=True, should_log_worker_skip=lambda: False)
    monkeypatch.setattr("workers.boss_worker.server_health_monitor", fake_mon)
    tick_maint = await worker.watch_active_battle_tick()
    assert tick_maint["skipped"] == "maintenance"
    cycle_maint = await worker.run_cycle()
    assert cycle_maint["reason"] == "maintenance"


def test_boss_worker_multi_account_isolation():
    api1 = SimpleNamespace()
    api2 = SimpleNamespace()
    w1 = legacy_bw.BossWorker(account_id=1, boss_api=api1, db_engine=None, enable_jitter=False)
    w2 = legacy_bw.BossWorker(account_id=2, boss_api=api2, db_engine=None, enable_jitter=False)

    w1._store_bootstrap_cache({"state": "active", "session": {"bossId": 10}})
    w1.melee_ready_at["punchChest"] = 999.0
    w1._melee_next_ready_at["punchChest"] = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    w1._completed_set_keys.add("set_1")
    w1._notified_victory_keys.add("vic_1")
    w1._last_friend_dmg_sess_id = "sess_1"
    w1._last_friend_dmg_mono = 123.4

    assert w2._last_bootstrap_data is None
    assert w2.melee_ready_at["punchChest"] == 0.0
    assert w2._melee_next_ready_at == {}
    assert w2._completed_set_keys == set()
    assert w2._notified_victory_keys == set()
    assert w2._last_friend_dmg_sess_id is None
    assert w2._last_friend_dmg_mono == 0.0


def test_drop_parser_key_invariants():
    parsed = {
        "rewards": [{"currency": "cigarettes", "label": "Сигареты", "amount": 250}],
        "drops": [{"kind": "stash", "title": "Шайтан", "subtitle": "Предмет коллекции"}],
    }
    inline = legacy_dp.DropParser.format_boss_rewards_inline(parsed, include_drops=False)
    assert "Сигареты" in inline
    assert "Шайтан" not in inline

    stash_item = legacy_dp.DropParser.normalize_drop_item({"kind": "stash", "title": "Шайтан"})
    gear_item = legacy_dp.DropParser.normalize_drop_item({"kind": "stashed_gear", "title": "Паяльник"})
    assert stash_item["kind"] == "stash"
    assert gear_item["kind"] == "stashed_gear"

    real_set = next(iter(legacy_dp.SetCatalogIndex.get_instance().tattoo_sets.values()))
    part_id = next(iter(real_set["part_ids"]))
    enriched = legacy_dp.DropParser.enrich_drops_with_set_progress(
        [
            {
                "kind": "tattoo",
                "tattooId": part_id,
                "title": f"Наколка: {real_set['set_name']}",
                "set_name": real_set["set_name"],
                "owned_count": 15,
                "total_count": real_set["total_parts"],
                "set_progress": f"15/{real_set['total_parts']}",
            }
        ],
        owned_tattoo_ids={part_id},
        preserve_existing_progress=True,
    )
    assert enriched[0]["owned_count"] == 15
    assert enriched[0]["set_progress"] == f"15/{real_set['total_parts']}"
