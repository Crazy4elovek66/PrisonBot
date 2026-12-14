from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest


ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.asyncio
async def test_get_talents_publishes_to_requested_account_not_hardcoded_one(monkeypatch):
    from core.state_hub import LiveStateHub
    from web.routers import profile as profile_router

    hub = LiveStateHub()
    hub.merge_talents_state(
        1,
        {
            "spentPoints": 75,
            "unspentPoints": 62,
            "totalPoints": 137,
            "currentDamage": 75,
            "requiredDamage": 1030,
        },
    )

    monkeypatch.setattr("web.routers.profile._get_hub", lambda _acc_id=1: hub)
    monkeypatch.setattr("web.routers.profile._hub_source_tag", lambda acc_id=1: f"test:{acc_id}")

    fake_player_api = MagicMock()
    fake_player_api.get_talents_status = AsyncMock(
        return_value={
            "state": {
                "spentPoints": 253,
                "unspentPoints": 48,
                "currentDamage": 253,
                "requiredDamage": 520,
                "talentLevels": {"1": 10},
            },
            "requiredDamage": 520,
            "biceps": 100,
            "config": [{"id": 1, "level": 10}],
        }
    )
    fake_runtime = MagicMock(player_api=fake_player_api)
    monkeypatch.setattr("web.routers.profile.get_runtime", lambda _acc_id=1: fake_runtime)

    res = await profile_router.get_talents(account_id=2)
    assert res["success"] is True
    assert res["state"]["unspentPoints"] == 48

    snap1 = hub.get_slice(1, "talents").data
    snap2 = hub.get_slice(2, "talents").data
    assert snap1["currentDamage"] == 75
    assert snap1["requiredDamage"] == 1030
    assert snap1["unspentPoints"] == 62
    assert snap2["currentDamage"] == 253
    assert snap2["requiredDamage"] == 520
    assert snap2["unspentPoints"] == 48


def test_boss_watcher_publishes_live_hp_to_own_account_only():
    from core.state_hub import LiveStateHub
    from workers.boss_worker import BossWorker

    hub = LiveStateHub()
    hub.update_slice(
        2,
        "boss",
        {"success": True, "state": "fighting", "session": {"bossId": 10, "currentHp": 999, "maxHp": 1000}},
    )

    w = BossWorker.__new__(BossWorker)
    w.account_id = 1
    w.account_name = "Acc1"
    w.state_hub = hub

    battle = {"currentHp": 120000, "maxHp": 30000000, "personalDamage": 5500, "endsAt": "2026-12-14T20:00:00Z"}
    w._publish_boss_hp_to_hub("fighting", battle)

    snap1 = hub.get_slice(1, "boss").data
    snap2 = hub.get_slice(2, "boss").data
    assert snap1["session"]["currentHp"] == 120000
    assert snap1["session"]["personalDamage"] == 5500
    assert snap2["session"]["currentHp"] == 999


@pytest.mark.asyncio
async def test_gastroler_live_availability_clears_stale_catalog_lock_and_cooldown(monkeypatch):
    from client.api.boss import BossAPI

    client = BossAPI.__new__(BossAPI)
    client.account_id = 1

    static_gastroler = {
        "id": 19,
        "name": "Гастролёр",
        "isArrival": True,
        "isLocked": True,
        "unlockReason": "Откроется во время налета Гастролёра",
        "cooldownSeconds": 86400,
        "requiredKeysCount": 0,
        "modes": {"pacansky": {"hp": 1000000}},
    }

    async def fake_get_boss_list(category_id=1):
        if category_id == 1:
            return {
                "bosses": [
                    {
                        "id": 19,
                        "name": "Гастролёр",
                        "access": {"available": True},
                    }
                ]
            }
        return {"bosses": []}

    client.get_boss_list = fake_get_boss_list
    monkeypatch.setattr("client.api.boss._load_bosses_catalog", lambda: [deepcopy(static_gastroler)])

    bosses = await client.get_all_bosses()
    assert len(bosses) == 1
    b19 = bosses[0]
    assert b19["isLocked"] is False
    assert b19["cooldownSeconds"] == 0
    assert b19["unlockReason"] is None

    evaluated_open = BossAPI.evaluate_bosses_availability(
        bosses,
        bootstrap={},
        arrivals_data={"active": True, "bossId": 19},
    )
    assert evaluated_open[0]["isLocked"] is False
    assert evaluated_open[0]["canAttack"] is True

    # Closed when live API says access.available = False
    b19_closed = deepcopy(b19)
    b19_closed["access"] = {"available": False, "reason": "Налет завершен"}
    b19_closed["isLocked"] = True
    evaluated_closed = BossAPI.evaluate_bosses_availability([b19_closed], bootstrap={})
    assert evaluated_closed[0]["isLocked"] is True
    assert evaluated_closed[0]["canAttack"] is False


def test_enrich_boss_mode_rewards_sets_hirurg_preview_urls_and_parts():
    from web.routers.bosses import _enrich_boss_mode_rewards

    cat_path = ROOT / "storage" / "bosses_catalog.json"
    catalog = json.loads(cat_path.read_text(encoding="utf-8"))
    b8 = deepcopy(next(b for b in catalog if b.get("id") == 8))

    # Simulate missing top-level previewUrl on clothing_set and camera
    for m_data in (b8.get("modes") or {}).values():
        for it in m_data.get("items") or []:
            if it.get("kind") in ("clothing_set", "camera"):
                it.pop("previewUrl", None)

    _enrich_boss_mode_rewards(
        b8,
        owned_cameras_set=set(),
        owned_clothing_set=set(),
        owned_tattoos_set=set(),
    )

    pac_items = b8["modes"]["pacansky"]["items"]
    opasny = next(it for it in pac_items if it.get("id") == 66)
    assert opasny["previewUrl"]
    assert len(opasny["previewParts"]) == 3
    assert all(p.get("zone") and p.get("imageUrl") for p in opasny["previewParts"])

    cam8 = next(it for it in pac_items if it.get("kind") == "camera")
    assert cam8["previewUrl"]

    stashed = [it for it in pac_items if it.get("kind") == "stashed_gear"]
    assert len(stashed) >= 1
    assert all(it.get("previewUrl") == "/static/assets/icons/stashed_gear.webp" for it in stashed)


def test_frontend_guards_for_fitting_room_icons_and_sse():
    fitting_js = (ROOT / "web" / "static" / "js" / "fitting_room.js").read_text(encoding="utf-8")
    assert "resolveAppAssetUrl(clean)" in fitting_js
    assert "setTimeout(() => finish(null), 8000)" in fitting_js
    assert "new Promise((res) => setTimeout(() => res(null), ms))" in fitting_js
    assert "if (myToken === fittingRenderToken && overlay) overlay.style.display = \"none\";" in fitting_js
    assert ".finally(() => {" in fitting_js

    boss_menu_js = (ROOT / "web" / "static" / "js" / "boss_menu_presets.js").read_text(encoding="utf-8")
    assert "this.naturalWidth<=1&&this.naturalHeight<=1&&this.dataset.fb" in boss_menu_js

    live_sse_js = (ROOT / "web" / "static" / "js" / "live_sse.js").read_text(encoding="utf-8")
    assert "Number(payload.account_id) !== Number(currentAccountId)" in live_sse_js
    assert "_triggerReturnSync" in live_sse_js

    profile_js = (ROOT / "web" / "static" / "js" / "profile_routine.js").read_text(encoding="utf-8")
    assert "_talentsReqSeq" in profile_js
