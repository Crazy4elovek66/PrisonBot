import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.admin_telemetry import _collect_other_services, _measure_proc_mem_mb
from core.catalog_sync import CatalogSyncService, register_global_catalog_sync_job
from core.scheduler import register_account_jobs
from workers.routine_worker import RoutineWorker
from workers.social_worker import SocialWorker


@pytest.mark.asyncio
async def test_incoming_friend_requests_auto_sync_when_auto_friends_disabled():
    """При auto_friends=False и активном аккаунте входящие заявки обновляются в StateHub и SSE."""
    api = MagicMock()
    api.get_enriched_friend_requests = AsyncMock(
        return_value=[{"userId": 101, "nickname": "Тест", "level": 10}]
    )
    hub = MagicMock()
    hub.has_active_subscribers.return_value = True
    hub.get_slice.return_value = None

    worker = SocialWorker(account_id=2, social_api=api, db_engine=None, state_hub=hub)
    cfg = SimpleNamespace(
        is_paused=False,
        sleep_mode_enabled=False,
        auto_friends=False,
    )

    res = await worker.check_incoming_friend_requests(config=cfg)
    assert res["status"] == "synced"
    assert res["remaining"] == 1
    hub.update_slice.assert_called_once()
    hub.emit_change.assert_called_once()


@pytest.mark.asyncio
async def test_incoming_friend_requests_respects_pause():
    """При is_paused=True проверка входящих заявок не дергает API игры."""
    api = MagicMock()
    api.get_enriched_friend_requests = AsyncMock(return_value=[])
    hub = MagicMock()
    worker = SocialWorker(account_id=2, social_api=api, db_engine=None, state_hub=hub)
    cfg = SimpleNamespace(
        is_paused=True,
        sleep_mode_enabled=False,
        auto_friends=False,
    )

    res = await worker.check_incoming_friend_requests(config=cfg)
    assert res["status"] == "skipped"
    assert res["reason"] == "paused_or_sleep"
    api.get_enriched_friend_requests.assert_not_called()


def test_admin_telemetry_uses_pss_with_rss_fallback():
    """_measure_proc_mem_mb предпочитает PSS (без двойного учета shared_buffers) и падает на RSS."""
    proc_pss = MagicMock()
    proc_pss.memory_full_info.return_value = SimpleNamespace(pss=10 * 1024 * 1024, rss=80 * 1024 * 1024)
    assert _measure_proc_mem_mb(proc_pss) == pytest.approx(10.0)

    proc_rss = MagicMock()
    proc_rss.memory_full_info.side_effect = RuntimeError("no smaps")
    proc_rss.memory_info.return_value = SimpleNamespace(rss=32 * 1024 * 1024)
    assert _measure_proc_mem_mb(proc_rss) == pytest.approx(32.0)


def test_collect_other_services_caches_proc_and_normalizes_cpu():
    """_collect_other_services использует PSS и кэширует процессы для корректного CPU%."""
    fake_proc = MagicMock()
    fake_proc.info = {"pid": 999999, "name": "postgres", "status": "running", "create_time": 1234.5}
    fake_proc.memory_full_info.return_value = SimpleNamespace(pss=50 * 1024 * 1024, rss=120 * 1024 * 1024)
    fake_proc.cpu_percent.side_effect = [0.0, 0.0, 20.0]

    fake_psutil = SimpleNamespace(
        process_iter=MagicMock(return_value=[fake_proc]),
        cpu_count=MagicMock(return_value=2),
        Process=MagicMock(side_effect=Exception("skip children")),
    )
    with patch.dict("sys.modules", {"psutil": fake_psutil}):
        first = _collect_other_services(current_pid=1, sys_total_mb=2000.0)
        second = _collect_other_services(current_pid=1, sys_total_mb=2000.0)

    assert first["services"][0]["ram_mb"] == pytest.approx(50.0)
    assert second["services"][0]["cpu_percent"] == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_admin_accounts_includes_first_login_msk(tmp_path):
    """GET /admin/accounts возвращает first_login_at и отформатированный first_login_msk."""
    from web.admin_routes import get_admin_accounts

    fake_acc = SimpleNamespace(
        id=2,
        owner_tg_id=12345,
        owner_username="player2",
        nickname="Игрок2",
        game_user_id="999",
        role="user",
        status="active",
        tier="free",
        priority_score=0,
        proxy_url=None,
        session_name=None,
        terms_accepted_at=None,
        terms_version=None,
        expires_at=None,
        created_at=datetime(2026, 12, 5, 11, 20, tzinfo=timezone.utc),
    )

    class _FakeExecRes:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, *args, **kwargs):
            return _FakeExecRes([])

    mock_lm = MagicMock()
    mock_lm.get_status_snapshot.return_value = {"accounts": {}, "slots": []}

    with patch("web.admin_routes._get_engine", return_value=MagicMock()), \
         patch("core.database.list_accounts", AsyncMock(return_value=[fake_acc])), \
         patch("core.database.get_slot_capacity_stats", AsyncMock(return_value=[])), \
         patch("core.runtime_registry.get_lifecycle_manager", return_value=mock_lm), \
         patch("web.admin_routes.get_session", return_value=_FakeSession()), \
         patch("core.db.accounts_repo.get_account_classification_stats", AsyncMock(return_value={"registered_accounts": 1, "active_accounts": 1, "pending_auth_accounts": 0, "inactive_accounts": 0})):
        res = await get_admin_accounts()

    assert res["success"] is True
    item = res["accounts"][0]
    assert item["first_login_at"].startswith("2026-12-05T11:20:00")
    assert item["first_login_msk"] == "05.12.2026 14:20 МСК"


def test_fitting_room_and_room_49_effects_static_contracts():
    """Проверяем центрирование татуировок спины и поддержку эффектов комнаты 49 (Сани)."""
    fitting_js = Path("web/static/js/fitting_room.js").read_text(encoding="utf-8")
    assert "x: -205 * 1.192" in fitting_js
    assert "y: -287 * 1.192" in fitting_js
    assert "origin: [0.5, 0.5]" in fitting_js

    room_js = Path("web/static/spine_room_player.js").read_text(encoding="utf-8")
    assert "48, 49" in room_js


def test_tattoo_clothing_cache_contains_sani_set_and_camera():
    """Проверяем наличие сета 'Новый год' (sani) и камеры 50 (RoomCameraUrl/49) в локальном каталоге."""
    cache = json.loads(Path("storage/tattoo_clothing_cache.json").read_text(encoding="utf-8"))
    sani_tattoos = [
        t for t in cache.get("tattoos", [])
        if "novyi_god" in str(t.get("imageUrl") or "")
    ]
    assert len(sani_tattoos) >= 40
    cam_50 = [c for c in cache.get("cameras", []) if int(c.get("id", 0)) == 50]
    assert len(cam_50) == 1
    assert "RoomCameraUrl/49/" in str(cam_50[0].get("imageUrl") or "")


@pytest.mark.asyncio
async def test_catalog_sync_service_atomic_update_and_cache_invalidation(tmp_path):
    """CatalogSyncService атомарно обновляет каталог, дедуплицирует по id и сбрасывает кэши."""
    cache_file = tmp_path / "tattoo_clothing_cache.json"
    cache_file.write_text(
        json.dumps({"success": True, "tattoos": [{"id": 1, "name": "Old"}], "clothing": [], "cameras": []}),
        encoding="utf-8",
    )

    async def fake_fetcher(path: str):
        if path.startswith("/api/tattoo/by-zone?zone=1"):
            return [{"id": 1, "name": "Updated"}, {"id": 9999, "name": "Новый год", "zone": 1}]
        if path.startswith("/api/clothing/by-zone?zone=1"):
            return [{"id": 500, "name": "Шапка", "zone": 1}]
        if path == "/api/camera/all":
            return [{"id": 50, "name": "Сани", "imageUrl": "assets/PrisonV3/RoomCameraUrl/49/1.png"}]
        return []

    svc = CatalogSyncService(cache_path=cache_file)
    with patch.object(CatalogSyncService, "invalidate_runtime_caches") as mock_inv:
        res = await svc.sync_catalog(fetcher=fake_fetcher, force=True)

    assert res["status"] == "ok"
    assert res["total_tattoos"] == 2
    assert res["total_clothing"] == 1
    assert res["total_cameras"] == 1
    mock_inv.assert_called_once()
    assert not (tmp_path / "tattoo_clothing_cache.json.tmp").exists()

    written = json.loads(cache_file.read_text(encoding="utf-8"))
    assert [t["id"] for t in written["tattoos"]] == [1, 9999]
    assert written["tattoos"][0]["name"] == "Updated"


def test_global_catalog_sync_job_registered_once():
    """register_global_catalog_sync_job регистрирует единую глобальную задачу global_catalog_sync."""
    sched = MagicMock()
    jid = register_global_catalog_sync_job(sched, lifecycle_manager=None)
    assert jid == "global_catalog_sync"
    sched.add_job.assert_called_once()
    assert sched.add_job.call_args.kwargs["id"] == "global_catalog_sync"


@pytest.mark.asyncio
async def test_daily_toilet_paper_cron_has_misfire_grace_and_forces_init_player():
    """Cron 00:01 МСК имеет misfire_grace_time=3600 и вызывает init_player(force=True)."""
    api = MagicMock()
    api.init_player = AsyncMock(return_value={"canClaimToiletPaper": True})
    api.claim_toilet_paper = AsyncMock(return_value={"success": True, "balance": 7})

    worker = RoutineWorker(account_id=2, player_api=api, db_engine=None)
    cfg = SimpleNamespace(is_paused=False, sleep_mode_enabled=False, auto_toilet_paper=True)

    with patch("workers.routine_worker.get_or_create_config", AsyncMock(return_value=cfg)), \
         patch.object(worker, "_log_action", AsyncMock()), \
         patch("bot.notifier.dispatch_notification", AsyncMock()):
        res = await worker.claim_daily_toilet_paper_if_ready()

    assert res["status"] == "claimed"
    api.init_player.assert_awaited_once_with(force=True)
    api.claim_toilet_paper.assert_awaited_once()

    sched = MagicMock()
    controller = MagicMock()
    controller.routine_worker = worker
    controller.boss_worker = None
    controller.prison_worker = None
    controller.social_worker = None
    controller.poker_worker = None
    controller.fartovy_worker = None
    controller.zaruby_worker = None
    controller.sled_worker = None
    controller.status_guard_worker = None
    controller.friend_outreach_worker = None
    controller.state_hub = None

    register_account_jobs(sched, account_id=2, controller=controller)
    tp_calls = [c for c in sched.add_job.call_args_list if c.kwargs.get("id") == "acc_2_daily_toilet_paper_msk"]
    assert len(tp_calls) == 1
    assert tp_calls[0].kwargs["misfire_grace_time"] == 3600
    assert tp_calls[0].kwargs["coalesce"] is True
