import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select

from core.admin_logs import admin_log_buffer
from core.database import get_engine, get_session
from core.models import (
    ActionLog,
    AdminAuditLog,
    FriendStats,
    Notification,
    PlayerSnapshot,
    TrackedCandidate,
)

_PROCESS_START_MONOTONIC = time.monotonic()


def _read_linux_mem_mb() -> Dict[str, Optional[float]]:
    proc_rss_mb: Optional[float] = None
    sys_total_mb: Optional[float] = None
    sys_used_mb: Optional[float] = None
    try:
        status_path = Path("/proc/self/status")
        if status_path.exists():
            for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        proc_rss_mb = round(int(parts[1]) / 1024.0, 2)
                        break
        meminfo_path = Path("/proc/meminfo")
        if meminfo_path.exists():
            kv: Dict[str, int] = {}
            for line in meminfo_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    kv[parts[0].rstrip(":")] = int(parts[1])
            total_kb = kv.get("MemTotal")
            avail_kb = kv.get("MemAvailable", kv.get("MemFree"))
            if total_kb:
                sys_total_mb = round(total_kb / 1024.0, 1)
                if avail_kb is not None:
                    sys_used_mb = round((total_kb - avail_kb) / 1024.0, 1)
    except Exception:
        pass
    return {"proc_rss_mb": proc_rss_mb, "sys_total_mb": sys_total_mb, "sys_used_mb": sys_used_mb}


def _collect_os_process_metrics() -> Dict[str, Any]:
    uptime_sec = int(max(0, time.monotonic() - _PROCESS_START_MONOTONIC))
    cpu_pct: Optional[float] = None
    load_avg: Optional[List[float]] = None
    proc_rss_mb: Optional[float] = None
    sys_total_mb: Optional[float] = None
    sys_used_mb: Optional[float] = None

    try:
        import psutil  # type: ignore

        proc = psutil.Process(os.getpid())
        proc_rss_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
        cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
        vm = psutil.virtual_memory()
        sys_total_mb = round(vm.total / (1024 * 1024), 1)
        sys_used_mb = round(vm.used / (1024 * 1024), 1)
        if hasattr(os, "getloadavg"):
            load_avg = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        linux_mem = _read_linux_mem_mb()
        proc_rss_mb = linux_mem["proc_rss_mb"]
        sys_total_mb = linux_mem["sys_total_mb"]
        sys_used_mb = linux_mem["sys_used_mb"]
        if hasattr(os, "getloadavg"):
            try:
                load_avg = [round(x, 2) for x in os.getloadavg()]
            except Exception:
                load_avg = None

    disk_free_gb: Optional[float] = None
    disk_used_pct: Optional[float] = None
    try:
        usage = shutil.disk_usage(Path.cwd())
        disk_free_gb = round(usage.free / (1024 ** 3), 2)
        if usage.total > 0:
            disk_used_pct = round((usage.used / usage.total) * 100.0, 1)
    except Exception:
        pass

    return {
        "process": {
            "uptime_seconds": uptime_sec,
            "pid": os.getpid(),
            "rss_mb": proc_rss_mb,
        },
        "system": {
            "platform": os.name,
            "cpu_percent": cpu_pct,
            "load_avg": load_avg,
            "mem_used_mb": sys_used_mb,
            "mem_total_mb": sys_total_mb,
            "disk_free_gb": disk_free_gb,
            "disk_used_pct": disk_used_pct,
        },
    }


def _resolve_sqlite_size_mb(db_engine: Any) -> float:
    try:
        url_str = str(getattr(db_engine, "url", "") or "")
        if ":memory:" in url_str or "sqlite" not in url_str.lower():
            return 0.0
        # sqlite+aiosqlite:///relative_or_abs
        db_path_str = url_str.split("///", 1)[-1] if "///" in url_str else ""
        if not db_path_str:
            return 0.0
        base = Path(db_path_str)
        total_bytes = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(base) + suffix)
            if p.exists() and p.is_file():
                total_bytes += p.stat().st_size
        return round(total_bytes / (1024 * 1024), 3)
    except Exception:
        return 0.0


async def collect_system_telemetry(
    db_engine: Optional[Any] = None,
    state_hub: Optional[Any] = None,
    asset_cache_manager: Optional[Any] = None,
    health_monitor: Optional[Any] = None,
) -> Dict[str, Any]:
    engine = db_engine or get_engine()
    os_metrics = _collect_os_process_metrics()

    table_counts: Dict[str, int] = {
        "notifications": 0,
        "action_logs": 0,
        "player_snapshots": 0,
        "admin_audit_logs": 0,
        "friend_stats": 0,
        "tracked_candidates": 0,
    }
    try:
        async with get_session(engine) as session:
            for key, model in (
                ("notifications", Notification),
                ("action_logs", ActionLog),
                ("player_snapshots", PlayerSnapshot),
                ("admin_audit_logs", AdminAuditLog),
                ("friend_stats", FriendStats),
                ("tracked_candidates", TrackedCandidate),
            ):
                res = await session.execute(select(func.count()).select_from(model))
                table_counts[key] = int(res.scalar() or 0)
    except Exception:
        pass

    asset_stats: Dict[str, Any] = {"files_count": 0, "total_mb": 0.0, "max_mb": 0, "free_gb": 0.0}
    if asset_cache_manager is not None:
        try:
            asset_stats = await asset_cache_manager.get_stats(force=True)
        except Exception:
            pass

    hub_subs = 0
    if state_hub is not None:
        try:
            subs_map = getattr(state_hub, "_subscribers", {})
            hub_subs = sum(len(s) for s in subs_map.values())
        except Exception:
            hub_subs = 0

    maint_dict: Dict[str, Any] = {"is_maintenance": False}
    if health_monitor is not None and hasattr(health_monitor, "to_dict"):
        try:
            maint_dict = health_monitor.to_dict()
        except Exception:
            pass

    from core.database import measure_db_size_mb
    db_size_mb = await measure_db_size_mb(engine)

    return {
        "process": os_metrics["process"],
        "system": os_metrics["system"],
        "database": {
            "size_mb": db_size_mb,
            "tables": table_counts,
        },
        "asset_cache": asset_stats,
        "connections": {
            "hub_sse_clients": hub_subs,
            "admin_log_sse_clients": admin_log_buffer.active_subscribers_count(),
        },
        "maintenance": maint_dict,
    }


async def collect_admin_stats(
    db_engine: Optional[Any] = None,
    range_key: str = "24h",
    account_id: int = 1,
) -> Dict[str, Any]:
    if range_key not in ("24h", "7d"):
        raise ValueError(f"Unsupported range: {range_key}")

    engine = db_engine or get_engine()
    now_utc = datetime.utcnow()
    delta = timedelta(hours=24) if range_key == "24h" else timedelta(days=7)
    cutoff = now_utc - delta

    async with get_session(engine) as session:
        act_rows = (
            await session.execute(
                select(ActionLog.action_type, ActionLog.status_code, ActionLog.success, ActionLog.created_at)
                .where(ActionLog.account_id == account_id, ActionLog.created_at >= cutoff)
                .order_by(ActionLog.created_at.asc())
            )
        ).all()

        snap_rows = (
            await session.execute(
                select(
                    PlayerSnapshot.created_at,
                    PlayerSnapshot.authority,
                    PlayerSnapshot.cigarettes,
                    PlayerSnapshot.rubles,
                    PlayerSnapshot.sugar,
                    PlayerSnapshot.paper,
                    PlayerSnapshot.soap,
                )
                .where(PlayerSnapshot.account_id == account_id, PlayerSnapshot.created_at >= cutoff)
                .order_by(PlayerSnapshot.created_at.asc())
            )
        ).all()

    # 1. ActionLog aggregation
    total = len(act_rows)
    success_cnt = 0
    http_classes = {"2xx": 0, "4xx": 0, "429": 0, "5xx": 0, "other": 0}
    by_action_map: Dict[str, Dict[str, Any]] = {}

    # Build time buckets
    msk_offset = timedelta(hours=3)
    now_msk = now_utc + msk_offset
    buckets: List[Dict[str, Any]] = []
    bucket_index: Dict[str, Dict[str, Any]] = {}
    if range_key == "24h":
        start_h = (now_msk - timedelta(hours=23)).replace(minute=0, second=0, microsecond=0)
        for i in range(24):
            dt_b = start_h + timedelta(hours=i)
            key = dt_b.strftime("%Y-%m-%d %H")
            entry = {"label": dt_b.strftime("%H:00"), "ok": 0, "errors": 0}
            buckets.append(entry)
            bucket_index[key] = entry
    else:
        start_d = (now_msk - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        for i in range(7):
            dt_b = start_d + timedelta(days=i)
            key = dt_b.strftime("%Y-%m-%d")
            entry = {"label": dt_b.strftime("%d.%m"), "ok": 0, "errors": 0}
            buckets.append(entry)
            bucket_index[key] = entry

    for act_type, code, ok, created_at in act_rows:
        is_ok = bool(ok)
        if is_ok:
            success_cnt += 1
        code_i = int(code or 0)
        if code_i == 429:
            http_classes["429"] += 1
        elif 200 <= code_i < 300:
            http_classes["2xx"] += 1
        elif 400 <= code_i < 500:
            http_classes["4xx"] += 1
        elif 500 <= code_i < 600:
            http_classes["5xx"] += 1
        else:
            http_classes["other"] += 1

        a_key = str(act_type or "unknown")
        st = by_action_map.setdefault(a_key, {
            "action_type": a_key,
            "total": 0,
            "success": 0,
            "failed": 0,
            "last_at": None,
        })
        st["total"] += 1
        if is_ok:
            st["success"] += 1
        else:
            st["failed"] += 1
        if created_at is not None:
            dt_iso = created_at.replace(tzinfo=timezone.utc).isoformat() if created_at.tzinfo is None else created_at.isoformat()
            st["last_at"] = dt_iso
            dt_msk = created_at + msk_offset
            b_key = dt_msk.strftime("%Y-%m-%d %H") if range_key == "24h" else dt_msk.strftime("%Y-%m-%d")
            if b_key in bucket_index:
                if is_ok:
                    bucket_index[b_key]["ok"] += 1
                else:
                    bucket_index[b_key]["errors"] += 1

    by_action = []
    for st in sorted(by_action_map.values(), key=lambda x: (-x["total"], x["action_type"]))[:20]:
        t_cnt = st["total"]
        st["success_rate_pct"] = round((st["success"] / t_cnt) * 100.0, 1) if t_cnt > 0 else 0.0
        by_action.append(st)

    # 2. PlayerSnapshot resources & deltas
    resource_keys = ("authority", "cigarettes", "rubles", "sugar", "paper", "soap")
    series: List[Dict[str, Any]] = []
    for row in snap_rows:
        dt = row[0]
        dt_iso = dt.replace(tzinfo=timezone.utc).isoformat() if dt and dt.tzinfo is None else (dt.isoformat() if dt else None)
        series.append({
            "ts": dt_iso,
            "authority": int(row[1] or 0),
            "cigarettes": int(row[2] or 0),
            "rubles": int(row[3] or 0),
            "sugar": int(row[4] or 0),
            "paper": int(row[5] or 0),
            "soap": int(row[6] or 0),
        })

    if len(series) > 48:
        sampled = [series[0]]
        step = (len(series) - 1) / 47.0
        for i in range(1, 47):
            sampled.append(series[int(round(i * step))])
        sampled.append(series[-1])
        series = sampled

    deltas: Dict[str, Dict[str, int]] = {}
    for rk in resource_keys:
        if series:
            start_v = int(series[0][rk])
            curr_v = int(series[-1][rk])
            deltas[rk] = {"start": start_v, "current": curr_v, "delta": curr_v - start_v}
        else:
            deltas[rk] = {"start": 0, "current": 0, "delta": 0}

    return {
        "range": range_key,
        "actions": {
            "total": total,
            "success": success_cnt,
            "failed": total - success_cnt,
            "success_rate_pct": round((success_cnt / total) * 100.0, 1) if total > 0 else 100.0,
            "http_classes": http_classes,
            "by_action": by_action,
            "series": buckets,
        },
        "resources": {
            "deltas": deltas,
            "series": series,
        },
    }
