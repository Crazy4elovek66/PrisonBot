"""Менеджер жизненного цикла многопользовательских игровых аккаунтов."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from bot.notifier import TelegramNotifier
from client.api.boss import BossAPI
from client.api.fartovy import FartovyAPI
from client.api.player import PlayerAPI
from client.api.poker import PokerAPI
from client.api.prison import PrisonAPI
from client.api.raids import RaidsAPI
from client.api.social import SocialAPI
from client.api.wheel import WheelAPI
from client.api.zaruby import ZarubyAPI
from client.api.sled import SledAPI
from client.auth_provider import AuthProvider
from client.http_client import GameHttpClient
from core.config import settings
from core.crypto import decrypt_secret
from core.database import get_account_by_id, get_or_create_config, list_accounts
from core.module_registry import module_registry
from core.runtime_registry import AccountRuntime, AccountRuntimeRegistry, runtime_registry
from core.scheduler import (
    SchedulerController,
    _get_account_job_ids,
    pause_account_jobs,
    register_account_jobs,
    register_global_maintenance_job,
    resume_account_jobs,
    unregister_account_jobs,
)
from core.server_health import server_health_monitor
from core.state_hub import state_hub as global_state_hub
from workers.boss_worker import BossWorker
from workers.fartovy_worker import FartovyWorker
from workers.friend_outreach_worker import FriendOutreachWorker
from workers.poker_worker import PokerWorker
from workers.prison_worker import PrisonWorker
from workers.routine_worker import RoutineWorker
from workers.social_worker import SocialWorker
from workers.status_guard_worker import StatusGuardWorker
from workers.zaruby_worker import ZarubyWorker
from workers.sled_worker import SledWorker

logger = logging.getLogger(__name__)


def compute_stagger_sec(stagger_index: int) -> float:
    """Рассчитывает сдвиг старта задач аккаунта (staggering) для защиты от thundering herd."""
    idx = int(stagger_index or 0)
    if idx <= 0:
        return 0.0
    return float((idx * 7) % 45) + 1.5


class AccountLifecycleManager:
    """Управляет запуском, паузой, перезагрузкой и остановкой изолированных стеков аккаунтов на лету."""

    def __init__(
        self,
        scheduler: AsyncIOScheduler,
        db_engine: Any,
        *,
        tg_bot: Optional[Any] = None,
        state_hub: Optional[Any] = None,
        registry: Optional[AccountRuntimeRegistry] = None,
    ) -> None:
        self.scheduler = scheduler
        self.db_engine = db_engine
        self.tg_bot = tg_bot
        self.state_hub = state_hub or global_state_hub
        self.registry = registry or runtime_registry
        self._runtimes: Dict[int, AccountRuntime] = {}
        self._locks: Dict[int, asyncio.Lock] = {}
        self._has_proxy_flags: Dict[int, bool] = {}
        self._paused_accounts: Dict[int, bool] = {}

    def _get_account_lock(self, account_id: int) -> asyncio.Lock:
        acc_id = int(account_id)
        if acc_id not in self._locks:
            self._locks[acc_id] = asyncio.Lock()
        return self._locks[acc_id]

    async def start_account(self, account_id: int, *, stagger_index: int = 0) -> AccountRuntime:
        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            return await self._start_account_locked(acc_id, stagger_index=stagger_index)

    async def _start_account_locked(self, acc_id: int, *, stagger_index: int = 0) -> AccountRuntime:
        existing = self._runtimes.get(acc_id)
        if existing is not None:
            return existing

        acc = await get_account_by_id(acc_id, engine=self.db_engine)
        if acc is None:
            raise ValueError(f"Account {acc_id} not found")
        if str(acc.status or "").lower() != "active":
            raise ValueError(f"Account {acc_id} is not active (status={acc.status})")
        if getattr(acc, "subscription_paused_at", None) is not None:
            raise ValueError(f"Account {acc_id} is paused due to missing channel subscription")

        decrypted_proxy: Optional[str] = None
        if acc.proxy_url:
            raw_proxy = decrypt_secret(acc.proxy_url)
            decrypted_proxy = str(raw_proxy).strip() if raw_proxy else None

        notify_chat_id = int(acc.owner_tg_id or (settings.ADMIN_TG_ID if acc.id == 1 else 0) or 0)
        notifier = TelegramNotifier(bot=self.tg_bot, admin_id=notify_chat_id)

        auth_provider = AuthProvider(
            account_id=acc.id,
            db_engine=self.db_engine,
            proxy_url=decrypted_proxy,
            session_path=acc.session_name,
        )
        http_client = GameHttpClient(
            auth_provider=auth_provider,
            health_monitor=server_health_monitor,
            proxy_url=decrypted_proxy,
        )

        player_api = PlayerAPI(http_client=http_client)
        boss_api = BossAPI(http_client=http_client)
        prison_api = PrisonAPI(http_client=http_client)
        social_api = SocialAPI(http_client=http_client)
        poker_api = PokerAPI(http_client=http_client)
        fartovy_api = FartovyAPI(http_client=http_client)
        wheel_api = WheelAPI(http_client=http_client)
        zaruby_api = ZarubyAPI(http_client=http_client)
        sled_api = SledAPI(http_client=http_client)

        routine_worker = RoutineWorker(
            account_id=acc.id,
            player_api=player_api,
            notifier=notifier,
            db_engine=self.db_engine,
            social_api=social_api,
            state_hub=self.state_hub,
        )
        boss_worker = BossWorker(
            account_id=acc.id,
            boss_api=boss_api,
            notifier=notifier,
            db_engine=self.db_engine,
            prison_api=prison_api,
            player_api=player_api,
            state_hub=self.state_hub,
        )
        prison_worker = PrisonWorker(
            account_id=acc.id,
            prison_api=prison_api,
            player_api=player_api,
            notifier=notifier,
            db_engine=self.db_engine,
            state_hub=self.state_hub,
        )
        social_worker = SocialWorker(
            account_id=acc.id,
            social_api=social_api,
            notifier=notifier,
            db_engine=self.db_engine,
            state_hub=self.state_hub,
        )
        friend_outreach_worker = FriendOutreachWorker(
            account_id=acc.id,
            social_api=social_api,
            player_api=player_api,
            raids_api=RaidsAPI(),
            db_engine=self.db_engine,
            state_hub=self.state_hub,
        )
        routine_worker.prison_worker = prison_worker
        poker_worker = PokerWorker(
            account_id=acc.id,
            poker_api=poker_api,
            player_api=player_api,
            db_engine=self.db_engine,
            notifier=notifier,
            state_hub=self.state_hub,
        )
        fartovy_worker = FartovyWorker(
            account_id=acc.id,
            fartovy_api=fartovy_api,
            player_api=player_api,
            db_engine=self.db_engine,
            notifier=notifier,
            state_hub=self.state_hub,
        )
        zaruby_worker = ZarubyWorker(
            account_id=acc.id,
            zaruby_api=zaruby_api,
            player_api=player_api,
            fartovy_worker=fartovy_worker,
            db_engine=self.db_engine,
            notifier=notifier,
            state_hub=self.state_hub,
        )
        sled_worker = SledWorker(
            account_id=acc.id,
            sled_api=sled_api,
            db_engine=self.db_engine,
            notifier=notifier,
            state_hub=self.state_hub,
        )
        status_guard_worker = StatusGuardWorker(
            account_id=acc.id,
            player_api=player_api,
            db_engine=self.db_engine,
            state_hub=self.state_hub,
        )

        cfg_boot = await get_or_create_config(acc.id, self.db_engine)
        sg_interval = max(1, min(1440, int(getattr(cfg_boot, "status_guard_interval_minutes", 10) or 10)))

        controller = SchedulerController(
            scheduler=self.scheduler,
            routine_worker=routine_worker,
            boss_worker=boss_worker,
            prison_worker=prison_worker,
            social_worker=social_worker,
            state_hub=self.state_hub,
        )
        controller.poker_worker = poker_worker
        controller.fartovy_worker = fartovy_worker
        controller.zaruby_worker = zaruby_worker
        controller.sled_worker = sled_worker
        controller.friend_outreach_worker = friend_outreach_worker
        controller.status_guard_worker = status_guard_worker

        stagger_sec = compute_stagger_sec(stagger_index)
        register_account_jobs(
            self.scheduler,
            account_id=acc.id,
            controller=controller,
            stagger_sec=stagger_sec,
            routine_interval_minutes=settings.ROUTINE_INTERVAL_MINUTES,
            boss_interval_minutes=settings.BOSS_INTERVAL_MINUTES,
            prison_interval_minutes=settings.PRISON_INTERVAL_MINUTES,
            social_interval_minutes=settings.SOCIAL_INTERVAL_MINUTES,
            status_guard_interval_minutes=sg_interval,
        )
        is_cfg_paused = bool(getattr(cfg_boot, "is_paused", False))
        if is_cfg_paused:
            controller.pause()
            pause_account_jobs(self.scheduler, acc.id)
            self._paused_accounts[acc.id] = True
        if self.db_engine is not None:
            register_global_maintenance_job(self.scheduler, self.db_engine)
        try:
            from core.catalog_sync import register_global_catalog_sync_job
            register_global_catalog_sync_job(self.scheduler, lifecycle_manager=self)
        except Exception as exc:
            logger.debug("Не удалось зарегистрировать global_catalog_sync: %s", exc)
        if self.db_engine is not None:
            try:
                from core.admin_telemetry import register_global_metrics_history_job
                register_global_metrics_history_job(
                    self.scheduler,
                    self.db_engine,
                    state_hub=self.state_hub,
                    lifecycle_manager=self,
                )
            except Exception as exc:
                logger.debug("Не удалось зарегистрировать global_system_metrics_history: %s", exc)
            try:
                from core.event_lifecycle import register_global_event_lifecycle_job
                register_global_event_lifecycle_job(
                    self.scheduler,
                    lifecycle_manager=self,
                    db_engine=self.db_engine,
                )
            except Exception as exc:
                logger.debug("Не удалось зарегистрировать global_event_lifecycle_check: %s", exc)
            try:
                from core.channel_subscription import register_global_channel_subscription_job
                register_global_channel_subscription_job(
                    self.scheduler,
                    lifecycle_manager=self,
                    db_engine=self.db_engine,
                )
            except Exception as exc:
                logger.debug("Не удалось зарегистрировать global_channel_subscription_audit: %s", exc)

        runtime = AccountRuntime(
            account_id=acc.id,
            db_engine=self.db_engine,
            scheduler=self.scheduler,
            routine_worker=routine_worker,
            boss_worker=boss_worker,
            prison_worker=prison_worker,
            social_worker=social_worker,
            state_hub=self.state_hub,
        )
        runtime.auth_provider = auth_provider
        runtime.http_client = http_client
        runtime.notifier = notifier
        runtime.scheduler_controller = controller
        runtime.player_api = player_api
        runtime.boss_api = boss_api
        runtime.prison_api = prison_api
        runtime.social_api = social_api
        runtime.poker_api = poker_api
        runtime.fartovy_api = fartovy_api
        runtime.wheel_api = wheel_api
        runtime.zaruby_api = zaruby_api
        runtime.sled_api = sled_api
        runtime.friend_outreach_worker = friend_outreach_worker
        runtime.poker_worker = poker_worker
        runtime.fartovy_worker = fartovy_worker
        runtime.zaruby_worker = zaruby_worker
        runtime.sled_worker = sled_worker
        runtime.status_guard_worker = status_guard_worker
        runtime.module_registry = module_registry
        runtime.server_health = server_health_monitor
        runtime._is_paused = is_cfg_paused

        self.registry.register(acc.id, runtime, make_default=(acc.id == 1))
        self._runtimes[acc.id] = runtime
        self._has_proxy_flags[acc.id] = bool(decrypted_proxy)
        self._paused_accounts[acc.id] = is_cfg_paused
        return runtime

    async def stop_account(self, account_id: int) -> bool:
        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            return await self._stop_account_locked(acc_id)

    async def _stop_account_locked(self, acc_id: int) -> bool:
        runtime = self._runtimes.pop(acc_id, None)
        self._has_proxy_flags.pop(acc_id, None)
        self._paused_accounts.pop(acc_id, None)
        unregister_account_jobs(self.scheduler, acc_id)
        try:
            from client.api.prison import invalidate_master_enter_cache
            invalidate_master_enter_cache(acc_id)
        except Exception:
            pass
        try:
            from core.db.snapshots_repo import clear_last_known_resources
            clear_last_known_resources(acc_id)
        except Exception:
            pass
        try:
            from workers.boss.summon import clear_account_boss_cooldowns
            clear_account_boss_cooldowns(acc_id)
        except Exception:
            pass
        try:
            from web.deps import clear_account_deps_caches
            clear_account_deps_caches(acc_id)
        except Exception:
            pass
        if self.state_hub is not None and hasattr(self.state_hub, "invalidate_account"):
            try:
                self.state_hub.invalidate_account(acc_id)
            except Exception:
                pass
        if runtime is None:
            self.registry.unregister(acc_id)
            return False

        ctrl = getattr(runtime, "scheduler_controller", None)
        if ctrl is not None and hasattr(ctrl, "shutdown"):
            try:
                ctrl.shutdown()
            except Exception as exc:
                logger.debug("Ошибка shutdown контроллера для account_id=%s: %s", acc_id, exc)

        await runtime.aclose()
        self.registry.unregister(acc_id)
        return True

    async def pause_account(self, account_id: int) -> bool:
        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            runtime = self._runtimes.get(acc_id)
            if runtime is None:
                return False
            pause_account_jobs(self.scheduler, acc_id)
            ctrl = getattr(runtime, "scheduler_controller", None)
            if ctrl is not None and hasattr(ctrl, "_is_paused"):
                ctrl._is_paused = True
            self._paused_accounts[acc_id] = True
            return True

    async def resume_account(self, account_id: int) -> bool:
        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            runtime = self._runtimes.get(acc_id)
            if runtime is None:
                return False
            resume_account_jobs(self.scheduler, acc_id)
            ctrl = getattr(runtime, "scheduler_controller", None)
            if ctrl is not None and hasattr(ctrl, "_is_paused"):
                ctrl._is_paused = False
            self._paused_accounts[acc_id] = False
            return True

    async def reload_account(self, account_id: int) -> Optional[AccountRuntime]:
        acc_id = int(account_id)
        async with self._get_account_lock(acc_id):
            await self._stop_account_locked(acc_id)
            try:
                return await self._start_account_locked(acc_id, stagger_index=0)
            except ValueError:
                return None

    async def start_all_active_accounts(self) -> List[int]:
        if self.db_engine is not None:
            try:
                from core.db.accounts_repo import load_platform_settings_into_runtime
                await load_platform_settings_into_runtime(engine=self.db_engine)
            except Exception as exc:
                logger.debug("Ошибка загрузки platform_settings: %s", exc)
            try:
                from core.event_lifecycle import event_lifecycle_service
                await event_lifecycle_service.load_from_db(db_engine=self.db_engine)
            except Exception as exc:
                logger.debug("Ошибка загрузки event_lifecycle_service: %s", exc)
            try:
                from core.channel_subscription import (
                    channel_subscription_service,
                    register_global_channel_subscription_job,
                )
                await channel_subscription_service.get_settings(db_engine=self.db_engine, force_db=True)
                register_global_channel_subscription_job(
                    self.scheduler,
                    lifecycle_manager=self,
                    db_engine=self.db_engine,
                )
            except Exception as exc:
                logger.debug("Ошибка загрузки channel_subscription_service: %s", exc)
        accounts = await list_accounts(engine=self.db_engine, status="active")
        started_ids: List[int] = []
        for idx, acc in enumerate(accounts):
            if getattr(acc, "subscription_paused_at", None) is not None:
                logger.info("Пропускаем автозапуск account_id=%s: активна подписочная пауза", acc.id)
                continue
            try:
                await self.start_account(acc.id, stagger_index=idx)
                started_ids.append(acc.id)
            except Exception as exc:
                logger.error("Не удалось запустить стек для account_id=%s: %s", acc.id, exc)
        return started_ids

    async def stop_all_accounts(self) -> None:
        for acc_id in list(self._runtimes.keys()):
            try:
                await self.stop_account(acc_id)
            except Exception as exc:
                logger.warning("Ошибка остановки account_id=%s: %s", acc_id, exc)

    def get_status_snapshot(self) -> Dict[str, Any]:
        running_ids = sorted(self._runtimes.keys())
        accounts_info: Dict[int, Dict[str, Any]] = {}
        for acc_id in running_ids:
            jobs = _get_account_job_ids(self.scheduler, acc_id)
            accounts_info[acc_id] = {
                "jobs_count": len(jobs),
                "has_proxy": bool(self._has_proxy_flags.get(acc_id, False)),
                "is_paused": bool(self._paused_accounts.get(acc_id, False)),
            }
        return {
            "running_account_ids": running_ids,
            "total_running": len(running_ids),
            "accounts": accounts_info,
        }
