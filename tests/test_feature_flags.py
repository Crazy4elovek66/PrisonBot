import logging
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI

from core.config import settings
from core.database import init_db
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine
from core.feature_flags import (
    DEFAULT_BETA_TESTERS,
    FEATURE_REGISTRY,
    STAGE_BETA,
    STAGE_OFF,
    STAGE_PUBLIC,
    get_user_feature_snapshot,
    invalidate_feature_flags_cache,
    is_beta_tester,
    is_feature_enabled,
    load_feature_flags_config,
    normalize_tester_identifier,
    set_beta_testers,
    set_feature_override,
    should_run_feature_for_account,
)
from web.app import app
from web.auth import AuthPrincipal, verify_admin
from web.deps import require_feature


@pytest.fixture(autouse=True)
def _reset_ff_cache():
    invalidate_feature_flags_cache()
    yield
    invalidate_feature_flags_cache()


def test_default_beta_testers_and_normalization():
    assert normalize_tester_identifier("  @Wick_Mode ") == "wick_mode"
    assert normalize_tester_identifier("123456789") == "123456789"
    assert "crazy4elovek" in DEFAULT_BETA_TESTERS
    assert "wick_mode" in DEFAULT_BETA_TESTERS

    assert is_beta_tester(tg_username="crazy4elovek") is True
    assert is_beta_tester(tg_username="@WICK_MODE") is True
    assert is_beta_tester(tg_username="some_regular_player", tg_id=999999) is False


@pytest.mark.asyncio
async def test_stage_matrix_off_beta_public():
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await load_feature_flags_config(engine=eng, force=True)

        # beta_sandbox_badge defaults to stage="beta"
        assert is_feature_enabled("beta_sandbox_badge", tg_username="crazy4elovek") is True
        assert is_feature_enabled("beta_sandbox_badge", tg_username="@wick_mode") is True
        assert is_feature_enabled("beta_sandbox_badge", tg_username="ordinary_user") is False

        # Numeric tg_id tester
        await set_beta_testers(["crazy4elovek", "wick_mode", "555777"], engine=eng)
        assert is_beta_tester(tg_id=555777) is True
        assert is_feature_enabled("beta_sandbox_badge", tg_id=555777) is True

        # Override -> off: disabled for everyone including testers
        await set_feature_override("beta_sandbox_badge", STAGE_OFF, engine=eng)
        assert is_feature_enabled("beta_sandbox_badge", tg_username="crazy4elovek") is False
        assert is_feature_enabled("beta_sandbox_badge", tg_id=555777) is False

        # Override -> public: enabled for everyone including non-testers
        await set_feature_override("beta_sandbox_badge", STAGE_PUBLIC, engine=eng)
        assert is_feature_enabled("beta_sandbox_badge", tg_username="ordinary_user") is True
        assert is_feature_enabled("beta_sandbox_badge", tg_username="crazy4elovek") is True

        # Override -> beta again, check account helper
        await set_feature_override("beta_sandbox_badge", STAGE_BETA, engine=eng)
        acc_tester = SimpleNamespace(owner_username="@wick_mode", owner_tg_id=101)
        acc_regular = SimpleNamespace(owner_username="normie", owner_tg_id=202)
        assert should_run_feature_for_account("beta_sandbox_badge", acc_tester) is True
        assert should_run_feature_for_account("beta_sandbox_badge", acc_regular) is False

        snap = get_user_feature_snapshot(tg_username="@wick_mode", tg_id=101)
        assert snap["is_beta_tester"] is True
        assert snap["features"]["beta_sandbox_badge"] is True
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_require_feature_returns_quiet_404_when_disabled(monkeypatch, caplog):
    mini = FastAPI()

    @mini.get("/beta-only", dependencies=[Depends(require_feature("beta_sandbox_badge"))])
    async def beta_only():
        return {"ok": True}

    current_user = {"username": "ordinary_user", "tg_id": 777}
    monkeypatch.setattr(
        "web.deps.resolve_request_user_identity",
        lambda req: (current_user["username"], current_user["tg_id"]),
    )

    transport = httpx.ASGITransport(app=mini)
    with caplog.at_level(logging.ERROR):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_denied = await client.get("/beta-only")
            assert r_denied.status_code == 404

            current_user["username"] = "@wick_mode"
            r_allowed = await client.get("/beta-only")
            assert r_allowed.status_code == 200
            assert r_allowed.json() == {"ok": True}

    assert not [rec for rec in caplog.records if rec.levelno >= logging.ERROR]


@pytest.mark.asyncio
async def test_admin_feature_flags_crud_and_non_admin_isolation(monkeypatch):
    eng = await create_test_pg_engine()
    try:
        await init_db(eng)

        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "ff_admin_token")
        monkeypatch.setattr("web.admin_routes._get_engine", lambda: eng)
        monkeypatch.setattr("web.admin_routes.log_admin_action", lambda *a, **kw: _noop_async())

        # @wick_mode is a beta tester, NOT an admin -> must receive 403 on admin endpoints!
        non_admin_principal = AuthPrincipal(
            actor_type="tg_user",
            is_superadmin=False,
            tg_id=222333,
            tg_username="wick_mode",
            account_id=2,
            account_status="active",
            role="user",
            tier="free",
        )

        async def _non_admin_principal(*a, **kw):
            return non_admin_principal

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            monkeypatch.setattr("web.auth.resolve_auth_principal", _non_admin_principal)
            r_forbid = await client.get("/api/v1/admin/feature-flags")
            assert r_forbid.status_code == 403

            # Admin reads initial flags
            r_get = await client.get("/api/v1/admin/feature-flags", headers={"X-Admin-Token": "ff_admin_token"})
            assert r_get.status_code == 200
            data = r_get.json()
            assert "crazy4elovek" in data["beta_testers"]
            assert "wick_mode" in data["beta_testers"]
            assert any(f["key"] == "beta_sandbox_badge" for f in data["flags"])

            # Admin sets beta_sandbox_badge -> public
            r_set = await client.post(
                "/api/v1/admin/feature-flags/beta_sandbox_badge",
                json={"stage": "public"},
                headers={"X-Admin-Token": "ff_admin_token"},
            )
            assert r_set.status_code == 200
            badge_row = next(f for f in r_set.json()["flags"] if f["key"] == "beta_sandbox_badge")
            assert badge_row["effective_stage"] == "public"

            # Cache invalidation & DB persistence check
            invalidate_feature_flags_cache()
            reloaded = await load_feature_flags_config(engine=eng, force=True)
            assert reloaded["feature_overrides"]["beta_sandbox_badge"] == "public"

            # Admin adds a beta tester and removes one
            r_add = await client.post(
                "/api/v1/admin/beta-testers",
                json={"add": "@New_Tester"},
                headers={"X-Admin-Token": "ff_admin_token"},
            )
            assert r_add.status_code == 200
            assert "new_tester" in r_add.json()["beta_testers"]

            # Admin resets override
            r_reset = await client.post(
                "/api/v1/admin/feature-flags/beta_sandbox_badge",
                json={"stage": "reset"},
                headers={"X-Admin-Token": "ff_admin_token"},
            )
            assert r_reset.status_code == 200
            badge_reset = next(f for f in r_reset.json()["flags"] if f["key"] == "beta_sandbox_badge")
            assert badge_reset["effective_stage"] == FEATURE_REGISTRY["beta_sandbox_badge"]["default_stage"]
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(eng)


@pytest.mark.asyncio
async def test_version_endpoint_effective_ui_version_isolation(monkeypatch):
    monkeypatch.setattr(
        "core.version.get_version_info",
        lambda *a, **kw: {
            "version": "3.2.2",
            "major": 3,
            "minor": 2,
            "patch": 2,
            "beta_build": 4,
            "beta_updated_at": "2026-12-12T12:00:00Z",
            "beta_updated_at_msk": "12.12.2026 15:00 МСК",
            "beta_note": "Тестовая сборка",
            "history": [],
        },
    )

    async def _reg_principal(*a, **kw):
        return AuthPrincipal(
            actor_type="tg_user",
            is_superadmin=False,
            tg_id=111,
            tg_username="regular_guy",
            account_id=2,
        )

    async def _beta_principal(*a, **kw):
        return AuthPrincipal(
            actor_type="tg_user",
            is_superadmin=False,
            tg_id=222,
            tg_username="@wick_mode",
            account_id=3,
        )

    app.dependency_overrides[verify_admin] = lambda: True
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Regular user
            monkeypatch.setattr("web.auth.resolve_auth_principal", _reg_principal)
            monkeypatch.setattr("web.deps.resolve_auth_principal", _reg_principal)
            monkeypatch.setattr("web.routers.system.resolve_auth_principal", _reg_principal)
            r_reg = await client.get("/api/v1/version")
            assert r_reg.status_code == 200
            d_reg = r_reg.json()
            assert d_reg["is_beta_tester"] is False
            assert d_reg["beta_build"] == 0
            assert d_reg["effective_ui_version"] == "3.2.2"
            assert d_reg["features"]["beta_sandbox_badge"] is False

            # Beta tester
            monkeypatch.setattr("web.auth.resolve_auth_principal", _beta_principal)
            monkeypatch.setattr("web.deps.resolve_auth_principal", _beta_principal)
            monkeypatch.setattr("web.routers.system.resolve_auth_principal", _beta_principal)
            r_beta = await client.get("/api/v1/version")
            assert r_beta.status_code == 200
            d_beta = r_beta.json()
            assert d_beta["is_beta_tester"] is True
            assert d_beta["beta_build"] == 4
            assert d_beta["effective_ui_version"] == "3.2.2-beta.4"
            assert d_beta["features"]["beta_sandbox_badge"] is True
    finally:
        app.dependency_overrides.pop(verify_admin, None)


async def _noop_async():
    return None


@pytest.mark.asyncio
async def test_browser_admin_session_resolves_account_beta_identity(monkeypatch):
    """Браузерная сессия (X-Admin-Token без Telegram initData) подтягивает owner_username/owner_tg_id целевого аккаунта."""
    from bot.handlers import bot_context
    from core.database import get_session
    from core.models import Account
    from tests._db_helpers import ensure_test_account
    from web.deps import resolve_request_user_identity

    eng = await create_test_pg_engine()
    try:
        await init_db(eng)
        await ensure_test_account(eng, 1)
        await ensure_test_account(eng, 2)
        async with get_session(eng) as session:
            a1 = await session.get(Account, 1)
            a1.owner_username = "crazy4elovek"
            a1.owner_tg_id = 111222333
            a2 = await session.get(Account, 2)
            a2.owner_username = "ordinary_browser_user"
            a2.owner_tg_id = 444555666
            await session.commit()

        monkeypatch.setattr(bot_context, "db_engine", eng)
        monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_browser_beta_tok")
        await load_feature_flags_config(engine=eng, force=True)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_ver = await client.get("/api/v1/version", headers={"X-Admin-Token": "test_browser_beta_tok"})
            assert r_ver.status_code == 200
            d_ver = r_ver.json()
            assert d_ver["is_beta_tester"] is True
            assert d_ver["features"]["beta_sandbox_badge"] is True
            assert d_ver["features"]["auto_combo"] is True

        from starlette.requests import Request as StarletteRequest

        def _make_req(acc_id: int) -> StarletteRequest:
            scope = {
                "type": "http",
                "method": "GET",
                "path": "/api/v1/state",
                "query_string": f"account_id={acc_id}".encode("ascii"),
                "headers": [(b"x-admin-token", b"test_browser_beta_tok")],
            }
            return StarletteRequest(scope)

        u1, id1 = await resolve_request_user_identity(_make_req(1))
        assert u1 == "crazy4elovek" and id1 == 111222333
        snap1 = get_user_feature_snapshot(tg_username=u1, tg_id=id1)
        assert snap1["is_beta_tester"] is True
        assert snap1["features"]["beta_sandbox_badge"] is True

        u2, id2 = await resolve_request_user_identity(_make_req(2))
        assert u2 == "ordinary_browser_user" and id2 == 444555666
        snap2 = get_user_feature_snapshot(tg_username=u2, tg_id=id2)
        assert snap2["is_beta_tester"] is False
        assert snap2["features"]["beta_sandbox_badge"] is False
    finally:
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(eng)

