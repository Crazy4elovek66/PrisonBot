from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from sqlalchemy import func, select

from core.admin_logs import admin_log_buffer, sanitize_log_message
from core.admin_telemetry import (
    collect_admin_stats,
    collect_global_candidates_summary,
    collect_system_telemetry,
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


async def build_admin_diagnostic_snapshot_md(
    engine: Optional[Any] = None,
    *,
    log_limit: int = 1000,
    user_actions_limit: int = 50,
    errors_limit: int = 40,
    account_id: int = 1,
    guards_snapshot: Optional[List[Dict[str, Any]]] = None,
    modules_snapshot: Optional[List[Dict[str, Any]]] = None,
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

    telemetry = await collect_system_telemetry(
        db_engine=eng,
        state_hub=hub,
        asset_cache_manager=acm,
        health_monitor=shm,
        scheduler=scheduler,
    )
    gc = await collect_global_candidates_summary(eng)
    stats = await collect_admin_stats(eng, range_key="24h", account_id=account_id)

    # Запросы к БД (только безопасные поля без encrypted/phone/tokens)
    accounts_rows: List[Account] = []
    configs_by_acc: Dict[int, BotConfig] = {}
    auth_acc_ids: set = set()
    error_logs: List[ActionLog] = []
    user_notifs: List[Notification] = []

    try:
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
            from core.db.accounts_repo import get_account_classification_stats
            acc_stats = await get_account_classification_stats(engine=engine)
            auth_acc_ids = set(acc_stats.get("authorized_ids") or set())

            error_logs = list(
                (
                    await session.execute(
                        select(ActionLog)
                        .where(ActionLog.success.is_(False))
                        .order_by(ActionLog.created_at.desc(), ActionLog.id.desc())
                        .limit(max(1, min(100, int(errors_limit))))
                    )
                )
                .scalars()
                .all()
            )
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
            if raw_status == "pending_auth" or (aid not in auth_acc_ids and raw_status not in ("deleted", "waitlisted", "paused")):
                st_lbl = "pending_auth"
            elif cfg and cfg.is_paused:
                st_lbl = "paused"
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

    # 9. Системные логи
    safe_log_lim = max(100, min(1000, int(log_limit or 1000)))
    recent_logs = admin_log_buffer.get_recent(level="ALL", q="", limit=safe_log_lim)
    lines.append(f"## 9. Системные логи (последние {len(recent_logs)} из лимита {safe_log_lim})")
    lines.append("```text")
    if recent_logs:
        for entry in recent_logs:
            msg = sanitize_log_message(entry.get("message", ""))
            lines.append(f"[{entry.get('ts', '-')}] [{entry.get('level', 'INFO')}] {entry.get('logger', 'root')}: {msg}")
    else:
        lines.append("(лог-буфер пуст)")
    lines.append("```")
    lines.append("")

    raw_md = "\n".join(lines)
    return redact_snapshot_secrets(raw_md)
