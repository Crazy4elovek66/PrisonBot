"""Комплексные тесты Этапа 1: Ядро Авто-комбо, бронь лимитов, пошаговый движок и коллективный предохранитель."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from client.api.combo import resolve_auto_combo_battle_mode, run_auto_combo_execution
from core.database import init_db, get_session
from core.db.combo_repo import (
    compute_combo_hash,
    current_msk_date,
    get_daily_combos,
    get_execution_by_session,
    save_auto_combo_settings,
    upsert_daily_combo,
    upsert_execution,
)
from core.models import BossPreset, BotConfig
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
from workers.boss_worker import BossWorker


def test_resolve_auto_combo_battle_mode_two_in_one():
    """Режим боя выбирается строго по приоритету: пресет -> автоатака -> avtoritetny."""
    assert (
        resolve_auto_combo_battle_mode(
            8,
            preset_steps=[{"bossId": 8, "mode": "blotnoy"}],
            preset_step_index=0,
            boss_targets=[{"bossId": 8, "mode": "pacansky", "enabled": True}],
        )
        == "blotnoy"
    )
    assert (
        resolve_auto_combo_battle_mode(
            8,
            preset_steps=[{"bossId": 1, "mode": "pacansky"}],
            preset_step_index=0,
            boss_targets=[
                {"bossId": 8, "mode": "pacansky", "enabled": True},
                {"bossId": 8, "mode": "blotnoy", "enabled": True},
            ],
        )
        == "blotnoy"
    )
    assert resolve_auto_combo_battle_mode(8, preset_steps=[], boss_targets=[]) == "avtoritetny"


@pytest.mark.asyncio
async def test_auto_combo_limit_reservation_for_autoatack_and_presets():
    """Бронь лимита удерживает квоту Авто-комбо от сжигания обычной автоатакой и пресетами."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 101)
    from core.feature_flags import invalidate_feature_flags_cache, set_feature_override
    invalidate_feature_flags_cache()
    await set_feature_override("auto_combo", "public", engine=engine)

    try:
        # Квота 7 на Хирурга (id=8) и квота 3 на Шайбу (id=5), разгадок еще нет
        await save_auto_combo_settings(
            engine,
            101,
            {
                "enabled": True,
                "targets": [
                    {"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 7}},
                    {"boss_id": 5, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 3}},
                ],
            },
        )
        async with get_session(engine) as session:
            session.add(
                BotConfig(
                    account_id=101,
                    auto_boss_enabled=True,
                    boss_targets=[
                        {"bossId": 8, "mode": "pacansky", "limit": 7, "enabled": True},
                        {"bossId": 5, "mode": "pacansky", "limit": 7, "enabled": True},
                        {"bossId": 2, "mode": "pacansky", "limit": 7, "enabled": True},
                    ],
                )
            )
            await session.commit()

        started: list[int] = []

        async def _start_battle(boss_id, mode="pacansky", **kwargs):
            started.append(boss_id)
            return {"success": True, "session": {"bossId": boss_id, "mode": mode, "currentHp": 1000, "maxHp": 1000}}

        # У Шайбы уже 4 победы (остаток 3 == бронь 3 -> пропускается!), у Хирурга 0 (бронь 7 -> пропускается!), бьет Сизого (2)
        boss_api = SimpleNamespace(
            get_bootstrap=AsyncMock(
                return_value={"state": "idle", "playerStats": {"dailyWins": {"8": 0, "5": 4, "2": 0}, "wins": {"1": 1}}}
            ),
            get_all_bosses=AsyncMock(
                return_value=[
                    {"id": 8, "name": "Хирург", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}},
                    {"id": 5, "name": "Шайба", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}},
                    {"id": 2, "name": "Сизый", "dailyLimit": 7, "modes": {"pacansky": {"hp": 1000}}},
                ]
            ),
            get_weapons=AsyncMock(return_value={}),
            start_battle=AsyncMock(side_effect=_start_battle),
        )
        worker = BossWorker(account_id=101, boss_api=boss_api, player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)
        await worker.run_cycle()
        assert started == [2]

        # Проверяем пресет на Хирурга при брони 7 -> шаг пресета пропускает Хирурга
        started.clear()
        async with get_session(engine) as session:
            session.add(
                BossPreset(
                    account_id=101,
                    name="Тест бронь",
                    is_running=True,
                    daily_enabled=False,
                    items=[
                        {"bossId": 8, "bossName": "Хирург", "mode": "pacansky", "count": 1},
                        {"bossId": 2, "bossName": "Сизый", "mode": "pacansky", "count": 1},
                    ],
                    current_step_index=0,
                )
            )
            await session.commit()
        await worker.run_cycle()
        assert started == [2]
    finally:
        await dispose_test_pg_engine(engine)





@pytest.mark.asyncio
async def test_auto_combo_feature_flag_gating_and_boss_filtering(monkeypatch):
    """Бета-флаг auto_combo изолирует API/воркер для обычных аккаунтов, а список боссов содержит только боссов с комбо."""
    import web.routers.combo as combo_router
    from client.api.combo import get_combo_supported_boss_ids
    from core.feature_flags import (
        FEATURE_REGISTRY,
        STAGE_BETA,
        STAGE_PUBLIC,
        invalidate_feature_flags_cache,
        save_feature_flags_config,
    )
    from core.models import Account

    assert "auto_combo" in FEATURE_REGISTRY
    assert FEATURE_REGISTRY["auto_combo"]["default_stage"] == STAGE_PUBLIC

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 401)
    await ensure_test_account(engine, 402)

    try:
        async with get_session(engine) as session:
            a_reg = await session.get(Account, 401)
            a_reg.owner_username = "regular_user"
            a_beta = await session.get(Account, 402)
            a_beta.owner_username = "crazy4elovek"
            session.add(
                BotConfig(
                    account_id=401,
                    auto_boss_enabled=True,
                    boss_targets=[{"bossId": 8, "mode": "pacansky", "limit": 7, "enabled": True}],
                )
            )
            await session.commit()

        invalidate_feature_flags_cache()
        await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={"auto_combo": STAGE_BETA}, engine=engine)

        monkeypatch.setattr(combo_router, "get_engine", lambda: engine)
        monkeypatch.setattr(combo_router, "get_runtime", lambda acc_id: None)

        # 1. Обычный аккаунт (401) -> 403 на GET/POST
        with pytest.raises(HTTPException) as exc_get:
            await combo_router.get_combo_auto_settings(account_id=401)
        assert exc_get.value.status_code == 403

        with pytest.raises(HTTPException) as exc_post:
            await combo_router.post_combo_auto_settings({"enabled": True, "targets": []}, account_id=401)
        assert exc_post.value.status_code == 403

        # Даже если в БД есть настройки для 401, BossWorker не бронирует лимиты
        await save_auto_combo_settings(
            engine,
            401,
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 7}}]},
        )
        worker_401 = BossWorker(account_id=401, boss_api=SimpleNamespace(), player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)
        assert await worker_401._get_auto_combo_reserved_wins(current_msk_date()) == {}

        # 2. Бета-тестер (402) -> 200 и в списке только боссы с поддержкой комбо
        res_beta = await combo_router.get_combo_auto_settings(account_id=402)
        assert res_beta["success"] is True
        supported_ids = get_combo_supported_boss_ids()
        assert len(supported_ids) == 11
        returned_ids = {b["boss_id"] for b in res_beta["bosses"]}
        assert returned_ids == supported_ids
        assert 2 not in returned_ids  # Сизый без комбо отсутствует
        assert 8 in returned_ids      # Хирург с комбо присутствует

        # Попытка сохранить квоту на босса без комбо (id=2 Сизый) -> 400
        with pytest.raises(HTTPException) as exc_bad_boss:
            await combo_router.post_combo_auto_settings(
                {"enabled": True, "targets": [{"boss_id": 2, "quotas": {"pacansky": 1, "blotnoy": 0, "avtoritetny": 0}}]},
                account_id=402,
            )
        assert exc_bad_boss.value.status_code == 400
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)



@pytest.mark.asyncio
async def test_auto_combo_melee_double_lock_and_unlock_on_done():
    """Пока статус комбо in_progress или paused_waiting_fix, авто-рукопашка молчит; после done добивает удары."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 102)
    today_msk = current_msk_date()
    from core.feature_flags import invalidate_feature_flags_cache, set_feature_override
    invalidate_feature_flags_cache()
    await set_feature_override("auto_combo", "public", engine=engine)

    try:
        async with get_session(engine) as session:
            session.add(BotConfig(account_id=102, boss_auto_melee=True, auto_boss_enabled=False))
            await session.commit()

        hits_called: list[str] = []

        async def _hit_boss(weapon, count=1):
            hits_called.append(weapon)
            return {"success": True, "currentHp": 500}

        boss_api = SimpleNamespace(
            get_bootstrap=AsyncMock(
                return_value={
                    "state": "active",
                    "session": {"sessionId": "sess_lock_1", "bossId": 1, "mode": "pacansky", "currentHp": 800, "maxHp": 1000},
                    "playerStats": {"dailyWins": {}},
                }
            ),
            get_weapons=AsyncMock(return_value={"equippedSlots": [{"type": "punchChest"}]}),
            hit_boss=AsyncMock(side_effect=_hit_boss),
        )
        worker = BossWorker(account_id=102, boss_api=boss_api, player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)

        await upsert_execution(
            engine,
            account_id=102,
            session_id="sess_lock_1",
            date_msk=today_msk,
            boss_id=1,
            boss_mode="pacansky",
            combo_mode="avtoritetny",
            combo_hash="h_lock",
            status="paused_waiting_fix",
            current_step=1,
            applied_steps=["punchChest"],
        )
        res_locked = await worker.trigger_auto_melee()
        assert res_locked.get("auto_combo_locked") is True
        assert hits_called == []

        await upsert_execution(engine, account_id=102, session_id="sess_lock_1", status="done")
        res_unlocked = await worker.trigger_auto_melee()
        assert res_unlocked.get("auto_combo_locked") is None
        assert len(hits_called) >= 1
    finally:
        await dispose_test_pg_engine(engine)





@pytest.mark.asyncio
async def test_auto_combo_feature_flag_gating_and_boss_filtering(monkeypatch):
    """Бета-флаг auto_combo изолирует API/воркер для обычных аккаунтов, а список боссов содержит только боссов с комбо."""
    import web.routers.combo as combo_router
    from client.api.combo import get_combo_supported_boss_ids
    from core.feature_flags import (
        FEATURE_REGISTRY,
        STAGE_BETA,
        STAGE_PUBLIC,
        invalidate_feature_flags_cache,
        save_feature_flags_config,
    )
    from core.models import Account

    assert "auto_combo" in FEATURE_REGISTRY
    assert FEATURE_REGISTRY["auto_combo"]["default_stage"] == STAGE_PUBLIC

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 401)
    await ensure_test_account(engine, 402)

    try:
        async with get_session(engine) as session:
            a_reg = await session.get(Account, 401)
            a_reg.owner_username = "regular_user"
            a_beta = await session.get(Account, 402)
            a_beta.owner_username = "crazy4elovek"
            session.add(
                BotConfig(
                    account_id=401,
                    auto_boss_enabled=True,
                    boss_targets=[{"bossId": 8, "mode": "pacansky", "limit": 7, "enabled": True}],
                )
            )
            await session.commit()

        invalidate_feature_flags_cache()
        await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={"auto_combo": STAGE_BETA}, engine=engine)

        monkeypatch.setattr(combo_router, "get_engine", lambda: engine)
        monkeypatch.setattr(combo_router, "get_runtime", lambda acc_id: None)

        # 1. Обычный аккаунт (401) -> 403 на GET/POST
        with pytest.raises(HTTPException) as exc_get:
            await combo_router.get_combo_auto_settings(account_id=401)
        assert exc_get.value.status_code == 403

        with pytest.raises(HTTPException) as exc_post:
            await combo_router.post_combo_auto_settings({"enabled": True, "targets": []}, account_id=401)
        assert exc_post.value.status_code == 403

        # Даже если в БД есть настройки для 401, BossWorker не бронирует лимиты
        await save_auto_combo_settings(
            engine,
            401,
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 7}}]},
        )
        worker_401 = BossWorker(account_id=401, boss_api=SimpleNamespace(), player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)
        assert await worker_401._get_auto_combo_reserved_wins(current_msk_date()) == {}

        # 2. Бета-тестер (402) -> 200 и в списке только боссы с поддержкой комбо
        res_beta = await combo_router.get_combo_auto_settings(account_id=402)
        assert res_beta["success"] is True
        supported_ids = get_combo_supported_boss_ids()
        assert len(supported_ids) == 11
        returned_ids = {b["boss_id"] for b in res_beta["bosses"]}
        assert returned_ids == supported_ids
        assert 2 not in returned_ids  # Сизый без комбо отсутствует
        assert 8 in returned_ids      # Хирург с комбо присутствует

        # Попытка сохранить квоту на босса без комбо (id=2 Сизый) -> 400
        with pytest.raises(HTTPException) as exc_bad_boss:
            await combo_router.post_combo_auto_settings(
                {"enabled": True, "targets": [{"boss_id": 2, "quotas": {"pacansky": 1, "blotnoy": 0, "avtoritetny": 0}}]},
                account_id=402,
            )
        assert exc_bad_boss.value.status_code == 400
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)



@pytest.mark.asyncio
async def test_auto_combo_step_429_and_timeout_recovery():
    """При 429 и TimeoutException на шаге 2 бот сверяет статус игры и никогда не сбрасывает на шаг 0."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 103)
    today_msk = current_msk_date()

    try:
        seq = ["punchChest", "kickBalls", "poison", "knife"]
        await upsert_daily_combo(
            engine,
            day_msk=today_msk,
            boss_id=8,
            boss_name="Хирург",
            combo_mode="avtoritetny",
            sequence=seq,
            rewards={},
            cost_rubles=22,
            cost_breakdown={},
            source="community",
        )

        # Сценарий A: 429 на шаге index=2 (poison) -> повторяет именно poison (не 0)
        hit_seq: list[str] = []
        poison_calls = 0

        async def _hit_429(weapon, count=1):
            nonlocal poison_calls
            hit_seq.append(weapon)
            if weapon == "poison":
                poison_calls += 1
                if poison_calls == 1:
                    req = httpx.Request("POST", "https://game.test/api/boss/use-weapon")
                    resp = httpx.Response(429, json={"message": "Too many requests"}, request=req)
                    raise httpx.HTTPStatusError("429", request=req, response=resp)
            return {"success": True}

        api_429 = SimpleNamespace(
            get_weapons=AsyncMock(return_value={"cooldowns": {}}),
            hit_boss=AsyncMock(side_effect=_hit_429),
            get_bootstrap=AsyncMock(return_value={"state": "active", "session": {"bossId": 8}}),
        )
        res_429 = await run_auto_combo_execution(
            account_id=103,
            session_id="sess_429",
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            boss_api=api_429,
            db_engine=engine,
            step_delay_sec=0.0,
            retry_delay_sec=0.0,
            day_msk=today_msk,
        )
        assert res_429["status"] == "done"
        assert hit_seq == ["punchChest", "kickBalls", "poison", "poison", "knife"]

        # Сценарий B: TimeoutException на шаге index=2 (poison), но игра уже засчитала poison -> сразу knife (индекс 3)
        hit_to: list[str] = []

        async def _hit_timeout(weapon, count=1):
            hit_to.append(weapon)
            if weapon == "poison":
                raise httpx.ReadTimeout("timeout")
            return {"success": True}

        api_to = SimpleNamespace(
            get_weapons=AsyncMock(return_value={"cooldowns": {}}),
            hit_boss=AsyncMock(side_effect=_hit_timeout),
            get_bootstrap=AsyncMock(
                return_value={
                    "state": "active",
                    "session": {"bossId": 8},
                    "combo": {"revealed": ["punchChest", "kickBalls", "poison"]},
                }
            ),
        )
        res_to = await run_auto_combo_execution(
            account_id=103,
            session_id="sess_to",
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            boss_api=api_to,
            db_engine=engine,
            step_delay_sec=0.0,
            retry_delay_sec=0.0,
            day_msk=today_msk,
        )
        assert res_to["status"] == "done"
        assert hit_to == ["punchChest", "kickBalls", "poison", "knife"]
    finally:
        await dispose_test_pg_engine(engine)





@pytest.mark.asyncio
async def test_auto_combo_feature_flag_gating_and_boss_filtering(monkeypatch):
    """Бета-флаг auto_combo изолирует API/воркер для обычных аккаунтов, а список боссов содержит только боссов с комбо."""
    import web.routers.combo as combo_router
    from client.api.combo import get_combo_supported_boss_ids
    from core.feature_flags import (
        FEATURE_REGISTRY,
        STAGE_BETA,
        STAGE_PUBLIC,
        invalidate_feature_flags_cache,
        save_feature_flags_config,
    )
    from core.models import Account

    assert "auto_combo" in FEATURE_REGISTRY
    assert FEATURE_REGISTRY["auto_combo"]["default_stage"] == STAGE_PUBLIC

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 401)
    await ensure_test_account(engine, 402)

    try:
        async with get_session(engine) as session:
            a_reg = await session.get(Account, 401)
            a_reg.owner_username = "regular_user"
            a_beta = await session.get(Account, 402)
            a_beta.owner_username = "crazy4elovek"
            session.add(
                BotConfig(
                    account_id=401,
                    auto_boss_enabled=True,
                    boss_targets=[{"bossId": 8, "mode": "pacansky", "limit": 7, "enabled": True}],
                )
            )
            await session.commit()

        invalidate_feature_flags_cache()
        await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={"auto_combo": STAGE_BETA}, engine=engine)

        monkeypatch.setattr(combo_router, "get_engine", lambda: engine)
        monkeypatch.setattr(combo_router, "get_runtime", lambda acc_id: None)

        # 1. Обычный аккаунт (401) -> 403 на GET/POST
        with pytest.raises(HTTPException) as exc_get:
            await combo_router.get_combo_auto_settings(account_id=401)
        assert exc_get.value.status_code == 403

        with pytest.raises(HTTPException) as exc_post:
            await combo_router.post_combo_auto_settings({"enabled": True, "targets": []}, account_id=401)
        assert exc_post.value.status_code == 403

        # Даже если в БД есть настройки для 401, BossWorker не бронирует лимиты
        await save_auto_combo_settings(
            engine,
            401,
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 7}}]},
        )
        worker_401 = BossWorker(account_id=401, boss_api=SimpleNamespace(), player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)
        assert await worker_401._get_auto_combo_reserved_wins(current_msk_date()) == {}

        # 2. Бета-тестер (402) -> 200 и в списке только боссы с поддержкой комбо
        res_beta = await combo_router.get_combo_auto_settings(account_id=402)
        assert res_beta["success"] is True
        supported_ids = get_combo_supported_boss_ids()
        assert len(supported_ids) == 11
        returned_ids = {b["boss_id"] for b in res_beta["bosses"]}
        assert returned_ids == supported_ids
        assert 2 not in returned_ids  # Сизый без комбо отсутствует
        assert 8 in returned_ids      # Хирург с комбо присутствует

        # Попытка сохранить квоту на босса без комбо (id=2 Сизый) -> 400
        with pytest.raises(HTTPException) as exc_bad_boss:
            await combo_router.post_combo_auto_settings(
                {"enabled": True, "targets": [{"boss_id": 2, "quotas": {"pacansky": 1, "blotnoy": 0, "avtoritetny": 0}}]},
                account_id=402,
            )
        assert exc_bad_boss.value.status_code == 400
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)



@pytest.mark.asyncio
async def test_collective_fuse_two_accounts_fix_and_abort():
    """Коллективный предохранитель: X ловит брак на шаге 2 -> U встает на паузу -> фикс (совпадающий префикс -> done / другой -> aborted)."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 201)  # X
    await ensure_test_account(engine, 202)  # U
    today_msk = current_msk_date()

    try:
        bad_seq = ["punchChest", "kickBalls", "poison", "knife"]
        await upsert_daily_combo(
            engine,
            day_msk=today_msk,
            boss_id=8,
            boss_name="Хирург",
            combo_mode="avtoritetny",
            sequence=bad_seq,
            rewards={},
            cost_rubles=22,
            cost_breakdown={},
            source="community",
        )

        async def _hit_x(weapon, count=1):
            if weapon == "poison":
                return {"success": False, "message": "Неверный удар, комбо сбито"}
            return {"success": True}

        api_x = SimpleNamespace(get_weapons=AsyncMock(return_value={"cooldowns": {}}), hit_boss=AsyncMock(side_effect=_hit_x))
        res_x = await run_auto_combo_execution(
            account_id=201,
            session_id="sess_x",
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            boss_api=api_x,
            db_engine=engine,
            step_delay_sec=0.0,
            retry_delay_sec=0.0,
            day_msk=today_msk,
        )
        assert res_x["status"] == "failed"
        assert res_x["broken_at_step"] == 2

        rows_after_x = await get_daily_combos(engine, day_msk=today_msk, boss_id=8, combo_mode="avtoritetny")
        assert rows_after_x[0]["broken_at_step"] == 2

        # Аккаунт U уже прошел шаги 0, 1 -> доходя до шага 2, переходит в paused_waiting_fix
        await upsert_execution(
            engine,
            account_id=202,
            session_id="sess_u1",
            date_msk=today_msk,
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            combo_hash=compute_combo_hash(bad_seq),
            status="in_progress",
            current_step=2,
            applied_steps=["punchChest", "kickBalls"],
        )
        u_hits: list[str] = []
        api_u = SimpleNamespace(
            get_weapons=AsyncMock(return_value={"cooldowns": {}}),
            hit_boss=AsyncMock(side_effect=lambda w, count=1: u_hits.append(w) or {"success": True}),
        )
        res_u_pause = await run_auto_combo_execution(
            account_id=202,
            session_id="sess_u1",
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            boss_api=api_u,
            db_engine=engine,
            step_delay_sec=0.0,
            retry_delay_sec=0.0,
            day_msk=today_msk,
        )
        assert res_u_pause["status"] == "paused_waiting_fix"
        assert u_hits == []

        # Пришел фикс с совпадающим префиксом (шаг 2 изменен на gunshot) -> U продолжает с шага 2!
        good_seq = ["punchChest", "kickBalls", "gunshot", "knife"]
        await upsert_daily_combo(
            engine,
            day_msk=today_msk,
            boss_id=8,
            boss_name="Хирург",
            combo_mode="avtoritetny",
            sequence=good_seq,
            rewards={},
            cost_rubles=9,
            cost_breakdown={},
            source="community",
            allow_overwrite_by_consensus=True,
        )
        res_u_resume = await run_auto_combo_execution(
            account_id=202,
            session_id="sess_u1",
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            boss_api=api_u,
            db_engine=engine,
            step_delay_sec=0.0,
            retry_delay_sec=0.0,
            day_msk=today_msk,
        )
        assert res_u_resume["status"] == "done"
        assert u_hits == ["gunshot", "knife"]

        # Если префикс не совпадает -> aborted без траты оружия
        await upsert_execution(
            engine,
            account_id=202,
            session_id="sess_u2",
            date_msk=today_msk,
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            combo_hash=compute_combo_hash(bad_seq),
            status="paused_waiting_fix",
            current_step=2,
            applied_steps=["punchChest", "pokeEyes"],
        )
        u_hits.clear()
        res_u_abort = await run_auto_combo_execution(
            account_id=202,
            session_id="sess_u2",
            boss_id=8,
            boss_mode="avtoritetny",
            combo_mode="avtoritetny",
            boss_api=api_u,
            db_engine=engine,
            step_delay_sec=0.0,
            retry_delay_sec=0.0,
            day_msk=today_msk,
        )
        assert res_u_abort["status"] == "aborted"
        assert u_hits == []
    finally:
        await dispose_test_pg_engine(engine)





@pytest.mark.asyncio
async def test_auto_combo_feature_flag_gating_and_boss_filtering(monkeypatch):
    """Бета-флаг auto_combo изолирует API/воркер для обычных аккаунтов, а список боссов содержит только боссов с комбо."""
    import web.routers.combo as combo_router
    from client.api.combo import get_combo_supported_boss_ids
    from core.feature_flags import (
        FEATURE_REGISTRY,
        STAGE_BETA,
        STAGE_PUBLIC,
        invalidate_feature_flags_cache,
        save_feature_flags_config,
    )
    from core.models import Account

    assert "auto_combo" in FEATURE_REGISTRY
    assert FEATURE_REGISTRY["auto_combo"]["default_stage"] == STAGE_PUBLIC

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 401)
    await ensure_test_account(engine, 402)

    try:
        async with get_session(engine) as session:
            a_reg = await session.get(Account, 401)
            a_reg.owner_username = "regular_user"
            a_beta = await session.get(Account, 402)
            a_beta.owner_username = "crazy4elovek"
            session.add(
                BotConfig(
                    account_id=401,
                    auto_boss_enabled=True,
                    boss_targets=[{"bossId": 8, "mode": "pacansky", "limit": 7, "enabled": True}],
                )
            )
            await session.commit()

        invalidate_feature_flags_cache()
        await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={"auto_combo": STAGE_BETA}, engine=engine)

        monkeypatch.setattr(combo_router, "get_engine", lambda: engine)
        monkeypatch.setattr(combo_router, "get_runtime", lambda acc_id: None)

        # 1. Обычный аккаунт (401) -> 403 на GET/POST
        with pytest.raises(HTTPException) as exc_get:
            await combo_router.get_combo_auto_settings(account_id=401)
        assert exc_get.value.status_code == 403

        with pytest.raises(HTTPException) as exc_post:
            await combo_router.post_combo_auto_settings({"enabled": True, "targets": []}, account_id=401)
        assert exc_post.value.status_code == 403

        # Даже если в БД есть настройки для 401, BossWorker не бронирует лимиты
        await save_auto_combo_settings(
            engine,
            401,
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 7}}]},
        )
        worker_401 = BossWorker(account_id=401, boss_api=SimpleNamespace(), player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)
        assert await worker_401._get_auto_combo_reserved_wins(current_msk_date()) == {}

        # 2. Бета-тестер (402) -> 200 и в списке только боссы с поддержкой комбо
        res_beta = await combo_router.get_combo_auto_settings(account_id=402)
        assert res_beta["success"] is True
        supported_ids = get_combo_supported_boss_ids()
        assert len(supported_ids) == 11
        returned_ids = {b["boss_id"] for b in res_beta["bosses"]}
        assert returned_ids == supported_ids
        assert 2 not in returned_ids  # Сизый без комбо отсутствует
        assert 8 in returned_ids      # Хирург с комбо присутствует

        # Попытка сохранить квоту на босса без комбо (id=2 Сизый) -> 400
        with pytest.raises(HTTPException) as exc_bad_boss:
            await combo_router.post_combo_auto_settings(
                {"enabled": True, "targets": [{"boss_id": 2, "quotas": {"pacansky": 1, "blotnoy": 0, "avtoritetny": 0}}]},
                account_id=402,
            )
        assert exc_bad_boss.value.status_code == 400
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)



@pytest.mark.asyncio
async def test_auto_combo_settings_api_and_boss_menu_cleanup(monkeypatch):
    """Проверка GET/POST /api/v1/combo/auto-settings, валидации квот и чистки меню боссов."""
    import web.routers.combo as combo_router

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 301)
    from core.feature_flags import invalidate_feature_flags_cache, set_feature_override
    invalidate_feature_flags_cache()
    await set_feature_override("auto_combo", "public", engine=engine)

    try:
        monkeypatch.setattr(combo_router, "get_engine", lambda: engine)
        monkeypatch.setattr(combo_router, "get_runtime", lambda acc_id: None)

        # Превышение дневного лимита -> 400
        with pytest.raises(HTTPException) as exc_info:
            await combo_router.post_combo_auto_settings(
                {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 5, "blotnoy": 3, "avtoritetny": 0}}]},
                account_id=301,
            )
        assert exc_info.value.status_code == 400

        saved = await combo_router.post_combo_auto_settings(
            {
                "enabled": True,
                "max_rubles_per_combo": 25,
                "allow_auto_buy_weapons": True,
                "allow_auto_buy_keys": False,
                "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 2, "avtoritetny": 3}}],
            },
            account_id=301,
        )
        assert saved["enabled"] is True
        assert saved["reserved_by_boss"]["8"] == 5
        assert saved["items"][0]["battle_mode"] == "avtoritetny"

        fetched = await combo_router.get_combo_auto_settings(account_id=301)
        assert fetched["enabled"] is True
        assert fetched["max_rubles_per_combo"] == 25
        assert isinstance(fetched.get("bosses"), list) and len(fetched["bosses"]) > 0
        b8 = next(b for b in fetched["bosses"] if b["boss_id"] == 8)
        assert b8["daily_limit"] >= 1
        assert b8["resolved_battle_mode"] == "avtoritetny"
        assert b8["battle_mode_source"] == "default"
        assert isinstance(b8["done_today"], dict)
        assert b8["status"] in ("waiting_solution", "ready", "done", "insufficient_resources", "paused_waiting_fix", "in_progress")

        # В boss_menu_presets.js больше нет сломанных селекторов комбо в меню боссов и одиночной атаке
        root = Path(__file__).resolve().parent.parent
        js_bosses = (root / "web" / "static" / "js" / "boss_menu_presets.js").read_text(encoding="utf-8")
        assert "boss-combo-mode-select" not in js_bosses
        assert "single-combo-mode-selector" not in js_bosses
        assert "selectedSingleBossComboMode" not in js_bosses
        assert "Режим комбо:" not in js_bosses
        assert "auto-combo-reserve-badge" in js_bosses

        # В index.html и combo.js присутствуют подвкладки, памятка про пацанский режим и степперы квот без кнопки ↻
        html_txt = (root / "web" / "static" / "index.html").read_text(encoding="utf-8")
        combo_js = (root / "web" / "static" / "js" / "combo.js").read_text(encoding="utf-8")
        assert 'data-combotab="daily"' in html_txt
        assert 'data-combotab="auto"' in html_txt
        assert "combo-subpane-auto" in html_txt
        assert "Пацанский" in html_txt and "авто-бронь" not in html_txt.lower()
        assert "бронируется автоматически" in html_txt
        assert "↻" not in html_txt.split('id="combo-subpane-auto"')[1].split("</section>")[0]
        assert "ac-step-btn" in combo_js
        assert "/combo/auto-settings" in combo_js
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_auto_combo_feature_flag_gating_and_boss_filtering(monkeypatch):
    """Бета-флаг auto_combo изолирует API/воркер для обычных аккаунтов, а список боссов содержит только боссов с комбо."""
    import web.routers.combo as combo_router
    from client.api.combo import get_combo_supported_boss_ids
    from core.feature_flags import (
        FEATURE_REGISTRY,
        STAGE_BETA,
        STAGE_PUBLIC,
        invalidate_feature_flags_cache,
        save_feature_flags_config,
    )
    from core.models import Account

    assert "auto_combo" in FEATURE_REGISTRY
    assert FEATURE_REGISTRY["auto_combo"]["default_stage"] == STAGE_PUBLIC

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 401)
    await ensure_test_account(engine, 402)

    try:
        async with get_session(engine) as session:
            a_reg = await session.get(Account, 401)
            a_reg.owner_username = "regular_user"
            a_beta = await session.get(Account, 402)
            a_beta.owner_username = "crazy4elovek"
            session.add(
                BotConfig(
                    account_id=401,
                    auto_boss_enabled=True,
                    boss_targets=[{"bossId": 8, "mode": "pacansky", "limit": 7, "enabled": True}],
                )
            )
            await session.commit()

        invalidate_feature_flags_cache()
        await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={"auto_combo": STAGE_BETA}, engine=engine)

        monkeypatch.setattr(combo_router, "get_engine", lambda: engine)
        monkeypatch.setattr(combo_router, "get_runtime", lambda acc_id: None)

        # 1. Обычный аккаунт (401) -> 403 на GET/POST
        with pytest.raises(HTTPException) as exc_get:
            await combo_router.get_combo_auto_settings(account_id=401)
        assert exc_get.value.status_code == 403

        with pytest.raises(HTTPException) as exc_post:
            await combo_router.post_combo_auto_settings({"enabled": True, "targets": []}, account_id=401)
        assert exc_post.value.status_code == 403

        # Даже если в БД есть настройки для 401, BossWorker не бронирует лимиты
        await save_auto_combo_settings(
            engine,
            401,
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 7}}]},
        )
        worker_401 = BossWorker(account_id=401, boss_api=SimpleNamespace(), player_api=SimpleNamespace(), db_engine=engine, enable_jitter=False)
        assert await worker_401._get_auto_combo_reserved_wins(current_msk_date()) == {}

        # 2. Бета-тестер (402) -> 200 и в списке только боссы с поддержкой комбо
        res_beta = await combo_router.get_combo_auto_settings(account_id=402)
        assert res_beta["success"] is True
        supported_ids = get_combo_supported_boss_ids()
        assert len(supported_ids) == 11
        returned_ids = {b["boss_id"] for b in res_beta["bosses"]}
        assert returned_ids == supported_ids
        assert 2 not in returned_ids  # Сизый без комбо отсутствует
        assert 8 in returned_ids      # Хирург с комбо присутствует

        # Попытка сохранить квоту на босса без комбо (id=2 Сизый) -> 400
        with pytest.raises(HTTPException) as exc_bad_boss:
            await combo_router.post_combo_auto_settings(
                {"enabled": True, "targets": [{"boss_id": 2, "quotas": {"pacansky": 1, "blotnoy": 0, "avtoritetny": 0}}]},
                account_id=402,
            )
        assert exc_bad_boss.value.status_code == 400
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)



def test_auto_combo_toggle_switch_and_autosave_contract():
    """Проверяет ползунок Авто-комбо, удаление кнопки Сохранить и автосохранение с защитой от гонок."""
    from pathlib import Path

    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert 'id="btn-ac-save"' not in html
    assert 'id="ac-save-status"' in html
    assert '<span class="toggle-switch">' in html
    assert '<input type="checkbox" id="ac-enabled">' in html

    combo_js = Path("web/static/js/combo.js").read_text(encoding="utf-8")
    assert "scheduleAutoComboSave" in combo_js
    assert "_flushAutoComboSave" in combo_js
    assert "_acPendingSave" in combo_js
    assert "_getAcAccountKey" in combo_js
    assert "_acConfirmedSnapshot" in combo_js


def test_melee_cooldown_iso_ms_future_end_time_and_400_persist():
    """Регрессия: kickBalls с last=2026-12-13T22:06:45.66Z (53с назад) без startedAt и с 24ч endTime не должен считаться ГОТОВ."""
    from datetime import datetime, timezone
    from workers.boss.melee import _extract_fight_started_at, compute_melee_weapon_cooldowns

    # Момент проверки: 2026-12-13T22:07:38Z (01:07:38 МСК), удар был 53 сек назад (22:06:45.66Z)
    now_dt = datetime(2026, 12, 13, 22, 7, 38, tzinfo=timezone.utc)
    session_24h_no_start = {
        "bossId": 8,
        "endTime": "2026-12-14T22:00:00Z",  # 24-часовой босс без startedAt!
    }
    # Раньше end_dt - 28800 (8ч) давало 2026-12-14T14:00:00Z (в будущем!) и сбрасывало все КД в 0.0
    fight_started_at = _extract_fight_started_at(session_24h_no_start, now_utc=now_dt)
    assert fight_started_at is None

    weapons_data = {
        "lastKickBallsTime": "2026-12-13T22:06:45.66Z",
        "freeHitCooldownMinutes": 480,
    }
    cds = compute_melee_weapon_cooldowns(
        weapons_data,
        fight_started_at=fight_started_at,
        now_utc=now_dt,
        weapon_stats_effective={"kickBallsCooldownSec": 28800},
        available_weapons=["kickBalls"],
    )
    # 8 часов = 28800с, прошло 52.34с -> осталось ~28747.66с (~07:59:07), точно не 0!
    assert cds["kickBalls"] > 28700
    assert cds["kickBalls"] <= 28800


def test_melee_cooldown_fresh_hit_25s_50s_136s_not_ready_even_with_started_at_skew():
    """Регрессия v3.31.10: удары 25с, 50с, 136с назад (acc=47/85/103) не обнуляются при сдвиге startedAt."""
    from datetime import datetime, timedelta, timezone
    from workers.boss.melee import compute_melee_weapon_cooldowns

    # Кейс acc=47 (25с), acc=85 (50с), acc=103 (136с) при сдвинутом вперед startedAt на +60с
    now_dt = datetime(2026, 12, 14, 7, 11, 32, tzinfo=timezone.utc)
    skewed_fight_start = now_dt + timedelta(seconds=2)  # на 27с позже удара 25с назад
    weapons_data = {
        "lastPunchChestTime": "2026-12-14T07:11:07.66Z",  # 24.34с назад
        "lastKickBallsTime": (now_dt - timedelta(seconds=50)).isoformat(),
        "lastPokeEyesTime": (now_dt - timedelta(seconds=136)).isoformat(),
    }
    cds = compute_melee_weapon_cooldowns(
        weapons_data,
        fight_started_at=skewed_fight_start,
        now_utc=now_dt,
        available_weapons=["punchChest", "kickBalls", "pokeEyes"],
    )
    assert cds["punchChest"] > 28770
    assert cds["kickBalls"] > 28740
    assert cds["pokeEyes"] > 28650


@pytest.mark.asyncio
async def test_auto_combo_notifications_format_and_empty_drops_allowed():
    """Уведомления Авто-комбо: русский режим, 0 эмодзи в WebApp, пропуск empty_drops и тумблер boss_auto_combo."""
    import re
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bot.notifier import dispatch_notification, normalize_tg_notify_modules, should_send_telegram_for_notification
    from client.api.combo import format_combo_mode_ru
    from core.models import Notification
    from sqlalchemy import select

    assert format_combo_mode_ru("pacansky") == "Пацанское"
    assert format_combo_mode_ru("blotnoy") == "Блатное"
    assert format_combo_mode_ru("avtoritetny") == "Авторитетное"

    mods_default = normalize_tg_notify_modules({})
    assert mods_default["bosses"] is True
    assert mods_default["boss_auto_combo"] is True

    # Иерархия тумблеров: boss_auto_combo уважает родителя bosses и главный выключатель
    assert should_send_telegram_for_notification(SimpleNamespace(tg_notifications_enabled=True, tg_notify_modules={"bosses": True, "boss_auto_combo": True}), category="bosses", tg_flag="boss_auto_combo") is True
    assert should_send_telegram_for_notification(SimpleNamespace(tg_notifications_enabled=True, tg_notify_modules={"bosses": True, "boss_auto_combo": False}), category="bosses", tg_flag="boss_auto_combo") is False
    assert should_send_telegram_for_notification(SimpleNamespace(tg_notifications_enabled=True, tg_notify_modules={"bosses": False, "boss_auto_combo": True}), category="bosses", tg_flag="boss_auto_combo") is False
    assert should_send_telegram_for_notification(SimpleNamespace(tg_notifications_enabled=False, tg_notify_modules={"bosses": True, "boss_auto_combo": True}), category="bosses", tg_flag="boss_auto_combo") is False

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)
    try:
        notifier_mock = SimpleNamespace(notify=AsyncMock(return_value=True))
        cfg_off = SimpleNamespace(tg_notifications_enabled=True, tg_notify_modules={"bosses": True, "boss_auto_combo": False})
        res_off = await dispatch_notification(
            1,
            {
                "category": "bosses",
                "event_type": "auto_combo_done",
                "event_key": "ac_test_off",
                "title": "Авто-комбо выполнено: Хирург (Авторитетное)",
                "subtitle": "Комбинация пробита (19/19 ударов)",
                "rewards": [],
                "drops": [],
                "meta_json": {
                    "type": "auto_combo_done",
                    "event_type": "auto_combo_done",
                    "duration_sec": 12,
                    "duration_formatted": "00:00:12",
                },
            },
            db_engine=engine,
            notifier=notifier_mock,
            tg_text="👊 <b>Авто-комбо выполнено: Хирург (Авторитетное)</b>\n⏱ Серия продлилась: 00:00:12",
            config=cfg_off,
            tg_flag="boss_auto_combo",
        )
        # TG-сообщение не отправлено, но запись в колокольчик WebApp сохранена (empty_drops не отклонил!)
        assert res_off["tg_sent"] is False
        assert res_off["saved"] is not None

        async with get_session(engine) as session:
            n_row = (await session.execute(select(Notification).where(Notification.event_key == "ac_test_off"))).scalar_one()
            assert "avtoritetny" not in n_row.title.lower()
            assert "Авторитетное" in n_row.title
            assert not re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", n_row.title + " " + (n_row.subtitle or ""))
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_auto_combo_daily_memory_status_transitions_and_midnight_reset(monkeypatch):
    """Суточная память: Выполнено (1/1) -> смена квоты 1->2 -> Выполняется (1/2) -> сброс в 00:00 МСК."""
    import web.routers.combo as combo_router
    from datetime import datetime, timedelta
    from core.db.combo_repo import MSK_TZ, compute_combo_hash, current_msk_date, save_auto_combo_settings, upsert_daily_combo, upsert_execution
    from core.feature_flags import invalidate_feature_flags_cache, save_feature_flags_config
    from core.models import Account

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 501)
    async with get_session(engine) as session:
        acc = await session.get(Account, 501)
        acc.owner_username = "crazy4elovek"
        await session.commit()

    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)
    monkeypatch.setattr(combo_router, "get_engine", lambda: engine)
    monkeypatch.setattr(combo_router, "get_runtime", lambda acc_id: None)

    today = current_msk_date()
    try:
        seq = ["poison", "knife"]
        await upsert_daily_combo(
            engine, day_msk=today, boss_id=8, boss_name="Хирург", combo_mode="avtoritetny",
            sequence=seq, rewards={}, cost_rubles=0, cost_breakdown={}, source="community",
        )
        await save_auto_combo_settings(
            engine, 501, {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 1}}]}
        )
        await upsert_execution(
            engine, account_id=501, session_id="s_done_1", date_msk=today,
            boss_id=8, boss_mode="pacansky", combo_mode="avtoritetny",
            combo_hash=compute_combo_hash(seq), status="done", current_step=2, applied_steps=seq,
        )

        # 1. Закрыто 1/1 -> status == "done"
        r1 = await combo_router.get_combo_auto_settings(account_id=501)
        b8_1 = next(b for b in r1["bosses"] if b["boss_id"] == 8)
        assert b8_1["done_today"]["avtoritetny"] == 1
        assert b8_1["status"] == "done"

        # 2. Увеличиваем квоту 1 -> 2: память 1 сохраняется, статус уходит из done
        await combo_router.post_combo_auto_settings(
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 0, "blotnoy": 0, "avtoritetny": 2}}]},
            account_id=501,
        )
        r2 = await combo_router.get_combo_auto_settings(account_id=501)
        b8_2 = next(b for b in r2["bosses"] if b["boss_id"] == 8)
        assert b8_2["done_today"]["avtoritetny"] == 1
        assert b8_2["status"] != "done"

        # 3. Возвращаем Авторитетный = 1, но добавляем Пацанский = 1 -> статус снова не done
        await combo_router.post_combo_auto_settings(
            {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 1, "blotnoy": 0, "avtoritetny": 1}}]},
            account_id=501,
        )
        r3 = await combo_router.get_combo_auto_settings(account_id=501)
        b8_3 = next(b for b in r3["bosses"] if b["boss_id"] == 8)
        assert b8_3["done_today"]["avtoritetny"] == 1
        assert b8_3["done_today"]["pacansky"] == 0
        assert b8_3["status"] != "done"

        # 4. После 00:00 МСК следующие сутки возвращают 0/N
        import core.db.combo_repo as combo_repo_mod
        tomorrow_msk = (datetime.now(MSK_TZ) + timedelta(days=1)).strftime("%Y-%m-%d")
        monkeypatch.setattr(combo_repo_mod, "current_msk_date", lambda: tomorrow_msk)
        monkeypatch.setattr(combo_router, "current_msk_date", lambda: tomorrow_msk, raising=False)
        r4 = await combo_router.get_combo_auto_settings(account_id=501)
        b8_4 = next(b for b in r4["bosses"] if b["boss_id"] == 8)
        assert b8_4["done_today"]["avtoritetny"] == 0
        assert b8_4["status"] != "done"
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_daily_resource_deltas_arsenal_positive_and_negative():
    """Проверяет суточные дельты в Боевом арсенале при расходе (-N) и приросте (+N) оружия."""
    from datetime import datetime
    from core.db.snapshots_repo import MSK_TZ, compute_daily_resource_deltas

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)
    now_msk = datetime.now(MSK_TZ)
    try:
        base = {
            "cigarettes": 100, "sugar": 10, "rubles": 50, "paper": 20, "soap": 5, "stew": 1,
            "weapon_poison": 23, "weapon_gunshot": 38, "weapon_knife": 24,
        }
        d0 = await compute_daily_resource_deltas(base, now_msk=now_msk, engine=engine, account_id=1)
        assert d0["deltas"]["weapon_poison"] == 0

        # Расход 2 яда -> -2
        spent = dict(base, weapon_poison=21)
        d_spent = await compute_daily_resource_deltas(spent, now_msk=now_msk, engine=engine, account_id=1)
        assert d_spent["deltas"]["weapon_poison"] == -2

        # Прирост за счет наград -> +1, +4, +2
        gained = dict(base, weapon_poison=24, weapon_gunshot=42, weapon_knife=26)
        d_gain = await compute_daily_resource_deltas(gained, now_msk=now_msk, engine=engine, account_id=1)
        assert d_gain["deltas"]["weapon_poison"] == 1
        assert d_gain["deltas"]["weapon_gunshot"] == 4
        assert d_gain["deltas"]["weapon_knife"] == 2
    finally:
        await dispose_test_pg_engine(engine)


def test_auto_combo_ui_toggle_and_status_badge_contract():
    """Проверяет UI-контракты: тумблер boss_auto_combo в «Бои и боссы», бейдж Выполнено в combo.js и длительность в notifications.js."""
    from pathlib import Path

    html_txt = Path("web/static/index.html").read_text(encoding="utf-8")
    assert 'data-module="boss_auto_combo"' in html_txt
    assert "Уведомление о выполнении комбинации комбо" in html_txt

    combo_js = Path("web/static/js/combo.js").read_text(encoding="utf-8")
    assert 'label: "Выполнено"' in combo_js
    assert "_resolveClientBossStatus" in combo_js

    notif_js = Path("web/static/js/notifications.js").read_text(encoding="utf-8")
    assert "Серия продлилась" in notif_js


@pytest.mark.asyncio
async def test_purge_old_combo_executions_retention():
    """Проверяет плановую очистку устаревших записей исполнений Авто-комбо старше 14 дней МСК."""
    from datetime import datetime, timedelta
    from core.db.combo_repo import MSK_TZ, current_msk_date, get_today_combo_counts, purge_old_combo_executions, upsert_execution

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 1)
    today = current_msk_date()
    old_day = (datetime.now(MSK_TZ) - timedelta(days=20)).strftime("%Y-%m-%d")
    try:
        await upsert_execution(
            engine, account_id=1, session_id="s_old_20d", date_msk=old_day,
            boss_id=8, boss_mode="avtoritetny", combo_mode="avtoritetny",
            combo_hash="h_old", status="done", current_step=2, applied_steps=["poison", "knife"],
        )
        await upsert_execution(
            engine, account_id=1, session_id="s_today_keep", date_msk=today,
            boss_id=8, boss_mode="avtoritetny", combo_mode="avtoritetny",
            combo_hash="h_new", status="done", current_step=2, applied_steps=["poison", "knife"],
        )
        deleted_cnt = await purge_old_combo_executions(engine, retention_days=14)
        assert deleted_cnt >= 1
        assert (await get_today_combo_counts(engine, 1, date_msk=old_day)) == {}
        assert (await get_today_combo_counts(engine, 1, date_msk=today)).get((8, "avtoritetny")) == 1
    finally:
        await dispose_test_pg_engine(engine)


def test_collect_combo_rewards_balance_diff_and_explicit():
    """Проверяет парсинг наград комбо из ответа игры и положительной дельты баланса без дублирования."""
    from workers.boss.auto_combo import _collect_combo_rewards_and_drops

    rw, dr = _collect_combo_rewards_and_drops(
        final_resp={"success": True, "comboReward": {"rewards": {"cigarettes": 200, "poison": 1}}},
        after_bootstrap=None,
        before_snap={"cigarettes": 100, "poison": 5, "knife": 3},
        after_snap={"cigarettes": 300, "poison": 6, "knife": 5},
    )
    by_cur = {r["currency"]: int(r["amount"]) for r in rw}
    assert by_cur["cigarettes"] == 200
    assert by_cur["poison"] == 1
    assert by_cur["knife"] == 2
    assert dr == []


@pytest.mark.asyncio
async def test_auto_combo_public_release_and_migration_v3320():
    """Публичный релиз v3.32.0: auto_combo открыт всем обычным аккаунтам по умолчанию, а миграция переводит beta->public."""
    from core.db.migrations import _migrate_auto_combo
    from core.feature_flags import (
        STAGE_BETA,
        STAGE_OFF,
        STAGE_PUBLIC,
        invalidate_feature_flags_cache,
        is_feature_enabled_for_account_id,
        load_feature_flags_config,
        save_feature_flags_config,
    )
    from core.models import Account, GlobalSetting
    from sqlalchemy import delete

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 701)
    async with get_session(engine) as session:
        acc = await session.get(Account, 701)
        acc.owner_username = "ordinary_player"
        await session.commit()

    invalidate_feature_flags_cache()
    try:
        # 1. Без override обычный аккаунт сразу получает доступ (default_stage = STAGE_PUBLIC)
        assert await is_feature_enabled_for_account_id("auto_combo", 701, engine=engine) is True

        # 2. Ручное отключение STAGE_OFF продолжает блокировать
        await save_feature_flags_config(feature_overrides={"auto_combo": STAGE_OFF}, engine=engine)
        assert await is_feature_enabled_for_account_id("auto_combo", 701, engine=engine) is False

        # 3. Идемпотентная миграция v3.32.0 переводит старый override 'beta' в публичный доступ
        await save_feature_flags_config(feature_overrides={"auto_combo": STAGE_BETA}, engine=engine)
        async with get_session(engine) as session:
            await session.execute(delete(GlobalSetting).where(GlobalSetting.key == "auto_combo_public_v3320_migrated"))
            await session.commit()
        async with engine.begin() as conn:
            await conn.run_sync(_migrate_auto_combo)

        invalidate_feature_flags_cache()
        cfg_after = await load_feature_flags_config(engine, force=True)
        assert cfg_after["feature_overrides"].get("auto_combo") != STAGE_BETA
        assert await is_feature_enabled_for_account_id("auto_combo", 701, engine=engine) is True
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


def test_auto_combo_reactive_sse_and_gold_bell_style():
    """Проверяет SSE-обновление карточек Авто-комбо (без F5) и золотой акцент уведомления auto_combo_done."""
    from pathlib import Path

    combo_js = Path("web/static/js/combo.js").read_text(encoding="utf-8")
    assert "refreshAutoComboProgress" in combo_js
    assert "_acAutoSyncTimer" in combo_js

    sse_js = Path("web/static/js/live_sse.js").read_text(encoding="utf-8")
    assert "combo_updated" in sse_js
    assert "refreshAutoComboProgress" in sse_js

    notif_js = Path("web/static/js/notifications.js").read_text(encoding="utf-8")
    assert "notif-boss-auto-combo" in notif_js

    css = Path("web/static/styles.css").read_text(encoding="utf-8")
    assert ".notif-card.notif-boss-auto-combo" in css
    assert "#f59e0b" in css
