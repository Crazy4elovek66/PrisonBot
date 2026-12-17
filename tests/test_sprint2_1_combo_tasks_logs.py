"""Профильный сьют Спринта 2.1: нормализация AUTO_COMBO, per-group 429, адаптивный TTL StateHub, on-demand задачи и свежесть логов."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest


# ---------------------------------------------------------------------------
# 1. AUTO_COMBO: pre-flight проверка остатка, декремент и стоп при 400
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_auto_combo_preflight_and_400_insufficient_weapon_stops_series(monkeypatch):
    from client.api.boss import BossAPI
    from client.auth_provider import AuthProvider
    from client.http_client import GameHttpClient
    from core.config import settings
    from core.database import init_db
    from core.db.combo_repo import current_msk_date, upsert_daily_combo
    from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
    from workers.boss_worker import BossWorker

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        from core.database import get_or_create_config, get_session
        from core.db.combo_repo import save_auto_combo_settings
        from core.models import Account

        acc_id = 140
        async with get_session(eng) as s:
            s.add(Account(id=acc_id, phone="+70000000140", owner_tg_id=acc_id, status="active"))
            await s.commit()

        monkeypatch.setattr(
            "core.feature_flags.is_feature_enabled_for_account_id",
            AsyncMock(return_value=True),
        )

        cfg = await get_or_create_config(acc_id, eng)
        await save_auto_combo_settings(
            eng,
            acc_id,
            {"enabled": True, "targets": [{"boss_id": 1, "quotas": {"avtoritetny": 1}}]},
        )

        await upsert_daily_combo(
            eng,
            day_msk=current_msk_date(),
            boss_id=1,
            boss_name="Босс #1",
            combo_mode="avtoritetny",
            sequence=["poison", "poison"],
            rewards={},
            cost_rubles=0,
            cost_breakdown={},
        )

        use_weapon_calls: list[dict] = []
        state = {
            "session_id": "sess_preflight_zero",
            "weapons": {"Poison": 0, "gunshot": 3},
            "force_400_on_hit": False,
        }

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/api/boss/weapons":
                return httpx.Response(200, json={"success": True, "inventory": dict(state["weapons"])})
            if path == "/api/boss/use-weapon":
                use_weapon_calls.append({"session": state["session_id"]})
                if state["force_400_on_hit"]:
                    return httpx.Response(
                        400,
                        json={"success": False, "message": "Недостаточно poison (0)"},
                    )
                return httpx.Response(200, json={"success": True, "damage": 100})
            if path == "/api/boss/bootstrap":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "currencies": {"rubles": 500},
                        "activeBattle": {
                            "bossId": 1,
                            "sessionId": state["session_id"],
                            "mode": "avtoritetny",
                            "comboMode": "avtoritetny",
                            "currentHp": 5000,
                            "maxHp": 10000,
                        },
                    },
                )
            return httpx.Response(200, json={"success": True})

        mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=settings.API_BASE_URL)
        auth = AuthProvider(account_id=acc_id, db_engine=eng)
        auth._access_token = "tok"
        auth._access_exp = 9999999999
        auth.get_valid_token = AsyncMock(return_value="tok")
        http_cli = GameHttpClient(auth_provider=auth)
        http_cli._client = mock_client
        boss_api = BossAPI(http_client=http_cli)
        worker = BossWorker(account_id=acc_id, boss_api=boss_api, db_engine=eng, enable_jitter=False)

        battle = {"bossId": 1, "sessionId": state["session_id"], "mode": "avtoritetny", "comboMode": "avtoritetny"}
        boot = {"currencies": {"rubles": 500}, "activeBattle": battle}
        res_flags: dict = {}

        # 1) Pre-flight: poison == 0 -> 0 запросов /api/boss/use-weapon и замок рукопашки снят
        status_1 = await worker._run_or_resume_auto_combo(bootstrap=boot, battle=battle, config=cfg, results=res_flags)
        assert status_1 == "failed"
        assert len(use_weapon_calls) == 0
        assert status_1 not in ("in_progress", "paused_waiting_fix")

        # 2) Серверный отказ 400 "Недостаточно poison (0)" -> немедленный стоп на session_id
        state["session_id"] = "sess_server_400"
        state["weapons"] = {"poison": 2}
        state["force_400_on_hit"] = True
        battle2 = {"bossId": 1, "sessionId": state["session_id"], "mode": "avtoritetny", "comboMode": "avtoritetny"}
        status_2 = await worker._run_or_resume_auto_combo(bootstrap=boot, battle=battle2, config=cfg, results={})
        assert status_2 == "failed"
        assert len(use_weapon_calls) == 1

        # Повторный тик в той же сессии не делает новых ударов
        status_2_repeat = await worker._run_or_resume_auto_combo(bootstrap=boot, battle=battle2, config=cfg, results={})
        assert status_2_repeat == "failed"
        assert len(use_weapon_calls) == 1

        # 3) Новая боевая сессия с достаточным оружием работает штатно
        state["session_id"] = "sess_ok_new"
        state["weapons"] = {"poison": 2}
        state["force_400_on_hit"] = False
        battle3 = {"bossId": 1, "sessionId": state["session_id"], "mode": "avtoritetny", "comboMode": "avtoritetny"}
        status_3 = await worker._run_or_resume_auto_combo(bootstrap=boot, battle=battle3, config=cfg, results={})
        assert status_3 == "done"
        assert len(use_weapon_calls) == 3  # 1 от 400 + 2 удара новой серии
    finally:
        await dispose_test_pg_engine(eng)


# ---------------------------------------------------------------------------
# 2. Изоляция consecutive_429 по endpoint_group и адаптивный TTL в StateHub
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_proxy_coordinator_per_group_429_and_state_hub_adaptive_ttl():
    from client.proxy_coordinator import ProxyTransportCoordinator
    from core.state_hub import LiveStateHub

    coord = ProxyTransportCoordinator(proxy_url=None)
    w1 = coord.record_429(endpoint_group="player_init", now_ts=1000.0)
    assert coord.consecutive_429_by_group.get("player_init") == 1

    # Успех в другой группе (boss) НЕ сбрасывает счетчик player_init
    coord.record_success(endpoint_group="boss")
    assert coord.consecutive_429_by_group.get("player_init") == 1
    assert coord.consecutive_429_by_group.get("boss") == 0

    w2 = coord.record_429(endpoint_group="player_init", now_ts=1010.0)
    assert coord.consecutive_429_by_group.get("player_init") == 2
    assert w2 > w1

    # Адаптивный TTL StateHub: 10с срез переиспользуется в фоне (0 подписчиков), но обновляется при активном SSE
    hub = LiveStateHub()
    acc_id = 505
    hub.publish_player_state(acc_id, {"energy": 55})
    hub._player_snapshots[acc_id]["monotonic_ts"] -= 10.0

    calls = {"n": 0}

    async def _fetch():
        calls["n"] += 1
        return {"energy": 77}

    # 0 подписчиков -> фоновый TTL 18с -> переиспользует старый срез (0 сетевых вызовов)
    bg_data = await hub.get_fresh_player_state(acc_id, fetcher=_fetch, source="bg")
    assert bg_data == {"energy": 55}
    assert calls["n"] == 0

    # 1 активный подписчик -> UI TTL <= 6с -> срез возрастом 10с обновляется заново
    q = hub.subscribe(acc_id)
    try:
        ui_data = await hub.get_fresh_player_state(acc_id, fetcher=_fetch, source="ui")
        assert ui_data == {"energy": 77}
        assert calls["n"] == 1
    finally:
        hub.unsubscribe(acc_id, q)


# ---------------------------------------------------------------------------
# 3. Ленивый жизненный цикл live_t1..t3 и отсутствие утечки asyncio-задач
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_lazy_ondemand_live_tasks_no_leak_across_accounts():
    from core.scheduler import SchedulerController, create_configured_scheduler, register_account_jobs
    from core.state_hub import LiveStateHub

    hub = LiveStateHub()
    sched = create_configured_scheduler()
    controllers = []
    base_live_tasks = [t for t in asyncio.all_tasks() if t.get_name().startswith("live_tiers_acc_")]
    assert len(base_live_tasks) == 0

    async def _noop_async():
        return {"status": "ok"}

    for aid in range(601, 611):
        rw = SimpleNamespace(
            account_id=aid,
            db_engine=None,
            run_cycle=_noop_async,
            claim_daily_toilet_paper_if_ready=_noop_async,
            send_podogrev_if_ready=_noop_async,
            process_auto_interactions=_noop_async,
        )
        ctrl = SchedulerController(scheduler=sched, routine_worker=rw, state_hub=hub, subscriber_grace_sec=0.0)
        ctrl.refresh_slice = AsyncMock(return_value=None)
        ctrl.refresh_tier2 = AsyncMock(return_value=None)
        ctrl.refresh_tier3 = AsyncMock(return_value=None)
        register_account_jobs(sched, account_id=aid, controller=ctrl, stagger_sec=0.0)
        controllers.append(ctrl)

    # При 0 подписчиков live_t1..t3 не создают ни одной фоновой задачи
    assert [t for t in asyncio.all_tasks() if t.get_name().startswith("live_tiers_acc_")] == []
    for aid in range(601, 611):
        assert sched.get_job(f"acc_{aid}_live_t1") is None

    # Подключение подписчика на 1 аккаунт запускает только 1 задачу live_tiers_acc_601
    q = hub.subscribe(601)
    await asyncio.sleep(0.02)
    live_now = [t for t in asyncio.all_tasks() if t.get_name().startswith("live_tiers_acc_")]
    assert len(live_now) == 1
    assert live_now[0].get_name() == "live_tiers_acc_601"

    # Отключение подписчика + остановка/grace чисто отменяет задачу без утечки
    hub.unsubscribe(601, q)
    await controllers[0].stop_live_loop()
    for ctrl in controllers:
        ctrl.shutdown()
    await asyncio.sleep(0.01)
    assert [t for t in asyncio.all_tasks() if t.get_name().startswith("live_tiers_acc_")] == []


# ---------------------------------------------------------------------------
# 4. Свежесть чтения логов с хвоста файла и asyncio_tasks_top
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_admin_snapshot_reads_freshest_log_tail_and_tasks_top(tmp_path):
    from core.admin_snapshot import analyze_24h_logs_streaming, collect_memory_diagnostics

    log_file = tmp_path / "runtime.log"
    now_utc = datetime.now(timezone.utc)
    old_ts = (now_utc - timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
    fresh_ts = (now_utc - timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S")

    with log_file.open("w", encoding="utf-8") as fh:
        for i in range(2500):
            fh.write(f"[{old_ts}] [INFO] test.old: old_line_{i}\n")
        fh.write(f"[{fresh_ts}] [ERROR] test.fresh: FRESH_TAIL_MARKER_2026\n")
        fh.write(f"[{fresh_ts}] [INFO] test.fresh: FRESH_END_LINE\n")

    rep = analyze_24h_logs_streaming(now_utc - timedelta(hours=24), log_path=log_file, max_lines=200)
    tail_joined = "\n".join(rep["raw_tail"])
    events_joined = "\n".join(rep["significant_events"])
    assert "FRESH_TAIL_MARKER_2026" in tail_joined
    assert "FRESH_END_LINE" in tail_joined
    assert "FRESH_TAIL_MARKER_2026" in events_joined

    mem_diag = collect_memory_diagnostics()
    assert "asyncio_tasks_top" in mem_diag
    assert isinstance(mem_diag["asyncio_tasks_top"], list)
    assert len(mem_diag["asyncio_tasks_top"]) >= 1
    assert "name" in mem_diag["asyncio_tasks_top"][0]
    assert "count" in mem_diag["asyncio_tasks_top"][0]
