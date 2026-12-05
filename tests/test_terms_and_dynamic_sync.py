import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bot.handlers import bot_context
from core.config import settings
from core.database import (
    get_friends_source_analytics,
    get_or_create_config,
    init_db,
    reconcile_friend_requests_with_friends,
    record_outreach_history,
)
from core.models import Account, FriendStats, SentFriendRequest
from core.runtime_registry import runtime_registry
from core.state_hub import state_hub
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import create_app
from workers.status_guard_worker import DEFAULT_BOT_SIGNATURE, StatusGuardWorker, merge_user_status_with_signature

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.asyncio
async def test_terms_acceptance_flow_and_state_flag(monkeypatch):
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        from core.database import get_session

        async with get_session(engine) as session:
            acc = Account(phone="+79990007788", nickname="TermsUser")
            session.add(acc)
            await session.flush()
            acc_id = acc.id
            await session.commit()

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "terms_test_token")
        monkeypatch.setattr(bot_context, "db_engine", engine)
        monkeypatch.setattr(bot_context, "player_api", None)
        monkeypatch.setattr(bot_context, "poker_api", None)
        state_hub.invalidate_slice(acc_id, "state")

        app = create_app()
        with TestClient(app) as client:
            st1 = client.get(
                f"/api/v1/state?account_id={acc_id}&force=1",
                headers={"X-Admin-Token": "terms_test_token"},
            )
            assert st1.status_code == 200
            d1 = st1.json()
            assert d1["terms_required"] is True
            assert d1["terms_accepted_at"] is None

            acc_resp = client.post(
                f"/api/v1/auth/accept-terms?account_id={acc_id}",
                headers={"X-Admin-Token": "terms_test_token"},
                json={"version": "v1"},
            )
            assert acc_resp.status_code == 200
            assert acc_resp.json()["terms_required"] is False
            assert acc_resp.json()["terms_version"] == "v1"

            st2 = client.get(
                f"/api/v1/state?account_id={acc_id}&force=1",
                headers={"X-Admin-Token": "terms_test_token"},
            )
            assert st2.status_code == 200
            assert st2.json()["terms_required"] is False
            assert st2.json()["terms_accepted_at"] is not None
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_status_signature_preserved_without_overwriting_user_text():
    res1 = merge_user_status_with_signature("Фармлю боссов 24/7")
    assert "Фармлю боссов 24/7" in res1
    assert DEFAULT_BOT_SIGNATURE in res1
    assert res1.count(DEFAULT_BOT_SIGNATURE) == 1

    # Не дублирует при повторном прогоне
    res2 = merge_user_status_with_signature(res1)
    assert res2 == res1

    # Пустой текст -> только подпись
    assert merge_user_status_with_signature("") == DEFAULT_BOT_SIGNATURE

    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        from datetime import datetime
        from core.database import get_session

        async with get_session(engine) as session:
            acc = Account(phone="+79990007789", nickname="SigUser", terms_accepted_at=datetime.utcnow(), terms_version="v1")
            session.add(acc)
            await session.flush()
            acc_id = acc.id
            await session.commit()
        from core.status_guard_settings import set_global_status_guard_enabled
        await get_or_create_config(acc_id, engine)
        await set_global_status_guard_enabled(True, engine=engine, sync_all_configs=True)

        player_api = AsyncMock()
        player_api.get_status_message = AsyncMock(return_value="Мой новый статус")
        player_api.update_status_message = AsyncMock(
            side_effect=lambda txt, **kw: {"success": True, "statusMessage": txt}
        )

        worker = StatusGuardWorker(account_id=acc_id, player_api=player_api, db_engine=engine)
        out = await worker.run_cycle()
        assert out["status"] == "ok"
        assert out["enforced"] is True
        assert out["target"].startswith("Мой новый статус | ")
        assert DEFAULT_BOT_SIGNATURE in out["target"]
        assert len(out["target"]) <= 55
        player_api.update_status_message.assert_awaited_once_with(
            out["target"],
            source="status_guard_worker",
            account_id=acc_id,
        )
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_dynamic_resource_and_poker_chips_sync_without_reload(monkeypatch):
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        from core.database import get_session

        async with get_session(engine) as session:
            acc = Account(phone="+79990007790", nickname="ChipsUser")
            session.add(acc)
            await session.flush()
            acc_id = acc.id
            await session.commit()

        chips_box = {"chips": 2, "rubles": 100}

        async def _fake_get_me():
            return {"level": 10, "authority": 500, "biceps": 20, "energy": 50, "maxEnergy": 50, "rubles": chips_box["rubles"]}

        async def _fake_poker_state():
            return {"chips": chips_box["chips"], "level": 3}

        fake_player_api = SimpleNamespace(get_me=_fake_get_me)
        fake_poker_api = SimpleNamespace(get_state=_fake_poker_state)

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "dyn_sync_token")
        monkeypatch.setattr(bot_context, "db_engine", engine)
        monkeypatch.setattr(bot_context, "player_api", fake_player_api)
        monkeypatch.setattr(bot_context, "poker_api", fake_poker_api)
        state_hub.invalidate_slice(acc_id, "state")
        state_hub.invalidate_slice(acc_id, "state_live_sync")

        app = create_app()
        with TestClient(app) as client:
            r1 = client.get(f"/api/v1/state?account_id={acc_id}&force=1", headers={"X-Admin-Token": "dyn_sync_token"})
            assert r1.status_code == 200
            assert r1.json()["game_resources"]["poker_chips"] == 2
            assert r1.json()["snapshot"]["rubles"] == 100

            # Имитируем получение фишек у Менялы или трату в игре
            chips_box["chips"] = 4
            chips_box["rubles"] = 85

            r2 = client.get(f"/api/v1/state?account_id={acc_id}&force=1", headers={"X-Admin-Token": "dyn_sync_token"})
            assert r2.status_code == 200
            assert r2.json()["game_resources"]["poker_chips"] == 4
            assert r2.json()["snapshot"]["rubles"] == 85
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_friends_conversion_reconciles_weekly_top_achievements_and_brigades():
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        from core.database import get_session

        async with get_session(engine) as session:
            acc = Account(phone="+79990007791", nickname="ConvUser")
            session.add(acc)
            await session.flush()
            acc_id = acc.id
            await session.commit()

        now_ts = time.time()
        await record_outreach_history(acc_id, 1001, "TopWeek1", source="weekly_top", damage=50000, status="sent", sent_at=now_ts, engine=engine)
        await record_outreach_history(acc_id, 1002, "TopWeek2", source="weekly_top", damage=40000, status="sent", sent_at=now_ts, engine=engine)
        await record_outreach_history(acc_id, 2001, "Ach1", source="achievements", damage=60000, status="sent", sent_at=now_ts, engine=engine)
        await record_outreach_history(acc_id, 3001, "Brig1", source="brigades", damage=70000, status="sent", sent_at=now_ts, engine=engine)

        # Игроки 1001, 2001, 3001 приняли заявку и появились в друзьях
        res = await reconcile_friend_requests_with_friends(
            account_id=acc_id,
            friend_ids={1001, 2001, 3001},
            damage_by_friend={1001: 55000, 2001: 65000, 3001: 75000},
            now_ts=now_ts + 60,
            engine=engine,
        )
        assert res["accepted"] == 3

        analytics = await get_friends_source_analytics(account_id=acc_id, engine=engine)
        by_src = {row["source"]: row for row in analytics}
        assert by_src["weekly_top"]["sent"] == 2
        assert by_src["weekly_top"]["accepted"] == 1
        assert by_src["weekly_top"]["conversionRate"] == 50.0
        assert by_src["weekly_top"]["avgDamage"] == 55000

        assert by_src["achievements"]["sent"] == 1
        assert by_src["achievements"]["accepted"] == 1
        assert by_src["achievements"]["conversionRate"] == 100.0
        assert by_src["achievements"]["avgDamage"] == 65000

        assert by_src["brigades"]["sent"] == 1
        assert by_src["brigades"]["accepted"] == 1
        assert by_src["brigades"]["conversionRate"] == 100.0
        assert by_src["brigades"]["avgDamage"] == 75000
    finally:
        await dispose_test_pg_engine(engine)


def test_terms_modal_html_css_and_fitting_room_back_beard_geometry():
    index_html = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    cc_css = (ROOT / "web" / "static" / "theme_concrete_copper.css").read_text(encoding="utf-8")
    winter_css = (ROOT / "web" / "static" / "theme_winter.css").read_text(encoding="utf-8")
    routine_js = (ROOT / "web" / "static" / "js" / "profile_routine.js").read_text(encoding="utf-8")
    games_js = (ROOT / "web" / "static" / "js" / "games_ui.js").read_text(encoding="utf-8")

    assert 'id="terms-modal-overlay"' in index_html
    assert 'id="terms-accept-checkbox"' in index_html
    assert 'id="btn-accept-terms"' in index_html
    assert "#terms-modal-overlay" in cc_css
    assert ".terms-modal-card" in winter_css
    assert "obwak:state-updated" in routine_js
    assert "obwak:state-updated" in games_js
    assert "syncAllVisibleCounters" in routine_js

    # Проверяем исправление заднего вида в fitting_room.js через Node
    fitting_js = (ROOT / "web" / "static" / "js" / "fitting_room.js").read_text(encoding="utf-8")
    assert "buildBackBeardLayer" in fitting_js

    import re
    norm_fitting = fitting_js.replace("\r\n", "\n")
    m_cfg = re.search(r"const FITTING_CONFIG = \{[\s\S]*?\n\};", norm_fitting)
    m_fn = re.search(r"function buildBackBeardLayer\(beardImg\) \{[\s\S]*?\n\}", norm_fitting)
    assert m_cfg and m_fn
    js_code = (
        m_cfg.group(0)
        + "\n"
        + m_fn.group(0)
        + "\nconsole.log(JSON.stringify({ trimmed: buildBackBeardLayer({ naturalWidth: 192, naturalHeight: 168 }), full2x: buildBackBeardLayer({ naturalWidth: 880, naturalHeight: 1232 }) }));"
    )
    proc = subprocess.run(["node"], input=js_code, capture_output=True, text=True, check=True)
    parsed = json.loads(proc.stdout.strip())
    trimmed = parsed["trimmed"]
    assert trimmed["origin"] == [0.5, 0]
    assert trimmed["y"] < -400
    assert trimmed["scale"] < 1.0

    full2x = parsed["full2x"]
    assert full2x["origin"] == [1, 1]
    assert full2x["y"] == 0
    assert abs(full2x["resolution"]["density"] - (880 / 410)) < 0.01
