"""
Отдельный многопользовательский воркер события «Санки» (SledWorker):
автослив накопленной дыхалки (>= 10), выбор силы толчка (weak/normal/strong),
динамическое пробуждение к моменту восстановления 10 дыхалки и мгновенное обновление StateHub.

Fail-Closed: никаких покупок дыхалки, санок, деталей или ремонта за платные валюты.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

from client.api.sled import (
    SledAPI,
    normalize_sled_push_power,
    parse_race_result,
    parse_sled_state,
)
from core.database import get_or_create_config, get_session, is_worker_active
from core.models import ActionLog
from core.server_health import GameMaintenanceError, server_health_monitor

logger = logging.getLogger(__name__)


class SledWorker:
    MAX_RACES_PER_CYCLE = 25
    INTER_RACE_DELAY_SEC = 0.6
    BOOST_WAIT_BUFFER_SEC = 0.4
    MAX_BOOST_WAIT_SEC = 8.0
    MIN_WAKEUP_DELAY_SEC = 30.0

    def __init__(
        self,
        account_id: int,
        sled_api: SledAPI,
        db_engine: Optional[Any] = None,
        notifier: Optional[Any] = None,
        on_wakeup_schedule: Optional[Callable[[str, datetime], Any]] = None,
        state_hub: Optional[Any] = None,
        inter_race_delay_sec: float = INTER_RACE_DELAY_SEC,
    ) -> None:
        self.account_id = account_id
        self.sled_api = sled_api
        self.db_engine = db_engine
        self.notifier = notifier
        self.on_wakeup_schedule = on_wakeup_schedule
        self.state_hub = state_hub
        self.inter_race_delay_sec = max(0.0, float(inter_race_delay_sec))
        self._lock = asyncio.Lock()
        self._config_cache: Optional[Dict[str, Any]] = None
        self._cached_run_id: Optional[int] = None
        self._last_race_summary: Optional[Dict[str, Any]] = None

    def _publish_state(self, parsed: Dict[str, Any], reason: str = "sled_updated") -> None:
        hub = self.state_hub
        if hub is None:
            return
        try:
            if hasattr(hub, "set_domain_data"):
                hub.set_domain_data(self.account_id, "sled", parsed)
            if hasattr(hub, "update_slice"):
                breath = parsed.get("breath") or {}
                hub.update_slice(
                    self.account_id,
                    "sled",
                    {
                        "sled_active": bool(parsed.get("active")),
                        "sled_breath_current": int(breath.get("current") or 0),
                        "sled_breath_max": int(breath.get("max") or 200),
                        "sled_tokens": int(parsed.get("tokens") or 0),
                        "sled_parts": int(parsed.get("parts") or 0),
                        "sled_level": int(parsed.get("level") or 0),
                    },
                )
            if hasattr(hub, "notify_mutation"):
                hub.notify_mutation(self.account_id, reason, extra_domains=["player", "sled"])
        except Exception as exc:
            logger.debug("SledWorker publish_state failed: %s", exc)

    async def _log_race_action(self, summary: Dict[str, Any]) -> None:
        if self.db_engine is None:
            return
        try:
            async with get_session(self.db_engine) as session:
                session.add(
                    ActionLog(
                        account_id=self.account_id,
                        action_type="sled_race",
                        endpoint="/api/sani/race/result",
                        status_code=200,
                        success=True,
                        details=summary,
                    )
                )
                await session.commit()
        except Exception as exc:
            logger.debug("SledWorker ActionLog failed: %s", exc)

    def _schedule_next_breath_wakeup(self, parsed: Dict[str, Any]) -> Optional[datetime]:
        if self.on_wakeup_schedule is None or not parsed.get("active"):
            return None
        breath = parsed.get("breath") or {}
        cost = max(1, int(breath.get("cost_per_race") or 10))
        current = int(breath.get("current") or 0)
        if current >= cost:
            return None

        interval_sec = max(1, int(breath.get("regen_interval_sec") or 144))
        next_in = int(breath.get("next_regen_in_sec") or interval_sec)
        needed = max(1, cost - current)
        wait_sec = max(
            self.MIN_WAKEUP_DELAY_SEC,
            float(next_in + (needed - 1) * interval_sec + 5),
        )
        wakeup_dt = datetime.now(timezone.utc) + timedelta(seconds=wait_sec)
        try:
            self.on_wakeup_schedule("sled", wakeup_dt)
        except Exception as exc:
            logger.debug("SledWorker wakeup schedule failed: %s", exc)
        return wakeup_dt

    async def _ensure_event_config(self, raw_state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        run_id = raw_state.get("runId")
        if self._config_cache is None or (run_id is not None and run_id != self._cached_run_id):
            if hasattr(self.sled_api, "get_config"):
                try:
                    cfg_data = await self.sled_api.get_config()
                    if isinstance(cfg_data, dict) and cfg_data:
                        self._config_cache = cfg_data
                        self._cached_run_id = run_id
                except GameMaintenanceError:
                    raise
                except Exception as exc:
                    logger.debug("SledWorker get_config fallback to defaults: %s", exc)
        return self._config_cache

    async def execute_single_race(
        self,
        raw_state: Dict[str, Any],
        push_power: str = "normal",
    ) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        """Выполняет 1 полный заезд (start -> boost -> wait -> result) и возвращает (new_raw_state, parsed, summary)."""
        norm_power = normalize_sled_push_power(push_power)
        race_obj = raw_state.get("race") if isinstance(raw_state.get("race"), dict) else None

        if race_obj is None:
            start_res = await self.sled_api.start_race()
            await server_health_monitor.record_success()
            if isinstance(start_res, dict):
                if isinstance(start_res.get("race"), dict):
                    race_obj = start_res["race"]
                if "breath" in start_res:
                    raw_state["breath"] = start_res["breath"]
                if "breathAt" in start_res:
                    raw_state["breathAt"] = start_res["breathAt"]

        # Выбор силы толчка (weak / normal / strong)
        await self.sled_api.select_boost(norm_power)

        # Ожидание окончания окна выбора буста (если сервер вернул boostUntilMs в будущем)
        if isinstance(race_obj, dict):
            boost_until_ms = int(race_obj.get("boostUntilMs") or 0)
            if boost_until_ms > 0:
                now_ms = int(time.time() * 1000)
                wait_sec = (boost_until_ms - now_ms) / 1000.0 + self.BOOST_WAIT_BUFFER_SEC
                if 0.0 < wait_sec <= self.MAX_BOOST_WAIT_SEC:
                    await asyncio.sleep(wait_sec)

        # Получение результата (с коротким ретраем, если окно буста закрывается с лагом)
        res_raw: Dict[str, Any] = {}
        for attempt in range(3):
            res_raw = await self.sled_api.finish_race()
            err_val = str((res_raw or {}).get("error") or "").lower()
            if err_val in ("busy", "boost_window", "race_not_ready") and attempt < 2:
                await asyncio.sleep(1.0)
                continue
            break

        await server_health_monitor.record_success()
        summary = parse_race_result(res_raw)
        self._last_race_summary = summary

        # Обновляем сырое состояние из ответа результата (или запрашиваем get_state при необходимости)
        merged_raw = dict(raw_state)
        merged_raw["race"] = None
        for key in ("points", "level", "details", "tokens", "sled", "streak", "breath", "breathAt"):
            if key in res_raw and res_raw[key] is not None:
                merged_raw[key] = res_raw[key]

        if "breath" not in res_raw:
            cost = int((self._config_cache or {}).get("breath", {}).get("raceCost") or 10)
            merged_raw["breath"] = max(0, int(merged_raw.get("breath") or 0) - cost)

        parsed = parse_sled_state(
            merged_raw,
            config_payload=self._config_cache,
            last_race=summary,
        )
        self._publish_state(parsed, reason="sled_race")
        await self._log_race_action(summary)
        return merged_raw, parsed, summary

    async def run_cycle(self, config: Optional[Any] = None, force: bool = False) -> Dict[str, Any]:
        if server_health_monitor.is_maintenance:
            return {"status": "skipped", "reason": "maintenance"}

        async with self._lock:
            if config is None and self.db_engine is not None:
                config = await get_or_create_config(self.account_id, self.db_engine)
            if not force and config is not None and not is_worker_active(config):
                return {"status": "skipped", "reason": "paused"}
            if not force and config is not None and not getattr(config, "auto_sled_enabled", False):
                return {"status": "skipped", "reason": "disabled"}

            try:
                raw_state = await self.sled_api.get_state()
                await server_health_monitor.record_success()
                await self._ensure_event_config(raw_state)
                parsed = parse_sled_state(
                    raw_state,
                    config_payload=self._config_cache,
                    last_race=self._last_race_summary,
                )
                self._publish_state(parsed, reason="sled_updated")

                if not parsed["active"]:
                    return {"status": "ok", "active": False, "races_done": 0, "state": parsed}

                push_power = normalize_sled_push_power(getattr(config, "sled_push_power", "normal"))
                cost = max(1, int(parsed["breath"]["cost_per_race"] or 10))
                races_done = 0

                while (
                    (parsed.get("active_race") is not None or parsed["breath"]["current"] >= cost)
                    and races_done < self.MAX_RACES_PER_CYCLE
                ):
                    raw_state, parsed, _ = await self.execute_single_race(raw_state, push_power=push_power)
                    races_done += 1
                    if (
                        (parsed.get("active_race") is not None or parsed["breath"]["current"] >= cost)
                        and races_done < self.MAX_RACES_PER_CYCLE
                        and self.inter_race_delay_sec > 0
                    ):
                        await asyncio.sleep(self.inter_race_delay_sec)

                wakeup_dt = self._schedule_next_breath_wakeup(parsed)
                return {
                    "status": "ok",
                    "active": True,
                    "races_done": races_done,
                    "last_race": self._last_race_summary,
                    "wakeup_at": wakeup_dt.isoformat() if wakeup_dt else None,
                    "state": parsed,
                }
            except GameMaintenanceError:
                return {"status": "skipped", "reason": "maintenance"}
            except Exception as exc:
                logger.warning("SledWorker error for account %s: %s", self.account_id, exc)
                return {"status": "error", "error": str(exc)}
