from collections import OrderedDict
import asyncio
import hmac
import inspect
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute

from bot.handlers import bot_context
from core.cache_utils import BoundedTTLCache
from core.config import settings
from core.database import get_session
from core.feature_flags import is_feature_enabled, load_feature_flags_config
from core.models import ActionLog
from core.runtime_registry import AccountRuntime, get_account_runtime, runtime_registry
from core.state_hub import state_hub as global_state_hub
from web.auth import (
    DEMO_READONLY_DETAIL,
    is_admin_token_allowed,
    is_demo_mutation_allowed,
    is_demo_sensitive_get_blocked,
    resolve_auth_principal,
)

logger = logging.getLogger(__name__)

ALLOWED_WEAPONS = {"punchChest", "kickBalls", "pokeEyes", "kneeEar", "poison", "gunshot", "knife"}
ALLOWED_ROUTINE_TARGETS = {
    "business",
    "toilet_paper",
    "beard",
    "podogrev",
    "gifts",
    "friends",
    "monthly",
    "paper_roll",
    "kolsik",
}

_ping_probe_lock = asyncio.Lock()
_ping_probe_locks: Dict[int, asyncio.Lock] = {}
_last_live_player_data = BoundedTTLCache(maxsize=512, ttl_sec=3600.0)
_last_live_biz_data = BoundedTTLCache(maxsize=512, ttl_sec=3600.0)


def clear_account_deps_caches(account_id: int) -> None:
    """Очищает per-account кэши в web.deps при остановке или удалении аккаунта."""
    acc_id = int(account_id)
    _last_live_player_data.pop(acc_id, None)
    _last_live_biz_data.pop(acc_id, None)
    _ping_probe_locks.pop(acc_id, None)
    _flight_cache.invalidate(account_id=acc_id)


def get_ping_probe_lock(account_id: int = 1) -> asyncio.Lock:
    """Возвращает изолированный asyncio.Lock для проверки пинга конкретного аккаунта."""
    acc_id = int(account_id or 1)
    lock = _ping_probe_locks.get(acc_id)
    if lock is None:
        if len(_ping_probe_locks) >= 1024:
            for k in [k for k, lk in _ping_probe_locks.items() if not lk.locked()][:256]:
                _ping_probe_locks.pop(k, None)
        lock = asyncio.Lock()
        _ping_probe_locks[acc_id] = lock
    return lock


def get_runtime(account_id: int = 1) -> AccountRuntime:
    """Возвращает изолированный рантайм указанного account_id (fallback к 1 только если account_id == 1)."""
    acc_id = int(account_id or 1)
    rt = get_account_runtime(acc_id, fallback_default=(acc_id == 1))
    if getattr(rt, "db_engine", None) is None:
        fallback_eng = getattr(bot_context, "db_engine", None)
        if fallback_eng is not None:
            rt.db_engine = fallback_eng
    return rt


def _get_hub(account_id: int = 1):
    rt = get_runtime(account_id)
    return getattr(rt, "state_hub", None) or global_state_hub


def _hub_source_tag(account_id: int = 1) -> str:
    rt = get_runtime(account_id)
    return (
        f"{id(rt.player_api)}:{id(rt.boss_api)}:"
        f"{id(rt.prison_api)}:{id(rt.social_api)}:{id(rt.db_engine)}"
    )


def _schedule_hub_refresh(account_id: int, *slice_names: str) -> None:
    """Асинхронно обновляет указанные срезы LiveStateHub в фоне без блокировки HTTP-ответа."""
    from web.routers.system import refresh_hub_slice

    for s_name in slice_names:
        try:
            asyncio.create_task(refresh_hub_slice(account_id=account_id, slice_name=s_name, force=True))
        except RuntimeError:
            pass


class _SingleFlightCache:
    """
    Потокобезопасный ограниченный TTL-кэш (LRU + maxsize) с дедупликацией параллельных запросов (Single-Flight).
    Предотвращает перегрузку игрового сервера и неконтролируемый рост памяти.
    """

    def __init__(self, maxsize: int = 1024, max_locks: int = 1024):
        self.maxsize = max(64, int(maxsize))
        self.max_locks = max(64, int(max_locks))
        self._cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._locks: Dict[str, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()

    def _prune_unlocked(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._cache.items() if now >= exp]
        for k in expired:
            self._cache.pop(k, None)
        while len(self._cache) >= self.maxsize:
            self._cache.popitem(last=False)
        if len(self._locks) > self.max_locks:
            stale_locks = [k for k, lk in self._locks.items() if not lk.locked() and k not in self._cache]
            for k in stale_locks[: len(self._locks) - self.max_locks]:
                self._locks.pop(k, None)

    async def get_or_set(self, key: str, ttl: float, corofn):
        now = time.time()
        if key in self._cache:
            exp, val = self._cache[key]
            if now < exp:
                self._cache.move_to_end(key)
                return val
            self._cache.pop(key, None)

        async with self._global_lock:
            if key not in self._locks:
                self._locks[key] = asyncio.Lock()
            lock = self._locks[key]

        async with lock:
            now = time.time()
            if key in self._cache:
                exp, val = self._cache[key]
                if now < exp:
                    self._cache.move_to_end(key)
                    return val
                self._cache.pop(key, None)

            val = await corofn()
            if len(self._cache) >= self.maxsize:
                self._prune_unlocked(now)
            self._cache[key] = (now + ttl, val)
            self._cache.move_to_end(key)
            return val

    def stats(self) -> Dict[str, Any]:
        return {
            "size": len(self._cache),
            "maxsize": self.maxsize,
            "locks": len(self._locks),
        }

    def invalidate(self, *prefixes: str, account_id: Optional[int] = None):
        if account_id is not None:
            acc_id = int(account_id)
            rt_existing = runtime_registry.get(acc_id, fallback_default=False)
            hub = (getattr(rt_existing, "state_hub", None) or global_state_hub) if rt_existing is not None else global_state_hub
            if not prefixes:
                suffix = f":{acc_id}"
                for k in [k for k in self._cache if k.endswith(suffix) or f":{acc_id}:" in k]:
                    self._cache.pop(k, None)
                for s_name in list(hub._slices.get(acc_id, {}).keys()):
                    hub.invalidate_slice(acc_id, s_name)
                return
            for p in prefixes:
                if ":" in p:
                    for k in [k for k in self._cache if k.startswith(p)]:
                        self._cache.pop(k, None)
                else:
                    for k in [
                        k
                        for k in self._cache
                        if (k.startswith(p) and (k.endswith(f":{acc_id}") or f":{acc_id}:" in k)) or k.startswith(f"acc:{acc_id}:{p}")
                    ]:
                        self._cache.pop(k, None)
                base_slice = p.split(":", 1)[0]
                for s_name in list(hub._slices.get(acc_id, {}).keys()):
                    if s_name.startswith(base_slice) or base_slice.startswith(s_name):
                        hub.invalidate_slice(acc_id, s_name)
            return

        # Без account_id: разрешаем только явные префиксы с :<id> или глобальные не-tenant ключи,
        # никогда не сбрасываем кэш чужих аккаунтов при передаче голого домена ("boss", "profile" и т.п.).
        if not prefixes:
            self._cache.clear()
            return
        for p in prefixes:
            if ":" in p:
                for k in [k for k in self._cache if k.startswith(p)]:
                    self._cache.pop(k, None)
                parts = p.split(":", 1)
                if parts[1].isdigit():
                    acc_id = int(parts[1])
                    hub = _get_hub(acc_id)
                    base_slice = parts[0]
                    for s_name in list(hub._slices.get(acc_id, {}).keys()):
                        if s_name.startswith(base_slice) or base_slice.startswith(s_name):
                            hub.invalidate_slice(acc_id, s_name)
            else:
                for k in [k for k in self._cache if k == p]:
                    self._cache.pop(k, None)


_flight_cache = _SingleFlightCache()


def invalidate_subcaches(account_id: int = 1, *keys: str) -> None:
    """Событийная инвалидация редко меняющихся подкэшей get_live_boss()."""
    if not keys:
        prefixes = (
            f"boss_list:{account_id}",
            f"boss_weapons:{account_id}",
            f"prisons_all:{account_id}",
            f"wardrobe_inv:{account_id}",
        )
    else:
        prefixes = tuple(f"{k}:{account_id}" if ":" not in k else k for k in keys)
    _flight_cache.invalidate(*prefixes)


def _on_hub_invalidation(account_id: int, slices: List[str], _patch: Optional[Dict[str, Any]], _source: str) -> None:
    if not slices:
        invalidate_subcaches(account_id)
        return
    to_clear: List[str] = []
    for s in slices:
        if s == "boss":
            to_clear.extend(("boss_list", "boss_weapons", "wardrobe_inv"))
        elif s == "prisons":
            to_clear.append("prisons_all")
        elif s in ("wardrobe", "kolsik", "routine"):
            to_clear.append("wardrobe_inv")
    if to_clear:
        invalidate_subcaches(account_id, *dict.fromkeys(to_clear))


global_state_hub.register_invalidation_callback(_on_hub_invalidation)


async def _log_action(
    account_id: int,
    action_type: str,
    endpoint: str,
    status_code: int = 200,
    success: bool = True,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    """Вспомогательное сохранение записей ActionLog."""
    engine = get_runtime(account_id).db_engine
    if not engine:
        return
    try:
        async with get_session(engine) as session:
            log = ActionLog(
                account_id=account_id,
                action_type=action_type,
                endpoint=endpoint,
                status_code=status_code,
                success=success,
                details=details or {},
            )
            session.add(log)
            await session.commit()
        if success:
            if "boss" in action_type:
                _flight_cache.invalidate("boss", "profile", account_id=account_id)
                invalidate_subcaches(account_id, "boss_list", "boss_weapons", "wardrobe_inv")
            elif "prison" in action_type or "master" in action_type:
                _flight_cache.invalidate("prisons", "profile", account_id=account_id)
                invalidate_subcaches(account_id, "prisons_all")
            elif "wardrobe" in action_type or "kolsik" in action_type or "baul" in action_type:
                _flight_cache.invalidate("wardrobe", "profile", account_id=account_id)
                invalidate_subcaches(account_id, "wardrobe_inv")
            elif "friend" in action_type:
                _flight_cache.invalidate("friends", account_id=account_id)
            elif "routine" in action_type or "business" in action_type:
                _flight_cache.invalidate("profile", "boss", "prisons", account_id=account_id)
    except Exception as e:
        logger.warning("Не удалось сохранить ActionLog: %s", e)


def _finalize_resource_deltas(rd: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Добавляет camelCase-алиасы ресурсов и исключает зеленые спички из дельт."""
    if not isinstance(rd, dict):
        return rd
    deltas = dict(rd.get("deltas") or {})
    baseline = dict(rd.get("baseline") or {})
    deltas.pop("match_green", None)
    deltas.pop("greenMatches", None)
    baseline.pop("match_green", None)
    if "match_red" in deltas:
        deltas["redMatches"] = deltas["match_red"]
    if "poker_chips" in deltas:
        deltas["pokerChips"] = deltas["poker_chips"]
    if "wheel_tickets" in deltas:
        deltas["wheelTickets"] = deltas["wheel_tickets"]
    if "match_blue" in deltas:
        deltas["blueMatches"] = deltas["match_blue"]
    return {**rd, "deltas": deltas, "baseline": baseline}


def _get_game_http_client(account_id: int = 1) -> Any:
    rt = get_runtime(account_id)
    player_api = getattr(rt, "player_api", None)
    if player_api is not None:
        hc = getattr(player_api, "http", None) or getattr(player_api, "client", None) or getattr(player_api, "_client", None)
        if hc is not None:
            return hc
    return getattr(rt, "game_client", None) or getattr(rt, "http_client", None)


def _update_game_resources_hub(account_id: int, patch: Dict[str, Any]) -> None:
    hub = _get_hub(account_id)
    tag = _hub_source_tag(account_id)
    cur_entry = hub.get_slice(account_id, "game_resources", source_tag=tag)
    cur_data = dict(cur_entry.data) if (cur_entry and isinstance(cur_entry.data, dict)) else {}
    cur_data.update(patch)
    hub.update_slice(account_id, "game_resources", cur_data, source_tag=tag)


class TenantScopedAPIRoute(APIRoute):
    """Обеспечивает сквозную tenant-изоляцию по account_id для всех маршрутов api_router."""

    def get_route_handler(self) -> Callable[[Request], Any]:
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            init_hdr = request.headers.get("X-Telegram-Init-Data")
            tok_hdr = request.headers.get("X-Admin-Token")
            has_valid_token = bool(
                tok_hdr
                and is_admin_token_allowed()
                and settings.WEB_ADMIN_TOKEN
                and hmac.compare_digest(tok_hdr, settings.WEB_ADMIN_TOKEN)
            )
            if init_hdr and not has_valid_token:
                principal = await resolve_auth_principal(request=request, x_telegram_init_data=init_hdr)
                if principal is not None:
                    request.state.principal = principal
                    if getattr(principal, "is_demo", False):
                        req_path = request.url.path or ""
                        if not is_demo_mutation_allowed(request.method, req_path):
                            return JSONResponse(
                                status_code=403,
                                content={"detail": DEMO_READONLY_DETAIL, "is_demo": True},
                            )
                        if is_demo_sensitive_get_blocked(req_path):
                            return JSONResponse(
                                status_code=403,
                                content={
                                    "detail": "Демо-режим (только просмотр): доступ к разделу ограничен.",
                                    "is_demo": True,
                                },
                            )
                    if not principal.is_superadmin and principal.account_id is None:
                        req_path = request.url.path or ""
                        is_onboarding_route = (
                            req_path.endswith("/account/me")
                            or req_path.endswith("/account/register")
                            or req_path.endswith("/account/accept-offer")
                            or req_path.endswith("/account/subscription/check")
                            or "/account/connect/" in req_path
                            or "/onboarding/" in req_path
                            or req_path.endswith("/onboarding")
                        )
                        if not is_onboarding_route:
                            st_code = 403 if int(getattr(settings, "ADMIN_TG_ID", 0) or 0) > 0 else 401
                            return JSONResponse(
                                status_code=st_code,
                                content={
                                    "detail": "Unauthorized: account_deleted_or_unregistered",
                                    "requires_onboarding": True,
                                },
                            )
                    if not principal.is_superadmin and principal.account_id is not None:
                        raw_acc_id = request.query_params.get("account_id")
                        if raw_acc_id is not None and str(raw_acc_id).strip() != "":
                            try:
                                req_acc_id = int(raw_acc_id)
                            except (TypeError, ValueError):
                                return JSONResponse(status_code=400, content={"detail": "Invalid account_id"})
                            if req_acc_id != int(principal.account_id):
                                return JSONResponse(
                                    status_code=403,
                                    content={"detail": "Forbidden: Cross-tenant account access denied"},
                                )
                        else:
                            qs = request.scope.get("query_string", b"")
                            extra = f"account_id={int(principal.account_id)}".encode("ascii")
                            request.scope["query_string"] = (qs + b"&" + extra) if qs else extra
                            if hasattr(request, "_query_params"):
                                delattr(request, "_query_params")
            return await original_route_handler(request)

        return custom_route_handler


async def resolve_request_user_identity(
    request: Optional[Request],
    principal: Optional[Any] = None,
) -> Tuple[Optional[str], Optional[int]]:
    """Safely extracts (tg_username, tg_id) from a FastAPI Request (with DB fallback for browser admin sessions)."""
    if request is None and principal is None:
        return None, None
    if principal is None and request is not None:
        try:
            principal = await resolve_auth_principal(request)
        except Exception:
            principal = None
    if principal is None:
        return None, None
    tg_username = getattr(principal, "tg_username", None)
    tg_id = getattr(principal, "tg_id", None)
    if tg_username is not None or tg_id is not None:
        return tg_username, tg_id

    target_acc_id: Optional[int] = getattr(principal, "account_id", None)
    if request is not None and getattr(principal, "is_superadmin", False):
        raw_acc = request.query_params.get("account_id")
        if raw_acc is not None and str(raw_acc).strip() != "":
            try:
                target_acc_id = int(raw_acc)
            except (TypeError, ValueError):
                pass
    if target_acc_id is not None:
        from core.database import get_account_by_id

        rt_eng = getattr(get_account_runtime(int(target_acc_id), fallback_default=(int(target_acc_id) == 1)), "db_engine", None)
        ctx_eng = getattr(bot_context, "db_engine", None)
        acc = None
        for cand_eng in (rt_eng, ctx_eng):
            if cand_eng is None:
                continue
            try:
                acc = await get_account_by_id(int(target_acc_id), engine=cand_eng)
                if acc is not None:
                    break
            except Exception:
                pass
        if acc is None and rt_eng is None and ctx_eng is None:
            try:
                acc = await get_account_by_id(int(target_acc_id))
            except Exception:
                pass
        if acc is not None:
            tg_username = getattr(acc, "owner_username", None) or None
            raw_tg_id = getattr(acc, "owner_tg_id", None)
            tg_id = int(raw_tg_id) if raw_tg_id is not None else None
    if tg_username is None and tg_id is None and getattr(principal, "is_superadmin", False):
        admin_tg_id = int(getattr(settings, "ADMIN_TG_ID", 0) or 0)
        if admin_tg_id > 0:
            tg_id = admin_tg_id
    return tg_username, tg_id


def require_feature(feature_key: str):
    """FastAPI dependency returning quiet HTTP 404 when a feature flag is disabled for the caller."""

    async def _dependency(request: Request) -> None:
        await load_feature_flags_config()
        ident = resolve_request_user_identity(request)
        if inspect.isawaitable(ident):
            ident = await ident
        tg_username, tg_id = ident
        if not is_feature_enabled(feature_key, tg_username=tg_username, tg_id=tg_id):
            raise HTTPException(status_code=404, detail="Not Found")

    return _dependency
