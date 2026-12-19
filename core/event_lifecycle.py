"""
Глобальный сервис жизненного цикла сезонных событий (например, «Санки» /api/sani/state).
Хранит состояние в platform_settings (key="seasonal_events_state") + in-memory кэш.
Выполняет 1 глобальную проверку раз в 2 часа на всю платформу, автоотключает событие
по таймеру ends_at_utc или HTTP 404/410 и отправляет однократные уведомления админу.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.config import settings

logger = logging.getLogger(__name__)

_PLATFORM_KEY_EVENTS = "seasonal_events_state"
_PLATFORM_KEY_DISCOVERED = "discovered_seasonal_events"

DEFAULT_EVENTS_REGISTRY: Dict[str, Dict[str, Any]] = {
    "sled": {
        "event_key": "sled",
        "title": "Санки",
        "endpoint": "/api/sani/state",
        "is_active": True,
        "ends_at_utc": None,
        "status_reason": "active",
        "last_checked_at": None,
        "manual_override": None,
    },
}

_KNOWN_INIT_KEYS = {"sled", "sani", "zaruby", "poker", "fartovy", "katala", "wheel", "monthly"}


def _parse_dt_utc(raw: Any) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


class EventLifecycleService:
    """Единый глобальный менеджер жизненного цикла сезонных событий."""

    def __init__(self) -> None:
        self._events: Dict[str, Dict[str, Any]] = {
            k: dict(v) for k, v in DEFAULT_EVENTS_REGISTRY.items()
        }
        self._discovered_keys: set[str] = set()
        self._loaded: bool = False
        self._lock = asyncio.Lock()

    def _ensure_event(self, event_key: str) -> Dict[str, Any]:
        key = str(event_key or "").strip().lower()
        if key not in self._events:
            base = DEFAULT_EVENTS_REGISTRY.get(key) or {
                "event_key": key,
                "title": key,
                "endpoint": "",
                "is_active": False,
                "ends_at_utc": None,
                "status_reason": "inactive_flag",
                "last_checked_at": None,
                "manual_override": None,
            }
            self._events[key] = dict(base)
        return self._events[key]

    async def load_from_db(self, db_engine: Optional[Any] = None) -> Dict[str, Dict[str, Any]]:
        from core.db.accounts_repo import get_platform_setting

        raw = await get_platform_setting(_PLATFORM_KEY_EVENTS, engine=db_engine)
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        if isinstance(v, dict):
                            ev = self._ensure_event(k)
                            ev.update(v)
            except Exception as exc:
                logger.debug("Не удалось разобрать seasonal_events_state: %s", exc)

        raw_disc = await get_platform_setting(_PLATFORM_KEY_DISCOVERED, engine=db_engine)
        if raw_disc:
            try:
                disc_list = json.loads(raw_disc)
                if isinstance(disc_list, list):
                    self._discovered_keys = {str(x) for x in disc_list if x}
            except Exception:
                pass

        self._loaded = True
        return self.get_all_events_state()

    async def _persist_to_db(self, db_engine: Optional[Any] = None) -> None:
        from core.db.accounts_repo import set_platform_setting
        try:
            await set_platform_setting(
                _PLATFORM_KEY_EVENTS,
                json.dumps(self._events, ensure_ascii=False),
                engine=db_engine,
            )
        except Exception as exc:
            logger.debug("Ошибка сохранения seasonal_events_state: %s", exc)

    def is_event_active(self, event_key: str = "sled", *, now_utc: Optional[datetime] = None) -> bool:
        """Быстрая синхронная проверка активности события (учитывает manual_override и ends_at_utc)."""
        ev = self._ensure_event(event_key)
        override = ev.get("manual_override")
        if override is False:
            return False
        if override is True:
            return True
        if not ev.get("is_active", False):
            return False
        ends_dt = _parse_dt_utc(ev.get("ends_at_utc"))
        if ends_dt is not None:
            ref = now_utc or datetime.now(timezone.utc)
            if ref.tzinfo is None:
                ref = ref.replace(tzinfo=timezone.utc)
            if ref >= ends_dt:
                ev["is_active"] = False
                ev["status_reason"] = "ended_by_timer"
                return False
        return True

    def get_event_state(self, event_key: str = "sled") -> Dict[str, Any]:
        ev = dict(self._ensure_event(event_key))
        ev["is_active"] = self.is_event_active(event_key)
        return ev

    def get_all_events_state(self) -> Dict[str, Dict[str, Any]]:
        return {k: self.get_event_state(k) for k in list(self._events.keys())}

    @staticmethod
    def _notify_admin_once(text: str) -> None:
        try:
            from core.admin_observer import emit_admin_event
            emit_admin_event("События игры", text, level="WARNING")
        except Exception:
            try:
                from bot.handlers import bot_context
                tg_bot = getattr(bot_context, "bot", None)
                if tg_bot is None:
                    notifier = getattr(bot_context, "notifier", None)
                    tg_bot = getattr(notifier, "bot", None) if notifier is not None else None
                admin_id = int(getattr(settings, "ADMIN_TG_ID", 0) or 0)
                if tg_bot is not None and admin_id > 0:
                    asyncio.create_task(tg_bot.send_message(admin_id, text))
            except Exception:
                pass

    async def mark_event_ended(
        self,
        event_key: str,
        reason: str = "endpoint_404",
        *,
        db_engine: Optional[Any] = None,
    ) -> Dict[str, Any]:
        async with self._lock:
            ev = self._ensure_event(event_key)
            was_active = bool(ev.get("is_active"))
            ev["is_active"] = False
            ev["status_reason"] = str(reason or "endpoint_404")
            ev["last_checked_at"] = datetime.now(timezone.utc).isoformat()
            await self._persist_to_db(db_engine=db_engine)
            if was_active:
                title = ev.get("title") or event_key
                self._notify_admin_once(
                    f"Событие «{title}» завершено (причина: {ev['status_reason']}). "
                    f"Фоновый опрос и раздел автоматически переведены в режим ожидания."
                )
            return dict(ev)

    async def mark_event_active(
        self,
        event_key: str,
        *,
        ends_at_utc: Optional[str] = None,
        db_engine: Optional[Any] = None,
        notify_if_changed: bool = True,
    ) -> Dict[str, Any]:
        async with self._lock:
            ev = self._ensure_event(event_key)
            was_active = bool(ev.get("is_active"))
            ev["is_active"] = True
            ev["status_reason"] = "active"
            ev["last_checked_at"] = datetime.now(timezone.utc).isoformat()
            if ends_at_utc:
                ev["ends_at_utc"] = str(ends_at_utc)
            await self._persist_to_db(db_engine=db_engine)
            if not was_active and notify_if_changed:
                title = ev.get("title") or event_key
                self._notify_admin_once(
                    f"Событие «{title}» снова активно! Фоновый опрос и раздел включены."
                )
            return dict(ev)

    async def set_manual_override(
        self,
        event_key: str,
        override: Optional[bool],
        *,
        db_engine: Optional[Any] = None,
    ) -> Dict[str, Any]:
        async with self._lock:
            ev = self._ensure_event(event_key)
            ev["manual_override"] = override
            if override is False:
                ev["is_active"] = False
                ev["status_reason"] = "manual_disabled"
            elif override is True:
                ev["is_active"] = True
                ev["status_reason"] = "active"
            ev["last_checked_at"] = datetime.now(timezone.utc).isoformat()
            await self._persist_to_db(db_engine=db_engine)
            return self.get_event_state(event_key)

    async def sync_from_state_payload(
        self,
        event_key: str,
        payload: Any,
        *,
        db_engine: Optional[Any] = None,
    ) -> None:
        if not isinstance(payload, dict):
            return
        ends_raw = payload.get("activeUntil") or payload.get("endsAtUtc") or payload.get("endsAt")
        active_flag = payload.get("active")
        if active_flag is False:
            await self.mark_event_ended(event_key, reason="inactive_flag", db_engine=db_engine)
            return
        if ends_raw:
            ends_dt = _parse_dt_utc(str(ends_raw))
            if ends_dt is not None and datetime.now(timezone.utc) >= ends_dt:
                ev = self._ensure_event(event_key)
                ev["ends_at_utc"] = ends_dt.isoformat()
                await self.mark_event_ended(event_key, reason="ended_by_timer", db_engine=db_engine)
                return
            if ends_dt is not None:
                ev = self._ensure_event(event_key)
                if ev.get("ends_at_utc") != ends_dt.isoformat():
                    ev["ends_at_utc"] = ends_dt.isoformat()
                    ev["last_checked_at"] = datetime.now(timezone.utc).isoformat()
                    await self._persist_to_db(db_engine=db_engine)

    async def inspect_init_player_for_new_events(
        self,
        init_payload: Any,
        *,
        db_engine: Optional[Any] = None,
    ) -> List[str]:
        if not isinstance(init_payload, dict):
            return []
        found: List[str] = []
        candidates: List[str] = []
        for k in ("activeEvents", "seasonalEvents"):
            val = init_payload.get(k)
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, dict):
                        ek = str(item.get("key") or item.get("id") or item.get("eventId") or "").strip()
                        if ek:
                            candidates.append(ek)
                    elif isinstance(item, str) and item.strip():
                        candidates.append(item.strip())
        for ev_key in candidates:
            low = ev_key.lower()
            if low in _KNOWN_INIT_KEYS or low in self._discovered_keys:
                continue
            self._discovered_keys.add(low)
            found.append(ev_key)
        if found:
            from core.db.accounts_repo import set_platform_setting
            try:
                await set_platform_setting(
                    _PLATFORM_KEY_DISCOVERED,
                    json.dumps(sorted(self._discovered_keys), ensure_ascii=False),
                    engine=db_engine,
                )
            except Exception:
                pass
            self._notify_admin_once(
                f"Обнаружено новое сезонное событие в игре: {', '.join(found)}. Проверьте его в админ-панели."
            )
        return found

    async def run_global_check(
        self,
        *,
        lifecycle_manager: Optional[Any] = None,
        db_engine: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Единая глобальная проверка (раз в 2 часа) через один активный аккаунт."""
        if not self._loaded:
            await self.load_from_db(db_engine=db_engine)

        # Проверка таймера для активных событий без сетевого запроса
        for key in list(self._events.keys()):
            ev = self._ensure_event(key)
            if ev.get("is_active") and not self.is_event_active(key):
                await self.mark_event_ended(key, reason="ended_by_timer", db_engine=db_engine)

        rt = None
        if lifecycle_manager is not None:
            runtimes = getattr(lifecycle_manager, "_runtimes", {}) or {}
            if 1 in runtimes:
                rt = runtimes[1]
            elif runtimes:
                rt = next(iter(runtimes.values()))
        if rt is None:
            return {"status": "skipped", "reason": "no_active_runtime"}

        # Проверяем неактивное событие sled (если нет manual_override=False), 1 легкий запрос
        sled_ev = self._ensure_event("sled")
        if sled_ev.get("manual_override") is not False and not self.is_event_active("sled"):
            sled_api = getattr(rt, "sled_api", None)
            if sled_api is not None:
                try:
                    raw = await sled_api.get_state(bypass_lifecycle=True)
                    if isinstance(raw, dict) and raw.get("active", True) is not False and not raw.get("ended"):
                        ends_raw = raw.get("activeUntil") or raw.get("endsAtUtc") or raw.get("endsAt")
                        await self.mark_event_active("sled", ends_at_utc=str(ends_raw) if ends_raw else None, db_engine=db_engine)
                except Exception:
                    pass

        player_api = getattr(rt, "player_api", None)
        if player_api is not None and hasattr(player_api, "init_player"):
            try:
                init_data = await player_api.init_player()
                await self.inspect_init_player_for_new_events(init_data, db_engine=db_engine)
            except Exception:
                pass

        return {"status": "ok", "events": self.get_all_events_state()}


event_lifecycle_service = EventLifecycleService()


def register_global_event_lifecycle_job(
    scheduler: Any,
    lifecycle_manager: Optional[Any] = None,
    db_engine: Optional[Any] = None,
) -> str:
    """Регистрирует единую глобальную задачу проверки сезонных событий (раз в 2 часа)."""
    job_id = "global_event_lifecycle_check"

    async def _run() -> None:
        try:
            await event_lifecycle_service.run_global_check(
                lifecycle_manager=lifecycle_manager,
                db_engine=db_engine,
            )
        except Exception as exc:
            logger.debug("[EVENT_LIFECYCLE] Ошибка глобальной проверки: %s", exc)

    scheduler.add_job(
        _run,
        trigger="interval",
        hours=2,
        id=job_id,
        name="Global Event Lifecycle Check",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )
    return job_id
