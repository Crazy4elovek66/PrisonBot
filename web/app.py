from contextlib import asynccontextmanager
import asyncio
import json
import logging
import os
import re
import traceback
from pathlib import Path
import httpx
from typing import Any, Optional
from urllib.parse import unquote, urlparse
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from core.config import settings
from core.database import init_db, get_engine, prune_old_notifications
from core.runtime_registry import runtime_registry
from core.state_hub import state_hub
from web.routes import api_router, public_router, proxy_game_asset, close_asset_client
from web.auth import is_trusted_proxy_ip
from web.admin_routes import admin_auth_router, admin_router
from web.routers.admin_billing import admin_billing_router
from web.routers.billing import billing_router
from web.routers.storefront import storefront_router

logger = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico")
_ALLOWED_REFERER_SUFFIXES = ("telegram.org", "t.me")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def is_allowed_static_referer(referer: Optional[str], request_host: Optional[str]) -> bool:
    """Мягкая проверка Referer для защиты статики от хотлинка без поломки мобильных WebView."""
    if not referer or not referer.strip():
        return True
    try:
        ref_host = (urlparse(referer).hostname or "").strip().lower()
    except Exception:
        return True
    if not ref_host:
        return True
    if ref_host in _LOCAL_HOSTS:
        return True
    own_host = (request_host or "").split(",")[0].strip().split(":")[0].lower()
    if own_host and ref_host == own_host:
        return True
    for suffix in _ALLOWED_REFERER_SUFFIXES:
        if ref_host == suffix or ref_host.endswith("." + suffix):
            return True
    return False


def _is_blocked_static_path(req_path: str) -> bool:
    """Блокирует скрытые файлы/папки (.*) и source-map (.map) внутри /static/."""
    decoded = unquote(req_path or "")
    rel = decoded[len("/static/"):] if decoded.startswith("/static/") else decoded
    if rel.lower().endswith(".map"):
        return True
    for seg in rel.split("/"):
        if seg.startswith(".") and seg not in ("", ".", ".."):
            return True
    return False


class SSEAwareGZipMiddleware:
    """Обёртка над GZipMiddleware, отключающая буферизующее сжатие для SSE-потоков (/live/stream, /logs/stream)."""

    def __init__(self, app, minimum_size: int = 500):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = str(scope.get("path", ""))
            if path.endswith("/live/stream") or path.endswith("/logs/stream"):
                await self.app(scope, receive, send)
                return
            for k, v in scope.get("headers") or ():
                if k.lower() == b"accept" and b"text/event-stream" in v.lower():
                    await self.app(scope, receive, send)
                    return
        await self.gzip(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from bot.handlers import bot_context
    from core.admin_observer import AdminObserverLogHandler, admin_observer, collect_lifecycle_account_counts, emit_admin_event, notify_system_lifecycle, sanitize_text

    _obs_log_handler: Optional[AdminObserverLogHandler] = None
    try:
        await admin_observer.start()
        root_logger = logging.getLogger()
        if not any(isinstance(h, AdminObserverLogHandler) for h in root_logger.handlers):
            _obs_log_handler = AdminObserverLogHandler(admin_observer)
            root_logger.addHandler(_obs_log_handler)
    except Exception:
        pass

    engine = getattr(bot_context, "db_engine", None) or get_engine()
    await init_db(engine)
    try:
        await prune_old_notifications(engine, retention_hours=int(getattr(settings, "NOTIFICATIONS_RETENTION_HOURS", 48) or 48))
    except Exception as pe:
        logger.warning("Could not prune old notifications on boot: %s", pe)
    try:
        from core.drop_parser import DropParser
        DropParser.load_collection_catalog()
    except Exception as ce:
        logger.warning("Could not load collections catalog on boot: %s", ce)

    # Очистка зависших активных пресетов после перезапуска процесса (stale PresetRunState guard)
    try:
        from sqlalchemy import update
        from core.database import get_session
        from core.models import BossPreset
        async with get_session(engine) as session:
            await session.execute(
                update(BossPreset)
                .where(BossPreset.is_running == True)
                .values(is_running=False, last_status="Сброшен при перезапуске")
            )
            await session.commit()
        state_hub.clear_preset_state(1)
    except Exception as se:
        logger.warning("Could not reset stale running boss presets on boot: %s", se)

    from bot.handlers import bot_context
    from core.admin_observer import AdminObserverLogHandler, admin_observer, collect_lifecycle_account_counts, emit_admin_event, notify_system_lifecycle, sanitize_text

    _obs_log_handler: Optional[AdminObserverLogHandler] = None
    try:
        await admin_observer.start()
        root_logger = logging.getLogger()
        if not any(isinstance(h, AdminObserverLogHandler) for h in root_logger.handlers):
            _obs_log_handler = AdminObserverLogHandler(admin_observer)
            root_logger.addHandler(_obs_log_handler)
    except Exception:
        pass
    if bot_context.db_engine is None:
        bot_context.db_engine = engine
    if getattr(bot_context, "state_hub", None) is None:
        bot_context.state_hub = state_hub

    standalone_scheduler = None
    standalone_auth_provider = None
    standalone_warmup_task = None
    standalone_initialized = False
    if bot_context.player_api is None and bot_context.boss_worker is None:
        try:
            from core.database import get_session
            from core.models import Account, SessionData
            from core.scheduler import create_scheduler
            from sqlalchemy import select
            from client.auth_provider import AuthProvider
            from client.http_client import GameHttpClient
            from client.api.player import PlayerAPI
            from client.api.boss import BossAPI
            from client.api.prison import PrisonAPI
            from client.api.social import SocialAPI
            from workers.routine_worker import RoutineWorker
            from workers.boss_worker import BossWorker
            from workers.prison_worker import PrisonWorker
            from workers.social_worker import SocialWorker

            has_token = False
            async with get_session(engine) as session:
                stmt = select(Account).order_by(Account.id.asc()).limit(1)
                acc = (await session.execute(stmt)).scalar_one_or_none()
                if not acc:
                    acc = Account(phone="+70000000000", is_active=True)
                    session.add(acc)
                    await session.flush()
                    session.add(SessionData(account_id=acc.id))
                    await session.commit()
                else:
                    s_stmt = select(SessionData).where(SessionData.account_id == acc.id)
                    s_row = (await session.execute(s_stmt)).scalar_one_or_none()
                    has_token = bool(
                        s_row
                        and (
                            s_row.access_token
                            or s_row.refresh_token
                            or getattr(s_row, "init_data", None)
                            or getattr(s_row, "tg_session_string", None)
                        )
                    )
                acc_id = acc.id

            auth_provider = AuthProvider(account_id=acc_id, db_engine=engine)
            standalone_auth_provider = auth_provider
            http_client = GameHttpClient(auth_provider=auth_provider)
            player_api = PlayerAPI(http_client=http_client)
            boss_api = BossAPI(http_client=http_client)
            prison_api = PrisonAPI(http_client=http_client)
            social_api = SocialAPI(http_client=http_client)

            routine_worker = RoutineWorker(
                account_id=acc_id,
                player_api=player_api,
                db_engine=engine,
                social_api=social_api,
                state_hub=state_hub,
            )
            boss_worker = BossWorker(
                account_id=acc_id,
                boss_api=boss_api,
                db_engine=engine,
                prison_api=prison_api,
                player_api=player_api,
                state_hub=state_hub,
            )
            prison_worker = PrisonWorker(
                account_id=acc_id,
                prison_api=prison_api,
                player_api=player_api,
                db_engine=engine,
                state_hub=state_hub,
            )
            social_worker = SocialWorker(account_id=acc_id, social_api=social_api, db_engine=engine, state_hub=state_hub)
            routine_worker.prison_worker = prison_worker

            bot_context.account_id = acc_id
            bot_context.auth_provider = auth_provider
            bot_context.http_client = http_client
            bot_context.player_api = player_api
            bot_context.boss_api = boss_api
            bot_context.prison_api = prison_api
            bot_context.social_api = social_api
            bot_context.routine_worker = routine_worker
            bot_context.boss_worker = boss_worker
            bot_context.prison_worker = prison_worker
            bot_context.social_worker = social_worker
            runtime_registry.register(acc_id, bot_context, make_default=True)
            standalone_initialized = True

            if bot_context.scheduler is None:
                standalone_scheduler = create_scheduler(
                    routine_worker=routine_worker,
                    boss_worker=boss_worker,
                    prison_worker=prison_worker,
                    social_worker=social_worker,
                )
                bot_context.scheduler = standalone_scheduler
                bot_context.scheduler_controller = getattr(standalone_scheduler, "controller", None)
                standalone_scheduler.start()
                if has_token and bot_context.scheduler_controller is not None and not os.environ.get("PYTEST_CURRENT_TEST"):
                    standalone_warmup_task = asyncio.create_task(bot_context.scheduler_controller.warmup_all())
        except Exception as e:
            logger.warning("Could not auto-initialize bot_context in web dashboard: %s", e)

    try:
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                from core.db.accounts_repo import cleanup_stale_pending_auth_accounts
                await cleanup_stale_pending_auth_accounts(engine=engine)
            except Exception as cleanup_err:
                logger.warning("[SLOT_CLEANUP] Ошибка стартовой очистки pending_auth: %s", cleanup_err)
            from core.runtime_registry import runtime_registry
            from core.version import get_running_app_version
            ver = get_running_app_version()
            auth_cnt, act_cnt = await collect_lifecycle_account_counts(db_engine=engine, registry=runtime_registry)
            notify_system_lifecycle(
                "Система запущена",
                version=ver,
                authorized_accounts=auth_cnt,
                active_accounts=act_cnt,
            )
            try:
                from core.subscription_enforcer import start_subscription_enforcer_loop
                start_subscription_enforcer_loop(db_engine=engine)
            except Exception as enf_err:
                logger.warning("Could not start subscription enforcer loop: %s", enf_err)
        yield
    finally:
        try:
            from core.subscription_enforcer import stop_subscription_enforcer_loop
            await stop_subscription_enforcer_loop()
        except Exception:
            pass
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            from core.runtime_registry import runtime_registry
            from core.version import get_running_app_version
            ver = get_running_app_version()
            auth_cnt, act_cnt = await collect_lifecycle_account_counts(db_engine=engine, registry=runtime_registry)
            notify_system_lifecycle(
                "Система остановлена",
                version=ver,
                authorized_accounts=auth_cnt,
                active_accounts=act_cnt,
            )
        if _obs_log_handler is not None:
            try:
                logging.getLogger().removeHandler(_obs_log_handler)
            except Exception:
                pass
        try:
            await admin_observer.stop()
        except Exception:
            pass
        if standalone_warmup_task is not None and not standalone_warmup_task.done():
            standalone_warmup_task.cancel()
            try:
                await asyncio.wait_for(standalone_warmup_task, timeout=1.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        if standalone_scheduler is not None:
            try:
                standalone_scheduler.shutdown(wait=False)
            except Exception:
                pass
        if standalone_auth_provider is not None:
            try:
                await asyncio.wait_for(bot_context.aclose(), timeout=2.0)
            except (asyncio.TimeoutError, Exception):
                pass
        if standalone_initialized:
            bot_context.auth_provider = None
            bot_context.http_client = None
            bot_context.player_api = None
            bot_context.boss_api = None
            bot_context.prison_api = None
            bot_context.social_api = None
            bot_context.routine_worker = None
            bot_context.boss_worker = None
            bot_context.prison_worker = None
            bot_context.social_worker = None
            if standalone_scheduler is not None:
                bot_context.scheduler = None
                bot_context.scheduler_controller = None
        await close_asset_client()


class ForwardedPrefixMiddleware:
    """Чистый ASGI middleware для переписывания /api/v1 и /static/ при X-Forwarded-Prefix без BaseHTTPMiddleware."""

    def __init__(self, app: Any, static_dir: Path, cache: Optional[dict] = None) -> None:
        self.app = app
        self.static_dir = static_dir
        self._cache = cache if cache is not None else {}

    def _get_static_cache_mtime(self, req_path: str) -> Optional[float]:
        try:
            if req_path == "/":
                idx = self.static_dir / "index.html"
                if not idx.exists():
                    return None
                mtimes = [idx.stat().st_mtime]
                for fname in ("styles.css", "theme_concrete_copper.css", "app.js"):
                    fpath = self.static_dir / fname
                    if fpath.exists():
                        mtimes.append(fpath.stat().st_mtime)
                js_dir = self.static_dir / "js"
                if js_dir.is_dir():
                    for js_file in js_dir.glob("*.js"):
                        mtimes.append(js_file.stat().st_mtime)
                return max(mtimes)
            if req_path in ("/app.js", "/static/app.js"):
                app_f = self.static_dir / "app.js"
                return app_f.stat().st_mtime if app_f.exists() else None
            if req_path.startswith(("/js/", "/static/js/")) and req_path.endswith(".js"):
                rel_name = req_path.split("/js/", 1)[1]
                if "/" not in rel_name and ".." not in rel_name:
                    js_f = self.static_dir / "js" / rel_name
                    return js_f.stat().st_mtime if js_f.exists() else None
        except OSError:
            return None
        return None

    @staticmethod
    def _ensure_vary_prefix_headers(raw_headers: list) -> list:
        out = []
        found = False
        for k, v in raw_headers:
            if k.lower() == b"vary":
                found = True
                existing = v.decode("latin-1")
                parts = [p.strip() for p in existing.split(",") if p.strip()]
                if not any(p.lower() == "x-forwarded-prefix" for p in parts):
                    parts.append("X-Forwarded-Prefix")
                out.append((k, ", ".join(parts).encode("latin-1")))
            else:
                out.append((k, v))
        if not found:
            out.append((b"vary", b"X-Forwarded-Prefix"))
        return out

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        req_path = str(scope.get("path") or "")
        needs_vary = req_path in ("/", "/app.js", "/static/app.js") or (
            req_path.startswith(("/js/", "/static/js/")) and req_path.endswith(".js")
        )
        prefix = ""
        for k, v in scope.get("headers") or ():
            if k.lower() == b"x-forwarded-prefix":
                prefix = v.decode("latin-1").strip().rstrip("/")
                break

        client = scope.get("client")
        peer_ip = str(client[0]).strip() if (client and len(client) > 0 and client[0]) else ""
        skip_rewrite = (
            not prefix
            or not re.fullmatch(r"/[A-Za-z0-9_/-]+", prefix)
            or not is_trusted_proxy_ip(peer_ip)
            or "/vendor/" in req_path
            or req_path.startswith("/static/assets/")
            or req_path.endswith("/api/v1/ping")
            or req_path.endswith("/api/v1/server-health")
            or req_path.endswith("/live/stream")
            or req_path.endswith("/logs/stream")
        )

        if skip_rewrite and not needs_vary:
            await self.app(scope, receive, send)
            return

        passthrough = False
        start_message: Optional[dict] = None
        body_chunks: list[bytes] = []

        async def send_wrapper(message: dict) -> None:
            nonlocal passthrough, start_message
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                if needs_vary:
                    raw_headers = self._ensure_vary_prefix_headers(raw_headers)
                if skip_rewrite:
                    passthrough = True
                    message = {**message, "headers": raw_headers}
                    await send(message)
                    return

                status_code = int(message.get("status", 200))
                ctype = ""
                for k, v in raw_headers:
                    if k.lower() == b"content-type":
                        ctype = v.decode("latin-1").lower()
                        break
                is_rewritable = (
                    not ctype.startswith("text/event-stream")
                    and status_code != 304
                    and (
                        ctype.startswith("text/html")
                        or ctype.startswith("application/json")
                        or "javascript" in ctype
                    )
                )
                if not is_rewritable:
                    passthrough = True
                    message = {**message, "headers": raw_headers}
                    await send(message)
                    return

                start_message = {**message, "headers": raw_headers}
                return

            if msg_type == "http.response.body":
                if passthrough or start_message is None:
                    await send(message)
                    return

                chunk = bytes(message.get("body") or b"")
                if chunk:
                    body_chunks.append(chunk)
                if message.get("more_body", False):
                    return

                raw_body = b"".join(body_chunks)
                static_mtime = self._get_static_cache_mtime(req_path)
                cache_key = (prefix, req_path)
                encoded = raw_body
                if static_mtime is not None and cache_key in self._cache and self._cache[cache_key][0] == static_mtime:
                    encoded = self._cache[cache_key][1]
                elif raw_body and (
                    b"/api/v1" in raw_body
                    or b"/static/" in raw_body
                    or b'"/static"' in raw_body
                    or b"'/static'" in raw_body
                    or b"`/static`" in raw_body
                ):
                    prefix_b = prefix.encode("utf-8")
                    for quote in (b'"', b"'", b"`"):
                        encoded = encoded.replace(quote + b"/api/v1", quote + prefix_b + b"/api/v1")
                        encoded = encoded.replace(quote + b"/static/", quote + prefix_b + b"/static/")
                        encoded = encoded.replace(quote + b"/static" + quote, quote + prefix_b + b"/static" + quote)
                    if static_mtime is not None and int(start_message.get("status", 200)) == 200:
                        self._cache[cache_key] = (static_mtime, encoded)

                new_headers = [
                    (k, v) for k, v in start_message["headers"] if k.lower() != b"content-length"
                ]
                new_headers = self._ensure_vary_prefix_headers(new_headers)
                new_headers.append((b"content-length", str(len(encoded)).encode("ascii")))
                await send({**start_message, "headers": new_headers})
                await send({"type": "http.response.body", "body": encoded, "more_body": False})
                return

            await send(message)

        await self.app(scope, receive, send_wrapper)


def create_app() -> FastAPI:
    """Создает и настраивает FastAPI приложение PrisonBot Dashboard."""
    app = FastAPI(
        title="PrisonBot Web Dashboard",
        version="2.0.0",
        docs_url="/docs" if settings.EXPOSE_API_DOCS else None,
        redoc_url="/redoc" if settings.EXPOSE_API_DOCS else None,
        openapi_url="/openapi.json" if settings.EXPOSE_API_DOCS else None,
        lifespan=lifespan,
    )

    from core.server_health import GameMaintenanceError

    @app.exception_handler(GameMaintenanceError)
    async def maintenance_exception_handler(request: Request, exc: GameMaintenanceError):
        logger.info("Game maintenance on %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Игровые сервера на технических работах",
                "maintenance": True,
                "active": False,
            },
        )

    @app.exception_handler(httpx.HTTPStatusError)
    async def upstream_http_status_handler(request: Request, exc: httpx.HTTPStatusError):
        status_code = exc.response.status_code if exc.response is not None else 502
        if status_code == 429:
            logger.warning(
                "Upstream HTTP 429 on %s %s: %s",
                request.method,
                request.url.path,
                exc,
            )
            return JSONResponse(
                status_code=429,
                content={
                    "detail": "Игровой сервер временно ограничил частоту запросов. Попробуйте через несколько секунд."
                },
            )
        return await unhandled_exception_handler(request, exc)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled server exception on %s %s", request.method, request.url.path)
        try:
            from core.admin_observer import emit_admin_event, sanitize_text
            tb_tail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)[-6:])
            emit_admin_event(
                "HTTP 500",
                f"{request.method} {sanitize_text(request.url.path, max_len=160)}",
                {"Тип": type(exc).__name__, "Фрагмент": sanitize_text(tb_tail, max_len=900)},
                level="ERROR",
            )
        except Exception:
            pass
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    static_dir = Path(__file__).resolve().parent / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    _prefix_rewrite_cache: dict = {}
    _index_html_cache: dict = {"mtime": None, "content": ""}

    @app.middleware("http")
    async def api_rate_limit_middleware(request: Request, call_next):
        if getattr(settings, "API_RATE_LIMIT_ENABLED", True):
            req_path = request.url.path or ""
            method = request.method.upper()
            if "/api/v1/" in req_path:
                from web.auth import api_post_rate_limiter, get_rate_limit_bucket_key, onboarding_rate_limiter
                is_onb = (
                    "/account/register" in req_path
                    or "/onboarding/" in req_path
                    or "/account/connect/" in req_path
                    or "/demo/" in req_path
                )
                if is_onb:
                    base_lim = int(getattr(settings, "API_ONBOARDING_RATE_LIMIT_PER_MIN", 15) or 15)
                    bucket_key, lim = get_rate_limit_bucket_key(request, category="onb", base_limit=base_lim)
                    ok, retry_after = onboarding_rate_limiter.check_and_record(bucket_key, limit=lim)
                    if not ok:
                        return JSONResponse(
                            status_code=429,
                            content={"detail": f"Слишком много запросов. Повторите через {retry_after} сек."},
                            headers={"Retry-After": str(retry_after)},
                        )
                elif method in ("POST", "PUT", "PATCH", "DELETE") and "/admin/" not in req_path:
                    base_lim = int(getattr(settings, "API_RATE_LIMIT_PER_MIN", 60) or 60)
                    bucket_key, lim = get_rate_limit_bucket_key(request, category="post", base_limit=base_lim)
                    ok, retry_after = api_post_rate_limiter.check_and_record(bucket_key, limit=lim)
                    if not ok:
                        return JSONResponse(
                            status_code=429,
                            content={"detail": f"Слишком много запросов. Повторите через {retry_after} сек."},
                            headers={"Retry-After": str(retry_after)},
                        )
        return await call_next(request)

    # Чистый ASGI middleware для переписывания /api/v1 и /static/ (регистрируется ДО GZipMiddleware).
    app.add_middleware(ForwardedPrefixMiddleware, static_dir=static_dir, cache=_prefix_rewrite_cache)

    # Security Headers middleware
    _ADMIN_CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    _WEBAPP_CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://telegram.org; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https:; "
        "font-src 'self' data:; "
        "connect-src 'self' https:; "
        "worker-src 'self' blob:; "
        "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    def _apply_security_headers(request: Request, response) -> None:
        if "server" in response.headers:
            del response.headers["server"]
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault("X-Robots-Tag", "noindex, nofollow, noarchive")

        req_path = request.url.path or ""
        is_admin_path = (
            req_path == "/admin"
            or req_path.startswith("/admin/")
            or req_path.endswith("/admin")
            or req_path.startswith("/api/v1/admin")
            or "/api/v1/admin/" in req_path
            or req_path.startswith("/api/admin")
            or "/api/admin/" in req_path
        )
        if is_admin_path:
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Content-Security-Policy", _ADMIN_CSP)
        else:
            response.headers.setdefault("Content-Security-Policy", _WEBAPP_CSP)

    @app.middleware("http")
    async def demo_readonly_middleware(request: Request, call_next):
        req_path = request.url.path or ""
        if "/api/" in req_path or req_path.startswith("/admin"):
            init_hdr = request.headers.get("X-Telegram-Init-Data")
            tok_hdr = request.headers.get("X-Admin-Token")
            if init_hdr and not tok_hdr:
                from web.auth import (
                    DEMO_READONLY_DETAIL,
                    is_demo_mutation_allowed,
                    is_demo_sensitive_get_blocked,
                    resolve_auth_principal,
                )
                principal = getattr(request.state, "principal", None)
                if principal is None:
                    principal = await resolve_auth_principal(request=request, x_telegram_init_data=init_hdr)
                    if principal is not None:
                        request.state.principal = principal
                if principal is not None and getattr(principal, "is_demo", False):
                    if not is_demo_mutation_allowed(request.method, req_path):
                        resp = JSONResponse(
                            status_code=403,
                            content={"detail": DEMO_READONLY_DETAIL, "is_demo": True},
                        )
                        _apply_security_headers(request, resp)
                        return resp
                    if is_demo_sensitive_get_blocked(req_path):
                        resp = JSONResponse(
                            status_code=403,
                            content={
                                "detail": "Демо-режим (только просмотр): доступ к разделу ограничен.",
                                "is_demo": True,
                            },
                        )
                        _apply_security_headers(request, resp)
                        return resp
        return await call_next(request)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        req_path = request.url.path or ""
        if req_path.startswith("/static/"):
            if _is_blocked_static_path(req_path):
                resp = JSONResponse(status_code=404, content={"detail": "Not found"})
                _apply_security_headers(request, resp)
                return resp
            if getattr(settings, "STATIC_HOTLINK_PROTECTION", True) and req_path.lower().endswith(_IMAGE_EXTENSIONS):
                req_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
                if not is_allowed_static_referer(request.headers.get("referer"), req_host):
                    resp = JSONResponse(status_code=403, content={"detail": "Forbidden"})
                    _apply_security_headers(request, resp)
                    return resp

        response = await call_next(request)
        _apply_security_headers(request, response)
        return response

    # Cache-Control headers: public for /static/assets/*, no-store for HTML, no-cache for JS/CSS
    @app.middleware("http")
    async def add_cache_control_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/static/assets/"):
            response.headers["Cache-Control"] = "public, max-age=86400"
        elif path in ("/", "/prison", "/prison/") or path.endswith(".html") and not path.startswith("/admin"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif path.endswith((".js", ".css")) or (path.startswith("/static/") and not path.startswith("/static/assets/")):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

    # CORS
    allowed_origins = [
        "https://zvezdoed.space",
        "http://127.0.0.1:8085",
        "http://localhost:8085",
    ]
    if settings.CORS_ORIGINS:
        for o in settings.CORS_ORIGINS.split(","):
            o_clean = o.strip().rstrip("/")
            if o_clean and o_clean not in allowed_origins:
                allowed_origins.append(o_clean)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-Admin-Token",
            "X-Telegram-Init-Data",
            "X-Requested-With",
        ],
    )

    # GZip compression (70-85% reduction for JSON/JS/CSS), но пропускает SSE /live/stream без буферизации
    app.add_middleware(SSEAwareGZipMiddleware, minimum_size=500)

    # REST API
    app.include_router(public_router)
    app.include_router(api_router)
    app.include_router(admin_auth_router)
    app.include_router(admin_router)
    app.include_router(admin_billing_router)
    app.include_router(storefront_router)
    app.include_router(billing_router)

    # Static files directory (created above)
    local_assets_root = (static_dir / "assets").resolve()

    # Direct fallback for /assets/... requests from browser (local static assets first, then game CDN proxy)
    @app.get("/assets/{rest_path:path}")
    async def root_assets_proxy(request: Request, rest_path: str):
        from fastapi.responses import FileResponse
        try:
            candidate = (local_assets_root / rest_path).resolve()
            if candidate.is_relative_to(local_assets_root) and candidate.is_file():
                return FileResponse(candidate, headers={"Cache-Control": "public, max-age=86400"})
        except Exception:
            pass
        try:
            thumb_val = int(request.query_params.get("thumb", 0) or 0)
        except (TypeError, ValueError):
            thumb_val = 0
        return await proxy_game_asset(request=request, path=f"assets/{rest_path}", thumb=thumb_val)

    @app.get("/robots.txt", include_in_schema=False)
    async def serve_robots_txt():
        return PlainTextResponse("User-agent: *\nDisallow: /\n", media_type="text/plain")

    @app.get("/favicon.ico")
    async def serve_favicon():
        ico_file = static_dir / "favicon.ico"
        if not ico_file.exists():
            return HTMLResponse("Not found", status_code=404)
        from fastapi.responses import FileResponse
        return FileResponse(
            ico_file,
            media_type="image/x-icon",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    # Direct hashed asset cache route (local dev + Nginx @prison_asset_miss fallback)
    @app.get("/assets_cache/{filename}")
    async def root_assets_cache(request: Request, filename: str, path: Optional[str] = None, url: Optional[str] = None):
        from web.routes import serve_direct_cached_asset
        return await serve_direct_cached_asset(filename=filename, path=path, url=url, request=request)

    @app.get("/sw.js")
    async def serve_service_worker():
        sw_file = static_dir / "sw.js"
        if not sw_file.exists():
            return HTMLResponse("Not found", status_code=404)
        from fastapi.responses import FileResponse
        return FileResponse(
            sw_file,
            media_type="application/javascript",
            headers={
                "Cache-Control": "no-cache, must-revalidate",
                "Service-Worker-Allowed": "/",
            },
        )

    _NO_STORE_HTML_HEADERS = {
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    # Dynamic index.html route with auto-versioning (?v=<mtime>) and RAM cache
    @app.get("/", response_class=HTMLResponse)
    @app.get("/prison", response_class=HTMLResponse)
    @app.get("/prison/", response_class=HTMLResponse)
    async def serve_index():
        index_file = static_dir / "index.html"
        if not index_file.exists():
            return HTMLResponse("Not found", status_code=404)
        styles_file = static_dir / "styles.css"
        theme_cc_file = static_dir / "theme_concrete_copper.css"
        app_file = static_dir / "app.js"
        mtimes = [index_file.stat().st_mtime]
        if styles_file.exists():
            mtimes.append(styles_file.stat().st_mtime)
        if theme_cc_file.exists():
            mtimes.append(theme_cc_file.stat().st_mtime)
        if app_file.exists():
            mtimes.append(app_file.stat().st_mtime)
        for extra_name in ("sw.js", "spine_room_player.js"):
            extra_f = static_dir / extra_name
            if extra_f.exists():
                mtimes.append(extra_f.stat().st_mtime)
        for th_file in static_dir.glob("theme_*.css"):
            mtimes.append(th_file.stat().st_mtime)
        js_dir = static_dir / "js"
        if js_dir.is_dir():
            for js_file in js_dir.glob("*.js"):
                mtimes.append(js_file.stat().st_mtime)
        max_mtime = max(mtimes)
        if _index_html_cache.get("mtime") == max_mtime and _index_html_cache.get("content"):
            return HTMLResponse(content=_index_html_cache["content"], headers=dict(_NO_STORE_HTML_HEADERS))

        from core.version import get_frontend_hash
        content = index_file.read_text(encoding="utf-8")
        v_tag = str(int(max_mtime))
        content = re.sub(r'styles\.css(?:\?v=[^"\'\s>]+)?', f'styles.css?v={v_tag}', content)
        content = re.sub(r'theme_concrete_copper\.css(?:\?v=[^"\'\s>]+)?', f'theme_concrete_copper.css?v={v_tag}', content)
        content = re.sub(r'app\.js(?:\?v=[^"\'\s>]+)?', f'app.js?v={v_tag}', content)
        content = re.sub(r'(js/[A-Za-z0-9_]+\.js)(?:\?v=[^"\'\s>]+)?', rf'\1?v={v_tag}', content)
        fe_hash = get_frontend_hash()
        hash_script = f'<script>window.__INITIAL_FRONTEND_HASH__={json.dumps(fe_hash)};</script>'
        if "</head>" in content:
            content = content.replace("</head>", f"  {hash_script}\n</head>", 1)
        _index_html_cache["mtime"] = max_mtime
        _index_html_cache["content"] = content
        return HTMLResponse(content=content, headers=dict(_NO_STORE_HTML_HEADERS))

    _admin_html_cache: Dict[str, Any] = {"mtime": None, "content": None}

    @app.get("/admin", response_class=HTMLResponse)
    @app.get("/admin/", response_class=HTMLResponse)
    async def serve_admin_index(request: Request):
        admin_index = static_dir / "admin" / "index.html"
        if not admin_index.exists():
            return HTMLResponse("Admin panel not found", status_code=404)
        admin_css = static_dir / "admin" / "admin.css"
        admin_js = static_dir / "admin" / "admin.js"
        admin_billing_js = static_dir / "admin" / "admin_billing.js"
        mtimes = [admin_index.stat().st_mtime]
        if admin_css.exists():
            mtimes.append(admin_css.stat().st_mtime)
        if admin_js.exists():
            mtimes.append(admin_js.stat().st_mtime)
        if admin_billing_js.exists():
            mtimes.append(admin_billing_js.stat().st_mtime)
        max_mtime = max(mtimes)
        v_tag = str(int(max_mtime))
        if _admin_html_cache.get("mtime") == max_mtime and _admin_html_cache.get("content"):
            base_content = _admin_html_cache["content"]
        else:
            raw_content = admin_index.read_text(encoding="utf-8")
            raw_content = re.sub(r'admin\.css(?:\?v=[^"\'\s>]+)?', f'admin.css?v={v_tag}', raw_content)
            raw_content = re.sub(r'admin\.js(?:\?v=[^"\'\s>]+)?', f'admin.js?v={v_tag}', raw_content)
            raw_content = re.sub(r'admin_billing\.js(?:\?v=[^"\'\s>]+)?', f'admin_billing.js?v={v_tag}', raw_content)
            _admin_html_cache["mtime"] = max_mtime
            _admin_html_cache["content"] = raw_content
            base_content = raw_content
        fwd_prefix = str(request.headers.get("x-forwarded-prefix", "") or "").rstrip("/")
        if not fwd_prefix:
            raw_path = str(request.url.path or "")
            idx = raw_path.find("/admin")
            if idx > 0:
                fwd_prefix = raw_path[:idx].rstrip("/")
        content = base_content.replace("__ADMIN_PREFIX__", fwd_prefix)
        return HTMLResponse(content=content, headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static_assets")
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static_root")

    return app


app = create_app()
