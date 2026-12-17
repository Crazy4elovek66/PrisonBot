from __future__ import annotations

import asyncio
import re
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
from sqlalchemy import func, select

from core.admin_logs import admin_log_buffer, iter_sanitized_logs_since, sanitize_log_message
from core.admin_telemetry import (
    build_metrics_hourly_and_anomalies,
    collect_admin_stats,
    collect_global_candidates_summary,
    collect_system_telemetry,
    fetch_system_metrics_history,
    find_nearest_metric,
)
from core.config import settings
from core.database import get_engine, get_session
from core.models import Account, ActionLog, BotConfig, Notification, SessionData
from core.version import get_version_info

MSK_TZ = timezone(timedelta(hours=3))

BOSS_MODE_RU: Dict[str, str] = {
    "pacansky": "Пацанский",
    "blotnoy": "Блатной",
    "avtoritetny": "Авторитетный",
    "vorovskoy": "Воровской",
    "odin": "В одного",
}

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MOZILLA_TAIL_RE = re.compile(r"\s*For more information check:\s*https?://\S+", re.IGNORECASE)
_HTTPX_CLIENT_ERR_RE = re.compile(
    r"(?:Client|Server)\s+error\s+'(\d{3})\s+[^']*'\s+for\s+url\s+'([^']+)'",
    re.IGNORECASE,
)
_AUTH_BEARER_RE = re.compile(r"(Authorization:\s*Bearer\s+)\S+", re.IGNORECASE)
_BEARER_LONG_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.=]{16,}", re.IGNORECASE)
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:token|access_token|refresh_token|secret|key|auth|session_string|initData)=)[^&\s\"'`]+",
    re.IGNORECASE,
)
_KV_SECRET_RE = re.compile(
    r"(\b(?:token|access_token|refresh_token|secret|session_string|tgWebAppData|initData)\s*=\s*)[^\s&\"'`]+",
    re.IGNORECASE,
)
_DSN_PASS_RE = re.compile(r"(postgresql(?:\+\w+)?://[^:\s]+:)[^@\s]+(@)", re.IGNORECASE)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}")


def collect_memory_diagnostics() -> Dict[str, Any]:
    """Собирает компактную телеметрию памяти процесса, размеров кэшей и пула соединений БД."""
    rss_mb = 0.0
    try:
        import psutil
        rss_mb = round(psutil.Process().memory_info().rss / (1024.0 * 1024.0), 2)
    except Exception:
        try:
            import resource
            import sys
            ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            # На macOS ru_maxrss в байтах, на Linux — в КБ
            rss_mb = round(ru / (1024.0 * 1024.0) if sys.platform == "darwin" else ru / 1024.0, 2)
        except Exception:
            rss_mb = 0.0

    active_runtimes = 0
    try:
        from core.runtime_registry import runtime_registry
        active_runtimes = len(runtime_registry.all_runtimes())
    except Exception:
        pass

    caches: Dict[str, Any] = {}
    try:
        from web.deps import _flight_cache, _last_live_biz_data, _last_live_player_data
        caches["single_flight_cache"] = _flight_cache.stats()
        caches["last_live_player_data"] = len(_last_live_player_data)
        caches["last_live_biz_data"] = len(_last_live_biz_data)
    except Exception:
        pass
    try:
        from workers.boss.summon import _INSUFFICIENT_FUNDS_COOLDOWN, _TEMP_BUY_COOLDOWN
        caches["temp_buy_cooldown"] = len(_TEMP_BUY_COOLDOWN)
        caches["insufficient_funds_cooldown"] = len(_INSUFFICIENT_FUNDS_COOLDOWN)
    except Exception:
        pass
    try:
        from core.state_hub import state_hub
        caches["state_hub_accounts"] = len(getattr(state_hub, "_slices", {}))
    except Exception:
        pass

    db_pool: Dict[str, Any] = {"pool_type": "unknown", "size": 0, "checkedin": 0, "checkedout": 0, "overflow": 0}
    try:
        eng = get_engine()
        pool = getattr(eng, "pool", None)
        if pool is not None:
            db_pool["pool_type"] = type(pool).__name__
            for attr in ("size", "checkedin", "checkedout", "overflow"):
                fn = getattr(pool, attr, None)
                if callable(fn):
                    try:
                        db_pool[attr] = int(fn())
                    except Exception:
                        pass
    except Exception:
        pass

    asyncio_tasks_total = 0
    asyncio_tasks_top: List[Dict[str, Any]] = []
    try:
        from collections import Counter
        all_tasks = list(asyncio.all_tasks())
        asyncio_tasks_total = len(all_tasks)
        task_counts: Counter = Counter()
        for t in all_tasks:
            t_name = str(t.get_name() or "").strip() if hasattr(t, "get_name") else ""
            if not t_name or t_name.startswith("Task-"):
                coro = t.get_coro() if hasattr(t, "get_coro") else None
                t_name = str(getattr(coro, "__qualname__", None) or getattr(coro, "__name__", None) or type(coro).__name__)
            task_counts[t_name] += 1
        asyncio_tasks_top = [{"name": n, "count": c} for n, c in task_counts.most_common(5)]
    except Exception:
        pass

    return {
        "rss_mb": rss_mb,
        "active_runtimes": active_runtimes,
        "caches": caches,
        "db_pool": db_pool,
        "asyncio_tasks_total": asyncio_tasks_total,
        "asyncio_tasks_top": asyncio_tasks_top,
    }


def translate_boss_mode_ru(mode: Optional[str]) -> str:
    raw = str(mode or "").strip()
    if not raw:
        return ""
    return BOSS_MODE_RU.get(raw.lower(), raw)


def sanitize_guard_reason(raw_reason: Optional[str]) -> str:
    """Очищает технические хвосты httpx/URL и длинные строки из причин предохранителей."""
    s = str(raw_reason or "").strip()
    if not s:
        return "Запрос отклонен сервером игры"

    # Убираем prefix вида contract_error (...) если внутри httpx-строка
    if s.startswith("contract_error (") and s.endswith(")"):
        s = s[len("contract_error (") : -1].strip()

    s = _MOZILLA_TAIL_RE.sub("", s).strip()

    m = _HTTPX_CLIENT_ERR_RE.search(s)
    if m:
        code = m.group(1)
        url_str = m.group(2)
        try:
            path = urlparse(url_str).path or url_str
        except Exception:
            path = url_str
        tail = s[m.end() :].strip(" :;-")
        msg = tail if tail else "Запрос отклонен сервером игры"
        s = f"HTTP {code} ({path}): {msg}"

    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 180:
        s = s[:177].rstrip() + "..."
    return s


def format_http_error_short(exc: BaseException) -> str:
    """Форматирует исключение (включая httpx.HTTPStatusError) в компактную читаемую строку без Mozilla-ссылок."""
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        resp = exc.response
        code = int(resp.status_code)
        msg = ""
        try:
            data = resp.json()
            if isinstance(data, dict):
                for key in ("message", "error", "detail", "title"):
                    val = data.get(key)
                    if isinstance(val, str) and val.strip():
                        msg = val.strip()
                        break
        except Exception:
            pass
        if not msg:
            try:
                raw_txt = _HTML_TAG_RE.sub(" ", resp.text or "")
                raw_txt = re.sub(r"\s+", " ", raw_txt).strip()
                if raw_txt:
                    msg = raw_txt[:140]
            except Exception:
                msg = ""
        if not msg:
            msg = "Запрос отклонен сервером игры"
        out = f"HTTP {code}: {msg}"
        return out[:180] if len(out) > 180 else out

    return sanitize_guard_reason(str(exc))


def redact_snapshot_secrets(text: str) -> str:
    """Гарантированно маскирует все токены, пароли DSN и секреты конфигурации в .md слепке."""
    s = str(text or "")
    for secret_val in (
        getattr(settings, "WEB_ADMIN_TOKEN", None),
        getattr(settings, "TG_BOT_TOKEN", None),
        getattr(settings, "TG_API_HASH", None),
    ):
        sec = str(secret_val or "").strip()
        if sec and len(sec) >= 4:
            s = s.replace(sec, "<REDACTED>")

    s = _AUTH_BEARER_RE.sub(r"\1<REDACTED>", s)
    s = _BEARER_LONG_RE.sub(r"\1<REDACTED>", s)
    s = _QUERY_SECRET_RE.sub(r"\1<REDACTED>", s)
    s = _KV_SECRET_RE.sub(r"\1<REDACTED>", s)
    s = _DSN_PASS_RE.sub(r"\1<REDACTED>\2", s)
    s = _JWT_RE.sub("<REDACTED>", s)
    s = re.sub(r"(\bbot)\d+:[A-Za-z0-9_-]{20,}", r"\1<REDACTED_TG_TOKEN>", s, flags=re.IGNORECASE)
    return s


def _fmt_uptime_short(sec: Any) -> str:
    try:
        s = max(0, int(sec or 0))
    except (TypeError, ValueError):
        return "-"
    d = s // 86400
    h = (s % 86400) // 3600
    m = (s % 3600) // 60
    return f"{d}д {h}ч {m}м" if d > 0 else f"{h}ч {m}м"


def _fmt_dt_msk(dt: Optional[datetime]) -> str:
    if dt is None:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(MSK_TZ).strftime("%H:%M %d.%m.%Y")


def _fmt_dt_msk_iso(val: Any) -> str:
    if not val:
        return "-"
    if isinstance(val, datetime):
        dt = val
    else:
        raw = str(val).strip()
        if not raw:
            return "-"
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return str(val)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(MSK_TZ).strftime("%H:%M:%S %d.%m.%Y МСК")


_HTTPX_REQ_RE = re.compile(
    r'HTTP Request:\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(\S+)\s+"HTTP/[^"]+\s+(\d{3})',
    re.IGNORECASE,
)
_HTTP_ERR_STATUS_RE = re.compile(r'"HTTP/[^"]+\s+([45]\d{2})\b|\bHTTP\s+([45]\d{2})\b', re.IGNORECASE)
_NUM_SEG_RE = re.compile(r"/\d+(?=/|$)")
_NUM_NORM_RE = re.compile(r"\b\d+\b")
_MAX_SNAPSHOT_BYTES = 1_500_000


def _normalize_http_endpoint(raw_url: str) -> str:
    try:
        parsed = urlparse(raw_url)
        path = parsed.path or raw_url
    except Exception:
        path = raw_url.split("?")[0]
    path = sanitize_log_message(path)
    path = _NUM_SEG_RE.sub("/{id}", path)
    return path[:120]


def _normalize_error_signature(logger_name: str, msg: str) -> str:
    first_line = str(msg or "").splitlines()[0] if msg else ""
    first_line = sanitize_log_message(first_line)
    sig = _NUM_NORM_RE.sub("{n}", first_line)
    sig = re.sub(r"\s+", " ", sig).strip()
    if len(sig) > 130:
        sig = sig[:127] + "..."
    return f"{logger_name}: {sig}" if logger_name else sig


def _is_routine_noise(logger_name: str, level: str, msg: str) -> bool:
    lvl = level.upper()
    if lvl in ("WARNING", "ERROR", "CRITICAL"):
        return False
    low_logger = logger_name.lower()
    if "httpx" in low_logger and "HTTP Request:" in msg and '"HTTP/' in msg and ' 200 ' in msg:
        return True
    if "apscheduler.executors" in low_logger and ("Running job" in msg or "executed successfully" in msg):
        return True
    if "apscheduler.scheduler" in low_logger and ("Adding job tentatively" in msg or "Added job " in msg):
        return True
    if "workers.boss_worker" in low_logger:
        if (
            "Активен бой с боссом! Оставшееся HP:" in msg
            or "Цикл проверки боссов завершен" in msg
            or "Запуск цикла проверки боссов" in msg
            or "Пропуск босса #" in msg
            or "Планировщик на паузе. Пропуск боссов." in msg
            or ("Авто-рукопашка: удар" in msg and "на КД" in msg)
        ):
            return True
    if "core.scheduler" in low_logger and "Следующий цикл PrisonWorker назначен через" in msg:
        return True
    if "Запуск цикла" in msg or "Завершение цикла" in msg or ("=== [Аккаунт" in msg and "Запуск цикла" in msg):
        return True
    return False


_CLIENT_HTTP_PATH_RE = re.compile(r"API\s+\d{3}\s+на\s+([^\s:]+)", re.IGNORECASE)


def analyze_24h_logs_streaming(
    since_utc: datetime,
    *,
    log_path: Optional[Path] = None,
    max_lines: int = 15000,
) -> Dict[str, Any]:
    """
    Выполняет однопроходный потоковый анализ суточных логов без загрузки файлов в память.
    Возвращает HTTP-сводку, уникальные сбои + контекст (8 до / 5 после),
    отфильтрованную ленту значимых событий (до 1500) и свежий сырой хвост (250 строк).
    """
    prev_window: Deque[str] = deque(maxlen=8)
    tail_lines: Deque[str] = deque(maxlen=250)
    http_stats: Dict[Tuple[str, str], Dict[str, int]] = {}
    sig_groups: Dict[str, Dict[str, Any]] = {}
    incidents_by_sig: Dict[str, Dict[str, Any]] = {}
    open_after_captures: List[Dict[str, Any]] = []
    significant_events: List[str] = []
    total_lines_scanned = 0
    last_httpx_err: Optional[Dict[str, Any]] = None
    last_entry_ts: Optional[datetime] = None

    for entry in iter_sanitized_logs_since(
        since_utc,
        log_path=log_path,
        max_lines=max_lines if max_lines > 0 else None,
    ):
        total_lines_scanned += 1
        ts_dt: datetime = entry["ts_dt"]
        if last_entry_ts is None or ts_dt > last_entry_ts:
            last_entry_ts = ts_dt
        ts_msk_str = ts_dt.astimezone(MSK_TZ).strftime("%d.%m %H:%M:%S")
        lvl = str(entry.get("level") or "INFO").upper()
        lgr = str(entry.get("logger") or "root")
        msg = str(entry.get("message") or "")
        raw_fmt = f"[{ts_msk_str}] [{lvl}] {lgr}: {sanitize_log_message(msg.splitlines()[0] if msg else '')}"

        for inc in list(open_after_captures):
            inc["after_lines"].append(raw_fmt)
            if len(inc["after_lines"]) >= 5:
                open_after_captures.remove(inc)

        tail_lines.append(sanitize_log_message(str(entry.get("raw") or raw_fmt)))

        m_http = _HTTPX_REQ_RE.search(msg)
        http_err_path: Optional[str] = None
        if m_http:
            method = m_http.group(1).upper()
            norm_path = _normalize_http_endpoint(m_http.group(2))
            code = int(m_http.group(3))
            bucket = http_stats.setdefault(
                (method, norm_path),
                {"method": method, "endpoint": norm_path, "total": 0, "c2xx": 0, "c4xx": 0, "c5xx": 0, "c429": 0},
            )
            bucket["total"] += 1
            if 200 <= code < 300:
                bucket["c2xx"] += 1
            elif 400 <= code < 500:
                bucket["c4xx"] += 1
                http_err_path = norm_path
                if code == 429:
                    bucket["c429"] += 1
            elif 500 <= code < 600:
                bucket["c5xx"] += 1
                http_err_path = norm_path

        is_http_err = bool(_HTTP_ERR_STATUS_RE.search(msg))
        has_tb = "Traceback (most recent call last)" in msg
        if lvl in ("WARNING", "ERROR", "CRITICAL") or is_http_err or has_tb:
            eff_lvl = lvl if lvl in ("WARNING", "ERROR", "CRITICAL") else "ERROR"
            merged_before: Optional[List[str]] = None

            if "client.http_client" in lgr.lower() and last_httpx_err is not None:
                m_cli = _CLIENT_HTTP_PATH_RE.search(msg)
                cli_path = _normalize_http_endpoint(m_cli.group(1)) if m_cli else ""
                delta_s = (ts_dt - last_httpx_err["ts_dt"]).total_seconds()
                if 0 <= delta_s <= 2.0 and (not cli_path or cli_path == last_httpx_err["path"]):
                    prev_sig = last_httpx_err["sig"]
                    prev_grp = sig_groups.get(prev_sig)
                    if prev_grp is not None:
                        if prev_grp["count"] <= 1:
                            sig_groups.pop(prev_sig, None)
                        else:
                            prev_grp["count"] -= 1
                    prev_inc = incidents_by_sig.pop(prev_sig, None)
                    if prev_inc is not None:
                        merged_before = list(prev_inc.get("before_lines") or [])
                        if prev_inc in open_after_captures:
                            open_after_captures.remove(prev_inc)
                    last_httpx_err = None

            sig = _normalize_error_signature(lgr, msg)
            grp = sig_groups.get(sig)
            if grp is None:
                sig_groups[sig] = {
                    "level": eff_lvl,
                    "count": 1,
                    "first_ts": ts_dt,
                    "last_ts": ts_dt,
                    "signature": sig,
                }
            else:
                grp["count"] += 1
                if eff_lvl in ("ERROR", "CRITICAL"):
                    grp["level"] = eff_lvl
                if ts_dt < grp["first_ts"]:
                    grp["first_ts"] = ts_dt
                if ts_dt > grp["last_ts"]:
                    grp["last_ts"] = ts_dt

            err_body = f"[{ts_msk_str}] [{eff_lvl}] {lgr}: {sanitize_log_message(msg)}"
            inc_obj = {
                "ts_dt": ts_dt,
                "time_msk": ts_msk_str,
                "level": eff_lvl,
                "signature": sig,
                "before_lines": merged_before if merged_before is not None else list(prev_window),
                "error_line": err_body,
                "after_lines": [],
            }
            incidents_by_sig[sig] = inc_obj
            open_after_captures.append(inc_obj)

            if "httpx" in lgr.lower() and (http_err_path or is_http_err):
                last_httpx_err = {"ts_dt": ts_dt, "path": http_err_path or "", "sig": sig}
            elif "client.http_client" not in lgr.lower():
                last_httpx_err = None

        if not _is_routine_noise(lgr, lvl, msg):
            significant_events.append(raw_fmt)

        prev_window.append(raw_fmt)

    if log_path is None and (
        last_entry_ts is None or (datetime.now(timezone.utc) - last_entry_ts).total_seconds() > 300.0
    ):
        try:
            import shutil
            import subprocess
            if shutil.which("journalctl"):
                proc = subprocess.run(
                    ["journalctl", "-u", "prisonbot.service", "-n", "250", "--no-pager", "-o", "short-iso"],
                    capture_output=True,
                    text=True,
                    timeout=1.0,
                )
                if proc.returncode == 0 and proc.stdout:
                    for jline in proc.stdout.splitlines():
                        clean_j = sanitize_log_message(jline.strip())
                        if clean_j:
                            tail_lines.append(clean_j)
                            significant_events.append(clean_j)
        except Exception:
            pass

    if len(significant_events) > 1500:
        omitted = len(significant_events) - 1500
        significant_events = (
            significant_events[:150]
            + [f"... [пропущено {omitted} промежуточных событий для компактности] ..."]
            + significant_events[-1350:]
        )

    if not http_stats and log_path is None:
        try:
            from client.http_client import get_http_traffic_summary_24h
            for row in get_http_traffic_summary_24h(since_utc):
                http_stats[(row["method"], row["endpoint"])] = dict(row)
        except Exception:
            pass
    http_sorted = sorted(http_stats.values(), key=lambda x: (-x["total"], x["endpoint"]))
    sig_sorted = sorted(sig_groups.values(), key=lambda x: (-x["count"], -x["last_ts"].timestamp()))
    incidents_sorted = sorted(incidents_by_sig.values(), key=lambda x: x["ts_dt"])[-15:]

    return {
        "total_lines_scanned": total_lines_scanned,
        "http_summary": http_sorted,
        "error_signatures": sig_sorted,
        "incidents": incidents_sorted,
        "significant_events": significant_events,
        "raw_tail": list(tail_lines),
    }


async def build_admin_diagnostic_snapshot_md(
    engine: Optional[Any] = None,
    *,
    log_limit: int = 1000,
    user_actions_limit: int = 50,
    errors_limit: int = 40,
    account_id: int = 1,
    guards_snapshot: Optional[List[Dict[str, Any]]] = None,
    modules_snapshot: Optional[List[Dict[str, Any]]] = None,
    log_path: Optional[Path] = None,
) -> str:
    """
    Собирает единый диагностический слепок админ-панели в формате Markdown со строгой очисткой секретов.
    """
    eng = engine or get_engine()
    now_utc = datetime.now(timezone.utc)
    now_msk = now_utc.astimezone(MSK_TZ)
    ver_info = get_version_info()

    from bot.handlers import bot_context

    hub = getattr(bot_context, "state_hub", None)
    if hub is None:
        try:
            from core.state_hub import state_hub
            hub = state_hub
        except Exception:
            hub = None

    shm = getattr(bot_context, "server_health", None)
    if shm is None:
        try:
            from core.server_health import server_health_monitor
            shm = server_health_monitor
        except Exception:
            shm = None

    acm = None
    try:
        from core.asset_cache import get_asset_cache_manager
        acm = get_asset_cache_manager()
    except Exception:
        acm = None

    scheduler = getattr(bot_context, "scheduler", None)

    io_timeout = float(getattr(settings, "SNAPSHOT_IO_TIMEOUT_SEC", 15))
    try:
        telemetry = await asyncio.wait_for(
            collect_system_telemetry(
                db_engine=eng,
                state_hub=hub,
                asset_cache_manager=acm,
                health_monitor=shm,
                scheduler=scheduler,
            ),
            timeout=min(io_timeout, 5.0),
        )
    except Exception:
        telemetry = {"host": {}, "obwakbot": {}, "other_services": {"services": []}, "table_counts": {}}
    gc = await collect_global_candidates_summary(eng)
    stats = await collect_admin_stats(eng, range_key="24h", account_id=account_id)

    # Запросы к БД (только безопасные поля без encrypted/phone/tokens)
    accounts_rows: List[Account] = []
    configs_by_acc: Dict[int, BotConfig] = {}
    auth_acc_ids: set = set()
    error_logs: List[ActionLog] = []
    user_notifs: List[Notification] = []

    try:
        from core.db.accounts_repo import get_account_classification_stats
        acc_stats = await get_account_classification_stats(engine=engine)
        auth_acc_ids = set(acc_stats.get("authorized_ids") or set())

        async with get_session(eng) as session:
            accounts_rows = list(
                (
                    await session.execute(
                        select(Account).where(Account.status != "deleted").order_by(Account.id.asc())
                    )
                ).scalars().all()
            )
            cfgs = (await session.execute(select(BotConfig))).scalars().all()
            configs_by_acc = {int(c.account_id): c for c in cfgs}

            raw_error_logs = list(
                (
                    await session.execute(
                        select(ActionLog)
                        .where(ActionLog.success.is_(False))
                        .order_by(ActionLog.created_at.desc(), ActionLog.id.desc())
                        .limit(max(20, min(250, int(errors_limit) * 3)))
                    )
                )
                .scalars()
                .all()
            )
            error_logs = []
            _skip_err_markers = (
                "reward not claimed",
                "сессия не найдена или завершена",
                "session not found",
                "не хватает ключей",
                "daily_limit_reached",
            )
            for el in raw_error_logs:
                act_low = str(getattr(el, "action_type", "") or "").lower()
                if act_low == "boss_preset_step_skip":
                    continue
                det = el.details if isinstance(el.details, dict) else {}
                msg_low = str(det.get("error") or det.get("reason") or det.get("message") or "").lower()
                if any(m in msg_low for m in _skip_err_markers):
                    continue
                if act_low in ("buy_baul", "upgrade_business") and int(getattr(el, "status_code", 0) or 0) == 400:
                    continue
                error_logs.append(el)
                if len(error_logs) >= max(1, min(100, int(errors_limit))):
                    break
            user_notifs = list(
                (
                    await session.execute(
                        select(Notification)
                        .order_by(Notification.created_at.desc(), Notification.id.desc())
                        .limit(max(1, min(200, int(user_actions_limit))))
                    )
                )
                .scalars()
                .all()
            )
    except Exception:
        pass

    host = telemetry.get("host") or telemetry.get("system") or {}
    obw = telemetry.get("obwakbot") or telemetry.get("process") or {}
    other = telemetry.get("other_services") or {}
    maint = telemetry.get("maintenance") or obw.get("maintenance") or {}

    lines: List[str] = []
    lines.append("# Диагностический слепок Общак Бот")
    lines.append("")
    lines.append("## 1. Шапка слепка")
    lines.append(f"- Версия: `v{ver_info.get('version', '3.0.0')}`")
    lines.append(f"- Сформирован (МСК): `{now_msk.strftime('%H:%M:%S %d.%m.%Y')} МСК`")
    lines.append(f"- Сформирован (UTC): `{now_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}`")
    lines.append(f"- Аптайм процесса: `{_fmt_uptime_short(obw.get('uptime_seconds'))}`")
    lines.append(f"- Статус игрового сервера: `{'TECH_MAINTENANCE' if maint.get('is_maintenance') else 'OK'}`")
    lines.append("")

    lines.append("## 2. Система и Сервис")
    lines.append(
        f"- **Сервер (VPS):** `{host.get('hostname', '-')}` ({host.get('os', '-')}, {host.get('arch', '-')}), "
        f"CPU: {host.get('cpu_cores', '-')} ядер / {host.get('cpu_percent', '-')}%, "
        f"LA: {host.get('load_avg', '-')}, "
        f"RAM: {host.get('mem_used_mb', '-')}/{host.get('mem_total_mb', '-')} МБ ({host.get('mem_percent', '-')}%) | "
        f"Swap: {host.get('swap_used_mb', '-')}/{host.get('swap_total_mb', '-')} МБ, "
        f"Диск: свободно {host.get('disk_free_gb', '-')} ГБ (занято {host.get('disk_used_pct', '-')}%), "
        f"Uptime хоста: {_fmt_uptime_short(host.get('uptime_seconds'))}"
    )
    lines.append(
        f"- **Общак Бот:** PID `{obw.get('pid', '-')}`, CPU `{obw.get('cpu_percent', '-')}%`, "
        f"RAM RSS/VMS `{obw.get('ram_rss_mb', obw.get('rss_mb', '-'))}/{obw.get('ram_vms_mb', obw.get('vms_mb', '-'))} МБ` ({obw.get('ram_percent', '-')}%), "
        f"потоки `{obw.get('threads', '-')}`, FD `{obw.get('open_fds', '-')}`, "
        f"БД `{obw.get('db_size_mb', '-')}` МБ, кэш ассетов `{obw.get('asset_cache_mb', '-')}` МБ ({obw.get('asset_cache_files', 0)} ф.), "
        f"сессии `{obw.get('sessions_dir_mb', '-')}` МБ, задачи `{obw.get('scheduler_jobs', 0)}`, "
        f"SSE `{obw.get('hub_sse_clients', 0)}/{obw.get('admin_log_sse_clients', 0)}`"
    )
    try:
        from core.db.engine import get_db_pool_stats
        pool_st = get_db_pool_stats(eng)
        lines.append(
            f"- **Пул БД:** `{pool_st.get('checked_out', 0)}/{pool_st.get('max_capacity', 0)}` активных "
            f"(pool `{pool_st.get('pool_size', 0)}`, overflow `{pool_st.get('overflow', 0)}`, "
            f"checked_in `{pool_st.get('checked_in', 0)}`, загрузка `{pool_st.get('usage_pct', 0.0)}%`, "
            f"класс `{pool_st.get('pool_class', '-')}`)"
        )
    except Exception:
        pass
    srv_items = list(other.get("services") or [])
    if other.get("other_summary"):
        srv_items.append(other["other_summary"])
    if srv_items:
        lines.append("")
        lines.append("| Сервис / Проект | Процессов | Статус | CPU % | RAM |")
        lines.append("|---|---:|---|---:|---:|")
        for s in srv_items:
            lines.append(
                f"| {s.get('service_name', '-')} | {s.get('process_count', 1)} | {s.get('status', 'running')} | "
                f"{s.get('cpu_percent', 0)}% | {s.get('ram_mb', 0)} МБ ({s.get('ram_percent', 0)}%) |"
            )
    lines.append("")

    mem_diag = collect_memory_diagnostics()
    lines.append("## 2b. Диагностика памяти и пула БД (`memory_diagnostics`)")
    lines.append(
        f"- RSS процесса: `{mem_diag['rss_mb']} МБ`, активных рантаймов: `{mem_diag['active_runtimes']}`"
    )
    lines.append(
        f"- Пул БД (`{mem_diag['db_pool'].get('pool_type', '-')}`): "
        f"size=`{mem_diag['db_pool'].get('size', 0)}`, "
        f"checkedin=`{mem_diag['db_pool'].get('checkedin', 0)}`, "
        f"checkedout=`{mem_diag['db_pool'].get('checkedout', 0)}`, "
        f"overflow=`{mem_diag['db_pool'].get('overflow', 0)}`"
    )
    lines.append(f"- Кэши в памяти: `{mem_diag['caches']}`")
    lines.append(
        f"- Активные asyncio-задачи: `{mem_diag.get('asyncio_tasks_total', 0)}`, "
        f"топ-5: `{mem_diag.get('asyncio_tasks_top', [])}`"
    )
    try:
        from core.proxy_pool import proxy_pool_manager
        pp = proxy_pool_manager.get_status()
        lines.append(
            f"- ProxyPool: state=`{pp['state']}`, checker=`{pp['checker_enabled']}`, "
            f"redirect=`{pp['redirect_enabled']}`, active=`{pp['active_count']}/{pp['target_size']}`, "
            f"routed=`{pp['routed_requests_total']}`, fallback=`{pp['fallback_to_direct_total']}`"
        )
    except Exception:
        pass
    lines.append("")

    lines.append("## 3. Общая база игроков и аккаунты платформы")
    lines.append(
        f"- Общая база `tracked_candidates`: всего `{gc.get('total_candidates', 0)}`, "
        f"обогащено `{gc.get('enriched_candidates', 0)}`, "
        f"с авторитетом `{gc.get('with_authority', 0)}`, "
        f"за 24ч `+{gc.get('added_24h', 0)}`"
    )
    lines.append("")
    if accounts_rows:
        lines.append("| ID | Имя | Game User ID | Статус | Авторизация | Авто-боссы | Авто-ходки | Авто-друзья |")
        lines.append("|---:|---|---:|---|---|---|---|---|")
        acc_labels: Dict[int, str] = {}
        for a in accounts_rows:
            aid = int(a.id)
            lbl = str(a.nickname or (f"@{a.owner_username.lstrip('@')}" if a.owner_username else f"Аккаунт #{aid}")).strip()
            acc_labels[aid] = lbl
            cfg = configs_by_acc.get(aid)
            auth_ok = "OK" if aid in auth_acc_ids else "NO"
            raw_status = str(getattr(a, "status", "") or "").strip().lower()
            sub_paused = getattr(a, "subscription_paused_at", None) is not None
            if raw_status == "pending_auth" or (aid not in auth_acc_ids and raw_status not in ("deleted", "waitlisted", "paused", "suspended")):
                st_lbl = "pending_auth"
            elif sub_paused:
                st_lbl = "paused (нет подписки)"
            elif raw_status == "paused" or (cfg and cfg.is_paused):
                st_lbl = "paused"
            elif raw_status in ("deleted", "waitlisted", "suspended"):
                st_lbl = raw_status
            elif a.is_active:
                st_lbl = "active"
            else:
                st_lbl = str(a.status or "inactive")
            b_on = "ON" if (cfg and (cfg.auto_boss_enabled or cfg.auto_boss_summon)) else "OFF"
            p_on = "ON" if (cfg and (cfg.auto_prison or cfg.auto_masters)) else "OFF"
            f_on = "ON" if (cfg and cfg.auto_friends) else "OFF"
            lines.append(
                f"| {aid} | {lbl} | {a.game_user_id or '-'} | {st_lbl} | {auth_ok} | {b_on} | {p_on} | {f_on} |"
            )
    else:
        acc_labels = {}
        lines.append("- Аккаунтов в базе нет.")
    lines.append("")

    lines.append("## 4. Состояние модулей планировщика")
    if modules_snapshot:
        lines.append("| Модуль | Статус | Интервал (с) | Последний запуск | Ошибки 24ч | Успехи 24ч |")
        lines.append("|---|---|---:|---|---:|---:|")
        for m in modules_snapshot:
            iv_sec = m.get("interval_seconds")
            if iv_sec is None:
                iv_sec = m.get("interval_sec")
            if iv_sec is None and m.get("interval_minutes") is not None:
                try:
                    iv_sec = int(round(float(m["interval_minutes"]) * 60))
                except (TypeError, ValueError):
                    iv_sec = None
            iv_txt = str(iv_sec) if iv_sec is not None else "-"
            last_run_txt = _fmt_dt_msk_iso(m.get("last_run_at"))
            lines.append(
                f"| {m.get('title') or m.get('key')} | {m.get('state', '-')} | {iv_txt} | "
                f"{last_run_txt} | {m.get('errors_24h', 0)} | {m.get('runs_24h', 0)} |"
            )
    else:
        lines.append("- Снимок модулей планировщика недоступен (или планировщик не запущен).")
    lines.append("")

    lines.append("## 5. Предохранители (Guards / Circuit Breakers)")
    blocked_details_lines: List[str] = []
    if guards_snapshot:
        lines.append("| Ключ | Название | Статус | Причина |")
        lines.append("|---|---|---|---|")
        for g in guards_snapshot:
            g_reason = sanitize_guard_reason(str(g.get("reason") or ""))
            lines.append(
                f"| `{g.get('key')}` | {g.get('title')} | {str(g.get('status', 'ok')).upper()} | {g_reason} |"
            )
            bl_items = (g.get("details") or {}).get("blocked_items") or []
            for it in bl_items:
                m_lbl = it.get("mode_label") or translate_boss_mode_ru(it.get("mode"))
                m_txt = f" ({m_lbl})" if m_lbl else ""
                blocked_details_lines.append(
                    f"- Акк #{it.get('account_id')}: {it.get('boss_name')}{m_txt} - {sanitize_guard_reason(it.get('reason'))}"
                )
        if blocked_details_lines:
            lines.append("")
            lines.append("### Детали блок-листа докупки ключей")
            lines.extend(blocked_details_lines)
    else:
        lines.append("- Данных по предохранителям нет.")
    lines.append("")

    lines.append("## 6. Статистика действий (24ч) и последние ошибки")
    act_stats = stats.get("actions") or {}
    lines.append(
        f"- Всего за 24ч: `{act_stats.get('total', 0)}` | Успешно: `{act_stats.get('success', 0)}` | "
        f"Ошибки: `{act_stats.get('failed', 0)}` | Успешность: `{act_stats.get('success_rate_pct', 100.0)}%`"
    )
    by_mod = act_stats.get("by_module") or []
    if by_mod:
        lines.append("")
        lines.append("### Сводка по модулям")
        lines.append("| Модуль | Всего | Успешно | Ошибки | Успех % |")
        lines.append("|---|---:|---:|---:|---:|")
        for m in by_mod:
            lines.append(
                f"| {m.get('module')} | {m.get('total', 0)} | {m.get('success', 0)} | {m.get('failed', 0)} | {m.get('success_rate_pct', 0)}% |"
            )
    by_act = act_stats.get("by_action") or []
    if by_act:
        lines.append("")
        lines.append("### Топ действий по типам")
        lines.append("| Действие | Модуль | Всего | Успешно | Ошибки | Успех % |")
        lines.append("|---|---|---:|---:|---:|---:|")
        for a in by_act:
            lines.append(
                f"| `{a.get('action_type')}` | {a.get('module', '-')} | {a.get('total', 0)} | "
                f"{a.get('success', 0)} | {a.get('failed', 0)} | {a.get('success_rate_pct', 0)}% |"
            )

    lines.append("")
    lines.append("### Последние ошибки (ActionLog)")
    if error_logs:
        for el in error_logs:
            det = el.details if isinstance(el.details, dict) else {}
            raw_err = det.get("error") or det.get("reason") or det.get("message") or f"HTTP {el.status_code}"
            clean_err = sanitize_guard_reason(str(raw_err))
            lines.append(
                f"- `{_fmt_dt_msk(el.created_at)}` | Акк #{el.account_id} | `{el.action_type}` | {clean_err}"
            )
    else:
        lines.append("- Ошибок за последнее время не зафиксировано.")
    lines.append("")

    # 7. Мысль персонажа (StatusGuard)
    auth_cfgs = [configs_by_acc[aid] for aid in auth_acc_ids if aid in configs_by_acc]
    sg_total = len(auth_acc_ids)
    sg_enabled = sum(1 for c in auth_cfgs if getattr(c, "status_guard_enabled", False))
    sg_custom = sum(
        1
        for c in auth_cfgs
        if getattr(c, "status_guard_enabled", False) or bool(str(getattr(c, "status_guard_text", "") or "").strip())
    )
    sg_applied = sum(
        1
        for c in auth_cfgs
        if getattr(c, "status_guard_enabled", False) and getattr(c, "status_guard_last_enforced_at", None) is not None
    )
    lines.append("## 7. Мысль персонажа (StatusGuard)")
    lines.append(
        f"- Аккаунтов всего: `{sg_total}` | Изменено/настроено: `{sg_custom}` | Включено: `{sg_enabled}` | Применено в игре: `{sg_applied}`"
    )
    lines.append("")

    # 8. Последние действия пользователей
    lines.append("## 8. Последние действия пользователей")
    if user_notifs:
        for n in user_notifs:
            aid = int(n.account_id)
            u_lbl = acc_labels.get(aid) or f"Аккаунт #{aid}"
            t_str = _fmt_dt_msk(n.created_at)
            n_title = str(n.title or n.subtitle or "Событие").strip()
            lines.append(f"- {u_lbl}: {n_title} {t_str}")
    else:
        lines.append("- Событий пользователей пока нет.")
    lines.append("")

    # 9. Системные логи (свежий сырой хвост, последних 250 строк)
    since_24h = now_utc - timedelta(hours=24)
    try:
        metrics_rows = await asyncio.wait_for(
            fetch_system_metrics_history(eng, hours=24),
            timeout=min(io_timeout, 3.0),
        )
    except asyncio.TimeoutError:
        metrics_rows = []
    metrics_analysis = build_metrics_hourly_and_anomalies(metrics_rows)
    try:
        log_analysis = await asyncio.wait_for(
            asyncio.to_thread(
                analyze_24h_logs_streaming,
                since_24h,
                log_path=log_path,
            ),
            timeout=min(io_timeout, 3.0),
        )
    except asyncio.TimeoutError:
        from client.http_client import get_http_traffic_summary_24h
        log_analysis = {
            "source": "timeout",
            "total_lines": 0,
            "total_errors": 0,
            "http_summary": get_http_traffic_summary_24h(since_24h),
            "unique_errors": [],
            "errors_by_hour": {},
            "timeline": [],
            "raw_tail": [f"(Таймаут чтения системных логов > {int(min(io_timeout, 3.0))}с)"],
        }

    raw_tail = log_analysis.get("raw_tail") or []
    if not raw_tail:
        safe_log_lim = max(50, min(250, int(log_limit or 250)))
        recent_logs = admin_log_buffer.get_recent(level="ALL", q="", limit=safe_log_lim)
        raw_tail = [
            f"[{entry.get('ts', '-')}] [{entry.get('level', 'INFO')}] {entry.get('logger', 'root')}: {sanitize_log_message(entry.get('message', ''))}"
            for entry in recent_logs
        ]
    lines.append(f"## 9. Системные логи (свежий сырой хвост, последних {len(raw_tail)} строк)")
    lines.append("```text")
    if raw_tail:
        lines.extend(raw_tail)
    else:
        lines.append("(лог-буфер пуст)")
    lines.append("```")
    lines.append("")

    # 10. Динамика ресурсов системы за 24ч (PostgreSQL system_metrics_history)
    lines.append("## 10. Динамика ресурсов системы за 24ч")
    hourly = metrics_analysis.get("hourly") or []
    if hourly:
        lines.append("### Почасовая сводка (МСК)")
        lines.append("| Час (МСК) | Bot RSS (min/avg/max МБ) | PG PSS (avg/max МБ) | Swap (max МБ) | CPU% (avg/max) | Задачи (max) | Ошибки / Предупр. |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for h in hourly:
            lines.append(
                f"| {h['hour_msk']} | {h['bot_rss_min']}/{h['bot_rss_avg']}/{h['bot_rss_max']} | "
                f"{h['pg_pss_avg']}/{h['pg_pss_max']} | {h['swap_max']} | "
                f"{h['cpu_avg']}/{h['cpu_max']} | {h['tasks_max']} | {h['errors']} / {h['warnings']} |"
            )
    else:
        lines.append("- История системных метрик за 24ч еще накапливается.")

    anomalies = metrics_analysis.get("anomalies") or []
    lines.append("")
    lines.append("### Аномалии и скачки ресурсов")
    if anomalies:
        for an in anomalies[-40:]:
            ev_txt = "; ".join(an["events"])
            mods_txt = ", ".join(an.get("active_modules") or []) or "нет"
            lines.append(
                f"- `{an['time_msk']} МСК` | {ev_txt} | PG PSS={an['pg_pss_mb']:.0f} МБ, Swap={an['swap_mb']:.0f} МБ, "
                f"CPU={an['cpu_pct']:.1f}% | модули: `{mods_txt}`"
            )
    else:
        lines.append("- Значимых скачков ресурсов или аномалий за 24ч не выявлено.")
    lines.append("")

    # 11. Сводка HTTP-трафика за 24ч
    lines.append("## 11. Сводка HTTP-трафика за 24ч")
    http_rows = log_analysis.get("http_summary") or []
    if http_rows:
        lines.append("| Эндпоинт | Всего | 2xx | 4xx | 5xx | 429 |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        top_http = http_rows[:30]
        for hr in top_http:
            lines.append(
                f"| `{hr['method']} {hr['endpoint']}` | {hr['total']} | {hr['c2xx']} | {hr['c4xx']} | {hr['c5xx']} | {hr['c429']} |"
            )
        rest_http = http_rows[30:]
        if rest_http:
            lines.append(
                f"| Прочие ({len(rest_http)} эндпоинтов) | {sum(x['total'] for x in rest_http)} | "
                f"{sum(x['c2xx'] for x in rest_http)} | {sum(x['c4xx'] for x in rest_http)} | "
                f"{sum(x['c5xx'] for x in rest_http)} | {sum(x['c429'] for x in rest_http)} |"
            )
    else:
        lines.append("- HTTP-запросов в суточном логе не зафиксировано.")
    lines.append("")

    # 12. Черный ящик ошибок и предупреждений за 24ч
    lines.append("## 12. Черный ящик ошибок и предупреждений за 24ч")
    err_sigs = log_analysis.get("error_signatures") or []
    if err_sigs:
        lines.append("### Таблица уникальных сбоев")
        lines.append("| Уровень | Кол-во | Первое (МСК) | Последнее (МСК) | Сигнатура |")
        lines.append("|---|---:|---|---|---|")
        for es in err_sigs[:40]:
            f_str = es["first_ts"].astimezone(MSK_TZ).strftime("%d.%m %H:%M:%S")
            l_str = es["last_ts"].astimezone(MSK_TZ).strftime("%d.%m %H:%M:%S")
            lines.append(f"| `{es['level']}` | {es['count']} | `{f_str}` | `{l_str}` | `{es['signature']}` |")

        incidents = log_analysis.get("incidents") or []
        if incidents:
            lines.append("")
            lines.append(f"### Контекстные вырезки по инцидентам ({len(incidents)} последних уникальных)")
            for idx, inc in enumerate(incidents, start=1):
                near = find_nearest_metric(metrics_rows, inc["ts_dt"])
                res_line = (
                    f"[Ресурсы: Bot RSS={near['bot_rss_mb']:.0f} МБ, PG PSS={near['pg_pss_mb']:.0f} МБ, "
                    f"Swap={near['swap_mb']:.0f} МБ, CPU={near['cpu_pct']:.1f}%]"
                    if near is not None
                    else "[Ресурсы: нет точки метрик в пределах ±3 мин]"
                )
                lines.append(f"#### Инцидент #{idx} ({inc['time_msk']} МСК) - {inc['level']}")
                lines.append(res_line)
                lines.append("```text")
                for bl in inc.get("before_lines") or []:
                    lines.append(bl)
                lines.append(f">>> {inc['error_line']}")
                for al in inc.get("after_lines") or []:
                    lines.append(al)
                lines.append("```")
    else:
        lines.append("- Ошибок и предупреждений в суточном логе не зафиксировано.")
    lines.append("")

    # 13. Хронология значимых событий за 24ч (без фонового шума)
    sig_events = log_analysis.get("significant_events") or []
    sig_start_idx = len(lines)
    lines.append(f"## 13. Хронология значимых событий за 24ч (без фонового шума, записей: {len(sig_events)})")
    lines.append("```text")
    if sig_events:
        lines.extend(sig_events)
    else:
        lines.append("(значимых событий за 24ч не зафиксировано)")
    lines.append("```")
    lines.append("")
    sig_end_idx = len(lines)

    raw_md = "\n".join(lines)
    if len(raw_md.encode("utf-8")) > _MAX_SNAPSHOT_BYTES and sig_events:
        # Мягкий предохранитель общего размера: подрезаем только длинную ленту значимых событий
        trimmed_sig = sig_events[-250:]
        lines[sig_start_idx:sig_end_idx] = [
            f"## 13. Хронология значимых событий за 24ч (сокращено до {len(trimmed_sig)} последних записей по лимиту размера)",
            "```text",
            *trimmed_sig,
            "```",
            "",
        ]
        raw_md = "\n".join(lines)

    return redact_snapshot_secrets(raw_md)
