import asyncio
import logging
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class AccountRuntime:
    """Изолированный контейнер рантайм-зависимостей одного игрового аккаунта."""

    def __init__(
        self,
        account_id: int = 1,
        db_engine: Optional[Any] = None,
        scheduler: Optional[Any] = None,
        routine_worker: Optional[Any] = None,
        boss_worker: Optional[Any] = None,
        prison_worker: Optional[Any] = None,
        social_worker: Optional[Any] = None,
        state_hub: Optional[Any] = None,
    ) -> None:
        self.account_id: int = int(account_id or 1)
        self.db_engine = db_engine
        self.auth_provider: Optional[Any] = None
        self.http_client: Optional[Any] = None
        self.notifier: Optional[Any] = None
        self.scheduler = scheduler
        self.scheduler_controller: Optional[Any] = None
        self.state_hub = state_hub

        self._player_api: Optional[Any] = None
        self._boss_api: Optional[Any] = None
        self._prison_api: Optional[Any] = None
        self._social_api: Optional[Any] = None

        self.poker_api: Optional[Any] = None
        self.fartovy_api: Optional[Any] = None
        self.wheel_api: Optional[Any] = None
        self.zaruby_api: Optional[Any] = None
        self.sled_api: Optional[Any] = None

        self.routine_worker = routine_worker
        self.boss_worker = boss_worker
        self.prison_worker = prison_worker
        self.social_worker = social_worker
        self.friend_outreach_worker: Optional[Any] = None
        self.poker_worker: Optional[Any] = None
        self.fartovy_worker: Optional[Any] = None
        self.zaruby_worker: Optional[Any] = None
        self.sled_worker: Optional[Any] = None
        self.status_guard_worker: Optional[Any] = None

        self.module_registry: Optional[Any] = None
        self.server_health: Optional[Any] = None

        self._is_paused: bool = False
        self._is_running_manual: bool = False
        self.currency_tx_lock: asyncio.Lock = asyncio.Lock()

    @property
    def controller(self):
        return self.scheduler_controller

    @controller.setter
    def controller(self, value) -> None:
        self.scheduler_controller = value

    @property
    def player_api(self):
        if self._player_api is not None:
            return self._player_api
        return getattr(self.routine_worker, "api", None)

    @player_api.setter
    def player_api(self, value) -> None:
        self._player_api = value

    @property
    def boss_api(self):
        if self._boss_api is not None:
            return self._boss_api
        return getattr(self.boss_worker, "api", None)

    @boss_api.setter
    def boss_api(self, value) -> None:
        self._boss_api = value

    @property
    def prison_api(self):
        if self._prison_api is not None:
            return self._prison_api
        return getattr(self.prison_worker, "prison_api", None)

    @prison_api.setter
    def prison_api(self, value) -> None:
        self._prison_api = value

    @property
    def social_api(self):
        if self._social_api is not None:
            return self._social_api
        return getattr(self.social_worker, "api", None)

    @social_api.setter
    def social_api(self, value) -> None:
        self._social_api = value

    def is_paused(self) -> bool:
        return bool(self._is_paused)

    def pause(self) -> None:
        self._is_paused = True
        ctrl = getattr(self, "scheduler_controller", None)
        if ctrl is not None and hasattr(ctrl, "pause"):
            try:
                ctrl.pause()
            except Exception as e:
                logger.warning("Ошибка вызова controller.pause() для account_id=%s: %s", self.account_id, e)
        if self.scheduler is not None:
            try:
                from core.scheduler import pause_account_jobs
                pause_account_jobs(self.scheduler, self.account_id)
            except Exception as e:
                logger.warning("Ошибка pause_account_jobs(account_id=%s): %s", self.account_id, e)

    def resume(self) -> None:
        self._is_paused = False
        ctrl = getattr(self, "scheduler_controller", None)
        if ctrl is not None and hasattr(ctrl, "resume"):
            try:
                ctrl.resume()
            except Exception as e:
                logger.warning("Ошибка вызова controller.resume() для account_id=%s: %s", self.account_id, e)
        if self.scheduler is not None:
            try:
                from core.scheduler import resume_account_jobs
                resume_account_jobs(self.scheduler, self.account_id)
            except Exception as e:
                logger.warning("Ошибка resume_account_jobs(account_id=%s): %s", self.account_id, e)

    async def aclose(self) -> None:
        """Мягко закрывает сетевые клиенты и провайдер авторизации аккаунта."""
        for obj in (self.http_client, self.auth_provider):
            if obj is not None and hasattr(obj, "aclose"):
                try:
                    await obj.aclose()
                except Exception as e:
                    logger.warning("Ошибка закрытия ресурса %s для account_id=%s: %s", type(obj).__name__, self.account_id, e)


class AccountRuntimeRegistry:
    """Потокобезопасный реестр рантаймов игровых аккаунтов."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._runtimes: Dict[int, AccountRuntime] = {}
        self._default_account_id: int = 1

    def register(
        self,
        account_id: int,
        runtime: AccountRuntime,
        *,
        make_default: bool = False,
    ) -> AccountRuntime:
        acc_id = int(account_id or 1)
        runtime.account_id = acc_id
        with self._lock:
            self._runtimes[acc_id] = runtime
            if make_default or not self._default_account_id:
                self._default_account_id = acc_id
        return runtime

    def get(
        self,
        account_id: Optional[int] = None,
        *,
        fallback_default: bool = True,
    ) -> Optional[AccountRuntime]:
        with self._lock:
            if account_id is not None:
                acc_id = int(account_id)
                rt = self._runtimes.get(acc_id)
                if rt is not None or not fallback_default:
                    return rt
            return self._runtimes.get(self._default_account_id)

    def get_or_create(self, account_id: int = 1) -> AccountRuntime:
        acc_id = int(account_id or 1)
        with self._lock:
            rt = self._runtimes.get(acc_id)
            if rt is None:
                rt = AccountRuntime(account_id=acc_id)
                self._runtimes[acc_id] = rt
            return rt

    def unregister(self, account_id: int) -> Optional[AccountRuntime]:
        acc_id = int(account_id)
        with self._lock:
            return self._runtimes.pop(acc_id, None)

    def list_account_ids(self) -> List[int]:
        with self._lock:
            return sorted(self._runtimes.keys())

    def all_runtimes(self) -> List[AccountRuntime]:
        with self._lock:
            return list(self._runtimes.values())

    def set_default_account_id(self, account_id: int) -> None:
        with self._lock:
            self._default_account_id = int(account_id or 1)

    def reset(self, keep_default: bool = False) -> None:
        with self._lock:
            if keep_default:
                default_rt = self._runtimes.get(self._default_account_id)
                self._runtimes.clear()
                if default_rt is not None:
                    self._runtimes[self._default_account_id] = default_rt
            else:
                self._runtimes.clear()
                self._default_account_id = 1


runtime_registry = AccountRuntimeRegistry()
_lifecycle_manager: Optional[Any] = None
_FALLBACK_CURRENCY_LOCKS: Dict[int, asyncio.Lock] = {}


def get_account_currency_lock(account_id: Optional[int] = None) -> asyncio.Lock:
    """Возвращает per-account asyncio.Lock для сериализации трат валюты и проверок баланса."""
    target_id = int(account_id or 1)
    rt = runtime_registry.get(target_id, fallback_default=False)
    if rt is not None:
        lock = getattr(rt, "currency_tx_lock", None)
        if isinstance(lock, asyncio.Lock):
            return lock
    with runtime_registry._lock:
        lock = _FALLBACK_CURRENCY_LOCKS.get(target_id)
        if lock is None:
            if len(_FALLBACK_CURRENCY_LOCKS) >= 2048:
                for k in [k for k, lk in _FALLBACK_CURRENCY_LOCKS.items() if not lk.locked()][:256]:
                    _FALLBACK_CURRENCY_LOCKS.pop(k, None)
            lock = asyncio.Lock()
            _FALLBACK_CURRENCY_LOCKS[target_id] = lock
        return lock


async def cleanup_account_runtime(account_id: int) -> Dict[str, Any]:
    """Централизованно очищает все per-account ресурсы, кэши и закрывает HTTP-клиент без разрыва общего пула."""
    acc_id = int(account_id or 1)
    cleaned: Dict[str, Any] = {"account_id": acc_id, "closed_http": False, "closed_auth": False}

    rt = runtime_registry.unregister(acc_id)
    with runtime_registry._lock:
        _FALLBACK_CURRENCY_LOCKS.pop(acc_id, None)

    if rt is not None:
        ctrl = getattr(rt, "scheduler_controller", None)
        if ctrl is not None:
            if hasattr(ctrl, "stop_live_loop"):
                try:
                    await ctrl.stop_live_loop()
                except Exception:
                    pass
            if hasattr(ctrl, "shutdown"):
                try:
                    ctrl.shutdown()
                except Exception:
                    pass
        hc = getattr(rt, "http_client", None)
        if hc is not None and hasattr(hc, "aclose"):
            try:
                await hc.aclose()
                cleaned["closed_http"] = True
            except Exception:
                pass
        ap = getattr(rt, "auth_provider", None)
        if ap is not None and hasattr(ap, "aclose"):
            try:
                await ap.aclose()
                cleaned["closed_auth"] = True
            except Exception:
                pass

    try:
        from web.deps import clear_account_deps_caches
        clear_account_deps_caches(acc_id)
    except Exception:
        pass

    try:
        from core.state_hub import state_hub
        state_hub.clear_account(acc_id)
    except Exception:
        pass

    try:
        from workers.boss.melee import clear_melee_cooldowns_for_account
        clear_melee_cooldowns_for_account(acc_id)
    except Exception:
        pass

    try:
        from client.api.raids import _DUNGEON_ENDPOINT_COOLDOWNS
        for k in [k for k in _DUNGEON_ENDPOINT_COOLDOWNS if k[0] == acc_id]:
            _DUNGEON_ENDPOINT_COOLDOWNS.pop(k, None)
    except Exception:
        pass

    try:
        from core.module_registry import module_registry
        if hasattr(module_registry, "_account_runtime"):
            module_registry._account_runtime.pop(acc_id, None)
    except Exception:
        pass

    return cleaned


def set_lifecycle_manager(manager: Optional[Any]) -> None:
    global _lifecycle_manager
    _lifecycle_manager = manager


def get_lifecycle_manager() -> Optional[Any]:
    return _lifecycle_manager


def get_account_runtime(
    account_id: Optional[int] = None,
    *,
    fallback_default: bool = True,
) -> AccountRuntime:
    """Возвращает рантайм указанного account_id (или default), гарантируя непустой объект."""
    rt = runtime_registry.get(account_id, fallback_default=fallback_default)
    if rt is not None:
        return rt
    target_id = int(account_id) if account_id is not None else runtime_registry._default_account_id
    return runtime_registry.get_or_create(target_id)
