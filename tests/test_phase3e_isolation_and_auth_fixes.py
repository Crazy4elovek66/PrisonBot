"""Тесты Фазы 3Д: полная изоляция мультиаккаунта, фоновый QR-вход, нормализация телефона, ребрендинг Общак Бот и фикс КД kneeEar."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy import text
from telethon.errors import SessionPasswordNeededError

from core.config import settings
from core.db import (
    compute_daily_resource_deltas,
    get_daily_resource_baseline,
    get_katala_guard_state,
    get_monthly_tasks,
    get_session,
    init_db,
    mark_katala_free_played_today,
    upsert_monthly_tasks,
)
from core.models import Account
from core.onboarding import OnboardingError, TelegramOnboardingManager, normalize_phone_number
from core.state_hub import LiveStateHub
from core.version import get_telethon_client_metadata, get_version_info
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from workers.boss_worker import BossWorker, compute_melee_weapon_cooldowns


@pytest.mark.asyncio
async def test_phase3e_daily_resource_deltas_isolation_and_legacy_migration():
    """1. Изоляция daily_resource_snapshots и дельт между account_id=1 и account_id=2 + идемпотентная миграция."""
    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        # Эмулируем старую таблицу без account_id с записью для аккаунта 1
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    """
                    CREATE TABLE daily_resource_snapshots (
                        day_msk TEXT PRIMARY KEY,
                        cigarettes BIGINT NOT NULL,
                        sugar BIGINT NOT NULL,
                        rubles BIGINT NOT NULL,
                        paper BIGINT NOT NULL,
                        soap BIGINT NOT NULL,
                        captured_at TEXT NOT NULL
                    );
                    """
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO daily_resource_snapshots (day_msk, cigarettes, sugar, rubles, paper, soap, captured_at) "
                    "VALUES ('2026-12-02', 75000, 112000, 5000, 100, 200, '2026-12-02T00:05:00+03:00')"
                )
            )

        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:1", role="superadmin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:2", role="user", status="active", is_active=True))
            await session.commit()

        now_msk = datetime(2026, 12, 2, 12, 0, tzinfo=timezone(timedelta(hours=3)))
        # Проверяем, что старые данные #1 сохранились
        b1 = await get_daily_resource_baseline("2026-12-02", engine=eng, account_id=1)
        assert b1 is not None and b1["cigarettes"] == 75000

        # Первый вход аккаунта #2 -> дельты строго 0 (никаких -72296!)
        d2_init = await compute_daily_resource_deltas(
            {"cigarettes": 2647, "sugar": 1692, "rubles": 100, "paper": 10, "soap": 5, "stew": 1},
            now_msk=now_msk,
            engine=eng,
            account_id=2,
        )
        assert d2_init is not None
        assert all(v == 0 for v in d2_init["deltas"].values())

        # Изменение у #2 -> +100, у #1 своя дельта
        d2_next = await compute_daily_resource_deltas(
            {"cigarettes": 2747, "sugar": 1692, "rubles": 100, "paper": 10, "soap": 5, "stew": 1},
            now_msk=now_msk,
            engine=eng,
            account_id=2,
        )
        assert d2_next["deltas"]["cigarettes"] == 100

        d1_next = await compute_daily_resource_deltas(
            {"cigarettes": 75500, "sugar": 112000, "rubles": 5000, "paper": 100, "soap": 200, "stew": 0},
            now_msk=now_msk,
            engine=eng,
            account_id=1,
        )
        assert d1_next["deltas"]["cigarettes"] == 500
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3e_katala_and_monthly_tasks_isolation():
    """2. Изоляция katala_guard_state и monthly_tasks_schedule строго по account_id."""
    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:11", role="superadmin", status="active", is_active=True))
            session.add(Account(id=2, phone="tg:22", role="user", status="active", is_active=True))
            await session.commit()

        await mark_katala_free_played_today(1, "2026-12-02", engine=eng)
        k1 = await get_katala_guard_state(account_id=1, engine=eng)
        k2 = await get_katala_guard_state(account_id=2, engine=eng)
        assert k1["last_free_day_msk"] == "2026-12-02"
        assert k2["last_free_day_msk"] is None

        await upsert_monthly_tasks(
            "2026-12",
            [{"day_num": 2, "title": "Делюга 1", "target": 10, "progress": 10, "status": "completed"}],
            engine=eng,
            account_id=1,
        )
        await upsert_monthly_tasks(
            "2026-12",
            [{"day_num": 2, "title": "Делюга 1", "target": 10, "progress": 2, "status": "active"}],
            engine=eng,
            account_id=2,
        )
        m1 = await get_monthly_tasks("2026-12", engine=eng, account_id=1)
        m2 = await get_monthly_tasks("2026-12", engine=eng, account_id=2)
        assert len(m1) == 1 and m1[0]["progress_value"] == 10 and m1[0]["status"] == "completed"
        assert len(m2) == 1 and m2[0]["progress_value"] == 2 and m2[0]["status"] == "active"
    finally:
        await dispose_test_pg_engine(eng)


def test_phase3e_state_hub_wakeup_callbacks_isolated_by_account():
    """3. Wakeup-колбэки LiveStateHub для account_id=1 не будят account_id=2."""
    hub = LiveStateHub()
    woke_1 = []
    woke_2 = []
    hub.register_wakeup_callback(lambda target, dt: woke_1.append(target), account_id=1)
    hub.register_wakeup_callback(lambda target, dt: woke_2.append(target), account_id=2)

    hub.notify_mutation(1, "prison_completed", {"ok": True})
    assert woke_1 == ["boss", "zaruby"]
    assert woke_2 == []


@pytest.mark.asyncio
async def test_phase3e_phone_normalization_telethon_meta_and_background_qr(monkeypatch):
    """4. Нормализация телефона, get_telethon_client_metadata() и фоновый QR-flow (Timeout -> recreate, completed, 2FA)."""
    assert normalize_phone_number("9997549818") == "+79997549818"
    assert normalize_phone_number("8 (999) 754-98-18") == "+79997549818"
    assert normalize_phone_number("79997549818") == "+79997549818"
    assert normalize_phone_number("+380501234567") == "+380501234567"
    with pytest.raises(OnboardingError):
        normalize_phone_number("123")

    meta = get_telethon_client_metadata()
    expected_ver = str((get_version_info() or {}).get("version") or "3.8.0").lstrip("vV")
    assert meta["device_model"] == "ObwakBot"
    assert meta["system_version"] == "Web"
    assert meta["app_version"] == expected_ver

    eng = await create_test_pg_engine(isolated_schema=True)
    monkeypatch.setattr(settings, "TG_API_ID", 123456)
    monkeypatch.setattr(settings, "TG_API_HASH", "test_hash")
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=2, phone="tg:6002", owner_tg_id=6002, role="user", status="pending_auth", is_active=True))
            session.add(Account(id=3, phone="tg:6003", owner_tg_id=6003, role="user", status="pending_auth", is_active=True))
            await session.commit()

        async def _fake_exchange(creds, *, proxy_url=None, http_client=None):
            uid = 99002 if "u2" in creds.get("init_data", "") else 99003
            return {
                "access_token": f"tok_{uid}",
                "refresh_token": f"ref_{uid}",
                "access_exp": 9999999999,
                "init_data": creds.get("init_data"),
                "game_user_id": uid,
                "nickname": f"Hero_{uid}",
            }

        monkeypatch.setattr("core.onboarding._exchange_credentials_with_game_server", _fake_exchange)
        fake_lm = MagicMock()
        fake_lm._runtimes = {}
        fake_lm.start_account = AsyncMock()
        fake_wv = MagicMock()
        fake_wv.fetch_fresh_init_data = AsyncMock(
            return_value="query_id=1&user=%7B%22id%22%3A99002%2C%22u%22%3A%22u2%22%7D&auth_date=1700000000&hash=h"
        )

        # Case A: Timeout -> recreate() -> completed
        qr_obj = MagicMock()
        qr_obj.url = "tg://login?token=qr_first"
        wait_calls = 0

        async def _wait_side_effect(timeout=28.0):
            nonlocal wait_calls
            wait_calls += 1
            if wait_calls == 1:
                raise asyncio.TimeoutError()
            return True

        async def _recreate_side_effect():
            qr_obj.url = "tg://login?token=qr_refreshed"

        qr_obj.wait = AsyncMock(side_effect=_wait_side_effect)
        qr_obj.recreate = AsyncMock(side_effect=_recreate_side_effect)

        client_a = MagicMock()
        client_a.connect = AsyncMock()
        client_a.disconnect = AsyncMock()
        client_a.qr_login = AsyncMock(return_value=qr_obj)

        mgr = TelegramOnboardingManager()
        q_start = await mgr.start_qr_login(
            2,
            client_factory=lambda _p: client_a,
            db_engine=eng,
            lifecycle_manager=fake_lm,
            webview_extractor=fake_wv,
        )
        assert q_start["qr_url"] == "tg://login?token=qr_first"

        # Ждем завершения фоновой задачи
        for _ in range(30):
            polled = await mgr.poll_qr_login(2, q_start["flow_id"], db_engine=eng, lifecycle_manager=fake_lm)
            if polled.get("status") == "active":
                break
            await asyncio.sleep(0.05)
        assert polled["status"] == "active"
        assert qr_obj.recreate.await_count >= 1
        fake_lm.start_account.assert_awaited_once_with(2)

        # Case B: SessionPasswordNeededError -> awaiting_2fa
        qr_2fa = MagicMock()
        qr_2fa.url = "tg://login?token=qr_2fa"
        qr_2fa.wait = AsyncMock(side_effect=SessionPasswordNeededError(request=None))
        client_b = MagicMock()
        client_b.connect = AsyncMock()
        client_b.disconnect = AsyncMock()
        client_b.qr_login = AsyncMock(return_value=qr_2fa)

        q_b = await mgr.start_qr_login(
            3,
            client_factory=lambda _p: client_b,
            db_engine=eng,
            lifecycle_manager=fake_lm,
            webview_extractor=fake_wv,
        )
        for _ in range(20):
            p_b = await mgr.poll_qr_login(3, q_b["flow_id"], db_engine=eng, lifecycle_manager=fake_lm)
            if p_b.get("state") == "awaiting_2fa":
                break
            await asyncio.sleep(0.05)
        assert p_b["state"] == "awaiting_2fa"
        await mgr.cancel_flow(3, q_b["flow_id"])
    finally:
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_phase3e_knee_ear_cooldown_case_insensitive_and_http_400_cache():
    """5. Фикс КД kneeEar: case-insensitive парсинг и кэширование 'Перезарядка kneeear (осталось: 06:59:44)'."""
    now_ref = datetime(2026, 12, 2, 5, 0, tzinfo=timezone.utc)
    fight_start = datetime(2026, 12, 2, 4, 0, tzinfo=timezone.utc)
    cd = compute_melee_weapon_cooldowns(
        {"kneeear": {"lastTime": "2026-12-02T04:24:18.23Z"}, "kneeearCooldownSec": 28800},
        fight_started_at=fight_start,
        now_utc=now_ref,
        available_weapons=["kneeEar"],
    )
    assert cd["kneeEar"] > 25000

    eng = await create_test_pg_engine(isolated_schema=True)
    try:
        await init_db(eng)
        async with get_session(eng) as session:
            session.add(Account(id=1, phone="tg:99", role="superadmin", status="active", is_active=True))
            await session.commit()

        hit_calls = []

        async def _hit_boss(weapon, count=1):
            hit_calls.append(weapon)
            req = httpx.Request("POST", "https://test.local/api/boss/use-weapon")
            resp = httpx.Response(
                400,
                json={"success": False, "message": "Перезарядка kneeear (осталось: 06:59:44)"},
                request=req,
            )
            raise httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)

        bootstrap_payload = {
            "state": "in_progress",
            "session": {
                "sessionId": "s_knee_1",
                "currentHp": 50000,
                "startedAt": fight_start.isoformat(),
                "endTime": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
            },
            "weaponStatsEffective": {},
        }
        mock_api = MagicMock()
        mock_api.get_bootstrap = AsyncMock(return_value=bootstrap_payload)
        mock_api.get_weapons = AsyncMock(return_value={"equippedSlots": ["kneeEar"], "lastKneeEarTime": None})
        mock_api.hit_boss = AsyncMock(side_effect=_hit_boss)

        bw = BossWorker(account_id=1, boss_api=mock_api, db_engine=eng)
        await bw.trigger_auto_melee(bootstrap=bootstrap_payload)
        assert hit_calls == ["kneeEar"]

        # Повторный вызов не должен снова долбить kneeEar, т.к. закэшировано ~7ч КД
        await bw.trigger_auto_melee(bootstrap=bootstrap_payload)
        assert hit_calls == ["kneeEar"]
    finally:
        await dispose_test_pg_engine(eng)


def test_phase3e_rebranding_obwak_bot_in_index_html():
    """6. Проверка видимого ребрендинга в Общак Бот (ObwakBot) в web/static/index.html."""
    html = Path("web/static/index.html").read_text(encoding="utf-8")
    assert "<title>Общак Бот - Панель управления</title>" in html
    assert "Общак Бот" in html
