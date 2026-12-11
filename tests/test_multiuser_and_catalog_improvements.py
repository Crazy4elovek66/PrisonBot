import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from bot.handlers import bot_context
from client.api.boss import BossAPI
from core.catalog_sync import CatalogSyncService, parse_itheprison_posts_html
from core.config import settings
from core.database import init_db
from core.models import Account
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from web.app import app


@pytest.mark.asyncio
async def test_boss_api_normalizes_new_boss_modes_and_rewards():
    """Новый босс из game_api без локальной записи получает корректные battleModes и globalReward."""
    fake_http = MagicMock()
    yava_raw = {
        "id": 999,
        "name": "Ява",
        "baseHp": 100000,
        "battleModes": {
            "pacansky": {"hp": 100000, "rewards": [{"type": "cigarettes", "amount": 50}]},
            "blotnoy": {"hp": 250000, "rewards": [{"type": "authority", "amount": 120}]},
            "avtoritetny": {"hp": 500000, "rewards": [{"type": "rubles", "amount": 15}]},
            "odin": {"hp": 150000, "isSolo": True},
        },
        "globalReward": {
            "keys": 2,
            "authority": 300,
            "currencies": [{"type": "cigarettes", "amount": 100}],
        },
        "soloSetReward": {"tattooId": 77},
    }

    api = BossAPI(fake_http)
    api.get_boss_list = AsyncMock(
        side_effect=lambda category_id: {"bosses": [yava_raw]} if category_id == 4 else {"bosses": []}
    )
    bosses = await api.get_all_bosses()
    yava = next((b for b in bosses if int(b["id"]) == 999), None)
    assert yava is not None
    assert set(["pacansky", "blotnoy", "avtoritetny", "odin"]).issubset(set(yava["modes"].keys()))
    assert yava["modes"]["blotnoy"]["hp"] == 250000
    assert yava["modes"]["blotnoy"]["rewards"][0]["type"] == "authority"
    assert yava["modes"]["odin"]["items"][0]["id"] == 77
    assert any(c.get("currency") == "cigarettes" and c.get("amount") == 50 for c in yava["modes"]["pacansky"]["currencies"])
    assert any(c.get("currency") == "cigarettes" and c.get("amount") == 100 for c in yava["modes"]["odin"]["currencies"])


@pytest.mark.asyncio
async def test_boss_api_new_boss_fallback_modes_when_game_api_omits_modes():
    """Если game_api вернул нового босса без battleModes, восстанавливаются все 4 стандартных режима."""
    fake_http = MagicMock()
    koschey_raw = {
        "id": 998,
        "name": "Кощей",
        "hp": 10000,
    }

    api = BossAPI(fake_http)
    api.get_boss_list = AsyncMock(
        side_effect=lambda category_id: {"bosses": [koschey_raw]} if category_id == 4 else {"bosses": []}
    )
    bosses = await api.get_all_bosses()
    koschey = next((b for b in bosses if int(b["id"]) == 998), None)
    assert koschey is not None
    assert set(["pacansky", "blotnoy", "avtoritetny", "odin"]).issubset(set(koschey["modes"].keys()))


def test_parse_itheprison_posts_html_extracts_bosses_and_text():
    sample_html = """
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="itheprison/1234">
        <div class="tgme_widget_message_text">Обновление! Добавлены новые боссы Ява, Беня и Кощей. Блатной 250к HP.</div>
        <time datetime="2026-12-01T12:00:00+00:00"></time>
      </div>
    </div>
    """
    posts = parse_itheprison_posts_html(sample_html)
    assert len(posts) == 1
    assert posts[0]["has_boss_mention"] is True
    assert "Ява" in posts[0]["text"]
    assert any(m["mode"].lower().startswith("блатн") for m in posts[0]["hp_mentions"])


@pytest.mark.asyncio
async def test_catalog_sync_service_sync_bosses_and_rewards(tmp_path, monkeypatch):
    boss_catalog_path = tmp_path / "bosses_catalog.json"
    boss_catalog_path.write_text("[]", encoding="utf-8")

    benya_raw = {
        "id": 997,
        "name": "Беня",
        "baseHp": 200000,
        "battleModes": {
            "pacansky": {"hp": 200000},
            "blotnoy": {"hp": 400000},
            "avtoritetny": {"hp": 800000},
            "odin": {"hp": 250000},
        },
    }
    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json = MagicMock(return_value={"bosses": [benya_raw]})
    fake_http = MagicMock()
    fake_http.get = AsyncMock(return_value=fake_resp)

    svc = CatalogSyncService(cache_path=tmp_path / "cosmetics.json")
    monkeypatch.setattr(svc, "sync_catalog", AsyncMock(return_value={"status": "ok"}))
    monkeypatch.setattr(
        "core.catalog_sync.fetch_itheprison_patchnotes",
        AsyncMock(return_value=[{"text": "Беня добавлен", "has_boss_mention": True, "hp_mentions": []}]),
    )

    res = await svc.sync_bosses_and_rewards(
        http_client=fake_http,
        bosses_catalog_path=boss_catalog_path,
    )
    assert res["success"] is True
    assert res["bosses_added"] >= 1
    assert res["news_posts_parsed"] == 1
    saved = json.loads(boss_catalog_path.read_text(encoding="utf-8"))
    assert any(int(b["id"]) == 997 for b in saved)


@pytest.mark.asyncio
async def test_admin_catalog_sync_endpoints_and_events_card_layout(monkeypatch):
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with engine.begin() as conn:
        from sqlalchemy import text
        await conn.execute(text("DELETE FROM accounts"))
    async with engine.connect() as conn:
        pass

    from core.database import get_session
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000099", nickname="catalog_admin"))

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "secret_catalog_token")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine

    mock_sync = AsyncMock(
        return_value={
            "status": "ok",
            "total_bosses": 55,
            "bosses_added": 2,
            "bosses_updated": 1,
            "modes_updated": 4,
            "news_posts_count": 5,
            "sources": ["game_api", "itheprison"],
        }
    )
    monkeypatch.setattr("core.catalog_sync.CatalogSyncService.sync_bosses_and_rewards", mock_sync)

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login_resp = await client.post("/api/v1/admin/auth/login", json={"token": "secret_catalog_token"})
            assert login_resp.status_code == 200

            st_resp = await client.get("/api/v1/admin/catalog/status")
            assert st_resp.status_code == 200
            assert st_resp.json()["success"] is True

            sync_resp = await client.post("/api/v1/admin/catalog/sync")
            assert sync_resp.status_code == 200
            body = sync_resp.json()
            assert body["success"] is True
            assert body["bosses_added"] == 2
            assert body["news_posts_count"] == 5
    finally:
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)

    # Проверяем перенос #admin-events-card в tab-modules и наличие контролов автообновления
    html = Path("web/static/admin/index.html").read_text(encoding="utf-8")
    modules_match = re.search(r'<section id="tab-modules"[\s\S]*?</section>', html)
    users_match = re.search(r'<section id="tab-users"[\s\S]*?</section>', html)
    assert modules_match is not None
    assert users_match is not None
    assert 'id="admin-events-card"' in modules_match.group(0)
    assert 'id="admin-catalog-sync-card"' in modules_match.group(0)
    assert 'id="admin-events-card"' not in users_match.group(0)
    assert 'id="btn-admin-autorefresh-toggle"' in html
    assert 'id="btn-catalog-sync"' in html


@pytest.mark.asyncio
async def test_admin_catalog_sync_real_pipeline_no_typeerror_and_isolation(tmp_path, monkeypatch):
    """Интеграционный тест POST /api/v1/admin/catalog/sync без мока sync_catalog."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with engine.begin() as conn:
        from sqlalchemy import text
        await conn.execute(text("DELETE FROM accounts"))
    from core.database import get_session
    async with get_session(engine) as session:
        session.add(Account(id=1, phone="+79990000100", nickname="real_sync_admin"))

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "real_sync_token")
    orig_engine = bot_context.db_engine
    bot_context.db_engine = engine

    boss_catalog_path = tmp_path / "bosses_catalog.json"
    boss_catalog_path.write_text("[]", encoding="utf-8")
    cosmetics_path = tmp_path / "cosmetics.json"

    yava_raw = {
        "id": 999,
        "name": "Ява",
        "baseHp": 100000,
        "battleModes": {
            "pacansky": {"hp": 100000, "rewards": [{"type": "cigarettes", "amount": 50}]},
            "blotnoy": {"hp": 250000, "rewards": [{"type": "authority", "amount": 120}]},
            "avtoritetny": {"hp": 500000, "rewards": [{"type": "rubles", "amount": 15}]},
            "odin": {"hp": 150000, "isSolo": True},
        },
        "globalReward": {
            "keys": 2,
            "authority": 300,
            "currencies": [{"type": "cigarettes", "amount": 100}],
        },
        "soloSetReward": {"tattooId": 77},
    }

    async def fake_http_get(path: str, **kwargs):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        if "/api/boss/list" in path:
            if "categoryId=4" in path:
                resp.json = MagicMock(return_value={"bosses": [yava_raw]})
            else:
                resp.json = MagicMock(return_value={"bosses": []})
        elif "/api/tattoo/by-zone" in path:
            resp.json = MagicMock(return_value={"tattoos": [{"id": 1001, "name": "Тестовая наколка"}]})
        elif "/api/clothing/by-zone" in path:
            resp.json = MagicMock(return_value={"clothing": []})
        elif "/api/camera/all" in path:
            resp.json = MagicMock(return_value={"cameras": []})
        else:
            resp.json = MagicMock(return_value={})
        return resp

    fake_http = MagicMock()
    fake_http.get = AsyncMock(side_effect=fake_http_get)

    svc = CatalogSyncService(cache_path=cosmetics_path)
    from core.runtime_registry import AccountRuntime, runtime_registry
    with runtime_registry._lock:
        saved_runtimes = dict(runtime_registry._runtimes)
        saved_default = runtime_registry._default_account_id
    rt = AccountRuntime(account_id=1)
    rt.http_client = fake_http
    runtime_registry.register(1, rt, make_default=True)
    orig_sync_bosses = svc.sync_bosses_and_rewards

    async def _wrapped_sync(**kwargs):
        kwargs.setdefault("bosses_catalog_path", boss_catalog_path)
        return await orig_sync_bosses(**kwargs)

    monkeypatch.setattr(svc, "sync_bosses_and_rewards", _wrapped_sync)
    monkeypatch.setattr("core.catalog_sync.get_catalog_sync_service", lambda: svc)
    monkeypatch.setattr(
        "core.catalog_sync.fetch_itheprison_patchnotes",
        AsyncMock(side_effect=RuntimeError("t.me timeout")),
    )

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login_resp = await client.post("/api/v1/admin/auth/login", json={"token": "real_sync_token"})
            assert login_resp.status_code == 200

            sync_resp = await client.post("/api/v1/admin/catalog/sync")
            assert sync_resp.status_code == 200
            body = sync_resp.json()
            assert body["success"] is True
            assert body["bosses_added"] >= 1
            assert any("itheprison" in w for w in body.get("warnings", []))
            assert body["added_tattoos"] >= 1

        saved_bosses = json.loads(boss_catalog_path.read_text(encoding="utf-8"))
        yava = next((b for b in saved_bosses if int(b["id"]) == 999), None)
        assert yava is not None
        assert set(["pacansky", "blotnoy", "avtoritetny", "odin"]).issubset(set(yava["modes"].keys()))
        assert cosmetics_path.exists()
    finally:
        with runtime_registry._lock:
            runtime_registry._runtimes.clear()
            runtime_registry._runtimes.update(saved_runtimes)
            runtime_registry._default_account_id = saved_default
        bot_context.db_engine = orig_engine
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_catalog_sync_resolves_client_from_runtime_registry_and_honest_no_client(tmp_path, monkeypatch):
    """Проверка резолва http_client из runtime_registry и честного статуса no_client без активных клиентов."""
    from core.runtime_registry import AccountRuntime, runtime_registry

    boss_catalog_path = tmp_path / "bosses_catalog.json"
    boss_catalog_path.write_text("[]", encoding="utf-8")
    cosmetics_path = tmp_path / "cosmetics.json"

    async def fake_get(path: str, **kwargs):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        if "/api/tattoo/by-zone" in path:
            resp.json = MagicMock(return_value={"tattoos": [{"id": 5001, "name": "Тест"}]})
        elif "/api/clothing/by-zone" in path:
            resp.json = MagicMock(return_value={"clothing": []})
        elif "/api/camera/all" in path:
            resp.json = MagicMock(return_value={"cameras": []})
        else:
            resp.json = MagicMock(return_value={"bosses": []})
        return resp

    fake_http = MagicMock()
    fake_http.is_closed = False
    fake_http.get = AsyncMock(side_effect=fake_get)

    svc = CatalogSyncService(cache_path=cosmetics_path)
    monkeypatch.setattr("core.catalog_sync.fetch_itheprison_patchnotes", AsyncMock(return_value=[{"text": "Пост", "links": [], "hp_mentions": []}]))

    # 1) Без клиентов -> честный no_client
    with runtime_registry._lock:
        saved_runtimes = dict(runtime_registry._runtimes)
        saved_default = runtime_registry._default_account_id
        runtime_registry._runtimes.clear()
    monkeypatch.setattr("core.runtime_registry.get_lifecycle_manager", lambda: None)
    try:
        no_cli_res = await svc.sync_bosses_and_rewards(lifecycle_manager=None, bosses_catalog_path=boss_catalog_path)
        assert no_cli_res["status"] == "no_client"
        assert no_cli_res["client_found"] is False
        assert len(no_cli_res["warnings"]) >= 1

        # 2) Аккаунт в runtime_registry с живым http_client при lifecycle_manager=None -> status == "ok"
        rt = AccountRuntime(account_id=1)
        rt.http_client = fake_http
        runtime_registry.register(1, rt, make_default=True)
        ok_res = await svc.sync_bosses_and_rewards(lifecycle_manager=None, bosses_catalog_path=boss_catalog_path)
        assert ok_res["status"] == "ok"
        assert ok_res["client_found"] is True
        assert ok_res["account_id_used"] == 1
    finally:
        with runtime_registry._lock:
            runtime_registry._runtimes.clear()
            runtime_registry._runtimes.update(saved_runtimes)
            runtime_registry._default_account_id = saved_default


@pytest.mark.asyncio
async def test_yava_benya_koschey_in_catalog_and_get_all_bosses():
    """Ява, Беня и Кощей присутствуют в каталоге и возвращаются get_all_bosses() со всеми 4 режимами и наградами."""
    from core.catalog_cache import clear_catalog_cache
    clear_catalog_cache()

    fake_http = MagicMock()
    api = BossAPI(fake_http)
    api.get_boss_list = AsyncMock(return_value={"bosses": []})

    bosses = await api.get_all_bosses()
    by_name = {b["name"]: b for b in bosses}

    expected = {
        "Ява": (6_000_000_000, 18_000_000_000, 36_000_000_000, 9_000_000_000, "Полтос", 3),
        "Беня": (9_000_000_000, 27_000_000_000, 54_000_000_000, 13_500_000_000, "Ява", 2),
        "Кощей": (12_000_000_000, 36_000_000_000, 72_000_000_000, 18_000_000_000, "Беня", 3),
    }
    for name, (hp_p, hp_b, hp_a, hp_o, key_boss, key_cnt) in expected.items():
        b = by_name.get(name)
        assert b is not None, f"Босс {name} отсутствует в get_all_bosses()"
        assert b["requiredKeyBossName"] == key_boss
        assert b["requiredKeysCount"] == key_cnt
        modes = b["modes"]
        assert set(["pacansky", "blotnoy", "avtoritetny", "odin"]).issubset(set(modes.keys()))
        assert modes["pacansky"]["hp"] == hp_p
        assert modes["blotnoy"]["hp"] == hp_b
        assert modes["avtoritetny"]["hp"] == hp_a
        assert modes["odin"]["hp"] == hp_o
        assert len(modes["pacansky"].get("items") or []) >= 1
        assert len(modes["blotnoy"].get("items") or []) >= 1
        assert len(modes["avtoritetny"].get("items") or []) >= 1


def test_parse_itheprison_links_and_apply_patchnotes_to_bosses():
    from core.catalog_sync import apply_patchnotes_to_bosses

    html = """
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message_text">
        Ява: Пацанский 6 млрд, Блатной 18 млрд, Авторитетный 36 млрд, В одного 9 млрд.
        Подробности: <a href="https://telegra.ph/Update-12-01">https://telegra.ph/Update-12-01</a>
      </div>
    </div>
    """
    posts = parse_itheprison_posts_html(html)
    assert len(posts) == 1
    assert "https://telegra.ph/Update-12-01" in posts[0]["links"]
    assert any(m["hp"] == 18_000_000_000 for m in posts[0]["hp_mentions"])

    by_id = {60: {"id": 60, "name": "Ява", "modes": {}}}
    enriched = apply_patchnotes_to_bosses(by_id, posts)
    assert enriched >= 1
    assert by_id[60]["modes"]["blotnoy"]["hp"] == 18_000_000_000


