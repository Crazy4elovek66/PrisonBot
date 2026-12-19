"""Комплексные тесты Sprint OPT-1: авто-комбо, повторная рукопашка, допробитие с 6/25 и защита /combo/execute."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from httpx import ASGITransport, AsyncClient
import pytest

from core.config import settings
from core.database import get_session, init_db
from core.db.combo_repo import (
    compute_combo_hash,
    current_msk_date,
    get_execution_by_session,
    get_today_combo_counts,
    save_auto_combo_settings,
    upsert_daily_combo,
    upsert_execution,
)
from core.feature_flags import STAGE_PUBLIC, invalidate_feature_flags_cache, set_feature_override
from core.models import Account, BotConfig
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import create_app
from workers.boss_worker import BossWorker


def _build_25_step_combo_press() -> list[str]:
    """25-шаговая комбинация Пресс Авторитетный с повторным kneeEar на шагах 5 и 7."""
    return [
        "punchChest", "knife", "kickBalls", "gunshot", "kneeEar", "poison",
        "kneeEar", "knife", "punchChest", "gunshot", "pokeEyes", "poison",
        "kickBalls", "knife", "kneeEar", "gunshot", "punchChest", "poison",
        "pokeEyes", "knife", "kickBalls", "gunshot", "kneeEar", "poison",
        "punchChest",
    ]


class _FakeHttpForCombo:
    def __init__(self, *, fail_on_restore_call: int | None = None):
        self.restore_calls: list[str] = []
        self.fail_on_restore_call = fail_on_restore_call

    async def post(self, url: str, json=None, **kwargs):
        if url == "/api/boss/restore-free-hit":
            wtype = (json or {}).get("weaponType", "")
            self.restore_calls.append(wtype)
            if self.fail_on_restore_call is not None and len(self.restore_calls) == self.fail_on_restore_call:
                raise httpx.LocalProtocolError("Connection closed mid-stream")
            resp = SimpleNamespace(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: {"success": True},
            )
            return resp
        raise AssertionError(f"Unexpected POST {url}")


class _FakeBossAPI:
    def __init__(
        self,
        *,
        boss_id: int,
        session_id: str,
        battle_mode: str,
        combo_mode: str,
        sequence: list[str],
        revealed_count: int = 0,
        fail_hit_at_index: int | None = None,
        fail_hit_attempts: int = 1,
        fail_exc_factory=None,
        weapons_inv: dict | None = None,
        melee_last_times: dict | None = None,
    ):
        self.boss_id = boss_id
        self.session_id = session_id
        self.battle_mode = battle_mode
        self.combo_mode = combo_mode
        self.sequence = list(sequence)
        self.revealed_count = revealed_count
        self.fail_hit_at_index = fail_hit_at_index
        self.fail_hit_remaining = fail_hit_attempts
        self.fail_exc_factory = fail_exc_factory
        self.weapons_inv = dict(weapons_inv if weapons_inv is not None else {"poison": 20, "gunshot": 20, "knife": 20})
        self.melee_last_times = dict(melee_last_times or {})
        self.hits: list[str] = []
        self.get_weapons_calls = 0
        self.http = _FakeHttpForCombo()

    async def get_bootstrap(self, force: bool = False):
        # Реальный контракт игры: /api/boss/bootstrap НЕ возвращает currencies.rubles!
        return {
            "state": "active",
            "hasReward": False,
            "session": {
                "sessionId": self.session_id,
                "bossId": self.boss_id,
                "title": "Пресс",
                "mode": self.battle_mode,
                "currentHp": 50000,
                "maxHp": 50000,
            },
            "combo": {
                "combo": {
                    "selectedComboType": self.combo_mode,
                    "revealed": self.sequence[: self.revealed_count],
                }
            },
        }

    async def get_weapons(self):
        self.get_weapons_calls += 1
        payload = {
            "inventory": dict(self.weapons_inv),
            "equippedSlots": [],
            "punchChestCooldownSec": 28800,
            "kickBallsCooldownSec": 28800,
            "pokeEyesCooldownSec": 28800,
            "kneeEarCooldownSec": 28800,
        }
        payload.update(self.melee_last_times)
        return payload

    async def hit_boss(self, weapon: str, count: int = 1):
        cur_idx = self.revealed_count
        if self.fail_hit_at_index is not None and cur_idx == self.fail_hit_at_index and self.fail_hit_remaining > 0:
            self.fail_hit_remaining -= 1
            if self.fail_exc_factory:
                raise self.fail_exc_factory()
            raise httpx.ReadTimeout("Simulated hit timeout")
        self.hits.append(weapon)
        if cur_idx < len(self.sequence) and weapon == self.sequence[cur_idx]:
            self.revealed_count += 1
        return {"success": True, "damage": 100}


class _FakePlayerAPI:
    def __init__(self, rubles: int = 500):
        self.rubles = rubles
        self.init_calls = 0

    async def init_player(self, force: bool = False):
        self.init_calls += 1
        return {"currencies": {"rubles": self.rubles}}

    async def get_me(self):
        return {"rubles": self.rubles, "poisonCount": 20, "gunshotCount": 20, "knifeCount": 20}


@pytest.mark.asyncio
async def test_alexander_case_auto_combo_priority_quota_and_no_double_run():
    """Кейс пользователя: авто-комбо стартует до авто-рукопашки при nested selectedComboType и max_rubles=None."""
    eng = await create_test_pg_engine("opt1_alexander")
    await init_db(eng)
    invalidate_feature_flags_cache()
    try:
        async with get_session(eng) as session:
            acc = Account(phone="+79990001111", owner_tg_id=501001, status="active", is_active=True)
            session.add(acc)
            await session.flush()
            session.add(BotConfig(account_id=acc.id, auto_boss_enabled=True, boss_auto_melee=True, is_paused=False))
            await session.commit()
            acc_id = acc.id

        await set_feature_override("auto_combo", STAGE_PUBLIC, engine=eng)
        today = current_msk_date()
        seq = ["punchChest", "knife", "kneeEar", "gunshot", "kneeEar"]
        await upsert_daily_combo(
            eng,
            day_msk=today,
            boss_id=14,
            combo_mode="pacansky",
            boss_name="Циклоп",
            sequence=seq,
            rewards={},
            cost_rubles=0,
            cost_breakdown={},
        )
        await save_auto_combo_settings(
            eng,
            acc_id,
            {
                "enabled": True,
                "max_rubles_per_combo": None,
                "targets": [{"boss_id": 14, "quotas": {"pacansky": 7}}],
            },
        )

        fake_boss = _FakeBossAPI(
            boss_id=14,
            session_id="sess_alex_1",
            battle_mode="pacansky",
            combo_mode="pacansky",
            sequence=seq,
        )
        fake_player = _FakePlayerAPI(rubles=300)
        worker = BossWorker(account_id=acc_id, boss_api=fake_boss, db_engine=eng, player_api=fake_player)
        worker.enable_jitter = False

        call_order: list[str] = []
        orig_melee = worker.trigger_auto_melee

        async def _spy_melee(*args, **kwargs):
            call_order.append("melee")
            assert kwargs.get("weapons_state") is not None
            return await orig_melee(*args, **kwargs)

        worker.trigger_auto_melee = _spy_melee

        orig_run = worker._run_or_resume_auto_combo

        async def _spy_combo(*args, **kwargs):
            call_order.append("auto_combo")
            return await orig_run(*args, **kwargs)

        worker._run_or_resume_auto_combo = _spy_combo

        res1 = await worker.run_cycle()
        assert call_order[:2] == ["auto_combo", "melee"]
        assert fake_boss.hits[: len(seq)] == seq
        assert fake_boss.http.restore_calls == ["KneeEar"]
        counts1 = await get_today_combo_counts(eng, acc_id, date_msk=today)
        assert counts1.get((14, "pacansky")) == 1

        # Повторный тик в той же session_id не бьет комбо повторно и не удваивает счетчик
        restore_before_second = len(fake_boss.http.restore_calls)
        await worker.run_cycle()
        assert len(fake_boss.http.restore_calls) == restore_before_second
        counts2 = await get_today_combo_counts(eng, acc_id, date_msk=today)
        assert counts2.get((14, "pacansky")) == 1
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_obwak_bot_case_25_steps_repeated_melee_and_auto_resume_from_6():
    """Кейс obwak_bot: 25 шагов с повторным kneeEar на 5 и 7 шагах + авто-допробитие с 6/25 без повтора 1..6."""
    eng = await create_test_pg_engine("opt1_obwak_25")
    await init_db(eng)
    invalidate_feature_flags_cache()
    try:
        async with get_session(eng) as session:
            acc = Account(phone="+79990002222", owner_tg_id=502002, status="active", is_active=True)
            session.add(acc)
            await session.flush()
            session.add(BotConfig(account_id=acc.id, auto_boss_enabled=True, boss_auto_melee=True, is_paused=False))
            await session.commit()
            acc_id = acc.id

        await set_feature_override("auto_combo", STAGE_PUBLIC, engine=eng)
        today = current_msk_date()
        seq = _build_25_step_combo_press()
        await upsert_daily_combo(
            eng,
            day_msk=today,
            boss_id=18,
            combo_mode="avtoritetny",
            boss_name="Пресс",
            sequence=seq,
            rewards={},
            cost_rubles=0,
            cost_breakdown={},
        )
        await save_auto_combo_settings(
            eng,
            acc_id,
            {
                "enabled": True,
                "max_rubles_per_combo": None,
                "targets": [{"boss_id": 18, "quotas": {"avtoritetny": 7}}],
            },
        )

        # Симулируем 3 последовательных таймаута на шаге 7 (index=6, перед повторным kneeEar)
        fake_boss = _FakeBossAPI(
            boss_id=18,
            session_id="sess_obwak_25",
            battle_mode="avtoritetny",
            combo_mode="avtoritetny",
            sequence=seq,
            fail_hit_at_index=6,
            fail_hit_attempts=3,
        )
        fake_player = _FakePlayerAPI(rubles=500)
        worker = BossWorker(account_id=acc_id, boss_api=fake_boss, db_engine=eng, player_api=fake_player)
        worker.enable_jitter = False

        # Тик 1: бьет шаги 1..6, на шаге 7 получает 3 таймаута -> остается in_progress на 6/25 и держит замок рукопашки
        res1 = await worker.run_cycle()
        assert res1.get("auto_combo_locked") is True
        exec_mid = await get_execution_by_session(eng, acc_id, "sess_obwak_25")
        assert exec_mid["status"] == "in_progress"
        assert exec_mid["current_step"] == 6
        assert fake_boss.hits == seq[:6]

        # Тик 2: автоматически добивает ровно шаги 7..25 без повтора 1..6
        res2 = await worker.run_cycle()
        assert fake_boss.hits[:25] == seq
        exec_done = await get_execution_by_session(eng, acc_id, "sess_obwak_25")
        assert exec_done["status"] == "done"
        assert exec_done["current_step"] == 25
        counts = await get_today_combo_counts(eng, acc_id, date_msk=today)
        assert counts.get((18, "avtoritetny")) == 1
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_manual_execute_resume_from_6_of_25_and_local_protocol_error_no_500(monkeypatch):
    """Ручная кнопка «Добить комбо» с 6/25 добивает ровно шаги 7..25, а LocalProtocolError не дает HTTP 500."""
    eng = await create_test_pg_engine("opt1_manual_resume")
    await init_db(eng)
    invalidate_feature_flags_cache()

    from bot.handlers import bot_context
    prev_eng = getattr(bot_context, "db_engine", None)
    bot_context.db_engine = eng
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test-opt1-token")
    monkeypatch.setattr("core.database.get_engine", lambda *a, **kw: eng)
    monkeypatch.setattr("core.db.engine.get_engine", lambda *a, **kw: eng)
    monkeypatch.setattr("web.routers.combo.get_engine", lambda *a, **kw: eng)

    try:
        async with get_session(eng) as session:
            acc = Account(phone="+79990003333", owner_tg_id=503003, status="active", is_active=True)
            session.add(acc)
            await session.commit()
            acc_id = acc.id

        today = current_msk_date()
        seq = _build_25_step_combo_press()
        await upsert_daily_combo(
            eng,
            day_msk=today,
            boss_id=18,
            combo_mode="avtoritetny",
            boss_name="Пресс",
            sequence=seq,
            rewards={},
            cost_rubles=0,
            cost_breakdown={},
        )

        now_iso = datetime.now(timezone.utc).isoformat()
        fake_boss = _FakeBossAPI(
            boss_id=18,
            session_id="sess_manual_6_25",
            battle_mode="avtoritetny",
            combo_mode="avtoritetny",
            sequence=seq,
            revealed_count=6,
            melee_last_times={
                "lastPunchChestTime": now_iso,
                "lastKickBallsTime": now_iso,
                "lastKneeEarTime": now_iso,
            },
        )
        fake_player = _FakePlayerAPI(rubles=500)
        fake_rt = SimpleNamespace(boss_api=fake_boss, player_api=fake_player, db_engine=eng)
        monkeypatch.setattr("web.routers.combo.get_runtime", lambda aid=1: fake_rt)

        app = create_app()
        headers = {"X-Admin-Token": "test-opt1-token"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Ручное допробитие с 6/25 -> ровно 19 ударов (шаги 7..25)
            r_ok = await client.post(
                f"/api/v1/combo/execute?account_id={acc_id}",
                headers=headers,
                json={"boss_id": 18, "combo_mode": "avtoritetny", "allow_paid_resets": True},
            )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["success"] is True
            assert body["skipped_revealed_steps"] == 6
            assert body["executed_steps"] == 19
            assert body["completed_steps"] == 25
            assert fake_boss.hits == seq[6:]
            assert fake_boss.http.restore_calls[0] == "KneeEar"

            # 2. LocalProtocolError во время execute -> НЕ HTTP 500, а понятный JSON с прогрессом
            fake_boss_err = _FakeBossAPI(
                boss_id=18,
                session_id="sess_proto_err",
                battle_mode="avtoritetny",
                combo_mode="avtoritetny",
                sequence=seq,
                revealed_count=6,
                fail_hit_at_index=7,
                fail_exc_factory=lambda: httpx.LocalProtocolError("Remote stream reset"),
            )
            fake_rt.boss_api = fake_boss_err
            r_err = await client.post(
                f"/api/v1/combo/execute?account_id={acc_id}",
                headers=headers,
                json={"boss_id": 18, "combo_mode": "avtoritetny", "allow_paid_resets": True},
            )
            assert r_err.status_code == 200
            err_body = r_err.json()
            assert err_body["success"] is False
            assert err_body["code"] == "network_error"
            assert err_body["completed_steps"] == 7
            assert err_body["executed_steps"] == 1
    finally:
        bot_context.db_engine = prev_eng
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_blocked_resources_stops_cleanly_without_spending():
    """Нехватка оружия при выключенном автодокупе останавливает комбо без траты рублей."""
    from client.api.combo import run_auto_combo_execution

    eng = await create_test_pg_engine("opt1_blocked_res")
    await init_db(eng)
    try:
        async with get_session(eng) as session:
            acc = Account(phone="+79990004444", owner_tg_id=504004, status="active", is_active=True)
            session.add(acc)
            await session.commit()
            acc_id = acc.id

        today = current_msk_date()
        seq = ["punchChest", "knife", "kneeEar"]
        await upsert_daily_combo(
            eng,
            day_msk=today,
            boss_id=14,
            combo_mode="pacansky",
            boss_name="Циклоп",
            sequence=seq,
            rewards={},
            cost_rubles=0,
            cost_breakdown={},
        )
        fake_boss = _FakeBossAPI(
            boss_id=14,
            session_id="sess_no_knife",
            battle_mode="pacansky",
            combo_mode="pacansky",
            sequence=seq,
            weapons_inv={"poison": 0, "gunshot": 0, "knife": 0},
        )
        fake_player = _FakePlayerAPI(rubles=500)
        res = await run_auto_combo_execution(
            account_id=acc_id,
            session_id="sess_no_knife",
            boss_id=14,
            boss_mode="pacansky",
            combo_mode="pacansky",
            boss_api=fake_boss,
            db_engine=eng,
            bootstrap=await fake_boss.get_bootstrap(),
            player_api=fake_player,
            step_delay_sec=0.0,
            retry_delay_sec=0.0,
            day_msk=today,
        )
        assert res["status"] == "failed"
        assert fake_boss.hits == ["punchChest"]
        assert fake_boss.http.restore_calls == []
    finally:
        await dispose_test_pg_engine(eng)
