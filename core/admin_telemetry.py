import asyncio
import os
import platform
import re
import shutil
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_, select

from core.admin_logs import admin_log_buffer
from core.config import settings
from core.database import get_engine, get_session
from core.models import (
    Account,
    ActionLog,
    AdminAuditLog,
    FriendStats,
    Notification,
    PlayerSnapshot,
    TrackedCandidate,
)

_PROCESS_START_MONOTONIC = time.monotonic()
_SYSTEMD_UNIT_RE = re.compile(r"/([^/]+\.service)(?:\s|$)")
_CACHED_PSUTIL_PROC: Optional[Any] = None
_CACHED_PSUTIL_PID: Optional[int] = None
_PSUTIL_CPU_WARMED: bool = False
_OTHER_PROC_CACHE: Dict[tuple, Any] = {}


def _measure_proc_mem_mb(proc: Any) -> float:
    """Возвращает PSS (если доступен, без двойного учета shared_buffers) или RSS процесса в МБ."""
    try:
        full_info = proc.memory_full_info()
        pss = getattr(full_info, "pss", None)
        if pss is not None and pss >= 0:
            return float(pss) / (1024 * 1024)
        rss = getattr(full_info, "rss", None)
        if rss is not None and rss >= 0:
            return float(rss) / (1024 * 1024)
    except Exception:
        pass
    try:
        mem_info = proc.memory_info()
        if mem_info is not None:
            return float(mem_info.rss) / (1024 * 1024)
    except Exception:
        pass
    return 0.0


def _get_cached_psutil_process() -> Optional[Any]:
    """Кэширует psutil.Process(os.getpid()) и прогревает cpu_percent(None)."""
    global _CACHED_PSUTIL_PROC, _CACHED_PSUTIL_PID, _PSUTIL_CPU_WARMED
    try:
        import psutil  # type: ignore

        pid = os.getpid()
        if _CACHED_PSUTIL_PROC is None or _CACHED_PSUTIL_PID != pid:
            _CACHED_PSUTIL_PROC = psutil.Process(pid)
            _CACHED_PSUTIL_PID = pid
            try:
                _CACHED_PSUTIL_PROC.cpu_percent(interval=None)
            except Exception:
                pass
        if not _PSUTIL_CPU_WARMED:
            try:
                psutil.cpu_percent(interval=None)
            except Exception:
                pass
            _PSUTIL_CPU_WARMED = True
        return _CACHED_PSUTIL_PROC
    except Exception:
        return None


_DIR_SIZE_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}


def _dir_size_stats(path: Path) -> Dict[str, Any]:
    total_bytes = 0
    files_cnt = 0
    try:
        if path.exists() and path.is_dir():
            for root_dir, _, filenames in os.walk(path):
                for fn in filenames:
                    files_cnt += 1
                    try:
                        total_bytes += (Path(root_dir) / fn).stat().st_size
                    except OSError:
                        pass
    except Exception:
        pass
    return {"files_count": files_cnt, "total_mb": round(total_bytes / (1024 * 1024), 2)}


def _dir_size_stats_cached(path: Path, ttl_sec: float = 60.0) -> Dict[str, Any]:
    key = str(path)
    now_m = time.monotonic()
    cached = _DIR_SIZE_CACHE.get(key)
    if cached is not None and (now_m - cached[0]) < ttl_sec:
        return dict(cached[1])
    stats = _dir_size_stats(path)
    _DIR_SIZE_CACHE[key] = (now_m, dict(stats))
    return stats


def _extract_systemd_service_name(pid: int) -> Optional[str]:
    if os.name == "nt":
        return None
    try:
        cg_path = Path(f"/proc/{int(pid)}/cgroup")
        if not cg_path.exists():
            return None
        txt = cg_path.read_text(encoding="utf-8", errors="ignore")
        m = _SYSTEMD_UNIT_RE.search(txt)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def _collect_other_services(current_pid: int, sys_total_mb: Optional[float]) -> Dict[str, Any]:
    """
    Безопасно агрегирует процессы других сервисов/проектов на сервере.
    Никогда не читает cmdline, environ и секреты.
    """
    services_map: Dict[str, Dict[str, Any]] = {}
    try:
        import psutil  # type: ignore

        own_pids = {int(current_pid)}
        try:
            me = psutil.Process(current_pid)
            for ch in me.children(recursive=True):
                own_pids.add(int(ch.pid))
        except Exception:
            pass

        cpu_cores = max(1, int(psutil.cpu_count(logical=True) or 1))
        seen_keys = set()
        for proc in psutil.process_iter(["pid", "name", "status", "create_time"]):
            try:
                info = proc.info
                pid = int(info.get("pid") or 0)
                if pid <= 0 or pid in own_pids:
                    continue
                ctime = float(info.get("create_time") or 0.0)
                cache_key = (pid, ctime)
                seen_keys.add(cache_key)
                cached_p = _OTHER_PROC_CACHE.get(cache_key)
                if cached_p is None:
                    cached_p = proc
                    try:
                        cached_p.cpu_percent(interval=None)
                    except Exception:
                        pass
                    _OTHER_PROC_CACHE[cache_key] = cached_p

                unit = _extract_systemd_service_name(pid)
                raw_name = str(info.get("name") or "unknown").strip()
                norm_name = unit or raw_name.lower()
                if norm_name.endswith(".exe"):
                    norm_name = norm_name[:-4]
                if not norm_name:
                    norm_name = "other"

                ram_val_mb = _measure_proc_mem_mb(cached_p)
                try:
                    raw_cpu = float(cached_p.cpu_percent(interval=None) or 0.0)
                except Exception:
                    raw_cpu = 0.0
                cpu_val = raw_cpu / cpu_cores
                st_str = str(info.get("status") or "running").lower()

                agg = services_map.setdefault(
                    norm_name,
                    {
                        "service_name": norm_name,
                        "process_count": 0,
                        "status": "running",
                        "cpu_percent": 0.0,
                        "ram_mb": 0.0,
                        "ram_percent": 0.0,
                    },
                )
                agg["process_count"] += 1
                agg["cpu_percent"] += cpu_val
                agg["ram_mb"] += ram_val_mb
                if st_str in ("zombie", "stopped", "dead"):
                    agg["status"] = st_str
            except Exception:
                continue
        for stale_key in list(_OTHER_PROC_CACHE.keys()):
            if stale_key not in seen_keys:
                _OTHER_PROC_CACHE.pop(stale_key, None)
    except Exception:
        return {"services": [], "other_summary": None}

    items: List[Dict[str, Any]] = []
    for agg in services_map.values():
        ram_mb = round(agg["ram_mb"], 2)
        ram_pct = round((ram_mb / sys_total_mb) * 100.0, 2) if sys_total_mb and sys_total_mb > 0 else 0.0
        items.append(
            {
                "service_name": agg["service_name"],
                "process_count": agg["process_count"],
                "status": agg["status"],
                "cpu_percent": round(agg["cpu_percent"], 1),
                "ram_mb": ram_mb,
                "ram_percent": ram_pct,
            }
        )

    items.sort(key=lambda x: (-x["ram_mb"], -x["cpu_percent"], x["service_name"]))
    top_services = items[:15]
    rest = items[15:]
    other_summary = None
    if rest:
        rest_ram = round(sum(x["ram_mb"] for x in rest), 2)
        other_summary = {
            "service_name": "Остальные системные процессы",
            "process_count": sum(x["process_count"] for x in rest),
            "status": "running",
            "cpu_percent": round(sum(x["cpu_percent"] for x in rest), 1),
            "ram_mb": rest_ram,
            "ram_percent": round((rest_ram / sys_total_mb) * 100.0, 2) if sys_total_mb and sys_total_mb > 0 else 0.0,
        }
    return {"services": top_services, "other_summary": other_summary}


async def collect_global_candidates_summary(db_engine: Optional[Any] = None) -> Dict[str, int]:
    """Возвращает агрегированную статистику по единой базе tracked_candidates."""
    engine = db_engine or get_engine()
    cutoff_24h = datetime.utcnow() - timedelta(hours=24)
    out = {
        "total_candidates": 0,
        "enriched_candidates": 0,
        "added_24h": 0,
        "with_authority": 0,
    }
    try:
        async with get_session(engine) as session:
            out["total_candidates"] = int(
                (await session.scalar(select(func.count(TrackedCandidate.id)))) or 0
            )
            out["enriched_candidates"] = int(
                (
                    await session.scalar(
                        select(func.count(TrackedCandidate.id)).where(
                            or_(
                                TrackedCandidate.enriched_at.is_not(None),
                                TrackedCandidate.obshak_type != "unknown",
                            )
                        )
                    )
                )
                or 0
            )
            out["added_24h"] = int(
                (
                    await session.scalar(
                        select(func.count(TrackedCandidate.id)).where(
                            TrackedCandidate.first_seen_at >= cutoff_24h
                        )
                    )
                )
                or 0
            )
            out["with_authority"] = int(
                (
                    await session.scalar(
                        select(func.count(TrackedCandidate.id)).where(
                            func.coalesce(TrackedCandidate.authority, 0) > 0
                        )
                    )
                )
                or 0
            )
    except Exception:
        pass
    return out


def _read_linux_mem_mb() -> Dict[str, Optional[float]]:
    proc_rss_mb: Optional[float] = None
    proc_vms_mb: Optional[float] = None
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
                elif line.startswith("VmSize:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        proc_vms_mb = round(int(parts[1]) / 1024.0, 2)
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
    return {"proc_rss_mb": proc_rss_mb, "proc_vms_mb": proc_vms_mb, "sys_total_mb": sys_total_mb, "sys_used_mb": sys_used_mb}


def _collect_os_process_metrics() -> Dict[str, Any]:
    uptime_sec = int(max(0, time.monotonic() - _PROCESS_START_MONOTONIC))
    host_uptime_sec: Optional[int] = None
    cpu_pct: Optional[float] = None
    proc_cpu_pct: Optional[float] = None
    load_avg: Optional[List[float]] = None
    proc_rss_mb: Optional[float] = None
    proc_vms_mb: Optional[float] = None
    threads_cnt: Optional[int] = None
    open_fds: Optional[int] = None
    sys_total_mb: Optional[float] = None
    sys_used_mb: Optional[float] = None
    sys_avail_mb: Optional[float] = None
    sys_mem_pct: Optional[float] = None
    swap_total_mb: Optional[float] = None
    swap_used_mb: Optional[float] = None
    swap_pct: Optional[float] = None
    net_ifaces: List[str] = []
    net_conns: Optional[int] = None

    try:
        import psutil  # type: ignore

        proc = _get_cached_psutil_process() or psutil.Process(os.getpid())
        mi = proc.memory_info()
        proc_rss_mb = round(mi.rss / (1024 * 1024), 2)
        proc_vms_mb = round(mi.vms / (1024 * 1024), 2)
        proc_cpu_pct = round(float(proc.cpu_percent(interval=None)), 1)
        threads_cnt = int(proc.num_threads())
        if hasattr(proc, "num_fds"):
            try:
                open_fds = int(proc.num_fds())
            except Exception:
                pass
        elif hasattr(proc, "num_handles"):
            try:
                open_fds = int(proc.num_handles())
            except Exception:
                pass

        cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
        vm = psutil.virtual_memory()
        sys_total_mb = round(vm.total / (1024 * 1024), 1)
        sys_used_mb = round(vm.used / (1024 * 1024), 1)
        sys_avail_mb = round(vm.available / (1024 * 1024), 1)
        sys_mem_pct = round(float(vm.percent), 1)

        sm = psutil.swap_memory()
        swap_total_mb = round(sm.total / (1024 * 1024), 1)
        swap_used_mb = round(sm.used / (1024 * 1024), 1)
        swap_pct = round(float(sm.percent), 1)

        try:
            host_uptime_sec = int(max(0, time.time() - float(psutil.boot_time())))
        except Exception:
            pass
        try:
            net_ifaces = sorted(list(psutil.net_if_addrs().keys()))[:12]
        except Exception:
            pass
        try:
            net_conns = len(psutil.net_connections(kind="inet"))
        except Exception:
            pass
        if hasattr(os, "getloadavg"):
            load_avg = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        linux_mem = _read_linux_mem_mb()
        proc_rss_mb = linux_mem["proc_rss_mb"]
        proc_vms_mb = linux_mem.get("proc_vms_mb")
        sys_total_mb = linux_mem["sys_total_mb"]
        sys_used_mb = linux_mem["sys_used_mb"]
        if sys_total_mb and sys_used_mb is not None:
            sys_avail_mb = round(max(0.0, sys_total_mb - sys_used_mb), 1)
            sys_mem_pct = round((sys_used_mb / sys_total_mb) * 100.0, 1)
        if hasattr(os, "getloadavg"):
            try:
                load_avg = [round(x, 2) for x in os.getloadavg()]
            except Exception:
                load_avg = None

    disk_total_gb: Optional[float] = None
    disk_used_gb: Optional[float] = None
    disk_free_gb: Optional[float] = None
    disk_used_pct: Optional[float] = None
    try:
        usage = shutil.disk_usage(Path.cwd())
        disk_total_gb = round(usage.total / (1024 ** 3), 2)
        disk_used_gb = round(usage.used / (1024 ** 3), 2)
        disk_free_gb = round(usage.free / (1024 ** 3), 2)
        if usage.total > 0:
            disk_used_pct = round((usage.used / usage.total) * 100.0, 1)
    except Exception:
        pass

    proc_ram_pct = (
        round((proc_rss_mb / sys_total_mb) * 100.0, 2)
        if proc_rss_mb is not None and sys_total_mb and sys_total_mb > 0
        else None
    )
    other_srv = _collect_other_services(os.getpid(), sys_total_mb)

    return {
        "process": {
            "uptime_seconds": uptime_sec,
            "pid": os.getpid(),
            "rss_mb": proc_rss_mb,
            "vms_mb": proc_vms_mb,
            "ram_vms_mb": proc_vms_mb,
            "ram_percent": proc_ram_pct,
            "cpu_percent": proc_cpu_pct,
            "threads": threads_cnt,
            "open_fds": open_fds,
        },
        "system": {
            "hostname": socket.gethostname(),
            "os": f"{platform.system()} {platform.release()}".strip(),
            "arch": platform.machine(),
            "platform": os.name,
            "uptime_seconds": host_uptime_sec,
            "cpu_cores": os.cpu_count() or 1,
            "cpu_percent": cpu_pct,
            "load_avg": load_avg,
            "mem_used_mb": sys_used_mb,
            "mem_total_mb": sys_total_mb,
            "mem_available_mb": sys_avail_mb,
            "mem_percent": sys_mem_pct,
            "swap_total_mb": swap_total_mb,
            "swap_used_mb": swap_used_mb,
            "swap_percent": swap_pct,
            "disk_total_gb": disk_total_gb,
            "disk_used_gb": disk_used_gb,
            "disk_free_gb": disk_free_gb,
            "disk_used_pct": disk_used_pct,
            "net_interfaces": net_ifaces,
            "net_connections": net_conns,
        },
        "other_services": other_srv,
    }


async def collect_system_telemetry(
    db_engine: Optional[Any] = None,
    state_hub: Optional[Any] = None,
    asset_cache_manager: Optional[Any] = None,
    health_monitor: Optional[Any] = None,
    scheduler: Optional[Any] = None,
) -> Dict[str, Any]:
    engine = db_engine or get_engine()
    io_timeout = float(getattr(settings, "SNAPSHOT_IO_TIMEOUT_SEC", 15))
    try:
        os_metrics = await asyncio.wait_for(asyncio.to_thread(_collect_os_process_metrics), timeout=io_timeout)
    except Exception:
        os_metrics = {
            "host": {},
            "process": {"pid": os.getpid()},
            "other_services": {"services": []},
        }

    table_counts: Dict[str, int] = {
        "notifications": 0,
        "action_logs": 0,
        "player_snapshots": 0,
        "admin_audit_logs": 0,
        "friend_stats": 0,
        "tracked_candidates": 0,
    }
    accounts_total = 0
    accounts_active = 0
    try:
        from core.db.accounts_repo import get_account_classification_stats
        cls_stats = await get_account_classification_stats(engine=engine)
        accounts_total = int(cls_stats.get("registered_accounts") or 0)
        accounts_active = int(cls_stats.get("active_accounts") or 0)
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
            asset_stats = await asyncio.wait_for(asset_cache_manager.get_stats(force=False), timeout=io_timeout)
        except Exception:
            pass
    else:
        try:
            asset_stats.update(
                await asyncio.wait_for(
                    asyncio.to_thread(_dir_size_stats_cached, Path("storage") / "asset_cache", 60.0),
                    timeout=io_timeout,
                )
            )
        except Exception:
            pass

    sessions_stats: Dict[str, Any] = {"files_count": 0, "total_mb": 0.0}
    try:
        sessions_stats = await asyncio.wait_for(
            asyncio.to_thread(_dir_size_stats_cached, Path("storage") / "sessions", 60.0),
            timeout=io_timeout,
        )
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

    scheduler_jobs = 0
    if scheduler is not None and hasattr(scheduler, "get_jobs"):
        try:
            scheduler_jobs = len(scheduler.get_jobs())
        except Exception:
            scheduler_jobs = 0

    from core.database import measure_db_size_mb
    from core.version import get_version_info
    db_size_mb = await measure_db_size_mb(engine)
    ver_info = get_version_info()

    obwakbot_block = {
        "version": ver_info.get("version", "3.0.0"),
        **os_metrics["process"],
        "db_size_mb": db_size_mb,
        "asset_cache_mb": asset_stats.get("total_mb", 0.0),
        "asset_cache_files": asset_stats.get("files_count", 0),
        "sessions_dir_mb": sessions_stats.get("total_mb", 0.0),
        "sessions_files": sessions_stats.get("files_count", 0),
        "active_accounts": accounts_active,
        "total_accounts": accounts_total,
        "scheduler_jobs": scheduler_jobs,
        "hub_sse_clients": hub_subs,
        "admin_log_sse_clients": admin_log_buffer.active_subscribers_count(),
        "maintenance": maint_dict,
    }

    return {
        "host": os_metrics["system"],
        "obwakbot": obwakbot_block,
        "other_services": os_metrics["other_services"],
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


_MODULE_LABELS: List[tuple] = [
    ("Боссы", ("boss", "buy_boss_key")),
    ("Ходки и Мастера", ("prison", "master")),
    ("Подогревы", ("podogrev",)),
    ("Катала", ("katala",)),
    ("Покер", ("poker",)),
    ("Фартовый", ("fartovy",)),
    ("Колесо", ("wheel",)),
    ("Зарубы", ("zarub",)),
    ("Меняла", ("menyala", "smuggling")),
    ("Друзья и Рассылка", ("friend", "outreach", "raid", "gift")),
    ("Мысль персонажа", ("status_guard",)),
    ("Рутина и Делюги", ("routine", "toilet_paper", "business", "beard", "kolsik", "monthly", "biceps", "harknut", "tossdroj", "auto_upgradebiceps", "auto_harknut", "auto_tossdroj", "interaction")),
]


def _resolve_action_module(action_type: str) -> str:
    low = str(action_type or "").lower()
    for mod_name, tokens in _MODULE_LABELS:
        if any(tok in low for tok in tokens):
            return mod_name
    return "Прочее"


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
    module_map: Dict[str, Dict[str, Any]] = {}
    for st in sorted(by_action_map.values(), key=lambda x: (-x["total"], x["action_type"])):
        t_cnt = st["total"]
        st["success_rate_pct"] = round((st["success"] / t_cnt) * 100.0, 1) if t_cnt > 0 else 0.0
        st["module"] = _resolve_action_module(st["action_type"])
        by_action.append(st)

        m_agg = module_map.setdefault(
            st["module"],
            {"module": st["module"], "total": 0, "success": 0, "failed": 0},
        )
        m_agg["total"] += st["total"]
        m_agg["success"] += st["success"]
        m_agg["failed"] += st["failed"]

    by_module = []
    for m_agg in sorted(module_map.values(), key=lambda x: (-x["total"], x["module"])):
        mt = m_agg["total"]
        m_agg["success_rate_pct"] = round((m_agg["success"] / mt) * 100.0, 1) if mt > 0 else 0.0
        by_module.append(m_agg)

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
            "by_module": by_module,
            "series": buckets,
        },
        "resources": {
            "deltas": deltas,
            "series": series,
        },
    }


_LAST_ERR_TOTAL: Optional[int] = None
_LAST_WARN_TOTAL: Optional[int] = None
_LAST_METRICS_PRUNE_MONO: float = 0.0
_MSK_TZ = timezone(timedelta(hours=3))


def _collect_recent_active_modules(window_sec: float = 120.0) -> List[str]:
    """Возвращает список модулей, выполнявшихся или активных за последние window_sec секунд."""
    modules: List[str] = []
    try:
        from core.module_registry import module_registry
        now_utc = datetime.now(timezone.utc)
        for key in module_registry.keys():
            rt = module_registry.get_runtime(key)
            if not isinstance(rt, dict):
                continue
            if int(rt.get("running_count") or 0) > 0:
                modules.append(key)
                continue
            last_dt = rt.get("last_finished_at") or rt.get("last_started_at")
            if isinstance(last_dt, datetime):
                dt_utc = last_dt.replace(tzinfo=timezone.utc) if last_dt.tzinfo is None else last_dt.astimezone(timezone.utc)
                if (now_utc - dt_utc).total_seconds() <= window_sec:
                    modules.append(key)
    except Exception:
        pass
    return modules


async def prune_system_metrics_history(
    engine: Optional[Any] = None,
    max_age_hours: int = 48,
) -> int:
    """Удаляет записи system_metrics_history старше max_age_hours (по умолчанию 48ч)."""
    from sqlalchemy import delete
    from core.models import SystemMetricsHistory

    target_engine = engine or get_engine()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, int(max_age_hours)))
    try:
        async with get_session(target_engine) as session:
            res = await session.execute(
                delete(SystemMetricsHistory).where(SystemMetricsHistory.recorded_at < cutoff)
            )
            await session.commit()
            return int(res.rowcount or 0)
    except Exception:
        return 0


async def record_system_metrics_tick(
    engine: Optional[Any] = None,
    *,
    state_hub: Optional[Any] = None,
    lifecycle_manager: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """Снимает легкий срез ресурсов, ошибок и активных модулей и сохраняет 1 строку в system_metrics_history."""
    global _LAST_ERR_TOTAL, _LAST_WARN_TOTAL, _LAST_METRICS_PRUNE_MONO
    import asyncio
    import json
    from core.models import BotConfig, SystemMetricsHistory

    target_engine = engine or get_engine()
    os_m = await asyncio.to_thread(_collect_os_process_metrics)
    proc = os_m.get("process") or {}
    sys_m = os_m.get("system") or {}
    other_srvs = (os_m.get("other_services") or {}).get("services") or []
    pg_pss_mb = round(
        sum(
            float(s.get("ram_mb") or 0.0)
            for s in other_srvs
            if "postgres" in str(s.get("service_name") or "").lower()
        ),
        2,
    )

    err_total, warn_total = admin_log_buffer.get_error_warning_totals()
    if _LAST_ERR_TOTAL is None:
        errors_delta = err_total
        warnings_delta = warn_total
    else:
        errors_delta = max(0, err_total - _LAST_ERR_TOTAL)
        warnings_delta = max(0, warn_total - _LAST_WARN_TOTAL)
    _LAST_ERR_TOTAL = err_total
    _LAST_WARN_TOTAL = warn_total

    try:
        tasks_count = len(asyncio.all_tasks())
    except Exception:
        tasks_count = 0

    sse_clients = admin_log_buffer.active_subscribers_count()
    if state_hub is not None:
        try:
            subs_map = getattr(state_hub, "_subscribers", {})
            sse_clients += sum(len(s) for s in subs_map.values())
        except Exception:
            pass

    active_accounts = 0
    try:
        async with get_session(target_engine) as session:
            paused_ids = set(
                int(aid)
                for aid in (
                    await session.execute(
                        select(BotConfig.account_id).where(BotConfig.is_paused == True)
                    )
                ).scalars().all()
                if aid is not None
            )
            acc_ids = (
                await session.execute(
                    select(Account.id).where(Account.status == "active", Account.is_active == True)
                )
            ).scalars().all()
            active_accounts = sum(1 for aid in acc_ids if int(aid) not in paused_ids)
    except Exception:
        if lifecycle_manager is not None:
            try:
                snap = lifecycle_manager.get_status_snapshot()
                active_accounts = sum(
                    1 for info in (snap.get("accounts") or {}).values()
                    if not info.get("is_paused", False)
                )
            except Exception:
                active_accounts = 0

    active_mods = _collect_recent_active_modules(120.0)
    now_utc = datetime.now(timezone.utc)
    row_data = {
        "recorded_at": now_utc,
        "vps_ram_mb": sys_m.get("mem_used_mb"),
        "swap_mb": sys_m.get("swap_used_mb"),
        "bot_rss_mb": proc.get("rss_mb"),
        "pg_pss_mb": pg_pss_mb,
        "cpu_pct": sys_m.get("cpu_percent"),
        "bot_cpu_pct": proc.get("cpu_percent"),
        "tasks_count": tasks_count,
        "sse_clients": sse_clients,
        "active_accounts": active_accounts,
        "errors_delta": errors_delta,
        "warnings_delta": warnings_delta,
        "active_modules_json": json.dumps(active_mods, ensure_ascii=False),
    }

    try:
        async with get_session(target_engine) as session:
            session.add(SystemMetricsHistory(**row_data))
            await session.commit()
    except Exception:
        return None

    now_mono = time.monotonic()
    if _LAST_METRICS_PRUNE_MONO <= 0 or (now_mono - _LAST_METRICS_PRUNE_MONO) >= 3600.0:
        _LAST_METRICS_PRUNE_MONO = now_mono
        await prune_system_metrics_history(target_engine, max_age_hours=48)

    return row_data


async def fetch_system_metrics_history(
    engine: Optional[Any] = None,
    hours: int = 24,
) -> List[Dict[str, Any]]:
    """Читает историю системных метрик за последние hours часов (по возрастанию времени)."""
    import json
    from core.models import SystemMetricsHistory

    target_engine = engine or get_engine()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours)))
    out: List[Dict[str, Any]] = []
    try:
        async with get_session(target_engine) as session:
            rows = (
                await session.execute(
                    select(SystemMetricsHistory)
                    .where(SystemMetricsHistory.recorded_at >= cutoff)
                    .order_by(SystemMetricsHistory.recorded_at.asc(), SystemMetricsHistory.id.asc())
                )
            ).scalars().all()
            for r in rows:
                dt = r.recorded_at
                dt_utc = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
                try:
                    mods = json.loads(r.active_modules_json or "[]")
                    if not isinstance(mods, list):
                        mods = []
                except Exception:
                    mods = []
                out.append({
                    "recorded_at": dt_utc,
                    "vps_ram_mb": float(r.vps_ram_mb or 0.0),
                    "swap_mb": float(r.swap_mb or 0.0),
                    "bot_rss_mb": float(r.bot_rss_mb or 0.0),
                    "pg_pss_mb": float(r.pg_pss_mb or 0.0),
                    "cpu_pct": float(r.cpu_pct or 0.0),
                    "bot_cpu_pct": float(r.bot_cpu_pct or 0.0),
                    "tasks_count": int(r.tasks_count or 0),
                    "sse_clients": int(r.sse_clients or 0),
                    "active_accounts": int(r.active_accounts or 0),
                    "errors_delta": int(r.errors_delta or 0),
                    "warnings_delta": int(r.warnings_delta or 0),
                    "active_modules": mods,
                })
    except Exception:
        return []
    return out


def build_metrics_hourly_and_anomalies(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Строит почасовую сводку (МСК, до 24 строк) и выявляет скачки/падения ресурсов и ошибки."""
    hourly_buckets: Dict[str, Dict[str, Any]] = {}
    anomalies: List[Dict[str, Any]] = []

    prev: Optional[Dict[str, Any]] = None
    for row in rows:
        dt_utc: datetime = row["recorded_at"]
        dt_msk = dt_utc.astimezone(_MSK_TZ)
        hour_key = dt_msk.strftime("%d.%m %H:00")
        b = hourly_buckets.setdefault(
            hour_key,
            {
                "hour_msk": hour_key,
                "bot_rss_vals": [],
                "pg_pss_vals": [],
                "swap_vals": [],
                "cpu_vals": [],
                "tasks_max": 0,
                "errors": 0,
                "warnings": 0,
            },
        )
        b["bot_rss_vals"].append(float(row.get("bot_rss_mb") or 0.0))
        b["pg_pss_vals"].append(float(row.get("pg_pss_mb") or 0.0))
        b["swap_vals"].append(float(row.get("swap_mb") or 0.0))
        b["cpu_vals"].append(float(row.get("cpu_pct") or 0.0))
        b["tasks_max"] = max(b["tasks_max"], int(row.get("tasks_count") or 0))
        b["errors"] += int(row.get("errors_delta") or 0)
        b["warnings"] += int(row.get("warnings_delta") or 0)

        events: List[str] = []
        if prev is not None:
            d_rss = float(row.get("bot_rss_mb") or 0.0) - float(prev.get("bot_rss_mb") or 0.0)
            if abs(d_rss) >= 25.0:
                sign = "+" if d_rss >= 0 else ""
                events.append(
                    f"Bot RSS: {prev['bot_rss_mb']:.0f} -> {row['bot_rss_mb']:.0f} МБ ({sign}{d_rss:.0f} МБ)"
                )
            d_pg = float(row.get("pg_pss_mb") or 0.0) - float(prev.get("pg_pss_mb") or 0.0)
            if abs(d_pg) >= 30.0:
                sign = "+" if d_pg >= 0 else ""
                events.append(
                    f"PG PSS: {prev['pg_pss_mb']:.0f} -> {row['pg_pss_mb']:.0f} МБ ({sign}{d_pg:.0f} МБ)"
                )
            d_swap = float(row.get("swap_mb") or 0.0) - float(prev.get("swap_mb") or 0.0)
            if d_swap >= 20.0:
                events.append(
                    f"Swap: {prev['swap_mb']:.0f} -> {row['swap_mb']:.0f} МБ (+{d_swap:.0f} МБ)"
                )
        if float(row.get("cpu_pct") or 0.0) >= 60.0:
            events.append(f"Пик CPU: {row['cpu_pct']:.1f}%")
        if int(row.get("errors_delta") or 0) > 0:
            events.append(f"Ошибки в тике: {int(row['errors_delta'])}")

        if events:
            anomalies.append({
                "time_msk": dt_msk.strftime("%d.%m %H:%M"),
                "events": events,
                "pg_pss_mb": float(row.get("pg_pss_mb") or 0.0),
                "swap_mb": float(row.get("swap_mb") or 0.0),
                "cpu_pct": float(row.get("cpu_pct") or 0.0),
                "active_modules": list(row.get("active_modules") or []),
            })
        prev = row

    hourly_summary: List[Dict[str, Any]] = []
    for b in list(hourly_buckets.values())[-24:]:
        rss_v = b["bot_rss_vals"]
        pg_v = b["pg_pss_vals"]
        sw_v = b["swap_vals"]
        cpu_v = b["cpu_vals"]
        hourly_summary.append({
            "hour_msk": b["hour_msk"],
            "bot_rss_min": round(min(rss_v), 1) if rss_v else 0.0,
            "bot_rss_avg": round(sum(rss_v) / len(rss_v), 1) if rss_v else 0.0,
            "bot_rss_max": round(max(rss_v), 1) if rss_v else 0.0,
            "pg_pss_avg": round(sum(pg_v) / len(pg_v), 1) if pg_v else 0.0,
            "pg_pss_max": round(max(pg_v), 1) if pg_v else 0.0,
            "swap_max": round(max(sw_v), 1) if sw_v else 0.0,
            "cpu_avg": round(sum(cpu_v) / len(cpu_v), 1) if cpu_v else 0.0,
            "cpu_max": round(max(cpu_v), 1) if cpu_v else 0.0,
            "tasks_max": b["tasks_max"],
            "errors": b["errors"],
            "warnings": b["warnings"],
        })

    return {"hourly": hourly_summary, "anomalies": anomalies}


def find_nearest_metric(
    rows: List[Dict[str, Any]],
    target_ts_utc: datetime,
    max_delta_sec: float = 180.0,
) -> Optional[Dict[str, Any]]:
    """Находит ближайшую точку метрик к target_ts_utc в пределах max_delta_sec секунд."""
    if not rows or target_ts_utc is None:
        return None
    t_utc = target_ts_utc.replace(tzinfo=timezone.utc) if target_ts_utc.tzinfo is None else target_ts_utc.astimezone(timezone.utc)
    best: Optional[Dict[str, Any]] = None
    best_diff = float("inf")
    for r in rows:
        dt = r.get("recorded_at")
        if not isinstance(dt, datetime):
            continue
        diff = abs((dt - t_utc).total_seconds())
        if diff < best_diff and diff <= max_delta_sec:
            best_diff = diff
            best = r
    return best


def register_global_metrics_history_job(
    scheduler: Any,
    db_engine: Any,
    *,
    state_hub: Optional[Any] = None,
    lifecycle_manager: Optional[Any] = None,
) -> str:
    """Регистрирует единую глобальную задачу записи системных метрик (каждые 2 минуты)."""
    job_id = "global_system_metrics_history"

    async def _tick() -> None:
        try:
            await record_system_metrics_tick(
                db_engine,
                state_hub=state_hub,
                lifecycle_manager=lifecycle_manager,
            )
        except Exception:
            pass

    scheduler.add_job(
        _tick,
        trigger="interval",
        seconds=120,
        id=job_id,
        name="Global System Metrics History",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
    )
    return job_id
