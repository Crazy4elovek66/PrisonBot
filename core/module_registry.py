import asyncio
import inspect
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from sqlalchemy import select

from core.config import settings
from core.database import (
    get_engine,
    get_or_create_config,
    get_session,
    is_module_admin_enabled,
    is_night_mode_active,
)
from core.models import ActionLog

logger = logging.getLogger(__name__)

_WORKER_SEMAPHORES: Dict[tuple, asyncio.Semaphore] = {}


def get_worker_semaphore(module_key: str) -> Optional[asyncio.Semaphore]:
    """Возвращает asyncio.Semaphore для ограничения пикового параллелизма тяжелых воркеров."""
    key = str(module_key or "").strip().lower()
    if key == "boss":
        group = "boss"
        limit = max(1, int(getattr(settings, "BOSS_WORKER_MAX_CONCURRENCY", 5)))
    elif key == "routine":
        group = "routine"
        limit = max(1, int(getattr(settings, "ROUTINE_WORKER_MAX_CONCURRENCY", 4)))
    elif key in ("bg_db_job", "boss_presets", "fast_friends", "profile_enrichment"):
        group = "bg_db_job"
        limit = max(1, int(getattr(settings, "BG_DB_JOB_MAX_CONCURRENCY", 4)))
    else:
        return None

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    cache_key = (group, id(loop), limit)
    sem = _WORKER_SEMAPHORES.get(cache_key)
    if sem is None:
        # Очищаем устаревшие семафоры для той же группы/цикла при смене лимита
        stale = [k for k in _WORKER_SEMAPHORES if k[0] == group and k[1] == id(loop)]
        for sk in stale:
            _WORKER_SEMAPHORES.pop(sk, None)
        sem = asyncio.Semaphore(limit)
        _WORKER_SEMAPHORES[cache_key] = sem
    return sem


@dataclass(frozen=True)
class ModuleDefinition:
    key: str
    name: str
    category: str
    description: str
    job_id_tpl: str
    config_fields: List[str] = field(default_factory=list)
    interval_configurable: bool = False
    default_interval_minutes: float = 5.0
    action_log_prefixes: List[str] = field(default_factory=list)
    worker_attr: str = ""


MODULE_DEFINITIONS: List[ModuleDefinition] = [
    ModuleDefinition(
        key="routine",
        name="Рутина и ресурсы",
        category="economy",
        description="Делюги, подогревы, тушенка, туалетная бумага, Катала и коллекции",
        job_id_tpl="acc_{acc_id}_routine",
        config_fields=["auto_business", "auto_podogrev_collect", "auto_podogrev_send", "auto_toilet_paper", "auto_katala", "auto_events"],
        interval_configurable=True,
        default_interval_minutes=5.0,
        action_log_prefixes=[
            "init_player", "claim_toilet_paper", "collect_business", "update_beard",
            "collect_podogrev", "send_podogrev", "kolsik", "katala", "monthly",
            "auto_harknut", "auto_upgradebiceps", "auto_tossdroj", "biceps",
            "spit", "yeast", "baul", "collection", "podogrev", "toilet_paper",
            "stew", "get_businesses",
        ],
        worker_attr="routine_worker",
    ),
    ModuleDefinition(
        key="boss",
        name="Боссы и пресеты",
        category="combat",
        description="Автопризыв, добивание, рукопашка, пресеты и сбор наград с боссов",
        job_id_tpl="acc_{acc_id}_boss",
        config_fields=["auto_boss_enabled"],
        interval_configurable=False,
        default_interval_minutes=1.0,
        action_log_prefixes=[
            "boss_melee_hit", "boss_auto_summon", "claim_boss_reward", "buy_boss_key",
            "boss_", "claim_boss", "summon_boss", "attack_boss", "melee",
        ],
        worker_attr="boss_worker",
    ),
    ModuleDefinition(
        key="prison",
        name="Ходки и мастера",
        category="energy",
        description="Трата энергии в тюрьмах и у мастеров, учет лимитов",
        job_id_tpl="acc_{acc_id}_prison",
        config_fields=["auto_prison", "auto_masters"],
        interval_configurable=True,
        default_interval_minutes=15.0,
        action_log_prefixes=["prison_work", "master_work", "prison_", "master_"],
        worker_attr="prison_worker",
    ),
    ModuleDefinition(
        key="social",
        name="Кореша и аудит",
        category="social",
        description="Автоприем заявок в друзья, статистика урона и чистка неактивных",
        job_id_tpl="acc_{acc_id}_social",
        config_fields=["auto_friends", "auto_friend_cleanup"],
        interval_configurable=True,
        default_interval_minutes=30.0,
        action_log_prefixes=[
            "accept_friend", "decline_friend", "remove_friend", "friend_remove",
            "friend_cleanup", "claim_gift", "gift", "social_",
        ],
        worker_attr="social_worker",
    ),
    ModuleDefinition(
        key="friend_outreach",
        name="Рассылка в друзья",
        category="social",
        description="Поиск кандидатов в рейдах и отправка заявок по критериям",
        job_id_tpl="acc_{acc_id}_friend_outreach",
        config_fields=["friend_outreach_enabled"],
        interval_configurable=True,
        default_interval_minutes=5.0,
        action_log_prefixes=["friend_outreach", "outreach_", "send_friend_request", "raid_scan", "guild_scan"],
        worker_attr="friend_outreach_worker",
    ),
    ModuleDefinition(
        key="poker",
        name="Покер",
        category="games",
        description="Автоматические игры в покер с защитой баланса",
        job_id_tpl="acc_{acc_id}_poker",
        config_fields=["auto_poker_enabled"],
        interval_configurable=True,
        default_interval_minutes=4.0,
        action_log_prefixes=["poker"],
        worker_attr="poker_worker",
    ),
    ModuleDefinition(
        key="fartovy",
        name="Фартовый",
        category="games",
        description="Бесплатные спины и трата зеленых/красных спичек",
        job_id_tpl="acc_{acc_id}_fartovy",
        config_fields=["auto_fartovy_enabled"],
        interval_configurable=True,
        default_interval_minutes=4.0,
        action_log_prefixes=["fartovy"],
        worker_attr="fartovy_worker",
    ),
    ModuleDefinition(
        key="zaruby",
        name="Зарубы",
        category="events",
        description="Автозапуск, выполнение безопасных заданий и сбор наград заруб",
        job_id_tpl="acc_{acc_id}_zaruby",
        config_fields=["auto_zaruby_enabled"],
        interval_configurable=True,
        default_interval_minutes=4.0,
        action_log_prefixes=["zaruby", "zaruba"],
        worker_attr="zaruby_worker",
    ),
    ModuleDefinition(
        key="sled",
        name="Санки",
        category="events",
        description="Автослив дыхалки в событии Санки и выбор силы толчка",
        job_id_tpl="acc_{acc_id}_sled",
        config_fields=["auto_sled_enabled"],
        interval_configurable=True,
        default_interval_minutes=4.0,
        action_log_prefixes=["sled_race", "sled_buy", "sled"],
        worker_attr="sled_worker",
    ),
    ModuleDefinition(
        key="status_guard",
        name="Контроль мысли",
        category="admin",
        description="Мониторинг и автоматическое восстановление мысли персонажа",
        job_id_tpl="acc_{acc_id}_status_guard",
        config_fields=["status_guard_enabled"],
        interval_configurable=True,
        default_interval_minutes=10.0,
        action_log_prefixes=["status_guard_enforce", "status_guard_"],
        worker_attr="status_guard_worker",
    ),
]


def _iso_or_none(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


class ModuleRegistry:
    """Единый реестр всех 9 фоновых воркеров с телеметрией и админ-рубильником."""

    def __init__(self) -> None:
        self._defs: Dict[str, ModuleDefinition] = {d.key: d for d in MODULE_DEFINITIONS}
        self._runtime: Dict[str, Dict[str, Any]] = {
            d.key: {
                "is_running": False,
                "running_count": 0,
                "last_run_at": None,
                "last_started_at": None,
                "last_finished_at": None,
                "last_duration_ms": None,
                "last_result": None,
                "last_error": None,
            }
            for d in MODULE_DEFINITIONS
        }
        self._account_runtime: Dict[Tuple[int, str], Dict[str, Any]] = {}

    def keys(self) -> List[str]:
        return [d.key for d in MODULE_DEFINITIONS]

    def get_definition(self, module_key: str) -> Optional[ModuleDefinition]:
        return self._defs.get(str(module_key or "").strip().lower())

    def get_runtime(self, module_key: str, account_id: Optional[int] = None) -> Dict[str, Any]:
        key = str(module_key or "").strip().lower()
        if account_id is not None:
            acc_key = (int(account_id), key)
            return self._account_runtime.setdefault(acc_key, {
                "is_running": False,
                "last_run_at": None,
                "last_started_at": None,
                "last_finished_at": None,
                "last_duration_ms": None,
                "last_result": None,
                "last_error": None,
            })
        return self._runtime.setdefault(key, {
            "is_running": False,
            "running_count": 0,
            "last_run_at": None,
            "last_started_at": None,
            "last_finished_at": None,
            "last_duration_ms": None,
            "last_result": None,
            "last_error": None,
        })

    def wrap_job(
        self,
        module_key: str,
        fn: Callable[..., Awaitable[Any]],
        account_id: int = 1,
        db_engine: Optional[Any] = None,
    ) -> Callable[..., Awaitable[Any]]:
        async def _wrapped(*args: Any, **kwargs: Any) -> Any:
            return await self.run_managed(
                module_key,
                fn,
                account_id=account_id,
                db_engine=db_engine,
                *args,
                **kwargs,
            )

        _wrapped.__name__ = f"managed_{module_key}"
        return _wrapped

    async def run_managed(
        self,
        module_key: str,
        fn: Callable[..., Awaitable[Any]],
        account_id: int = 1,
        db_engine: Optional[Any] = None,
        *args: Any,
        force: bool = False,
        **kwargs: Any,
    ) -> Any:
        key = str(module_key or "").strip().lower()
        acc_id = int(account_id or 1)
        rt = self.get_runtime(key, account_id=acc_id)
        agg_rt = self.get_runtime(key)
        engine = db_engine or get_engine()

        if rt.get("is_running"):
            return {"status": "skipped", "reason": "already_running"}

        sem = get_worker_semaphore(key)

        async def _execute_under_lock() -> Any:
            try:
                cfg = await get_or_create_config(acc_id, engine)
            except Exception as exc:
                logger.debug("ModuleRegistry config load failed for %s: %s", key, exc)
                cfg = None

            if cfg is not None and not is_module_admin_enabled(cfg, key):
                rt["last_result"] = "disabled_by_admin"
                rt["is_running"] = False
                return {"status": "skipped", "reason": "disabled_by_admin"}

            if rt.get("is_running"):
                return {"status": "skipped", "reason": "already_running"}

            rt["is_running"] = True
            now_dt = datetime.now(timezone.utc)
            rt["last_started_at"] = now_dt
            agg_rt["running_count"] = int(agg_rt.get("running_count") or 0) + 1
            agg_rt["is_running"] = True
            agg_rt["last_started_at"] = now_dt
            started_mono = time.monotonic()
            try:
                call_kwargs = dict(kwargs)
                if force:
                    try:
                        sig = inspect.signature(fn)
                        if "force" in sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                        ):
                            call_kwargs["force"] = True
                    except (TypeError, ValueError):
                        pass
                res = await fn(*args, **call_kwargs)
                fin_dt = datetime.now(timezone.utc)
                dur_ms = int(round((time.monotonic() - started_mono) * 1000))
                last_res = str(res.get("reason") or res.get("status")) if (isinstance(res, dict) and res.get("status")) else "ok"
                rt["last_run_at"] = fin_dt
                rt["last_finished_at"] = fin_dt
                rt["last_duration_ms"] = dur_ms
                rt["last_result"] = last_res
                rt["last_error"] = None
                agg_rt["last_run_at"] = fin_dt
                agg_rt["last_finished_at"] = fin_dt
                agg_rt["last_duration_ms"] = dur_ms
                agg_rt["last_result"] = last_res
                agg_rt["last_error"] = None
                return res
            except Exception as exc:
                fin_dt = datetime.now(timezone.utc)
                dur_ms = int(round((time.monotonic() - started_mono) * 1000))
                err_msg = str(exc)[:300]
                rt["last_run_at"] = fin_dt
                rt["last_finished_at"] = fin_dt
                rt["last_duration_ms"] = dur_ms
                rt["last_result"] = "error"
                rt["last_error"] = err_msg
                agg_rt["last_run_at"] = fin_dt
                agg_rt["last_finished_at"] = fin_dt
                agg_rt["last_duration_ms"] = dur_ms
                agg_rt["last_result"] = "error"
                agg_rt["last_error"] = err_msg
                logger.error("Managed job %s error: %s", key, exc, exc_info=True)
                return {"status": "error", "error": str(exc)}
            finally:
                rt["is_running"] = False
                agg_rt["running_count"] = max(0, int(agg_rt.get("running_count") or 1) - 1)
                agg_rt["is_running"] = agg_rt["running_count"] > 0

        if sem is not None:
            async with sem:
                return await _execute_under_lock()
        return await _execute_under_lock()

    async def get_modules_snapshot(
        self,
        account_id: int = 1,
        db_engine: Optional[Any] = None,
        scheduler: Optional[Any] = None,
        controller: Optional[Any] = None,
        health_monitor: Optional[Any] = None,
        workers_map: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        engine = db_engine or get_engine()
        cfg = await get_or_create_config(account_id, engine)

        # Aggregate ActionLog for last 24h
        cutoff = datetime.utcnow() - timedelta(hours=24)
        logs_24h: List[tuple] = []
        try:
            async with get_session(engine) as session:
                res = await session.execute(
                    select(ActionLog.action_type, ActionLog.success).where(
                        ActionLog.account_id == account_id,
                        ActionLog.created_at >= cutoff,
                    )
                )
                logs_24h = list(res.all())
        except Exception as exc:
            logger.debug("ModuleRegistry ActionLog query failed: %s", exc)

        is_maintenance = bool(health_monitor and getattr(health_monitor, "is_maintenance", False))
        is_paused = bool(getattr(cfg, "is_paused", False))
        night_active = is_night_mode_active(cfg)
        workers = workers_map or {}

        result: List[Dict[str, Any]] = []
        for d in MODULE_DEFINITIONS:
            rt = self.get_runtime(d.key, account_id=account_id)
            admin_enabled = is_module_admin_enabled(cfg, d.key)
            config_enabled = any(bool(getattr(cfg, f, False)) for f in d.config_fields) if d.config_fields else True

            worker_obj = workers.get(d.key)
            if worker_obj is None and controller is not None and d.worker_attr:
                worker_obj = getattr(controller, d.worker_attr, None)

            cooldown_until = getattr(worker_obj, "_cooldown_until", 0.0) if worker_obj else 0.0
            in_cooldown = bool(isinstance(cooldown_until, (int, float)) and cooldown_until > time.monotonic())

            # Next run & interval from APScheduler
            job_id = d.job_id_tpl.format(acc_id=account_id)
            next_run_at: Optional[str] = None
            interval_minutes: Optional[float] = d.default_interval_minutes
            if scheduler is not None:
                try:
                    job = scheduler.get_job(job_id)
                    if job is not None:
                        if getattr(job, "next_run_time", None) is not None:
                            next_run_at = _iso_or_none(job.next_run_time)
                        trig = getattr(job, "trigger", None)
                        iv = getattr(trig, "interval", None)
                        if iv is not None:
                            interval_minutes = round(iv.total_seconds() / 60.0, 2)
                except Exception:
                    pass
            if d.key == "status_guard":
                cfg_sg_iv = float(getattr(cfg, "status_guard_interval_minutes", 3) or 3)
                if interval_minutes is None or interval_minutes <= 0:
                    interval_minutes = cfg_sg_iv

            # Priority: maintenance -> disabled_by_admin -> paused -> sleeping -> running -> cooldown -> disabled -> error -> idle
            if is_maintenance:
                state = "maintenance"
            elif not admin_enabled:
                state = "disabled_by_admin"
            elif is_paused:
                state = "paused"
            elif night_active and d.key in ("boss", "status_guard"):
                state = "sleeping"
            elif rt.get("is_running"):
                state = "running"
            elif in_cooldown:
                state = "cooldown"
            elif not config_enabled:
                state = "disabled"
            elif rt.get("last_error"):
                state = "error"
            else:
                state = "idle"

            runs_24h = 0
            errors_24h = 0
            prefixes = tuple(p.lower() for p in d.action_log_prefixes)
            if prefixes:
                for act_name, ok in logs_24h:
                    low = str(act_name or "").lower()
                    if any(pref in low for pref in prefixes):
                        runs_24h += 1
                        if not ok:
                            errors_24h += 1

            result.append({
                "key": d.key,
                "name": d.name,
                "category": d.category,
                "description": d.description,
                "admin_enabled": admin_enabled,
                "config_enabled": config_enabled,
                "state": state,
                "last_run_at": _iso_or_none(rt.get("last_run_at")),
                "next_run_at": next_run_at,
                "last_duration_ms": rt.get("last_duration_ms"),
                "last_result": rt.get("last_result"),
                "last_error": rt.get("last_error"),
                "runs_24h": runs_24h,
                "ok_24h": max(0, runs_24h - errors_24h),
                "errors_24h": errors_24h,
                "interval_minutes": interval_minutes,
                "interval_configurable": d.interval_configurable,
            })
        return result


module_registry = ModuleRegistry()
