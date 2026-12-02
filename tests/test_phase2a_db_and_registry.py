from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.config import MSK_TZ
import core.database as legacy_db
from core.db import (
    config_repo,
    engine as db_engine_mod,
    games_repo,
    maintenance,
    migrations,
    snapshots_repo,
    social_repo,
)
from core.runtime_registry import (
    AccountRuntime,
    get_account_runtime,
    runtime_registry,
)
from bot.handlers import BotContext, bot_context
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def test_project_root_and_normalize_db_url():
    assert db_engine_mod.PROJECT_ROOT is legacy_db.PROJECT_ROOT
    assert (db_engine_mod.PROJECT_ROOT / "main.py").is_file()
    assert (db_engine_mod.PROJECT_ROOT / "core" / "database.py").is_file()

    expected = (db_engine_mod.PROJECT_ROOT / "storage" / "prison_bot.db").resolve().as_posix()
    normalized = legacy_db.normalize_db_url("sqlite+aiosqlite:///./storage/prison_bot.db")
    assert normalized == f"sqlite+aiosqlite:///{expected}"


def test_facade_reexports_all_52_functions_and_constants():
    facade_lines = Path(legacy_db.__file__).read_text(encoding="utf-8").splitlines()
    assert len(facade_lines) < 150

    expected_mapping = {
        db_engine_mod: [
            "PROJECT_ROOT",
            "normalize_db_url",
            "_set_sqlite_pragmas",
            "get_engine",
            "get_session_factory",
            "reset_engine_cache",
            "init_db",
            "get_session",
        ],
        migrations: [
            "_migrate_bot_configs",
            "normalize_energy_target_flags",
            "_migrate_notifications",
            "_migrate_tracked_candidates",
            "_migrate_sent_friend_requests",
            "_migrate_boss_presets",
        ],
        config_repo: [
            "get_or_create_config",
            "_VALID_BOSS_MODES",
            "_BOSS_MODE_ALIASES",
            "normalize_boss_mode",
            "normalize_boss_targets",
            "is_worker_active",
            "is_module_admin_enabled",
            "log_admin_action",
            "is_night_mode_active",
        ],
        snapshots_repo: [
            "prune_old_notifications",
            "TRACKED_SNAPSHOT_FIELDS",
            "_normalize_snapshot_payload",
            "save_player_snapshot",
            "_DAILY_RESOURCE_KEYS",
            "_REQUIRED_DAILY_RESOURCE_KEYS",
            "_OPTIONAL_DAILY_EXTRA_KEYS",
            "_last_known_resources",
            "_extract_optional_daily_extras",
            "_validate_daily_resources",
            "get_daily_resource_baseline",
            "ensure_daily_resource_baseline",
            "compute_daily_resource_deltas",
            "_DROP_NOTIFICATION_CATEGORIES",
            "validate_notification_payload",
        ],
        maintenance: [
            "_measure_sqlite_files_mb",
            "compact_database",
            "prune_old_records",
        ],
        games_repo: [
            "upsert_monthly_tasks",
            "get_monthly_tasks",
            "get_katala_guard_state",
            "mark_katala_free_played_today",
            "trip_katala_rubles_guard",
            "reset_katala_rubles_guard",
            "get_game_guard_state",
            "trip_game_guard",
            "reset_game_guard",
        ],
        social_repo: [
            "DEFAULT_OUTREACH_SOURCES",
            "OUTREACH_SOURCE_LABELS",
            "_OUTREACH_SOURCE_ALIAS_MAP",
            "normalize_outreach_source",
            "normalize_outreach_criteria",
            "count_outreach_sent_last_24h",
            "get_outreach_excluded_ids",
            "record_outreach_history",
            "record_incoming_friend_request",
            "mark_friends_removed_in_outreach",
            "reconcile_friend_requests_with_friends",
            "get_friends_source_analytics",
            "upsert_tracked_candidate",
            "get_candidates_needing_profile_enrichment",
            "get_obshak_coverage_stats",
        ],
    }

    for mod, symbols in expected_mapping.items():
        for name in symbols:
            assert hasattr(legacy_db, name), f"Missing {name} in core.database"
            assert hasattr(mod, name), f"Missing {name} in {mod.__name__}"
            assert getattr(legacy_db, name) is getattr(mod, name), f"Identity mismatch for {name}"

    assert legacy_db._last_known_resources is snapshots_repo._last_known_resources
    assert isinstance(legacy_db._last_known_resources, dict)


@pytest.mark.asyncio
async def test_db_lifecycle_and_multi_account_isolation(tmp_path):
    db_file = tmp_path / "phase2a_test.db"
    eng = await create_test_pg_engine()
    try:
        await legacy_db.init_db(eng)
        await ensure_test_account(eng, 1)
        await ensure_test_account(eng, 2)

        cfg1 = await legacy_db.get_or_create_config(1, engine=eng)
        cfg2 = await legacy_db.get_or_create_config(2, engine=eng)
        assert cfg1.account_id == 1
        assert cfg2.account_id == 2
        assert cfg1.id != cfg2.id

        snap1, inserted1 = await legacy_db.save_player_snapshot(
            eng,
            1,
            {"level": 10, "cigarettes": 100, "sugar": 20, "rubles": 5, "paper": 30, "soap": 2},
        )
        snap2, inserted2 = await legacy_db.save_player_snapshot(
            eng,
            2,
            {"level": 25, "cigarettes": 500, "sugar": 80, "rubles": 15, "paper": 90, "soap": 7},
        )
        assert inserted1 and inserted2
        assert snap1.account_id == 1 and snap2.account_id == 2
        assert snap1.level == 10 and snap2.level == 25

        fixed_now_msk = datetime(2026, 12, 1, 12, 0, 0, tzinfo=MSK_TZ)
        fixed_day_msk = fixed_now_msk.strftime("%Y-%m-%d")

        res1 = {"cigarettes": 100, "sugar": 20, "rubles": 5, "paper": 30, "soap": 2, "stew": 1}
        res2 = {"cigarettes": 500, "sugar": 80, "rubles": 15, "paper": 90, "soap": 7, "stew": 4}
        await legacy_db.ensure_daily_resource_baseline(fixed_day_msk, res1, engine=eng, account_id=1)
        await legacy_db.ensure_daily_resource_baseline(fixed_day_msk, res2, engine=eng, account_id=2)
        assert legacy_db._last_known_resources[1]["cigarettes"] == 100
        assert legacy_db._last_known_resources[2]["cigarettes"] == 500

        deltas1 = await legacy_db.compute_daily_resource_deltas(
            {"cigarettes": 125, "sugar": 20, "rubles": 5, "paper": 30, "soap": 2, "stew": 1},
            now_msk=fixed_now_msk,
            engine=eng,
            account_id=1,
        )
        assert deltas1 is not None
        assert deltas1["day_msk"] == fixed_day_msk
        assert deltas1["deltas"]["cigarettes"] == 25

        deltas2 = await legacy_db.compute_daily_resource_deltas(
            {"cigarettes": 510, "sugar": 80, "rubles": 15, "paper": 90, "soap": 7, "stew": 4},
            now_msk=fixed_now_msk,
            engine=eng,
            account_id=2,
        )
        assert deltas2 is not None
        assert deltas2["day_msk"] == fixed_day_msk
        assert deltas2["deltas"]["cigarettes"] == 410
        assert legacy_db._last_known_resources[1]["cigarettes"] == 125
        assert legacy_db._last_known_resources[2]["cigarettes"] == 510

        up_cnt = await legacy_db.upsert_monthly_tasks(
            "2026-12",
            [{"day_num": 1, "title": "Тест делюга", "target": 10, "progress": 3, "status": "active"}],
            engine=eng,
        )
        assert up_cnt == 1
        tasks = await legacy_db.get_monthly_tasks("2026-12", engine=eng)
        assert len(tasks) == 1

        await legacy_db.trip_game_guard(2, "poker", "test_trip", engine=eng)
        g1 = await legacy_db.get_game_guard_state(1, "poker", engine=eng)
        g2 = await legacy_db.get_game_guard_state(2, "poker", engine=eng)
        assert g1["guard_tripped"] is False
        assert g2["guard_tripped"] is True

        await legacy_db.record_outreach_history(1, 777001, nickname="UserA", engine=eng)
        excl1 = await legacy_db.get_outreach_excluded_ids(1, engine=eng)
        excl2 = await legacy_db.get_outreach_excluded_ids(2, engine=eng)
        assert 777001 in excl1
        assert 777001 not in excl2

        prune_res = await legacy_db.prune_old_records(engine=eng)
        assert "snapshots" in prune_res

        compact_res = await legacy_db.compact_database(engine=eng)
        assert compact_res["vacuum_performed"] is True
    finally:
        legacy_db._last_known_resources.pop(1, None)
        legacy_db._last_known_resources.pop(2, None)
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_account_runtime_registry_and_bot_context_compatibility():
    assert isinstance(bot_context, AccountRuntime)
    assert isinstance(bot_context, BotContext)
    assert runtime_registry.get(1) is bot_context

    sentinel_api = object()
    prev_boss_api = bot_context._boss_api
    rt2 = AccountRuntime(account_id=2)
    try:
        bot_context.boss_api = sentinel_api
        assert runtime_registry.get(1).boss_api is sentinel_api

        runtime_registry.register(2, rt2)
        assert runtime_registry.get(2) is rt2
        assert rt2.player_api is None
        assert rt2.boss_api is None
        assert set(runtime_registry.list_account_ids()) >= {1, 2}

        assert runtime_registry.get(999, fallback_default=False) is None
        assert runtime_registry.get(999, fallback_default=True) is runtime_registry.get(1)
        assert get_account_runtime(2) is rt2

        # Проверяем безопасный aclose() с None и с моками
        await rt2.aclose()
        rt2.http_client = AsyncMock()
        rt2.auth_provider = AsyncMock()
        await rt2.aclose()
        rt2.http_client.aclose.assert_awaited_once()
        rt2.auth_provider.aclose.assert_awaited_once()
    finally:
        bot_context.boss_api = prev_boss_api
        runtime_registry.unregister(2)
