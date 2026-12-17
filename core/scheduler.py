import asyncio
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from core.config import settings
from core.state_hub import state_hub as global_state_hub
from core.server_health import server_health_monitor, GameMaintenanceError
from workers.routine_worker import RoutineWorker
from workers.boss_worker import BossWorker
from workers.prison_worker import PrisonWorker
from workers.social_worker import SocialWorker

logger = logging.getLogger(__name__)


class SchedulerController:
    """
    Адаптивный контроллер фонового планировщика:
    - Переводит BossWorker на быстрый тик (12с) при активном бое/пресете и 60с в простое.
    - Переназначает PrisonWorker точно на момент накопления энергии для 1 следующего этапа.
    - Обеспечивает мгновенное пробуждение воркеров при изменении настроек и ручном запуске.
    - Поддерживает многоуровневый 24/7 фоновый прогрев LiveStateHub.
    """

    BOSS_FAST_INTERVAL_SEC = 12
    BOSS_IDLE_INTERVAL_SEC = 60
    FRIEND_REQUESTS_FAST_SEC = 30
    TIER1_FAST_SEC = 20
    TIER1_IDLE_SEC = 40
    TIER2_INTERVAL_SEC = 105
    TIER3_INTERVAL_SEC = 360

    def __init__(
        self,
        scheduler: AsyncIOScheduler,
        routine_worker: RoutineWorker,
        boss_worker: Optional[BossWorker] = None,
        prison_worker: Optional[PrisonWorker] = None,
        social_worker: Optional[SocialWorker] = None,
        state_hub: Optional[Any] = None,
        subscriber_grace_sec: float = 20.0,
    ) -> None:
        self.scheduler = scheduler
        self.routine_worker = routine_worker
        self.boss_worker = boss_worker
        self.prison_worker = prison_worker
        self.social_worker = social_worker
        self.state_hub = state_hub or global_state_hub
        self._subscriber_grace_sec = max(0.0, float(subscriber_grace_sec))
        self.health_monitor = server_health_monitor
        self.account_id = getattr(routine_worker, "account_id", 1)
        self._boss_fast_mode = False
        self._battle_watcher_task: Optional[asyncio.Task] = None
        self._immediate_boss_task: Optional[asyncio.Task] = None
        self._immediate_prison_task: Optional[asyncio.Task] = None
        self._immediate_routine_task: Optional[asyncio.Task] = None
        self._immediate_social_req_task: Optional[asyncio.Task] = None
        self._melee_timer_task: Optional[asyncio.Task] = None
        self._melee_timer_target_mono: Optional[float] = None
        self._business_timer_task: Optional[asyncio.Task] = None
        self._katala_timer_task: Optional[asyncio.Task] = None
        self._wakeup_tasks: Dict[str, asyncio.Task] = {}
        self.worker_status: Dict[str, Dict[str, Any]] = {}
        self.poker_worker: Optional[Any] = None
        self.fartovy_worker: Optional[Any] = None
        self.zaruby_worker: Optional[Any] = None
        self.sled_worker: Optional[Any] = None
        self.status_guard_worker: Optional[Any] = None
        self._immediate_status_guard_task: Optional[asyncio.Task] = None
        self._last_ui_connect_refresh_mono: float = 0.0
        self._is_paused: bool = False
        self._account_job_ids: List[str] = []
        self._first_sub_cb: Optional[Any] = None
        self._live_loop_task: Optional[asyncio.Task] = None

    def _resolve_job_id(self, primary_id: str, legacy_id: Optional[str] = None) -> str:
        if self.scheduler is not None:
            if self.scheduler.get_job(primary_id) is not None:
                return primary_id
            if legacy_id and self.scheduler.get_job(legacy_id) is not None:
                return legacy_id
        return primary_id

    def is_paused(self) -> bool:
        return bool(self._is_paused)

    def pause(self) -> int:
        self._is_paused = True
        self.set_boss_fast_mode(False)
        if self._live_loop_task is not None and not self._live_loop_task.done():
            self._live_loop_task.cancel()
        if self.scheduler is None:
            return 0
        return pause_account_jobs(self.scheduler, self.account_id)

    def resume(self) -> int:
        self._is_paused = False
        if self.scheduler is None:
            return 0
        return resume_account_jobs(self.scheduler, self.account_id)

    def schedule_wakeup(self, worker_name: str, run_at_utc: datetime) -> None:
        """
        Универсальный real-time wake-up триггер для любого независимого воркера.
        Пробуждает воркер точно по откату серверного таймера (без блокировки соседних воркеров).
        """
        now_utc = datetime.now(timezone.utc)
        target = run_at_utc if run_at_utc.tzinfo else run_at_utc.replace(tzinfo=timezone.utc)
        delay = max(1.0, min((target - now_utc).total_seconds(), 86500.0))

        old_task = self._wakeup_tasks.get(worker_name)
        if old_task is not None and not old_task.done():
            old_task.cancel()

        st = self.worker_status.setdefault(worker_name, {})
        st["next_wakeup_at"] = target.isoformat()

        async def _runner() -> None:
            try:
                await asyncio.sleep(delay)
                if self.health_monitor and self.health_monitor.is_maintenance:
                    return
                worker_map = {
                    "poker": self.poker_worker,
                    "fartovy": self.fartovy_worker,
                    "zaruby": self.zaruby_worker,
                    "sled": self.sled_worker,
                    "boss": self.boss_worker,
                    "prison": self.prison_worker,
                    "routine": self.routine_worker,
                    "social": self.social_worker,
                    "status_guard": self.status_guard_worker,
                }
                w = worker_map.get(worker_name)
                if w is not None and hasattr(w, "run_cycle"):
                    st["status"] = "running"
                    st["last_run_at"] = datetime.now(timezone.utc).isoformat()
                    res = await w.run_cycle()
                    st["status"] = "idle"
                    st["last_result"] = res.get("status") if isinstance(res, dict) else "ok"
            except asyncio.CancelledError:
                return
            except Exception as exc:
                st["status"] = "error"
                st["last_result"] = str(exc)
                logger.debug("Wakeup error for %s: %s", worker_name, exc)

        try:
            loop = asyncio.get_running_loop()
            t = loop.create_task(_runner(), name=f"wakeup_{self.account_id}_{worker_name}")
            self._wakeup_tasks[worker_name] = t
            t.add_done_callback(
                lambda done_t, wn=worker_name: self._wakeup_tasks.pop(wn, None)
                if self._wakeup_tasks.get(wn) is done_t
                else None
            )
        except RuntimeError:
            pass

    def set_boss_fast_mode(self, active: bool) -> None:
        """Переключает интервал проверки боссов (адаптивный BattleWatcher в бою / 60с в простое)."""
        target_fast = bool(active)
        if target_fast == self._boss_fast_mode:
            if target_fast and (self._battle_watcher_task is None or self._battle_watcher_task.done()):
                self._start_battle_watcher()
            return
        self._boss_fast_mode = target_fast

        if target_fast:
            self._start_battle_watcher()
            watcher_alive = self._battle_watcher_task is not None and not self._battle_watcher_task.done()
            interval_sec = (
                max(12, int(settings.BOSS_WATCHED_SAFETY_INTERVAL_SEC))
                if watcher_alive
                else self.BOSS_FAST_INTERVAL_SEC
            )
        else:
            self._stop_battle_watcher()
            interval_sec = self.BOSS_IDLE_INTERVAL_SEC

        job_id = self._resolve_job_id(f"acc_{self.account_id}_boss", f"boss_worker_{self.account_id}")
        try:
            job = self.scheduler.get_job(job_id)
            if job is not None:
                self.scheduler.reschedule_job(job_id, trigger=IntervalTrigger(seconds=interval_sec))
                logger.info("BossWorker переключен в %s режим (%sс).", "быстрый" if target_fast else "фоновый", interval_sec)
        except Exception as e:
            logger.debug("Не удалось изменить интервал BossWorker: %s", e)

    def _start_battle_watcher(self) -> None:
        if not self.boss_worker:
            return
        if self._battle_watcher_task is not None and not self._battle_watcher_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._battle_watcher_task = loop.create_task(self._battle_watcher_loop())
        except RuntimeError:
            pass

    def _stop_battle_watcher(self) -> None:
        if self._battle_watcher_task is not None and not self._battle_watcher_task.done():
            self._battle_watcher_task.cancel()
        self._battle_watcher_task = None

    async def _battle_watcher_loop(self) -> None:
        from workers.boss_worker import compute_adaptive_battle_poll_interval

        last_logged_interval: Optional[float] = None
        try:
            while self._boss_fast_mode and not self._is_paused and self.boss_worker:
                cur_hp = None
                max_hp = None
                boss_entry = self.state_hub.get_slice(self.account_id, "boss")
                if boss_entry and isinstance(boss_entry.data, dict):
                    sess = boss_entry.data.get("session") or {}
                    if isinstance(sess, dict):
                        cur_hp = sess.get("currentHp")
                        max_hp = sess.get("maxHp")

                degraded = bool(
                    self.health_monitor.is_maintenance
                    or getattr(self.health_monitor, "consecutive_failures", 0) > 0
                )
                interval = compute_adaptive_battle_poll_interval(cur_hp, max_hp, server_degraded=degraded)
                if last_logged_interval != interval:
                    logger.info(
                        "BattleWatcher: адаптивный интервал %.1fс (hp=%s/%s, degraded=%s).",
                        interval,
                        cur_hp,
                        max_hp,
                        degraded,
                    )
                    last_logged_interval = interval

                await asyncio.sleep(interval)
                if self._is_paused or not self._boss_fast_mode or not self.boss_worker:
                    break

                tick = await self.boss_worker.watch_active_battle_tick()
                if tick.get("needs_action"):
                    if hasattr(self.boss_worker, "invalidate_bootstrap_cache"):
                        self.boss_worker.invalidate_bootstrap_cache()
                    cycle_res = await self.boss_worker.run_cycle()
                    did_mutate = isinstance(cycle_res, dict) and bool(
                        cycle_res.get("hits_performed")
                        or cycle_res.get("rewards_claimed")
                        or cycle_res.get("summoned_bosses")
                        or cycle_res.get("victories")
                    )
                    if did_mutate and self.state_hub.has_active_subscribers(self.account_id):
                        await self.refresh_tier1()
                elif not tick.get("active"):
                    self.set_boss_fast_mode(False)
                    break
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.debug("BattleWatcher завершился с ошибкой: %s", e)
        finally:
            if self._boss_fast_mode and self.scheduler is not None:
                job_id = self._resolve_job_id(f"acc_{self.account_id}_boss", f"boss_worker_{self.account_id}")
                try:
                    job = self.scheduler.get_job(job_id)
                    if job is not None:
                        self.scheduler.reschedule_job(
                            job_id,
                            trigger=IntervalTrigger(seconds=self.BOSS_FAST_INTERVAL_SEC),
                        )
                except Exception:
                    pass

    PRISON_MAX_SLEEP_SEC = 7200.0

    def reschedule_prison_in(self, wait_seconds: float) -> None:
        """Планирует следующее пробуждение PrisonWorker точно к моменту накопления энергии на 1 этап."""
        clamped = max(15.0, min(float(wait_seconds), self.PRISON_MAX_SLEEP_SEC))
        job_id = self._resolve_job_id(f"acc_{self.account_id}_prison", f"prison_worker_{self.account_id}")
        try:
            job = self.scheduler.get_job(job_id)
            if job is not None:
                next_dt = datetime.now(timezone.utc) + timedelta(seconds=clamped)
                self.scheduler.modify_job(job_id, next_run_time=next_dt)
                logger.info("Следующий цикл PrisonWorker назначен через %.0fс (%s).", clamped, next_dt.strftime("%H:%M:%S UTC"))
        except Exception as e:
            logger.debug("Не удалось переназначить next_run_time для PrisonWorker: %s", e)

    async def _run_boss_and_refresh(self, force_manual: bool = False) -> Any:
        if not self.boss_worker:
            return None
        try:
            res = await self.boss_worker.run_cycle(force_manual=force_manual)
            await self.refresh_tier1()
            return res
        except Exception as e:
            logger.warning("Ошибка немедленного цикла BossWorker: %s", e)
            return None

    async def _run_prison_and_refresh(self) -> Any:
        if not self.prison_worker:
            return None
        try:
            res = await self.prison_worker.run_cycle()
            await asyncio.gather(self.refresh_slice("profile"), self.refresh_slice("prisons"), return_exceptions=True)
            return res
        except Exception as e:
            logger.warning("Ошибка немедленного цикла PrisonWorker: %s", e)
            return None

    def trigger_boss_now(self, force_manual: bool = False) -> Optional[asyncio.Task]:
        """Немедленно запускает цикл BossWorker в фоне без ожидания следующего тика планировщика."""
        if not self.boss_worker:
            return None
        if self._immediate_boss_task is not None and not self._immediate_boss_task.done():
            return self._immediate_boss_task
        self._immediate_boss_task = asyncio.create_task(self._run_boss_and_refresh(force_manual=force_manual))
        return self._immediate_boss_task

    def trigger_prison_now(self) -> Optional[asyncio.Task]:
        """Немедленно запускает цикл PrisonWorker в фоне при изменении настроек."""
        if not self.prison_worker:
            return None
        if self._immediate_prison_task is not None and not self._immediate_prison_task.done():
            return self._immediate_prison_task
        self._immediate_prison_task = asyncio.create_task(self._run_prison_and_refresh())
        return self._immediate_prison_task

    async def _delayed_melee_hit(self, delay_sec: float) -> None:
        try:
            await asyncio.sleep(delay_sec)
            if not self.boss_worker:
                return
            if self.boss_worker.db_engine:
                from core.database import get_or_create_config, is_worker_active, is_night_mode_active
                cfg = await get_or_create_config(self.account_id, self.boss_worker.db_engine)
                if not is_worker_active(cfg) or is_night_mode_active(cfg) or not (
                    getattr(cfg, "boss_auto_melee", False) or getattr(cfg, "auto_boss_enabled", False)
                ):
                    return
                res = await self.boss_worker.trigger_auto_melee(config=cfg)
            else:
                res = await self.boss_worker.trigger_auto_melee()
            if res and (res.get("hits_performed") or res.get("killed")):
                await self.refresh_slice("boss", force=True)
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.debug("Ошибка отложенного авто-удара босса: %s", e)
        finally:
            self._melee_timer_target_mono = None

    def reschedule_boss_melee_in(self, wait_seconds: float) -> None:
        """Планирует точный одноразовый таймер следующего рукопашного удара по КД."""
        if not self.boss_worker:
            return
        if wait_seconds is None or float(wait_seconds) <= 0:
            if self._melee_timer_task is not None and not self._melee_timer_task.done():
                self._melee_timer_task.cancel()
            self._melee_timer_task = None
            self._melee_timer_target_mono = None
            return

        clamped = max(5.0, min(float(wait_seconds), 3600.0))
        target_mono = time.monotonic() + clamped
        if (
            self._melee_timer_task is not None
            and not self._melee_timer_task.done()
            and self._melee_timer_target_mono is not None
            and abs(self._melee_timer_target_mono - target_mono) <= 5.0
        ):
            return

        if self._melee_timer_task is not None and not self._melee_timer_task.done():
            self._melee_timer_task.cancel()
        try:
            loop = asyncio.get_running_loop()
            self._melee_timer_target_mono = target_mono
            self._melee_timer_task = loop.create_task(self._delayed_melee_hit(clamped))
        except RuntimeError:
            self._melee_timer_target_mono = None

    async def _delayed_business_collect(self, delay_sec: float) -> None:
        try:
            await asyncio.sleep(delay_sec)
            if not self.routine_worker:
                return
            await self.routine_worker.run_cycle()
            await asyncio.gather(
                self.refresh_slice("profile", force=True),
                self.refresh_slice("state", force=True),
                return_exceptions=True,
            )
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.debug("Ошибка отложенного сбора прибыли бизнесов: %s", e)

    def reschedule_business_in(self, wait_seconds: float) -> None:
        """Планирует точное пробуждение RoutineWorker к моменту готовности сбора бизнесов."""
        if not self.routine_worker:
            return
        clamped = max(1.0, min(float(wait_seconds), 9 * 3600.0))
        if self._business_timer_task is not None and not self._business_timer_task.done():
            self._business_timer_task.cancel()
        try:
            loop = asyncio.get_running_loop()
            self._business_timer_task = loop.create_task(self._delayed_business_collect(clamped))
        except RuntimeError:
            pass

    async def _delayed_katala_run(self, delay_sec: float) -> None:
        try:
            await asyncio.sleep(delay_sec)
            if not self.routine_worker:
                return
            await self.routine_worker.play_katala_if_ready()
            await self.refresh_slice("profile", force=True)
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.debug("Ошибка отложенного запуска Каталы: %s", e)

    def reschedule_katala_in(self, wait_seconds: float) -> None:
        """Планирует точный одноразовый запуск Каталы секунда в секунду к моменту отката."""
        if not self.routine_worker:
            return
        clamped = max(2.0, min(float(wait_seconds), 86500.0))
        if self._katala_timer_task is not None and not self._katala_timer_task.done():
            self._katala_timer_task.cancel()
        try:
            loop = asyncio.get_running_loop()
            self._katala_timer_task = loop.create_task(self._delayed_katala_run(clamped))
        except RuntimeError:
            pass

    async def _run_routine_and_refresh(self) -> Any:
        if not self.routine_worker:
            return None
        try:
            res = await self.routine_worker.run_cycle()
            await asyncio.gather(
                self.refresh_slice("profile", force=True),
                self.refresh_slice("monthly", force=True),
                self.refresh_slice("state", force=True),
                return_exceptions=True,
            )
            return res
        except Exception as e:
            logger.warning("Ошибка немедленного цикла RoutineWorker: %s", e)
            return None

    def trigger_routine_now(self) -> Optional[asyncio.Task]:
        """Немедленно запускает цикл RoutineWorker в фоне при изменении настроек."""
        if not self.routine_worker:
            return None
        if self._immediate_routine_task is not None and not self._immediate_routine_task.done():
            return self._immediate_routine_task
        self._immediate_routine_task = asyncio.create_task(self._run_routine_and_refresh())
        return self._immediate_routine_task

    async def _run_social_requests_and_refresh(self) -> Any:
        if not self.social_worker:
            return None
        try:
            res = await self.social_worker.check_incoming_friend_requests()
            if isinstance(res, dict) and (res.get("accepted", 0) > 0 or res.get("declined", 0) > 0):
                await asyncio.gather(
                    self.refresh_slice("friends", force=True),
                    self.refresh_slice("friend_requests", force=True),
                    return_exceptions=True,
                )
            return res
        except Exception as e:
            logger.warning("Ошибка немедленной проверки заявок в друзья: %s", e)
            return None

    def trigger_social_requests_now(self) -> Optional[asyncio.Task]:
        """Немедленно проверяет входящие заявки в друзья (при смене фильтров в UI)."""
        if not self.social_worker:
            return None
        if self._immediate_social_req_task is not None and not self._immediate_social_req_task.done():
            return self._immediate_social_req_task
        self._immediate_social_req_task = asyncio.create_task(self._run_social_requests_and_refresh())
        return self._immediate_social_req_task

    def trigger_status_guard_now(self, force: bool = False) -> Optional[asyncio.Task]:
        """Немедленно запускает проверку авто-контроля мысли персонажа."""
        if not self.status_guard_worker:
            return None
        if self._immediate_status_guard_task is not None and not self._immediate_status_guard_task.done():
            return self._immediate_status_guard_task

        async def _run() -> None:
            try:
                await self.status_guard_worker.run_cycle(force=force)
            except Exception as exc:
                logger.warning("Ошибка немедленного запуска StatusGuardWorker: %s", exc)

        self._immediate_status_guard_task = asyncio.create_task(_run())
        return self._immediate_status_guard_task

    def reschedule_status_guard(self, interval_minutes: int) -> None:
        """Обновляет интервал задачи StatusGuardWorker в планировщике."""
        if not self.status_guard_worker or not self.scheduler:
            return
        safe_minutes = max(1, min(1440, int(interval_minutes or 3)))
        sg_jitter_sec = random.randint(10, 25)
        job_id = self._resolve_job_id(f"acc_{self.account_id}_status_guard", f"status_guard_worker_{self.account_id}")
        try:
            if self.scheduler.get_job(job_id):
                self.scheduler.reschedule_job(
                    job_id,
                    trigger=IntervalTrigger(seconds=safe_minutes * 60 + sg_jitter_sec),
                )
            else:
                self.scheduler.add_job(
                    self.status_guard_worker.run_cycle,
                    trigger="interval",
                    seconds=safe_minutes * 60 + sg_jitter_sec,
                    id=job_id,
                    name=f"Status Guard Worker for account {self.account_id}",
                    replace_existing=True,
                    max_instances=1,
                )
        except Exception as exc:
            logger.debug("reschedule_status_guard(%s) failed: %s", safe_minutes, exc)

    async def refresh_slice(self, slice_name: str, force: bool = True) -> None:
        if self.health_monitor and self.health_monitor.is_maintenance:
            return
        try:
            from web.routes import refresh_hub_slice
            await refresh_hub_slice(account_id=self.account_id, slice_name=slice_name, force=force)
        except GameMaintenanceError:
            return
        except Exception as e:
            logger.debug("Фоновое обновление среза '%s' завершилось с ошибкой: %s", slice_name, e)

    async def refresh_tier1(self) -> None:
        """Tier 1 (20-40с): профиль, состояние, активный босс и награды."""
        if self.health_monitor and self.health_monitor.is_maintenance:
            return
        await asyncio.gather(
            self.refresh_slice("profile", force=True),
            self.refresh_slice("boss", force=True),
            self.refresh_slice("talents", force=True),
            self.refresh_slice("state", force=True),
            return_exceptions=True,
        )

    async def refresh_tier2(self) -> None:
        """Tier 2 (90-120с): тюрьмы, друзья, входящие заявки и боевая статистика друзей (последовательно, без залпа 429)."""
        if self.health_monitor and self.health_monitor.is_maintenance:
            return
        for slice_name, force_flag in (
            ("prisons", False),
            ("friends", False),
            ("friend_requests", False),
            ("friends_stats", False),
        ):
            if self.health_monitor and self.health_monitor.is_maintenance:
                return
            await self.refresh_slice(slice_name, force=force_flag)
            await asyncio.sleep(0.35)

    def shutdown(self) -> None:
        """Отменяет все фоновые задачи и отписывает колбэки контроллера."""
        if self.state_hub is not None:
            if hasattr(self.state_hub, "unregister_wakeup_callback"):
                self.state_hub.unregister_wakeup_callback(self.schedule_wakeup, account_id=self.account_id)
            if self._first_sub_cb is not None and hasattr(self.state_hub, "unregister_on_first_subscriber"):
                self.state_hub.unregister_on_first_subscriber(self._first_sub_cb)
        tasks = [
            self._battle_watcher_task,
            self._immediate_boss_task,
            self._immediate_prison_task,
            self._immediate_routine_task,
            self._immediate_social_req_task,
            self._immediate_status_guard_task,
            self._melee_timer_task,
            self._business_timer_task,
            self._katala_timer_task,
            self._live_loop_task,
            *self._wakeup_tasks.values(),
        ]
        for t in tasks:
            if t is not None and not t.done():
                t.cancel()
        self._live_loop_task = None
        self._wakeup_tasks.clear()

    def reschedule_module_interval(self, module_key: str, interval_minutes: int) -> bool:
        """Динамически перенастраивает интервал запуска модуля в APScheduler."""
        if not self.scheduler:
            return False
        from core.module_registry import module_registry
        defn = module_registry.get_definition(module_key)
        if not defn or not defn.interval_configurable:
            return False
        safe_minutes = max(1, min(1440, int(interval_minutes or defn.default_interval_minutes)))
        job_id = defn.job_id_tpl.format(acc_id=self.account_id)
        try:
            job = self.scheduler.get_job(job_id)
            if job is not None:
                self.scheduler.reschedule_job(job_id, trigger="interval", minutes=safe_minutes)
                return True
        except Exception as exc:
            logger.debug("reschedule_module_interval(%s, %s) failed: %s", module_key, safe_minutes, exc)
        return False

    async def refresh_tier3(self) -> None:
        """Tier 3 (5-6м): радар активных дамагеров, рутина (месячные + баулы), коллекции."""
        if self.health_monitor and self.health_monitor.is_maintenance:
            return
        await asyncio.gather(
            self.refresh_slice("radar", force=True),
            self.refresh_slice("routine", force=True),
            self.refresh_slice("collections", force=True),
            return_exceptions=True,
        )

    async def refresh_tier1_periodic(self) -> None:
        """Периодический Tier 1: пропускает холостые опросы для паузы и без активных SSE-подписчиков."""
        if self._is_paused:
            return
        if self.state_hub is not None and not self.state_hub.has_active_subscribers(self.account_id, grace_sec=self._subscriber_grace_sec):
            return
        if self.health_monitor and self.health_monitor.is_maintenance:
            return
        await asyncio.gather(
            self.refresh_slice("profile", force=True),
            self.refresh_slice("boss", force=True),
            self.refresh_slice("talents", force=False),
            self.refresh_slice("state", force=True),
            return_exceptions=True,
        )

    async def refresh_tier2_periodic(self) -> None:
        """Периодический Tier 2: пропускает холостые опросы для паузы и без SSE-подписчиков."""
        if self._is_paused:
            return
        if self.state_hub is not None and not self.state_hub.has_active_subscribers(self.account_id, grace_sec=self._subscriber_grace_sec):
            return
        await self.refresh_tier2()

    async def refresh_tier3_periodic(self) -> None:
        """Периодический Tier 3: пропускает холостые опросы для паузы и без SSE-подписчиков."""
        if self._is_paused:
            return
        if self.state_hub is not None and not self.state_hub.has_active_subscribers(self.account_id, grace_sec=self._subscriber_grace_sec):
            return
        await self.refresh_tier3()

    def ensure_live_loop(self) -> Optional[asyncio.Task]:
        """Лениво запускает фоновый цикл live_t1..t3 только при наличии активного UI/SSE-подписчика."""
        if self._is_paused:
            return None
        if self._live_loop_task is not None and not self._live_loop_task.done():
            return self._live_loop_task
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = loop.create_task(self._live_tiers_loop(), name=f"live_tiers_acc_{self.account_id}")
        self._live_loop_task = task
        task.add_done_callback(
            lambda done_t: setattr(self, "_live_loop_task", None) if self._live_loop_task is done_t else None
        )
        return task

    async def stop_live_loop(self) -> None:
        """Чисто отменяет и дожидается завершения on-demand цикла live_t1..t3."""
        task = self._live_loop_task
        self._live_loop_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _live_tiers_loop(self) -> None:
        """Ленивый цикл live_t1..t3: работает только пока есть подписчики (или grace), затем сам завершается."""
        tick = 0
        t1_interval = max(0.05, float(self.TIER1_IDLE_SEC))
        try:
            while not self._is_paused:
                await asyncio.sleep(t1_interval)
                if self._is_paused:
                    break
                if self.state_hub is not None and not self.state_hub.has_active_subscribers(
                    self.account_id, grace_sec=self._subscriber_grace_sec
                ):
                    break
                tick += 1
                await self.refresh_tier1_periodic()
                if tick % 3 == 0:
                    await self.refresh_tier2_periodic()
                if tick % 12 == 0:
                    await self.refresh_tier3_periodic()
        except asyncio.CancelledError:
            return

    async def on_ui_client_connected(self) -> None:
        """Мягко освежает устаревшие срезы Tier 1 при первом подключении SSE-клиента (0 -> 1) и будит live_t1..t3."""
        if self._is_paused:
            return
        self.ensure_live_loop()
        now = time.monotonic()
        if (now - self._last_ui_connect_refresh_mono) < 5.0:
            return
        self._last_ui_connect_refresh_mono = now
        if self.health_monitor and self.health_monitor.is_maintenance:
            return
        await asyncio.gather(
            self.refresh_slice("profile", force=False),
            self.refresh_slice("boss", force=False),
            self.refresh_slice("talents", force=False),
            self.refresh_slice("state", force=False),
            return_exceptions=True,
        )

    async def warmup_all(self) -> None:
        """Первичный прогрев всех срезов LiveStateHub при старте сервиса."""
        logger.info("Запуск фонового прогрева LiveStateHub (Tier 1 -> Tier 2 -> Tier 3)...")
        await self.refresh_tier1()
        await self.refresh_tier2()
        await self.refresh_tier3()
        logger.info("Первичный прогрев LiveStateHub завершен.")


def _get_account_job_ids(scheduler: AsyncIOScheduler, account_id: int) -> List[str]:
    acc_id = int(account_id)
    prefix = f"acc_{acc_id}_"
    legacy_suffix = f"_{acc_id}"
    found: List[str] = []
    tracked = getattr(scheduler, "_account_jobs", None)
    if isinstance(tracked, dict):
        for jid in tracked.get(acc_id, ()):
            if jid not in found:
                found.append(jid)
    for job in scheduler.get_jobs():
        jid = str(getattr(job, "id", "") or "")
        if jid == "prune_db_records_global":
            continue
        if jid.startswith(prefix) or jid.endswith(legacy_suffix):
            if jid not in found:
                found.append(jid)
    return found


def pause_account_jobs(scheduler: AsyncIOScheduler, account_id: int) -> int:
    """Ставит на паузу все задачи указанного account_id в общем планировщике."""
    count = 0
    for jid in _get_account_job_ids(scheduler, account_id):
        job = scheduler.get_job(jid)
        if job is not None:
            try:
                job.pause()
                count += 1
            except Exception as e:
                logger.debug("pause_account_jobs(%s, %s) failed: %s", account_id, jid, e)
    return count


def resume_account_jobs(scheduler: AsyncIOScheduler, account_id: int) -> int:
    """Возобновляет все задачи указанного account_id в общем планировщике."""
    count = 0
    for jid in _get_account_job_ids(scheduler, account_id):
        job = scheduler.get_job(jid)
        if job is not None:
            try:
                job.resume()
                count += 1
            except Exception as e:
                logger.debug("resume_account_jobs(%s, %s) failed: %s", account_id, jid, e)
    return count


def unregister_account_jobs(scheduler: AsyncIOScheduler, account_id: int) -> int:
    """Удаляет все задачи указанного account_id из общего планировщика."""
    acc_id = int(account_id)
    removed = 0
    for jid in _get_account_job_ids(scheduler, acc_id):
        try:
            if scheduler.get_job(jid) is not None:
                scheduler.remove_job(jid)
                removed += 1
        except Exception as e:
            logger.debug("unregister_account_jobs(%s, %s) failed: %s", acc_id, jid, e)
    tracked = getattr(scheduler, "_account_jobs", None)
    if isinstance(tracked, dict):
        tracked.pop(acc_id, None)
    return removed


def register_global_maintenance_job(scheduler: AsyncIOScheduler, db_engine: Any) -> str:
    """Регистрирует единую глобальную задачу обслуживания PostgreSQL БД (1 раз в 24 часа)."""
    from core.database import compact_database, prune_old_records

    job_id = "prune_db_records_global"

    async def _prune_db_records_job() -> None:
        try:
            await prune_old_records(db_engine, snapshot_days=30, action_log_days=14)
            await compact_database(db_engine)
        except Exception as de:
            logger.debug("Ошибка плановой очистки БД: %s", de)

    scheduler.add_job(
        _prune_db_records_job,
        trigger="interval",
        hours=24,
        id=job_id,
        name="Global PostgreSQL Maintenance (Prune & VACUUM ANALYZE)",
        replace_existing=True,
        max_instances=1,
    )
    register_pending_auth_cleanup_job(scheduler, db_engine)
    register_global_combo_sync_job(scheduler, db_engine)
    return job_id


def register_global_combo_sync_job(scheduler: AsyncIOScheduler, db_engine: Any) -> str:
    """Регистрирует глобальное обновление комбо в 00:00:15 МСК и фоновый скан темы Комбо каждые 4 мин."""
    from client.api.combo import sync_daily_combos_from_game
    from core.config import settings
    from core.runtime_registry import get_lifecycle_manager
    from telegram.combo_chat_scanner import scan_combo_chat_today

    cron_id = "global_daily_combo_sync_msk"
    poll_id = "global_daily_combo_poll"
    msk_tz = timezone(timedelta(hours=3))
    scan_sec = max(60, int(getattr(settings, "COMBO_SCAN_INTERVAL_SEC", 240) or 240))

    async def _run_combo_sync() -> None:
        try:
            await sync_daily_combos_from_game(
                db_engine,
                lifecycle_manager=get_lifecycle_manager(),
            )
        except Exception as exc:
            logger.warning("Ошибка синхронизации комбо из игры (сканер чата продолжит работу): %s", exc)
        try:
            await scan_combo_chat_today(db_engine)
        except Exception as exc:
            logger.warning("Ошибка планового сканирования комбо из чата: %s", exc)

    scheduler.add_job(
        _run_combo_sync,
        trigger=CronTrigger(hour=0, minute=0, second=15, timezone=msk_tz),
        id=cron_id,
        name="Global Daily Combo Sync 00:00:15 MSK",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        _run_combo_sync,
        trigger="interval",
        seconds=scan_sec,
        id=poll_id,
        name=f"Global Daily Combo Chat & Game Poll ({scan_sec}s)",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    return cron_id


def register_pending_auth_cleanup_job(scheduler: AsyncIOScheduler, db_engine: Any) -> str:
    """Регистрирует глобальную задачу очистки просроченных pending_auth слотов (раз в 10 минут)."""
    from core.db.accounts_repo import cleanup_stale_pending_auth_accounts

    job_id = "cleanup_stale_pending_auth_global"

    async def _cleanup_pending_auth_job() -> None:
        try:
            await cleanup_stale_pending_auth_accounts(engine=db_engine)
        except Exception as exc:
            logger.exception("[SLOT_CLEANUP] Ошибка фоновой очистки pending_auth слотов: %s", exc)

    scheduler.add_job(
        _cleanup_pending_auth_job,
        trigger="interval",
        minutes=10,
        id=job_id,
        name="Global Stale Pending-Auth Slot Cleanup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )
    return job_id


DEFAULT_SCHEDULER_JOB_DEFAULTS: Dict[str, Any] = {
    "coalesce": True,
    "max_instances": 1,
    "misfire_grace_time": 30,
}


def create_configured_scheduler(**kwargs: Any) -> AsyncIOScheduler:
    """Создает AsyncIOScheduler с защитными job_defaults (coalesce=True, max_instances=1, misfire_grace_time=30)."""
    for _noisy in ("apscheduler.executors.default", "apscheduler.scheduler", "httpx"):
        logging.getLogger(_noisy).setLevel(logging.WARNING)
    merged_defaults = dict(DEFAULT_SCHEDULER_JOB_DEFAULTS)
    if isinstance(kwargs.get("job_defaults"), dict):
        merged_defaults.update(kwargs.pop("job_defaults"))
    return AsyncIOScheduler(job_defaults=merged_defaults, **kwargs)


def compute_midnight_auto_interactions_slot(account_id: int) -> tuple[int, int]:
    """Возвращает (minute, second) в окне 00:00:15..00:03:55 МСК для плавного старта авто-взаимодействий."""
    offset_sec = 15 + ((int(account_id) * 11) % 221)
    return offset_sec // 60, offset_sec % 60


def compute_midnight_account_second(account_id: int, salt: int = 0) -> int:
    """Возвращает детерминированную секунду (0..59) для разброса полуночных задач по account_id."""
    return (int(account_id) * 7 + int(salt)) % 60


def register_account_jobs(
    scheduler: AsyncIOScheduler,
    *,
    account_id: int,
    controller: SchedulerController,
    stagger_sec: float = 0.0,
    routine_interval_minutes: Optional[int] = None,
    boss_interval_minutes: Optional[int] = None,
    prison_interval_minutes: Optional[int] = None,
    social_interval_minutes: Optional[int] = None,
    status_guard_interval_minutes: int = 3,
) -> List[str]:
    """Регистрирует полный набор фоновых задач одного аккаунта в общем AsyncIOScheduler со staggering."""
    from core.module_registry import module_registry

    acc_id = int(account_id)
    controller.module_registry = module_registry
    state_hub = controller.state_hub
    if state_hub is not None and hasattr(state_hub, "register_wakeup_callback"):
        state_hub.register_wakeup_callback(controller.schedule_wakeup, account_id=acc_id)

    job_ids: List[str] = []
    now_utc = datetime.now(timezone.utc)
    base_stagger = max(0.0, float(stagger_sec or 0.0))
    interval_idx = 0

    def _next_run(extra_delay: float = 0.0, *, interval_sec: float = 60.0) -> Optional[datetime]:
        nonlocal interval_idx
        idx = interval_idx
        interval_idx += 1
        max_jitter_cfg = max(0, int(getattr(settings, "SCHEDULER_START_JITTER_MAX_SEC", 15)))
        rand_jitter = (
            random.uniform(0.0, min(float(max_jitter_cfg), max(1.0, float(interval_sec) * 0.25)))
            if max_jitter_cfg > 0
            else 0.0
        )
        if base_stagger <= 0.0 and extra_delay <= 0.0 and rand_jitter <= 0.0:
            return None
        return now_utc + timedelta(seconds=base_stagger + extra_delay + rand_jitter + idx * 0.5)

    def _add_interval_job(jid: str, func, *, extra_delay: float = 0.0, **kwargs) -> None:
        iv_sec = float(kwargs.get("seconds") or 0) or float(kwargs.get("minutes") or 0) * 60.0 or 60.0
        max_jitter_cfg = max(0, int(getattr(settings, "SCHEDULER_START_JITTER_MAX_SEC", 15)))
        if max_jitter_cfg > 0 and "jitter" not in kwargs:
            kwargs["jitter"] = min(max_jitter_cfg, max(1, int(iv_sec // 4)))
        nrt = _next_run(extra_delay=extra_delay, interval_sec=iv_sec)
        if nrt is not None:
            kwargs["next_run_time"] = nrt
        scheduler.add_job(
            func,
            trigger="interval",
            id=jid,
            replace_existing=True,
            max_instances=1,
            **kwargs,
        )
        job_ids.append(jid)

    poker_worker = getattr(controller, "poker_worker", None)
    fartovy_worker = getattr(controller, "fartovy_worker", None)
    zaruby_worker = getattr(controller, "zaruby_worker", None)
    sled_worker = getattr(controller, "sled_worker", None)
    status_guard_worker = getattr(controller, "status_guard_worker", None)
    friend_outreach_worker = getattr(controller, "friend_outreach_worker", None)
    routine_worker = controller.routine_worker
    boss_worker = controller.boss_worker
    prison_worker = controller.prison_worker
    social_worker = controller.social_worker

    if poker_worker is not None:
        poker_worker.on_wakeup_schedule = controller.schedule_wakeup
        _add_interval_job(
            f"acc_{acc_id}_poker",
            module_registry.wrap_job("poker", poker_worker.run_cycle, account_id=acc_id),
            minutes=4,
        )
    if fartovy_worker is not None:
        fartovy_worker.on_wakeup_schedule = controller.schedule_wakeup
        _add_interval_job(
            f"acc_{acc_id}_fartovy",
            module_registry.wrap_job("fartovy", fartovy_worker.run_cycle, account_id=acc_id),
            minutes=4,
        )
    if zaruby_worker is not None:
        zaruby_worker.on_wakeup_schedule = controller.schedule_wakeup
        _add_interval_job(
            f"acc_{acc_id}_zaruby",
            module_registry.wrap_job("zaruby", zaruby_worker.run_cycle, account_id=acc_id),
            minutes=4,
        )
    if sled_worker is not None:
        sled_worker.on_wakeup_schedule = controller.schedule_wakeup
        _add_interval_job(
            f"acc_{acc_id}_sled",
            module_registry.wrap_job("sled", sled_worker.run_cycle, account_id=acc_id),
            minutes=4,
        )
    if status_guard_worker is not None:
        default_sg_min = max(1, int(getattr(settings, "STATUS_GUARD_INTERVAL_MINUTES", 3) or 3))
        raw_sg_min = status_guard_interval_minutes if status_guard_interval_minutes is not None else default_sg_min
        sg_interval_min = max(1, min(1440, int(raw_sg_min)))
        sg_base_sec = max(60, sg_interval_min * 60)
        sg_jitter_sec = random.randint(10, 25)
        _add_interval_job(
            f"acc_{acc_id}_status_guard",
            module_registry.wrap_job("status_guard", status_guard_worker.run_cycle, account_id=acc_id),
            seconds=sg_base_sec + sg_jitter_sec,
            extra_delay=float(sg_jitter_sec),
            name=f"Status Guard Worker for account {acc_id}",
        )

    r_interval = routine_interval_minutes or settings.ROUTINE_INTERVAL_MINUTES
    routine_worker.on_business_reschedule = controller.reschedule_business_in
    routine_jitter = float((acc_id * 37) % 180)
    routine_period_sec = max(60, int(r_interval) * 60) + ((acc_id * 17) % 45)
    _add_interval_job(
        f"acc_{acc_id}_routine",
        module_registry.wrap_job("routine", routine_worker.run_cycle, account_id=acc_id),
        extra_delay=routine_jitter,
        seconds=routine_period_sec,
        jitter=25,
        name=f"Routine Worker for account {acc_id}",
    )

    msk_tz = timezone(timedelta(hours=3))
    tp_sec = compute_midnight_account_second(acc_id, salt=2)
    podogrev_sec = compute_midnight_account_second(acc_id, salt=3)
    ai_min, ai_sec = compute_midnight_auto_interactions_slot(acc_id)
    for cron_id, fn, h, m, s, cname in (
        (f"acc_{acc_id}_daily_toilet_paper_msk", routine_worker.claim_daily_toilet_paper_if_ready, 0, 1, tp_sec, "Daily Toilet Paper 00:01 MSK"),
        (f"acc_{acc_id}_daily_podogrev_send_msk", routine_worker.send_podogrev_if_ready, 0, 0, podogrev_sec, "Daily Podogrev Send 00:00 MSK"),
        (f"acc_{acc_id}_daily_auto_interactions_msk", routine_worker.process_auto_interactions, 0, ai_min, ai_sec, f"Daily Auto Interactions 00:{ai_min:02d}:{ai_sec:02d} MSK"),
    ):
        scheduler.add_job(
            fn,
            trigger=CronTrigger(hour=h, minute=m, second=s, timezone=msk_tz),
            id=cron_id,
            name=f"{cname} for account {acc_id}",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
        job_ids.append(cron_id)
    routine_worker.on_katala_reschedule = controller.reschedule_katala_in

    if boss_worker is not None:
        boss_worker.on_activity_change = controller.set_boss_fast_mode
        boss_worker.on_melee_reschedule = controller.reschedule_boss_melee_in
        boss_sec = SchedulerController.BOSS_IDLE_INTERVAL_SEC
        _add_interval_job(
            f"acc_{acc_id}_boss",
            module_registry.wrap_job("boss", boss_worker.run_cycle, account_id=acc_id),
            seconds=boss_sec,
            name=f"Boss Worker for account {acc_id}",
        )
        async def _guarded_boss_presets() -> Any:
            from core.module_registry import get_worker_semaphore
            sem = get_worker_semaphore("bg_db_job")
            if sem is not None:
                async with sem:
                    return await boss_worker.check_scheduled_presets()
            return await boss_worker.check_scheduled_presets()

        _add_interval_job(
            f"acc_{acc_id}_boss_presets",
            _guarded_boss_presets,
            minutes=1,
            name=f"Boss Preset Scheduler for account {acc_id}",
            coalesce=True,
            misfire_grace_time=30,
        )

    if prison_worker is not None:
        prison_worker.on_reschedule = controller.reschedule_prison_in
        p_interval = prison_interval_minutes or settings.PRISON_INTERVAL_MINUTES
        _add_interval_job(
            f"acc_{acc_id}_prison",
            module_registry.wrap_job("prison", prison_worker.run_cycle, account_id=acc_id),
            minutes=p_interval,
            name=f"Prison Worker for account {acc_id}",
        )

    if social_worker is not None:
        s_interval = social_interval_minutes or settings.SOCIAL_INTERVAL_MINUTES
        _add_interval_job(
            f"acc_{acc_id}_social",
            module_registry.wrap_job("social", social_worker.run_cycle, account_id=acc_id),
            minutes=s_interval,
            name=f"Social Worker for account {acc_id}",
        )
        async def _guarded_fast_friends() -> Any:
            from core.module_registry import get_worker_semaphore
            sem = get_worker_semaphore("bg_db_job")
            if sem is not None:
                async with sem:
                    return await social_worker.check_incoming_friend_requests()
            return await social_worker.check_incoming_friend_requests()

        _add_interval_job(
            f"acc_{acc_id}_fast_friends",
            _guarded_fast_friends,
            extra_delay=float((acc_id * 11) % 35),
            seconds=SchedulerController.FRIEND_REQUESTS_FAST_SEC + ((acc_id * 5) % 15),
            jitter=10,
            name=f"Fast Friend Requests Check for account {acc_id}",
            coalesce=True,
            misfire_grace_time=30,
        )

    if friend_outreach_worker is not None:
        _add_interval_job(
            f"acc_{acc_id}_friend_outreach",
            module_registry.wrap_job("friend_outreach", friend_outreach_worker.run_cycle, account_id=acc_id),
            extra_delay=10.0 + float((acc_id * 19) % 60),
            seconds=300 + ((acc_id * 7) % 30),
            jitter=15,
            name=f"Friend Outreach Worker for account {acc_id}",
            coalesce=True,
        )
        async def _guarded_profile_enrichment() -> Any:
            from core.module_registry import get_worker_semaphore
            sem = get_worker_semaphore("bg_db_job")
            if sem is not None:
                async with sem:
                    return await friend_outreach_worker.run_profile_enrichment_pass()
            return await friend_outreach_worker.run_profile_enrichment_pass()

        _add_interval_job(
            f"acc_{acc_id}_profile_enrichment",
            _guarded_profile_enrichment,
            extra_delay=15.0 + float((acc_id * 13) % 40),
            seconds=45 + ((acc_id * 3) % 15),
            jitter=8,
            name=f"Background Profile & Obshak Enrichment for account {acc_id}",
            coalesce=True,
            misfire_grace_time=30,
        )
        _add_interval_job(
            f"acc_{acc_id}_candidate_discovery",
            friend_outreach_worker.run_discovery_pass,
            extra_delay=20.0 + float((acc_id * 29) % 120),
            seconds=600 + ((acc_id * 11) % 45),
            jitter=20,
            name=f"Global Candidate Discovery for account {acc_id}",
            coalesce=True,
        )

    if state_hub is not None and hasattr(state_hub, "register_on_first_subscriber"):
        def _on_first_sse(connected_acc_id: int) -> None:
            if connected_acc_id == acc_id:
                try:
                    controller.ensure_live_loop()
                    asyncio.get_running_loop().create_task(
                        controller.on_ui_client_connected(),
                        name=f"ui_connect_acc_{acc_id}",
                    )
                except RuntimeError:
                    pass
        controller._first_sub_cb = _on_first_sse
        state_hub.register_on_first_subscriber(_on_first_sse)

    if getattr(routine_worker, "db_engine", None) is not None:
        from core.database import cleanup_old_notifications

        async def _prune_notifs_job() -> None:
            try:
                await cleanup_old_notifications(
                    routine_worker.db_engine,
                    retention_hours=int(getattr(settings, "NOTIFICATIONS_RETENTION_HOURS", 48) or 48),
                )
            except Exception as pe:
                logger.debug("Ошибка плановой очистки уведомлений: %s", pe)

        _add_interval_job(
            f"acc_{acc_id}_prune_notifs",
            _prune_notifs_job,
            minutes=45,
            name=f"Prune Notifications > 48h for account {acc_id}",
        )

    controller._account_job_ids = list(job_ids)
    if not hasattr(scheduler, "_account_jobs") or not isinstance(getattr(scheduler, "_account_jobs"), dict):
        setattr(scheduler, "_account_jobs", {})
    scheduler._account_jobs[acc_id] = list(job_ids)
    return job_ids


def create_scheduler(
    routine_worker: RoutineWorker,
    boss_worker: Optional[BossWorker] = None,
    prison_worker: Optional[PrisonWorker] = None,
    social_worker: Optional[SocialWorker] = None,
    poker_worker: Optional[Any] = None,
    fartovy_worker: Optional[Any] = None,
    zaruby_worker: Optional[Any] = None,
    sled_worker: Optional[Any] = None,
    friend_outreach_worker: Optional[Any] = None,
    status_guard_worker: Optional[Any] = None,
    routine_interval_minutes: Optional[int] = None,
    boss_interval_minutes: Optional[int] = None,
    prison_interval_minutes: Optional[int] = None,
    social_interval_minutes: Optional[int] = None,
    status_guard_interval_minutes: int = 3,
) -> AsyncIOScheduler:
    """Создает и настраивает AsyncIOScheduler + SchedulerController для воркеров и фонового LiveStateHub."""
    scheduler = create_configured_scheduler()
    acc_id = routine_worker.account_id
    controller = SchedulerController(
        scheduler=scheduler,
        routine_worker=routine_worker,
        boss_worker=boss_worker,
        prison_worker=prison_worker,
        social_worker=social_worker,
    )
    setattr(scheduler, "controller", controller)
    controller.poker_worker = poker_worker
    controller.fartovy_worker = fartovy_worker
    controller.zaruby_worker = zaruby_worker
    controller.sled_worker = sled_worker
    controller.friend_outreach_worker = friend_outreach_worker
    controller.status_guard_worker = status_guard_worker

    register_account_jobs(
        scheduler,
        account_id=acc_id,
        controller=controller,
        stagger_sec=0.0,
        routine_interval_minutes=routine_interval_minutes,
        boss_interval_minutes=boss_interval_minutes,
        prison_interval_minutes=prison_interval_minutes,
        social_interval_minutes=social_interval_minutes,
        status_guard_interval_minutes=status_guard_interval_minutes,
    )
    if getattr(routine_worker, "db_engine", None) is not None:
        register_global_maintenance_job(scheduler, routine_worker.db_engine)

    return scheduler


def create_routine_scheduler(worker: RoutineWorker, interval_minutes: int = 15) -> AsyncIOScheduler:
    """Обратная совместимость: создание планировщика только для RoutineWorker."""
    return create_scheduler(routine_worker=worker, routine_interval_minutes=interval_minutes)
