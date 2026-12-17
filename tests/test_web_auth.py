"""Тесты авторизации Mini App (web/auth.py и web/routers/accounts.py)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.parse
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from core.config import settings
from web.auth import (
    _verify_init_data_hmac_and_date,
    resolve_auth_principal,
    verify_admin,
)


def _build_signed_init_data(bot_token: str, user_id: int, auth_date: int) -> str:
    user_json = json.dumps({"id": user_id, "username": "tg_tester"}, separators=(",", ":"))
    params = {
        "auth_date": str(auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": user_json,
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = calc_hash
    return urllib.parse.urlencode(params)


def _make_request(path: str = "/api/v1/state", headers: dict | None = None) -> Request:
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": raw_headers,
    }
    return Request(scope)


def test_verify_init_data_clock_skew_and_expiration():
    token = "123456:TEST_BOT_TOKEN"
    now = 1_750_000_000
    # Небольшой рассинхрон часов клиента вперед (до 120с) допускается
    init_ahead = _build_signed_init_data(token, 1729610144, now + 90)
    assert _verify_init_data_hmac_and_date(init_ahead, token, max_age_sec=86400, now_ts=now) is not None

    # Слишком далеко в будущем (>120с) — отказ
    init_far_future = _build_signed_init_data(token, 1729610144, now + 300)
    assert _verify_init_data_hmac_and_date(init_far_future, token, max_age_sec=86400, now_ts=now) is None

    # Протухший auth_date — отказ
    init_expired = _build_signed_init_data(token, 1729610144, now - 90000)
    assert _verify_init_data_hmac_and_date(init_expired, token, max_age_sec=86400, now_ts=now) is None


@pytest.mark.asyncio
async def test_stale_admin_token_does_not_break_valid_tg_init_data(monkeypatch):
    bot_token = "123456:TEST_BOT_TOKEN"
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", bot_token)
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "Valid_Prod_Admin_Token_999")
    monkeypatch.setattr(settings, "ADMIN_TG_ID", 1729610144)

    async def _noop_touch(*args, **kwargs):
        return None

    monkeypatch.setattr("core.db.accounts_repo.touch_webapp_open", _noop_touch, raising=False)

    now = int(time.time())
    init_data = _build_signed_init_data(bot_token, 1729610144, now)
    req = _make_request("/api/v1/account/me")

    principal = await resolve_auth_principal(
        request=req,
        x_telegram_init_data=init_data,
        x_admin_token="stale_garbage_token",
    )
    assert principal is not None
    assert principal.actor_type == "tg_superadmin"
    assert principal.tg_id == 1729610144


@pytest.mark.asyncio
async def test_verify_admin_logs_reason_without_secrets(monkeypatch, caplog):
    bot_token = "123456:TEST_BOT_TOKEN"
    monkeypatch.setattr(settings, "TG_BOT_TOKEN", bot_token)
    monkeypatch.setattr(settings, "TG_INIT_DATA_MAX_AGE_SEC", 86400)

    expired_init = _build_signed_init_data(bot_token, 1729610144, int(time.time()) - 100000)
    req = _make_request("/api/v1/state", headers={"User-Agent": "Mozilla/5.0 iPhone Mobile/15E148"})

    with caplog.at_level(logging.WARNING, logger="web.auth"):
        with pytest.raises(HTTPException) as exc_info:
            await verify_admin(request=req, x_telegram_init_data=expired_init, x_admin_token=None)

    assert exc_info.value.status_code == 401
    assert "expired_auth_date" in exc_info.value.detail
    assert "reason=expired_auth_date" in caplog.text
    assert "tg_id=1729610144" in caplog.text
    assert "hash=" not in caplog.text
    assert expired_init not in caplog.text
