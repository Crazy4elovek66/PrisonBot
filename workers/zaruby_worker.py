"""
Независимый реальновременной воркер Зарубов:
автозапуск выбранного тира, сбор наград и выполнение ТОЛЬКО безопасных бесплатных задач.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

from core.database import get_or_create_config, is_worker_active
from core.drop_parser import DropParser
from core.server_health import GameMaintenanceError, server_health_monitor
from client.api.zaruby import ZarubyAPI, parse_zaruby_state

logger = logging.getLogger(__name__)


class ZarubyWorker:
    def __init__(
        self,
        account_id: int,
        zaruby_api: ZarubyAPI,
        player_api: Optional[Any] = None,
        fartovy_worker: Optional[Any] = None,
        db_engine: Optional[Any] = None,
        notifier: Optional[Any] = None,
        on_wakeup_schedule: Optional[Callable[[str, datetime], Any]] = None,
        state_hub: Optional[Any] = None,
    ) -> None:
        self.account_id = account_id
        self.zaruby_api = zaruby_api
        self.player_api = player_api
        self.fartovy_worker = fartovy_worker
        self.db_engine = db_engine
        self.notifier = notifier
        self.on_wakeup_schedule = on_wakeup_schedule
        self.state_hub = state_hub
        self._lock = asyncio.Lock()
        self._start_backoff_until: float = 0.0
        self._start_backoff_tier: Optional[str] = None

    async def run_cycle(self, config: Optional[Any] = None) -> Dict[str, Any]:
        if server_health_monitor.is_maintenance:
            return {"status": "skipped", "reason": "maintenance"}

        async with self._lock:
            if config is None and self.db_engine is not None:
                config = await get_or_create_config(self.account_id, self.db_engine)
            if config is not None and not is_worker_active(config):
                return {"status": "skipped", "reason": "paused"}
            if config is not None and not getattr(config, "auto_zaruby_enabled", False):
                return {"status": "skipped", "reason": "disabled"}

            try:
                raw_st = await self.zaruby_api.get_state()
                res_health = server_health_monitor.record_success()
                if inspect.isawaitable(res_health):
                    await res_health
                parsed = parse_zaruby_state(raw_st, config=config)

                claimed = False
                started = False
                safe_actions_done = 0

                def _is_reward_pending_err(err_or_res: Any) -> bool:
                    if isinstance(err_or_res, dict):
                        err_code = str(err_or_res.get("error") or err_or_res.get("code") or "").lower()
                        msg = str(err_or_res.get("message") or "").lower()
                        return err_code == "reward_pending" or "reward_pending" in msg
                    resp = getattr(err_or_res, "response", None)
                    body = str(getattr(resp, "text", "") or "") if resp is not None else ""
                    return "reward_pending" in f"{err_or_res} {body}".lower()

                async def _claim_and_refresh(cur_parsed: Dict[str, Any]) -> Dict[str, Any]:
                    nonlocal claimed
                    c_res = await self.zaruby_api.claim_reward()
                    claimed = True
                    from bot.notifier import dispatch_notification
                    await dispatch_notification(
                        self.account_id,
                        {
                            "category": "business",
                            "event_type": "zaruby_claim",
                            "title": "Зарубы: награда собрана",
                            "body": f"Режим: {cur_parsed['tier_title']}",
                            "meta_json": c_res if isinstance(c_res, dict) else {},
                        },
                        db_engine=self.db_engine,
                        notifier=self.notifier,
                        state_hub=self.state_hub,
                        tg_text=f"<b>Зарубы: награда собрана!</b>\nРежим: {cur_parsed['tier_title']}",
                        config=config,
                    )
                    fresh_raw = await self.zaruby_api.get_state()
                    return parse_zaruby_state(fresh_raw, config=config)

                # 1. Забор награды за завершенный заруб
                if parsed.get("pending_reward") or parsed.get("can_claim"):
                    try:
                        parsed = await _claim_and_refresh(parsed)
                    except GameMaintenanceError:
                        raise
                    except Exception as ce:
                        logger.warning("Zaruby claim error: %s", ce)

                def _extract_err_code(err_or_res: Any) -> str:
                    if isinstance(err_or_res, dict):
                        return f"{err_or_res.get('error') or ''} {err_or_res.get('code') or ''} {err_or_res.get('message') or ''}".lower()
                    resp = getattr(err_or_res, "response", None)
                    body = str(getattr(resp, "text", "") or "") if resp is not None else ""
                    return f"{err_or_res} {body}".lower()

                def _set_start_backoff(tier_name: str, err_txt: str) -> None:
                    now_m = time.monotonic()
                    self._start_backoff_tier = tier_name
                    if any(k in err_txt for k in ("limit_reached", "daily_limit", "limit", "лимит")):
                        msk_tz = timezone(timedelta(hours=3))
                        now_msk = datetime.now(msk_tz)
                        next_midnight = (now_msk + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
                        wait_s = max(300.0, (next_midnight - now_msk).total_seconds())
                        self._start_backoff_until = now_m + wait_s
                    else:
                        self._start_backoff_until = now_m + 3600.0

                # 2. Старт нового заруба, если активного нет (с автодобором reward_pending и backoff на 400)
                if not parsed["active"]:
                    tier = str(getattr(config, "auto_zaruby_tier", "pacan") or "pacan")
                    if self._start_backoff_tier is not None and self._start_backoff_tier != tier:
                        self._start_backoff_until = 0.0
                        self._start_backoff_tier = None

                    # Проверка доступности режима и лимита до отправки POST
                    skip_start = False
                    if time.monotonic() < self._start_backoff_until:
                        skip_start = True
                    else:
                        modes_list = parsed.get("modes")
                        if isinstance(modes_list, list):
                            for m_item in modes_list:
                                if isinstance(m_item, dict) and str(m_item.get("tier") or m_item.get("id") or "").lower() == tier.lower():
                                    if m_item.get("unlocked") is False or m_item.get("locked") is True:
                                        _set_start_backoff(tier, "mode_locked")
                                        logger.info("[Аккаунт %s] Zaruby режим '%s' заблокирован (mode_locked), backoff 60 мин.", self.account_id, tier)
                                        skip_start = True
                                        break
                        limits_obj = parsed.get("limits")
                        if not skip_start and isinstance(limits_obj, dict):
                            rem_lim = limits_obj.get("remaining")
                            if rem_lim is not None and int(rem_lim) <= 0:
                                _set_start_backoff(tier, "limit_reached")
                                logger.info("[Аккаунт %s] Zaruby суточный лимит исчерпан, backoff до 00:00 МСК.", self.account_id)
                                skip_start = True

                    for _attempt in range(0 if skip_start else 2):
                        try:
                            s_res = await self.zaruby_api.start_zarub(tier=tier)
                            if isinstance(s_res, dict) and s_res.get("success") is False:
                                if _is_reward_pending_err(s_res):
                                    if _attempt == 0:
                                        parsed = await _claim_and_refresh(parsed)
                                        continue
                                    logger.warning("[Аккаунт %s] Zaruby start вернул reward_pending после сбора награды.", self.account_id)
                                    break
                                err_txt = _extract_err_code(s_res)
                                _set_start_backoff(tier, err_txt)
                                logger.warning("[Аккаунт %s] Zaruby start отклонен (%s) - выставлен backoff.", self.account_id, err_txt[:120])
                                break
                            started = True
                            self._start_backoff_until = 0.0
                            raw_st = await self.zaruby_api.get_state()
                            parsed = parse_zaruby_state(raw_st, config=config)
                            break
                        except GameMaintenanceError:
                            raise
                        except Exception as se:
                            if _is_reward_pending_err(se) and _attempt == 0:
                                logger.info("[Аккаунт %s] Zaruby start вернул reward_pending - забираем награду и повторяем старт.", self.account_id)
                                try:
                                    parsed = await _claim_and_refresh(parsed)
                                    continue
                                except GameMaintenanceError:
                                    raise
                                except Exception as ce:
                                    logger.warning("[Аккаунт %s] Zaruby claim при reward_pending завершился ошибкой: %s", self.account_id, ce)
                                    break
                            if _is_reward_pending_err(se):
                                logger.warning("[Аккаунт %s] Zaruby start повторно вернул reward_pending - пропуск тика.", self.account_id)
                                break
                            sc = getattr(getattr(se, "response", None), "status_code", None)
                            err_txt = _extract_err_code(se)
                            if sc == 400 or any(k in err_txt for k in ("mode_locked", "limit_reached", "daily_limit")):
                                _set_start_backoff(tier, err_txt)
                                logger.warning("[Аккаунт %s] Zaruby start HTTP 400 (%s) - выставлен backoff.", self.account_id, err_txt[:120])
                                break
                            raise

                # 3. Выполнение только safe_auto задач (без урона, платных и конфликта энергии)
                for task in parsed.get("tasks") or []:
                    if task.get("completed"):
                        continue
                    if task.get("classification") != "safe_auto":
                        continue
                    t_type = int(task.get("type") or 0)
                    if t_type == 13 and self.fartovy_worker is not None:
                        fw_res = await self.fartovy_worker.run_cycle(config=config)
                        if (fw_res.get("spins_done") or 0) > 0:
                            safe_actions_done += 1

                # 4. Планируем точный real-time wake-up только в будущем
                if self.on_wakeup_schedule is not None and parsed.get("end_unix", 0) > 0:
                    wake_dt = datetime.fromtimestamp(int(parsed["end_unix"]) + 5, tz=timezone.utc)
                    if wake_dt > datetime.now(timezone.utc):
                        self.on_wakeup_schedule("zaruby", wake_dt)

                try:
                    from core.state_hub import state_hub
                    state_hub.set_domain_data(self.account_id, "zaruby", parsed)
                    if claimed or started or safe_actions_done > 0:
                        state_hub.notify_mutation(self.account_id, "zarub_updated", reason="zaruby_worker")
                except Exception:
                    pass

                return {
                    "status": "ok",
                    "claimed": claimed,
                    "started": started,
                    "safe_actions_done": safe_actions_done,
                    "summary_label": parsed["summary_label"],
                    "active": parsed["active"],
                }
            except GameMaintenanceError:
                return {"status": "skipped", "reason": "maintenance"}
            except Exception as e:
                logger.warning("ZarubyWorker error: %s", e)
                return {"status": "error", "error": str(e)}
