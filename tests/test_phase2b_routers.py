from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from core.config import settings
from core.database import get_engine, init_db
from core.runtime_registry import AccountRuntime, runtime_registry
from core.version import _file_domain
import web.deps as web_deps
import web.routes as web_routes
from web.app import create_app
from web.routers import assets as assets_router_mod
from web.routers import bosses as bosses_router_mod
from web.routers import profile as profile_router_mod
from web.routers import social as social_router_mod
from web.routers import system as system_router_mod
from web.routers import wardrobe as wardrobe_router_mod
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def _collect_api_v1_routes(router_obj, prefix: str = ""):
    out = []
    for r in getattr(router_obj, "routes", []):
        if hasattr(r, "original_router"):
            sub_prefix = getattr(r.original_router, "prefix", "") or ""
            out.extend(_collect_api_v1_routes(r.original_router, prefix + sub_prefix))
        elif hasattr(r, "methods"):
            p = getattr(r, "path", "")
            full = p if p.startswith(prefix) else prefix + p
            for m in sorted(getattr(r, "methods", None) or []):
                out.append((m, full))
    return out


def test_routes_completeness_uniqueness_and_auth_policy(monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_phase2b_token")
    monkeypatch.setattr(settings, "DEBUG", False)

    all_routes = _collect_api_v1_routes(web_routes.api_router, web_routes.api_router.prefix) + _collect_api_v1_routes(
        web_routes.public_router, web_routes.public_router.prefix
    )
    assert len(all_routes) >= 103
    assert len(all_routes) == len(set(all_routes)), "Duplicate (method, path) detected"

    route_set = set(all_routes)
    required_routes = [
        ("GET", "/api/v1/assets/proxy"),
        ("GET", "/api/v1/ping"),
        ("GET", "/api/v1/state"),
        ("GET", "/api/v1/config"),
        ("PATCH", "/api/v1/config"),
        ("GET", "/api/v1/notifications"),
        ("GET", "/api/v1/live/profile"),
        ("GET", "/api/v1/live/boss"),
        ("GET", "/api/v1/live/prisons"),
        ("GET", "/api/v1/wardrobe/overview"),
        ("GET", "/api/v1/poker/state"),
        ("GET", "/api/v1/raids/players"),
        ("GET", "/api/v1/friends/summary"),
        ("GET", "/api/v1/live/stream"),
        ("GET", "/api/v1/news/media/{media_id}"),
    ]
    for item in required_routes:
        assert item in route_set, f"Missing route {item}"

    app = create_app()
    with TestClient(app) as client:
        # Protected route rejects unauthenticated requests
        assert client.get("/api/v1/state").status_code == 401
        assert client.get("/api/v1/live/stream?once=true").status_code == 401
        # Public asset proxy does not require admin token
        r_pub = client.get("/api/v1/assets/proxy?path=assets/icons/PlayerSpriteBack.png")
        assert r_pub.status_code == 200


def test_routes_facade_size_and_symbol_identity():
    facade_lines = Path(web_routes.__file__).read_text(encoding="utf-8").splitlines()
    assert len(facade_lines) < 250

    deps_symbols = [
        "bot_context",
        "_flight_cache",
        "invalidate_subcaches",
        "_get_hub",
    ]
    for name in deps_symbols:
        assert getattr(web_routes, name) is getattr(web_deps, name)

    module_symbols = [
        (assets_router_mod, [
            "proxy_game_asset",
            "serve_direct_cached_asset",
            "close_asset_client",
            "ASSET_CACHE_DIR",
            "_ASSET_LRU_CACHE",
            "_ASSET_NEGATIVE_CACHE",
            "asset_proxy_rate_limiter",
        ]),
        (system_router_mod, ["refresh_hub_slice"]),
        (bosses_router_mod, ["_enrich_boss_mode_rewards", "get_live_boss"]),
        (profile_router_mod, ["_build_character_layers"]),
        (wardrobe_router_mod, ["_build_wardrobe_sets", "parse_set_description"]),
        (social_router_mod, ["get_friends_stats", "get_friends_summary"]),
    ]
    for mod, names in module_symbols:
        for name in names:
            assert getattr(web_routes, name) is getattr(mod, name), f"Identity mismatch for {name}"


@pytest.mark.asyncio
async def test_multi_account_isolation_via_get_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "strong_phase2b_token")
    monkeypatch.setattr(settings, "DEBUG", False)

    db2 = tmp_path / "acc2.db"
    eng2 = await create_test_pg_engine()
    await init_db(eng2)

    p_api2 = AsyncMock()
    p_api2.init_player = AsyncMock(return_value={
        "userId": 2002,
        "nickname": "AccTwoHero",
        "level": 77,
        "energy": 55,
        "maxEnergy": 100,
        "currencies": {"cigarettes": 123, "sugar": 45, "rubles": 6, "paper": 78, "soap": 9, "stew": 2},
        "tattooZones": {},
        "clothingZones": {},
        "clothingFrontIds": {},
        "face": {},
        "beardPhase": 0,
        "roomCameraUrl": "",
    })
    p_api2.get_wardrobe_inventory = AsyncMock(return_value={"ownedTattoos": [], "ownedClothing": [], "ownedCameras": [1]})
    p_api2.get_cameras = AsyncMock(return_value={"cameras": [{"id": 1, "name": "Базовая", "imageUrl": ""}]})
    p_api2.get_tattoos_catalog = AsyncMock(return_value=[])
    p_api2.get_clothing_catalog = AsyncMock(return_value=[])
    p_api2.get_businesses = AsyncMock(return_value=[])

    b_api2 = AsyncMock()
    b_api2.get_all_bosses = AsyncMock(return_value=[{"id": 99, "name": "BossTwo"}])
    b_api2.get_bootstrap = AsyncMock(return_value={"playerStats": {"keys": {"1": 3}}})

    pr_api2 = AsyncMock()
    pr_api2.get_all_prisons = AsyncMock(return_value=[])

    rt2 = AccountRuntime(account_id=2, db_engine=eng2)
    rt2.player_api = p_api2
    rt2.boss_api = b_api2
    rt2.prison_api = pr_api2
    runtime_registry.register(2, rt2)

    prev_acc1_player = web_deps._last_live_player_data.get(1)
    try:
        web_deps._flight_cache.invalidate("profile", "wardrobe_overview")
        prof2 = await profile_router_mod.get_live_profile(account_id=2, force=True)
        assert prof2["success"] is True
        assert prof2["profile"]["nickname"] == "AccTwoHero"
        assert web_deps._last_live_player_data.get(2, {}).get("nickname") == "AccTwoHero"
        assert web_deps._last_live_player_data.get(1) is prev_acc1_player

        ward2 = await wardrobe_router_mod.get_wardrobe_overview(account_id=2)
        assert ward2["success"] is True
        assert any(k.startswith("wardrobe_overview:2") for k in web_deps._flight_cache._cache.keys())

        cat2 = await profile_router_mod.get_catalogs(account_id=2)
        assert cat2["success"] is True
        assert cat2["bosses"][0]["name"] == "BossTwo"
    finally:
        web_deps._last_live_player_data.pop(2, None)
        web_deps._last_live_biz_data.pop(2, None)
        web_deps._flight_cache.invalidate("wardrobe_overview:2", "profile:2", "catalogs:2")
        runtime_registry.unregister(2)
        await eng2.dispose()


def test_version_file_domain_recognizes_web_deps_and_routers():
    assert _file_domain("web/deps.py") == "web_backend"
    assert _file_domain("web/routers/bosses.py") == "web_backend"
    assert _file_domain("web/routes.py") == "web_backend"
