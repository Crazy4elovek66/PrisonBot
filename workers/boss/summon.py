import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import random
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import httpx
from sqlalchemy import select, update

from bot.notifier import TelegramNotifier
from client.api.boss import (
    FALLBACK_BOSSES,
    BossAPI,
    _load_bosses_catalog,
    check_boss_attack_eligibility,
    is_account_not_in_guild,
    is_brigade_boss_meta,
    is_not_in_guild_error,
    mark_account_not_in_guild,
    resolve_boss_battle_metadata,
)
from core.config import MSK_TZ, settings
from core.database import get_or_create_config, get_session, is_night_mode_active, is_worker_active
from core.drop_parser import CURRENCY_LABELS, DropParser
from core.models import ActionLog, BossBattleSnapshot, BossFriendDamageLog, BossPreset, BotConfig, FriendStats
from core.server_health import GameMaintenanceError, server_health_monitor
from workers.boss.common import resolve_boss_worker_attr
from workers.boss.formatting import (
    MODE_ALIASES,
    _normalize_boss_mode,
    format_boss_outcome_telegram_message,
    resolve_catalog_boss_max_hp,
    resolve_defeat_boss_hp,
)
from workers.routine_worker import parse_iso_utc

from core.cache_utils import BoundedTTLCache

logger = logging.getLogger("workers.boss_worker")

TEMP_BUY_COOLDOWN_SEC = 90.0
_TEMP_BUY_COOLDOWN = BoundedTTLCache(maxsize=1024, ttl_sec=TEMP_BUY_COOLDOWN_SEC)
_GUILD_REQUIRED_BOSS_MODES: Set[Tuple[int, str]] = set()
INSUFFICIENT_FUNDS_COOLDOWN_SEC = 300.0
_INSUFFICIENT_FUNDS_COOLDOWN = BoundedTTLCache(maxsize=1024, ttl_sec=INSUFFICIENT_FUNDS_COOLDOWN_SEC)


def clear_account_boss_cooldowns(account_id: int) -> None:
    """Очищает кэши кулдаунов покупки ключей и клановых ограничений для account_id."""
    acc_id = int(account_id)
    _TEMP_BUY_COOLDOWN.clear_account(acc_id)
    _INSUFFICIENT_FUNDS_COOLDOWN.clear_account(acc_id)
    for k in [item for item in _GUILD_REQUIRED_BOSS_MODES if item[0] == acc_id]:
        _GUILD_REQUIRED_BOSS_MODES.discard(k)


class BossSummonMixin:
    """Пресеты, очередь boss_targets и Just-in-Time докуп ключей."""

    @staticmethod
    def _normalize_boss_target(item: Any) -> Optional[Dict[str, Any]]:
        from core.database import normalize_boss_mode

        if isinstance(item, dict):
            if not item.get("enabled", True):
                return None
            raw_id = item.get("bossId") if item.get("bossId") is not None else (item.get("boss_id") if item.get("boss_id") is not None else item.get("id"))
            if raw_id is None:
                return None
            try:
                b_id = int(raw_id)
            except (ValueError, TypeError):
                return None
            if b_id <= 0 or b_id == 1:
                return None
            raw_limit = item.get("limit") if item.get("limit") is not None else item.get("daily_limit")
            try:
                limit_val = max(1, min(50, int(raw_limit if raw_limit is not None else 7)))
            except (ValueError, TypeError):
                limit_val = 7
            raw_cm = item.get("combo_mode") if item.get("combo_mode") is not None else item.get("comboMode")
            cm_str = str(raw_cm).strip().lower() if raw_cm else None
            if cm_str not in ("pacansky", "blotnoy", "avtoritetny"):
                cm_str = None
            return {
                "bossId": b_id,
                "mode": normalize_boss_mode(item.get("mode"), default="pacansky"),
                "combo_mode": cm_str,
                "limit": limit_val,
                "name": item.get("name") or item.get("bossName"),
                "enabled": True,
                "priority": item.get("priority"),
            }
        if isinstance(item, (int, str)) and str(item).strip().isdigit():
            return {
                "bossId": int(item),
                "mode": "pacansky",
                "limit": 7,
                "name": None,
                "enabled": True,
                "priority": None,
            }
        return None


    async def _fetch_prisons_safe(self) -> Optional[Any]:
        from client.api.prison import fetch_enriched_prisons_list
        from core.state_hub import state_hub

        entry = state_hub.get_slice(self.account_id, "prisons", max_age_seconds=float(settings.PRISONS_EVAL_CACHE_TTL_SEC))
        dom = state_hub.get_domain_state(self.account_id, "prisons")
        if entry is not None and not dom.dirty and isinstance(entry.data, dict):
            pr_list = entry.data.get("prisons") or []
            if any(isinstance(p, dict) and "dayRuns" in p for p in pr_list):
                return entry.data

        if not self.prison_api:
            return entry.data if (entry and isinstance(entry.data, dict)) else None
        try:
            enriched = await fetch_enriched_prisons_list(self.prison_api)
            if enriched:
                cur_data = dict(entry.data) if (entry and isinstance(entry.data, dict)) else {"success": True}
                cur_data["prisons"] = enriched
                state_hub.set_domain_data(self.account_id, "prisons", cur_data)
                state_hub.update_slice(self.account_id, "prisons", cur_data)
                return cur_data
            return await self.prison_api.get_all_prisons()
        except Exception as e:
            logger.debug(f"Не удалось загрузить prisons_data для оценки боссов: {e}")
            return entry.data if (entry and isinstance(entry.data, dict)) else None


    async def _fetch_evaluated_bosses(
        self,
        bootstrap: Dict[str, Any],
        prisons_data: Optional[Any],
    ) -> Dict[int, Dict[str, Any]]:
        """
        Собирает актуальный список боссов (API + каталог), оценивает доступность и сохраняет
        серверные флаги isLocked / unlockReason, если API явно пометил босса заблокированным.
        """
        base_catalog = _load_bosses_catalog() or FALLBACK_BOSSES
        by_id: Dict[int, Dict[str, Any]] = {int(b["id"]): dict(b) for b in base_catalog}

        try:
            api_bosses = await self.api.get_all_bosses()
            if isinstance(api_bosses, list) and api_bosses:
                for ab in api_bosses:
                    if not isinstance(ab, dict) or ab.get("id") is None:
                        continue
                    bid = int(ab["id"])
                    merged = dict(by_id.get(bid, {}))
                    merged.update(ab)
                    # Сохраняем явную блокировку из ответа API/мока, если access.available не True
                    ab_acc = ab.get("access") if isinstance(ab.get("access"), dict) else {}
                    if ab.get("isLocked") is True and ab_acc.get("available") is not True:
                        merged["_explicitLocked"] = True
                        merged["_explicitUnlockReason"] = ab.get("unlockReason")
                    by_id[bid] = merged
        except Exception as e:
            logger.debug(f"Fallback на локальный каталог боссов (get_all_bosses={e})")

        eval_list = list(by_id.values())
        BossAPI.evaluate_bosses_availability(
            eval_list,
            bootstrap=bootstrap,
            prisons_data=prisons_data,
            arrivals_data=bootstrap.get("arrivals") if isinstance(bootstrap, dict) else None,
            account_id=getattr(self, "account_id", None),
        )

        for b in eval_list:
            if b.pop("_explicitLocked", False):
                b["isLocked"] = True
                b["canAttack"] = False
                if b.get("_explicitUnlockReason"):
                    b["unlockReason"] = b.pop("_explicitUnlockReason")
                    b["attackBlockReason"] = b["unlockReason"]

        return {int(b["id"]): b for b in eval_list}


    @staticmethod
    def _count_total_steps(items: Any) -> int:
        if not isinstance(items, list):
            return 0
        total = 0
        for it in items:
            if isinstance(it, dict):
                total += max(1, int(it.get("count") or 1))
        return total


    async def _publish_presets_slice(self) -> None:
        """Публикует актуальное состояние BossPreset в LiveStateHub (срез presets)."""
        if not self.state_hub or not self.db_engine:
            return
        try:
            async with get_session(self.db_engine) as db_sess:
                stmt = select(BossPreset).where(BossPreset.account_id == self.account_id).order_by(BossPreset.id.asc())
                rows = (await db_sess.execute(stmt)).scalars().all()
            serialized = []
            active_run = None
            for p in rows:
                t_steps = self._count_total_steps(p.items)
                p_dict = {
                    "id": p.id,
                    "name": p.name,
                    "items": p.items or [],
                    "totalSteps": t_steps,
                    "daily_enabled": bool(p.daily_enabled),
                    "schedule_time_msk": p.schedule_time_msk,
                    "last_run_date_msk": p.last_run_date_msk,
                    "is_running": bool(p.is_running),
                    "current_step_index": p.current_step_index,
                    "last_status": p.last_status,
                    "created_at": p.created_at.isoformat() if p.created_at else None,
                    "updated_at": p.updated_at.isoformat() if p.updated_at else None,
                }
                serialized.append(p_dict)
                if p.is_running and active_run is None:
                    active_run = p
            if active_run is not None:
                self.state_hub.set_preset_state(
                    self.account_id,
                    active_run.id,
                    current_step=active_run.current_step_index,
                    total_steps=self._count_total_steps(active_run.items),
                    status="running",
                    presets_list=serialized,
                )
            else:
                self.state_hub.set_preset_state(
                    self.account_id,
                    None,
                    status="idle",
                    presets_list=serialized,
                )
        except Exception as e:
            logger.debug(f"Could not publish presets slice: {e}")


    async def _load_active_preset(self) -> Tuple[Optional[BossPreset], List[Dict[str, Any]]]:
        """Загружает запущенный BossPreset и разворачивает его шаги."""
        if not self.db_engine:
            return None, []

        active_preset: Optional[BossPreset] = None
        preset_steps: List[Dict[str, Any]] = []
        try:
            async with get_session(self.db_engine) as db_sess:
                stmt_act = select(BossPreset).where(
                    BossPreset.account_id == self.account_id,
                    BossPreset.is_running == True,
                )
                active_preset = (await db_sess.execute(stmt_act)).scalar_one_or_none()
                if active_preset and active_preset.items:
                    b_cat = _load_bosses_catalog() or FALLBACK_BOSSES
                    names_map = {b["id"]: b.get("name") for b in b_cat}
                    for itm in active_preset.items:
                        if not isinstance(itm, dict):
                            continue
                        cnt = max(1, int(itm.get("count") or 1))
                        b_id = itm.get("bossId") if itm.get("bossId") is not None else itm.get("boss_id")
                        if not b_id:
                            continue
                        b_id_int = int(b_id)
                        b_name = itm.get("bossName") or itm.get("name") or names_map.get(b_id_int) or f"Босс #{b_id}"
                        b_mode = itm.get("mode") or "pacansky"
                        for _ in range(cnt):
                            preset_steps.append({"bossId": b_id_int, "bossName": b_name, "mode": b_mode})
        except Exception as e:
            logger.warning(f"Ошибка чтения активного пресета: {e}")
            return None, []

        if active_preset and (not preset_steps or active_preset.current_step_index >= len(preset_steps)):
            async with get_session(self.db_engine) as db_sess:
                p_obj = await db_sess.get(BossPreset, active_preset.id)
                if p_obj:
                    p_obj.is_running = False
                    p_obj.last_status = f"Выполнен ({len(preset_steps)}/{len(preset_steps)})"
                    db_sess.add(p_obj)
                    await db_sess.commit()
            logger.info(f"Пресет '{active_preset.name}' успешно выполнен!")
            await self._log_action(
                "boss_preset_completed",
                "/api/v1/boss/presets",
                200,
                True,
                {"preset_id": active_preset.id, "name": active_preset.name, "total_steps": len(preset_steps)},
            )
            await self._publish_presets_slice()
            return None, []

        return active_preset, preset_steps


    async def _advance_preset_step(
        self,
        preset_id: int,
        preset_steps: List[Dict[str, Any]],
        status_note: Optional[str] = None,
    ) -> Optional[BossPreset]:
        if not self.db_engine:
            return None
        async with get_session(self.db_engine) as db_sess:
            p_obj = await db_sess.get(BossPreset, preset_id)
            if not p_obj:
                return None
            p_obj.current_step_index += 1
            if p_obj.current_step_index >= len(preset_steps):
                p_obj.is_running = False
                p_obj.last_status = status_note or f"Выполнен ({len(preset_steps)}/{len(preset_steps)})"
            elif status_note:
                p_obj.last_status = status_note
            else:
                nxt = preset_steps[p_obj.current_step_index]
                p_obj.last_status = f"Выполняется: шаг {p_obj.current_step_index + 1}/{len(preset_steps)} ({nxt['bossName']})"
            db_sess.add(p_obj)
            await db_sess.commit()
            await db_sess.refresh(p_obj)
            res = p_obj if p_obj.is_running else None
        await self._publish_presets_slice()
        return res


    async def check_scheduled_presets(self, now_utc: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        """
        Проверка и запуск сохраненных пресетов боссов по расписанию МСК (UTC+3).
        """
        if self.is_paused or resolve_boss_worker_attr("server_health_monitor", server_health_monitor).is_maintenance:
            return None

        config = await get_or_create_config(self.account_id, self.db_engine)
        if not is_worker_active(config) or resolve_boss_worker_attr("is_night_mode_active", is_night_mode_active)(config):
            return None

        now_utc_dt = now_utc or datetime.now(timezone.utc)
        now_utc_aware = now_utc_dt if now_utc_dt.tzinfo is not None else now_utc_dt.replace(tzinfo=timezone.utc)
        now_msk = now_utc_aware.astimezone(MSK_TZ)
        today_msk = now_msk.strftime("%Y-%m-%d")
        hhmm_msk = now_msk.strftime("%H:%M")

        if not self.db_engine:
            return None

        async with get_session(self.db_engine) as session:
            stmt_running = select(BossPreset).where(
                BossPreset.account_id == self.account_id,
                BossPreset.is_running == True,
            )
            if (await session.execute(stmt_running)).scalar_one_or_none() is not None:
                return None

            stmt = (
                select(BossPreset)
                .where(
                    BossPreset.account_id == self.account_id,
                    BossPreset.daily_enabled == True,
                )
                .order_by(BossPreset.schedule_time_msk.asc())
            )
            presets = (await session.execute(stmt)).scalars().all()

            target_preset: Optional[BossPreset] = None
            for p in presets:
                if not p.items or len(p.items) == 0:
                    continue
                if p.last_run_date_msk == today_msk:
                    continue
                if p.schedule_time_msk <= hhmm_msk:
                    target_preset = p
                    break

            if not target_preset:
                return None

            target_preset.is_running = True
            target_preset.current_step_index = 0
            target_preset.last_run_date_msk = today_msk
            target_preset.last_status = f"Запущен по расписанию ({hhmm_msk} МСК)"
            session.add(target_preset)
            await session.commit()
            preset_id = target_preset.id
            preset_name = target_preset.name

        logger.info(f"Пресет '{preset_name}' (ID={preset_id}) запущен по расписанию МСК ({hhmm_msk}).")
        await self._log_action(
            "boss_preset_schedule_start",
            "/api/v1/boss/presets",
            200,
            True,
            {"preset_id": preset_id, "name": preset_name, "time_msk": hhmm_msk, "date_msk": today_msk},
        )
        try:
            res_cycle = await self.run_cycle()
        except BaseException:
            try:
                async with get_session(self.db_engine) as session:
                    p_row = await session.get(BossPreset, preset_id)
                    if p_row is not None:
                        p_row.is_running = False
                        p_row.last_run_date_msk = None
                        p_row.last_status = "Прерван при выполнении (повтор разрешен)"
                        await session.commit()
            except Exception as exc:
                logger.debug("[Аккаунт %s] Ошибка сброса пресета после исключения: %s", self.account_id, exc)
            raise
        # Не сбрасываем is_running=False, если бой активен (многошаговый пресет продолжит _advance_preset_step)
        async with get_session(self.db_engine) as session:
            p_row = await session.get(BossPreset, preset_id)
            if p_row is not None and not p_row.is_running:
                p_row.last_run_date_msk = today_msk
                if not p_row.last_status or p_row.last_status.startswith("Запущен по расписанию"):
                    p_row.last_status = f"Выполнен по расписанию ({hhmm_msk} МСК)"
                await session.commit()
        if isinstance(res_cycle, dict):
            res_cycle["preset_id"] = preset_id
        return res_cycle


    @staticmethod
    def _parse_auto_buy_keys_ids(raw_val: Any) -> Set[int]:
        """Парсит список ID боссов для автодокупа ключей, фильтруя по белому списку."""
        from client.api.boss import BossAPI
        allowed = set(BossAPI.BUYABLE_BOSS_KEYS_SPEC.keys())
        items: List[Any] = []
        if isinstance(raw_val, str):
            try:
                parsed = json.loads(raw_val)
                if isinstance(parsed, list):
                    items = parsed
            except Exception:
                items = []
        elif isinstance(raw_val, (list, tuple, set)):
            items = list(raw_val)
        result: Set[int] = set()
        for x in items:
            try:
                ix = int(x)
                if ix in allowed:
                    result.add(ix)
            except (TypeError, ValueError):
                pass
        return result


    @staticmethod
    def _get_daily_buy_blocklist(config: Any, now_msk: Optional[datetime] = None) -> Dict[str, Any]:
        today_msk = (now_msk or datetime.now(MSK_TZ)).strftime("%Y-%m-%d")
        raw = getattr(config, "boss_buy_blocklist", None)
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = {}
        if not isinstance(raw, dict) or raw.get("date_msk") != today_msk:
            return {"date_msk": today_msk, "blocked": {}}
        blocked = raw.get("blocked")
        if not isinstance(blocked, dict):
            blocked = {}
        return {"date_msk": today_msk, "blocked": dict(blocked)}


    async def _record_daily_buy_block(
        self,
        config: Any,
        boss_id: int,
        mode: str,
        reason: str,
        now_msk: Optional[datetime] = None,
        exc: Optional[BaseException] = None,
    ) -> None:
        """Персистентно блокирует докупку ключей для (boss_id, mode) до 00:00 МСК (Circuit Breaker)."""
        if (exc is not None and self._is_transient_infra_error(exc)) or self._is_transient_or_race_reason(reason):
            logger.warning(
                "Пропуск daily_blocklist_circuit_breaker для босса %s (%s): транзиентная ошибка (%s)",
                boss_id,
                mode,
                str(reason or exc or "")[:120],
            )
            return
        from core.admin_snapshot import sanitize_guard_reason
        ref_msk = now_msk or datetime.now(MSK_TZ)
        reg = self._get_daily_buy_blocklist(config, ref_msk)
        mode_key = str(mode or "pacansky").strip().lower()
        clean_reason = sanitize_guard_reason(str(reason or "start_rejected"))
        reg["blocked"][f"{boss_id}:{mode_key}"] = {
            "reason": clean_reason[:180],
            "at": ref_msk.isoformat(),
        }
        if config is not None:
            try:
                setattr(config, "boss_buy_blocklist", reg)
            except Exception:
                pass
        if self.db_engine:
            try:
                async with get_session(self.db_engine) as session:
                    await session.execute(
                        update(BotConfig)
                        .where(BotConfig.account_id == self.account_id)
                        .values(boss_buy_blocklist=reg)
                    )
            except Exception as db_err:
                logger.warning(f"Не удалось сохранить boss_buy_blocklist в БД: {db_err}")
        await self._log_action(
            "boss_buy_circuit_breaker",
            "/api/boss/start-attack",
            400,
            False,
            {"boss_id": boss_id, "mode": mode_key, "reason": str(reason or "")[:240], "date_msk": reg["date_msk"]},
        )


    @staticmethod
    def _is_session_already_active_error(err_or_res: Any) -> bool:
        """Определяет ошибку гонки состояния о том, что бой уже активен."""
        if isinstance(err_or_res, dict):
            code = str(err_or_res.get("code") or "").strip().lower()
            msg = str(err_or_res.get("message") or err_or_res.get("error") or "").lower()
            return code == "session_already_active" or "session already active" in msg or "already active" in msg
        err_body = str(getattr(getattr(err_or_res, "response", None), "text", "") or "")
        combined = f"{err_or_res} {err_body}".lower()
        return "session already active" in combined or "already active" in combined

    @classmethod
    def _is_transient_or_race_reason(cls, reason: Any) -> bool:
        low = str(reason or "").lower()
        return any(
            tok in low
            for tok in (
                "session already active",
                "already active",
                "pending_reward",
                "reward not claimed",
                "429",
                "too many requests",
                "timeout",
                "timed out",
                "connectiondoesnotexist",
                "connection was closed",
                "internalclienterror",
                "cannot switch to state",
                "sqlalchemy",
                "dbapierror",
                "postgreserror",
                "interfaceerror",
                "connectionerror",
                "connecterror",
                "bad gateway",
                "service unavailable",
                "502",
                "503",
                "504",
            )
        )

    @classmethod
    def _is_transient_infra_error(cls, err: Any) -> bool:
        """Определяет транзиентные ошибки БД, сети и HTTP 429/5xx, которые не должны заносить босса в суточный блок-лист."""
        if err is None:
            return False
        if isinstance(err, (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError, httpx.HTTPError)):
            if isinstance(err, httpx.HTTPStatusError) and err.response is not None:
                return err.response.status_code == 429 or err.response.status_code >= 500
            return True
        try:
            from sqlalchemy.exc import SQLAlchemyError
            if isinstance(err, SQLAlchemyError):
                return True
        except Exception:
            pass
        for obj in (err, getattr(err, "orig", None)):
            if obj is None:
                continue
            cname = type(obj).__name__.lower()
            if any(k in cname for k in ("postgres", "asyncpg", "interfaceerror", "connectiondoesnotexist", "internalclient", "dbapi", "timeout")):
                return True
        return cls._is_transient_or_race_reason(str(err))

    @classmethod
    def _is_business_start_rejection(cls, err: Exception) -> bool:
        if isinstance(err, (asyncio.TimeoutError, httpx.TimeoutException, httpx.ConnectError)):
            return False
        if cls._is_session_already_active_error(err) or cls._is_pending_reward_error(err):
            return False
        if isinstance(err, httpx.HTTPStatusError) and err.response is not None:
            if err.response.status_code == 429 or err.response.status_code >= 500:
                return False
            err_body = str(getattr(err.response, "text", "") or "")
            if cls._is_transient_or_race_reason(f"{err} {err_body}"):
                return False
            return err.response.status_code in (400, 403, 404, 409, 422)
        msg = str(err).lower()
        if cls._is_transient_or_race_reason(msg):
            return False
        return any(tok in msg for tok in ("лимит", "limit", "недоступ", "unavail", "cooldown", "кулдаун", "заблок", "locked", "daily"))


    @staticmethod
    def _is_pending_reward_error(err_or_res: Any) -> bool:
        """Определяет ошибку незабранной награды (PENDING_REWARD / Reward not claimed)."""
        if isinstance(err_or_res, dict):
            code = str(err_or_res.get("code") or "").strip().upper()
            msg = str(err_or_res.get("message") or err_or_res.get("error") or "").lower()
            return code == "PENDING_REWARD" or "reward not claimed" in msg or "pending_reward" in msg
        err_body = str(getattr(getattr(err_or_res, "response", None), "text", "") or "")
        combined = f"{err_or_res} {err_body}".lower()
        return "pending_reward" in combined or "reward not claimed" in combined

    @classmethod
    def _is_transient_buy_error(cls, err: Exception) -> bool:
        return cls._is_transient_infra_error(err)

    def _read_fresh_hub_balance(self, currency: str, max_age_sec: float = 90.0) -> Optional[int]:
        """Читает актуальный баланс из LiveStateHub['profile'], если срез моложе max_age_sec."""
        try:
            from core.state_hub import state_hub as _global_hub
            hub = getattr(self, "state_hub", None) or _global_hub
            if hub is None or not hasattr(hub, "get_slice"):
                return None
            entry = hub.get_slice(self.account_id, "profile")
            if entry is None or not isinstance(getattr(entry, "data", None), dict):
                return None
            upd_dt = parse_iso_utc(getattr(entry, "updated_at", None))
            if upd_dt is None or (datetime.now(timezone.utc) - upd_dt).total_seconds() > max_age_sec:
                return None
            p_data = entry.data
            cur_map = p_data.get("currencies") or (p_data.get("player") or {}).get("currencies") or {}
            if isinstance(cur_map, dict) and currency in cur_map:
                return int(cur_map.get(currency) or 0)
        except Exception:
            return None
        return None

    async def _fetch_player_init_safe(self, force: bool = False) -> Optional[Dict[str, Any]]:
        if not self.player_api or not hasattr(self.player_api, "init_player"):
            return None
        try:
            if force:
                try:
                    return await self.player_api.init_player(force=True)
                except TypeError:
                    if hasattr(self.player_api, "invalidate_init_cache"):
                        self.player_api.invalidate_init_cache()
                    return await self.player_api.init_player()
            return await self.player_api.init_player()
        except Exception as e:
            logger.debug(f"Автодокуп ключей: ошибка чтения баланса через init_player(force={force}): {e}")
            return None

    async def _maybe_auto_buy_keys_for_boss(
        self,
        config: Any,
        b_meta: Dict[str, Any],
        bootstrap: Dict[str, Any],
        mode: str = "pacansky",
        user_limit: Optional[int] = None,
        cycle_bought_keys: Optional[Set[Tuple[int, str]]] = None,
        fresh_balance_state: Optional[Dict[str, bool]] = None,
    ) -> bool:
        """
        При включённом boss_auto_buy_keys докупает недостающие ключи для призыва босса
        строго ПОСЛЕ подтверждения доступности/лимита босса, по правилу All-or-Nothing и с учётом Circuit Breaker.
        """
        self._last_buy_skip_reason = ""

        def _fail(reason_str: str) -> bool:
            self._last_buy_skip_reason = reason_str
            return False

        if not bool(getattr(config, "boss_auto_buy_keys", False)):
            return _fail("auto_buy_disabled")

        target_boss_id = int(b_meta.get("id") or 0)
        cd_key = (int(self.account_id), target_boss_id)
        cd_until = _TEMP_BUY_COOLDOWN.get(cd_key, 0.0)
        now_mono = time.monotonic()
        if cd_until > now_mono:
            rem_s = max(1, int(round(cd_until - now_mono)))
            reason = f"temp_buy_cooldown (retry_in={rem_s}s)"
            logger.info(f"Автодокуп ключей отложен (босс ID={target_boss_id}, режим={mode}): {reason}")
            return _fail(reason)

        # Шаг 1: Железная проверка доступности и суточного лимита (fail-closed) ДО любых трат
        now_msk = datetime.now(MSK_TZ)
        blocked_reg = self._get_daily_buy_blocklist(config, now_msk)
        eligible, elig_reason = check_boss_attack_eligibility(
            b_meta,
            mode=mode,
            now_msk=now_msk,
            blocked_registry=blocked_reg,
            user_limit=user_limit,
        )
        if not eligible:
            if elig_reason == "daily_blocklist_circuit_breaker":
                b_entry = (blocked_reg.get("blocked") or {}).get(f"{target_boss_id}:{str(mode).lower()}", {})
                b_r = b_entry.get("reason") if isinstance(b_entry, dict) else ""
                elig_reason = f"daily_blocklist_circuit_breaker (reason={b_r or 'blocked'})"
            logger.info(f"Автодокуп ключей отклонён (босс ID={b_meta.get('id')}, режим={mode}): {elig_reason}")
            return _fail(elig_reason)

        mode_key = str(mode or "pacansky").strip().lower()
        modes_acc = b_meta.get("modesAccess") or {}
        mode_obj = modes_acc.get(mode_key) if isinstance(modes_acc, dict) else None
        req_keys_count = (
            int(mode_obj.get("requiredKeysCount"))
            if isinstance(mode_obj, dict) and mode_obj.get("requiredKeysCount") is not None
            else int(b_meta.get("requiredKeysCount") if b_meta.get("requiredKeysCount") is not None else 0)
        )
        spec = BossAPI.get_buyable_key_spec(target_boss_id)
        req_key_boss_id = b_meta.get("requiredKeyBossId") or (spec.get("keyBossId") if spec else None)
        if req_keys_count <= 0 or not req_key_boss_id or int(target_boss_id) in (2, 59):
            b_meta["missingKeysCount"] = 0
            b_meta["canAttack"] = True
            return False

        try:
            key_boss_id = int(req_key_boss_id)
        except (TypeError, ValueError):
            return _fail("missing_required_key_boss_id")
        p_stats = bootstrap.get("playerStats") if isinstance(bootstrap, dict) else None
        keys_map = (p_stats.get("keys") if isinstance(p_stats, dict) else None) or {}
        if isinstance(keys_map, dict) and (str(key_boss_id) in keys_map or key_boss_id in keys_map):
            owned_keys = int(keys_map.get(str(key_boss_id)) if str(key_boss_id) in keys_map else keys_map.get(key_boss_id) or 0)
            missing_keys = max(0, req_keys_count - owned_keys)
            b_meta["missingKeysCount"] = missing_keys
        else:
            owned_keys = int(b_meta.get("ownedKeysCount") or 0)
            missing_keys = int(b_meta.get("missingKeysCount") or 0)

        if missing_keys <= 0:
            b_meta["missingKeysCount"] = 0
            b_meta["canAttack"] = True
            return False

        if cycle_bought_keys is not None and (target_boss_id, mode_key) in cycle_bought_keys:
            reason = f"cycle_buy_dedup (boss_id={target_boss_id}, mode={mode_key})"
            logger.warning(f"Автодокуп ключей заблокирован: {reason}")
            return _fail(reason)

        if is_account_not_in_guild(self.account_id) and (
            is_brigade_boss_meta(b_meta, mode_key) or (target_boss_id, mode_key) in _GUILD_REQUIRED_BOSS_MODES
        ):
            return _fail("not_in_guild")

        selected_ids = self._parse_auto_buy_keys_ids(getattr(config, "boss_auto_buy_keys_ids", "[]"))
        if target_boss_id not in selected_ids:
            return _fail(
                f"boss_not_in_buy_whitelist (boss_id={target_boss_id}, key_boss_id={key_boss_id}, selected={sorted(selected_ids)})"
            )

        if not spec:
            return _fail(f"key_price_unknown (boss_id={target_boss_id})")

        currency = spec["currency"]
        price = int(spec["price"])
        total_cost = missing_keys * price
        min_reserve = max(
            0,
            int(
                getattr(
                    config,
                    "boss_auto_buy_min_rubles" if currency == "rubles" else "boss_auto_buy_min_paper",
                    0,
                )
                or 0
            ),
        )

        required_total = total_cost + min_reserve
        hub_balance = self._read_fresh_hub_balance(currency, max_age_sec=90.0)

        if_cd_key = (int(self.account_id), int(target_boss_id), str(currency))
        if_cd_entry = _INSUFFICIENT_FUNDS_COOLDOWN.get(if_cd_key)
        now_mono = time.monotonic()
        if if_cd_entry and float(if_cd_entry.get("until") or 0.0) > now_mono:
            prev_req = int(if_cd_entry.get("required") or 0)
            if required_total < prev_req or (hub_balance is not None and hub_balance >= required_total):
                _INSUFFICIENT_FUNDS_COOLDOWN.pop(if_cd_key, None)
            else:
                cached_have = hub_balance if hub_balance is not None else if_cd_entry.get("last_balance")
                return _fail(
                    f"insufficient_funds (currency={currency}, have={cached_have}, need={total_cost}, reserve={min_reserve}, cached=True)"
                )

        cur_balance: Optional[int] = hub_balance
        if cur_balance is None:
            init_data = await self._fetch_player_init_safe(force=False)
            if isinstance(init_data, dict):
                cur_map = init_data.get("currencies") or {}
                if currency in cur_map:
                    cur_balance = int(cur_map.get(currency) or 0)

        if cur_balance is None and isinstance(bootstrap, dict):
            boot_cur = bootstrap.get("currencies") or (bootstrap.get("player") or {}).get("currencies") or {}
            if currency in boot_cur:
                cur_balance = int(boot_cur.get(currency) or 0)

        # Если баланс отсутствует или не хватает по кэшу без свежего среза - делаем не более 1 init_player(force=True) за цикл
        needs_fresh = cur_balance is None or (hub_balance is None and (cur_balance < total_cost or (cur_balance - total_cost) < min_reserve))
        already_fresh = bool(fresh_balance_state and fresh_balance_state.get("checked"))
        if needs_fresh and not already_fresh and self.player_api and hasattr(self.player_api, "init_player"):
            if fresh_balance_state is not None:
                fresh_balance_state["checked"] = True
            fresh_init = await self._fetch_player_init_safe(force=True)
            if isinstance(fresh_init, dict):
                f_cur = fresh_init.get("currencies") or (fresh_init.get("player") or {}).get("currencies") or {}
                if currency in f_cur:
                    cur_balance = int(f_cur.get(currency) or 0)
                    if isinstance(bootstrap, dict):
                        bootstrap.setdefault("currencies", {})[currency] = cur_balance

        # All-or-Nothing: если баланса не хватает на ВСЕ недостающие ключи (или нарушается резерв) - покупаем 0
        if cur_balance is None or cur_balance < total_cost or (cur_balance - total_cost) < min_reserve:
            _INSUFFICIENT_FUNDS_COOLDOWN[if_cd_key] = {
                "until": time.monotonic() + INSUFFICIENT_FUNDS_COOLDOWN_SEC,
                "required": required_total,
                "last_balance": cur_balance,
            }
            reason = f"insufficient_funds (currency={currency}, have={cur_balance}, need={total_cost}, reserve={min_reserve})"
            logger.info(
                f"Автодокуп ключей (босс ID={target_boss_id} {spec['name']}): пропуск - {reason}"
            )
            return _fail(reason)
        _INSUFFICIENT_FUNDS_COOLDOWN.pop(if_cd_key, None)

        if cycle_bought_keys is not None:
            cycle_bought_keys.add((target_boss_id, mode_key))

        logger.info(
            f"Автодокуп ключей для босса ID={target_boss_id} ({spec['name']}): "
            f"покупаем {missing_keys} шт. ключа key_boss_id={key_boss_id} за {total_cost} {currency}"
        )

        bought = 0
        buy_err_reason = ""

        async def _try_claim_pending_reward_on_buy() -> bool:
            try:
                boot_now = await self.api.get_bootstrap(force=True)
                if isinstance(boot_now, dict):
                    claimed_cnt, _ = await self._claim_pending_rewards(
                        boot_now,
                        {"rewards_claimed": 0, "errors": []},
                        None,
                        [],
                        set(),
                    )
                    if claimed_cnt > 0:
                        logger.info(
                            "Забрана зависшая награда перед докупкой ключа для босса ID=%s (%s)",
                            target_boss_id,
                            spec["name"],
                        )
                        return True
            except Exception as claim_err:
                logger.debug("Ошибка авто-сбора зависшей награды при докупке ключа: %s", claim_err)
            return False

        for idx in range(missing_keys):
            if idx > 0 and getattr(self, "enable_jitter", True):
                await asyncio.sleep(random.uniform(0.9, 1.3))
            retried_reward_claim = False
            while True:
                try:
                    from core.runtime_registry import get_account_currency_lock
                    async with get_account_currency_lock(self.account_id):
                        res = await self.api.buy_key(target_boss_id)
                    if isinstance(res, dict) and res.get("success") is False:
                        buy_err_reason = str(res.get("message") or "success=false")
                        if "reward not claimed" in buy_err_reason.lower():
                            if not retried_reward_claim:
                                retried_reward_claim = True
                                if await _try_claim_pending_reward_on_buy():
                                    continue
                            logger.info(
                                "Автодокуп ключей (босс ID=%s %s): пропуск тика без блок-листа - не забрана награда (%s)",
                                target_boss_id,
                                spec["name"],
                                buy_err_reason,
                            )
                            buy_err_reason = "reward_not_claimed_retry_later"
                            break
                        if is_not_in_guild_error(buy_err_reason):
                            mark_account_not_in_guild(self.account_id)
                            _GUILD_REQUIRED_BOSS_MODES.add((target_boss_id, mode_key))
                            logger.info(
                                "Автодокуп ключей (босс ID=%s %s): аккаунт #%s не состоит в бригаде - кэшировано без блок-листа.",
                                target_boss_id,
                                spec["name"],
                                self.account_id,
                            )
                            buy_err_reason = "not_in_guild"
                            break
                        await self._log_action(
                            "buy_boss_key",
                            "/api/boss/buy-keys",
                            400,
                            False,
                            {"boss_id": target_boss_id, "key_boss_id": key_boss_id, "boss_name": spec["name"], "error": buy_err_reason},
                        )
                        await self._record_daily_buy_block(
                            config,
                            target_boss_id,
                            mode_key,
                            buy_err_reason,
                            now_msk=now_msk,
                            exc=None,
                        )
                        break
                    bought += 1
                    await self._log_action(
                        "buy_boss_key",
                        "/api/boss/buy-keys",
                        200,
                        True,
                        {
                            "boss_id": target_boss_id,
                            "key_boss_id": key_boss_id,
                            "boss_name": spec["name"],
                            "currency": currency,
                            "price": price,
                            "target_boss_id": target_boss_id,
                        },
                    )
                    break
                except Exception as err:
                    status_code = err.response.status_code if isinstance(err, httpx.HTTPStatusError) and err.response is not None else 400
                    err_body = ""
                    if isinstance(err, httpx.HTTPStatusError) and err.response is not None:
                        err_body = str(getattr(err.response, "text", "") or "")
                    err_combined = f"{err} {err_body}".lower()
                    if "reward not claimed" in err_combined:
                        if not retried_reward_claim:
                            retried_reward_claim = True
                            if await _try_claim_pending_reward_on_buy():
                                continue
                        logger.info(
                            "Автодокуп ключей (босс ID=%s %s): пропуск тика без блок-листа - не забрана награда (HTTP %s)",
                            target_boss_id,
                            spec["name"],
                            status_code,
                        )
                        buy_err_reason = "reward_not_claimed_retry_later"
                        break
                    if is_not_in_guild_error(err):
                        mark_account_not_in_guild(self.account_id)
                        _GUILD_REQUIRED_BOSS_MODES.add((target_boss_id, mode_key))
                        logger.info(
                            "Автодокуп ключей (босс ID=%s %s): аккаунт #%s не состоит в бригаде (HTTP %s) - кэшировано без блок-листа.",
                            target_boss_id,
                            spec["name"],
                            self.account_id,
                            status_code,
                        )
                        buy_err_reason = "not_in_guild"
                        break
                    await self._log_action(
                        "buy_boss_key",
                        "/api/boss/buy-keys",
                        status_code,
                        False,
                        {"boss_id": target_boss_id, "key_boss_id": key_boss_id, "boss_name": spec["name"], "error": str(err)},
                    )
                    from client.api.boss import AmbiguousPurchaseError
                    if isinstance(err, AmbiguousPurchaseError):
                        _TEMP_BUY_COOLDOWN[cd_key] = time.monotonic() + TEMP_BUY_COOLDOWN_SEC
                        logger.warning(
                            "Автодокуп ключей (босс ID=%s %s): неопределенный результат покупки (%s), сверяю ключи через сервер",
                            target_boss_id,
                            spec["name"],
                            err,
                        )
                        reconciled_applied = False
                        try:
                            if hasattr(self.api, "invalidate_bootstrap_cache"):
                                self.api.invalidate_bootstrap_cache()
                            bs_fresh = await self.api.get_bootstrap(force=True) if hasattr(self.api, "get_bootstrap") else None
                            if isinstance(bs_fresh, dict):
                                fresh_keys = (bs_fresh.get("playerStats") or {}).get("keys") or {}
                                after_k = int(fresh_keys.get(str(key_boss_id)) or fresh_keys.get(key_boss_id) or 0)
                                if after_k > owned_keys + bought:
                                    reconciled_applied = True
                                    bought += 1
                                    await self._log_action(
                                        "buy_boss_key",
                                        "/api/boss/buy-keys",
                                        200,
                                        True,
                                        {
                                            "boss_id": target_boss_id,
                                            "key_boss_id": key_boss_id,
                                            "boss_name": spec["name"],
                                            "currency": currency,
                                            "price": price,
                                            "status": "ambiguous_reconciled",
                                        },
                                    )
                        except Exception as rec_err:
                            logger.warning("Ошибка сверки ключей после ambiguous покупки (босс ID=%s): %s", target_boss_id, rec_err)
                        if not reconciled_applied:
                            buy_err_reason = "result_unknown"
                            logger.warning(
                                "Автодокуп ключей (босс ID=%s %s): исход покупки не подтвержден (result_unknown), прекращаю докупку",
                                target_boss_id,
                                spec["name"],
                            )
                            return False
                        break
                    if self._is_transient_buy_error(err):
                        _TEMP_BUY_COOLDOWN[cd_key] = time.monotonic() + TEMP_BUY_COOLDOWN_SEC
                        buy_err_reason = f"temp_buy_cooldown (retry_in={int(TEMP_BUY_COOLDOWN_SEC)}s, err={type(err).__name__})"
                    else:
                        from core.admin_snapshot import format_http_error_short
                        buy_err_reason = format_http_error_short(err)
                        await self._record_daily_buy_block(
                            config,
                            target_boss_id,
                            mode_key,
                            buy_err_reason,
                            now_msk=now_msk,
                            exc=None,
                        )
                    break
            if buy_err_reason:
                break

        if bought > 0:
            if self.player_api and hasattr(self.player_api, "invalidate_init_cache"):
                self.player_api.invalidate_init_cache()
            if isinstance(bootstrap, dict):
                ps = bootstrap.setdefault("playerStats", {})
                if isinstance(ps, dict):
                    km = ps.setdefault("keys", {})
                    if isinstance(km, dict):
                        km[str(key_boss_id)] = owned_keys + bought
                b_cur = bootstrap.setdefault("currencies", {})
                if isinstance(b_cur, dict) and cur_balance is not None:
                    b_cur[currency] = max(0, int(cur_balance) - bought * price)
            b_meta["missingKeysCount"] = max(0, missing_keys - bought)
            if b_meta["missingKeysCount"] == 0:
                b_meta["canAttack"] = True
                b_meta["attackBlockReason"] = None
                for m_obj in (b_meta.get("modesAccess") or {}).values():
                    if isinstance(m_obj, dict) and m_obj.get("available"):
                        m_obj["canAttack"] = True
                        m_obj["reason"] = None

        if bought != missing_keys and buy_err_reason:
            self._last_buy_skip_reason = buy_err_reason
        return bought == missing_keys


    @staticmethod
    def _build_boss_summon_signature(
        config: Any,
        active_preset: Optional[BossPreset],
        preset_steps: List[Dict[str, Any]],
        bootstrap: Optional[Dict[str, Any]] = None,
    ) -> str:
        is_summon = bool(getattr(config, "auto_boss_enabled", False) or getattr(config, "auto_boss_summon", False))
        auto_buy = bool(getattr(config, "boss_auto_buy_keys", False))
        raw_targets = getattr(config, "boss_targets", None) or []
        p_stats = (bootstrap.get("playerStats") or {}) if isinstance(bootstrap, dict) else {}
        dw_map = p_stats.get("dailyWins") if isinstance(p_stats.get("dailyWins"), dict) else {}
        norm = []
        for item in raw_targets:
            t = BossSummonMixin._normalize_boss_target(item)
            if t:
                dw = int(dw_map.get(str(t["bossId"])) or dw_map.get(t["bossId"]) or 0)
                norm.append((t["bossId"], t["mode"], int(t.get("limit") or 7), dw))
        preset_key = (
            f"{active_preset.id}:{active_preset.current_step_index}:{len(preset_steps)}"
            if active_preset is not None
            else "none"
        )
        return f"{int(is_summon)}:{int(auto_buy)}:{preset_key}:{norm}"

    async def _get_auto_combo_reserved_wins(self, today_msk: str) -> Dict[int, int]:
        """Возвращает словарь {boss_id: reserved_wins} для незакрытых квот Авто-комбо."""
        if not self.db_engine:
            return {}
        try:
            from client.api.combo import get_combo_supported_boss_ids
            from core.db.combo_repo import compute_boss_reserved_wins
            from core.feature_flags import is_feature_enabled_for_account_id

            if not await is_feature_enabled_for_account_id("auto_combo", self.account_id, engine=self.db_engine):
                return {}
            raw_res = await compute_boss_reserved_wins(self.db_engine, self.account_id, date_msk=today_msk)
            supported_ids = get_combo_supported_boss_ids()
            return {bid: cnt for bid, cnt in raw_res.items() if bid in supported_ids}
        except Exception as exc:
            logger.debug("Не удалось рассчитать бронь Авто-комбо: %s", exc)
            return {}

    async def _try_summon_auto_combo_boss(
        self,
        *,
        bootstrap: Dict[str, Any],
        config: Any,
        eval_by_id: Dict[int, Dict[str, Any]],
        active_preset: Optional[BossPreset],
        preset_steps: List[Dict[str, Any]],
        results: Dict[str, Any],
        today_msk: str,
        cycle_bought_keys: Set[Tuple[int, str]],
        fresh_balance_state: Dict[str, bool],
    ) -> Tuple[bool, Dict[str, Any], Optional[BossPreset]]:
        """Проверяет готовые задачи Авто-комбо и призывает босса при наличии разгадки, лимита и ресурсов."""
        if not self.db_engine:
            return False, bootstrap, active_preset
        try:
            from client.api.combo import (
                _extract_weapons_inventory,
                calculate_personal_combo_cost,
                get_combo_supported_boss_ids,
                resolve_auto_combo_battle_mode,
            )
            from core.db.combo_repo import (
                compute_combo_hash,
                get_auto_combo_settings,
                get_daily_combos,
                get_today_combo_counts,
                upsert_execution,
            )
            from core.feature_flags import is_feature_enabled_for_account_id

            if not await is_feature_enabled_for_account_id("auto_combo", self.account_id, engine=self.db_engine):
                return False, bootstrap, active_preset

            ac_cfg = await get_auto_combo_settings(self.db_engine, self.account_id)
            if not ac_cfg.get("enabled") or not ac_cfg.get("targets"):
                return False, bootstrap, active_preset
            supported_ids = get_combo_supported_boss_ids()

            counts_map = await get_today_combo_counts(self.db_engine, self.account_id, date_msk=today_msk)
            combos_list = await get_daily_combos(self.db_engine, day_msk=today_msk)
            combos_by_key = {(int(c["boss_id"]), str(c["combo_mode"]).lower()): c for c in combos_list}

            weapons_state: Dict[str, Any] = {}
            if hasattr(self.api, "get_weapons"):
                try:
                    weapons_state = await self.api.get_weapons()
                except Exception:
                    weapons_state = {}
            weapons_inv = _extract_weapons_inventory(weapons_state)
            raw_targets = getattr(config, "boss_targets", None) or []
            norm_targets = [t for t in (self._normalize_boss_target(x) for x in raw_targets) if t]

            for tgt in ac_cfg.get("targets") or []:
                bid = int(tgt.get("boss_id") or 0)
                if bid <= 0 or bid not in supported_ids:
                    continue
                b_meta = eval_by_id.get(bid, {})
                b_name = b_meta.get("title") or b_meta.get("name") or f"Босс #{bid}"
                quotas = tgt.get("quotas") or {}

                for cmode in ("avtoritetny", "blotnoy", "pacansky"):
                    q_val = max(0, int(quotas.get(cmode) or 0))
                    if q_val <= 0:
                        continue
                    done_val = max(0, int(counts_map.get((bid, cmode), 0)))
                    if done_val >= q_val:
                        continue

                    combo_row = combos_by_key.get((bid, cmode))
                    if not combo_row or not combo_row.get("is_solved") or combo_row.get("broken_at_step") is not None:
                        continue

                    battle_mode = resolve_auto_combo_battle_mode(
                        bid,
                        preset_steps=preset_steps,
                        preset_step_index=active_preset.current_step_index if active_preset else 0,
                        boss_targets=norm_targets,
                    )
                    b_mode_key = str(battle_mode).lower()
                    if is_account_not_in_guild(self.account_id) and (
                        is_brigade_boss_meta(b_meta, b_mode_key) or (bid, b_mode_key) in _GUILD_REQUIRED_BOSS_MODES
                    ):
                        continue

                    seq = combo_row.get("sequence") or []
                    personal_cost = calculate_personal_combo_cost(
                        seq,
                        {
                            "weapons": weapons_inv,
                            "melee_cooldowns": {},
                            "is_active_battle": False,
                        },
                    )
                    missing_w_rub = int(personal_cost.get("missing_weapons_rubles") or 0)
                    melee_reset_rub = int(personal_cost.get("melee_reset_rubles") or 0)
                    missing_keys_cnt = max(0, int(b_meta.get("missingKeysCount") or 0))
                    key_spec = self.api.get_buyable_key_spec(bid) if hasattr(self.api, "get_buyable_key_spec") else None
                    missing_key_rub = (
                        missing_keys_cnt * int(key_spec.get("price") or 0)
                        if (key_spec and str(key_spec.get("currency") or "") == "rubles")
                        else 0
                    )
                    total_upper_rub = missing_key_rub + missing_w_rub + melee_reset_rub
                    is_conflicted_combo = str(combo_row.get("verification_status") or "").lower() == "conflict"

                    if missing_w_rub > 0 and not ac_cfg.get("allow_auto_buy_weapons", True):
                        continue
                    max_rub = ac_cfg.get("max_rubles_per_combo")
                    if max_rub is not None and total_upper_rub > int(max_rub):
                        continue
                    if is_conflicted_combo and total_upper_rub > 0:
                        continue
                    if total_upper_rub > 0:
                        cur_rub = self._read_fresh_hub_balance("rubles", max_age_sec=90.0)
                        if cur_rub is None and isinstance(bootstrap, dict):
                            b_cur = bootstrap.get("currencies") or (bootstrap.get("player") or {}).get("currencies") or {}
                            if "rubles" in b_cur:
                                cur_rub = int(b_cur.get("rubles") or 0)
                        if cur_rub is None:
                            p_init = await self._fetch_player_init_safe(force=True)
                            if isinstance(p_init, dict):
                                p_cur = p_init.get("currencies") or (p_init.get("player") or {}).get("currencies") or {}
                                if "rubles" in p_cur:
                                    cur_rub = int(p_cur.get("rubles") or 0)
                        min_reserve = max(0, int(getattr(config, "boss_auto_buy_min_rubles", 0) or 0))
                        if cur_rub is None or (cur_rub - total_upper_rub) < min_reserve:
                            continue

                    now_msk = datetime.now(MSK_TZ)
                    eligible, _ = check_boss_attack_eligibility(
                        b_meta,
                        mode=battle_mode,
                        now_msk=now_msk,
                        blocked_registry=None,
                    )
                    if not eligible:
                        if missing_keys_cnt > 0 and ac_cfg.get("allow_auto_buy_keys"):
                            bought_ok = await self._maybe_auto_buy_keys_for_boss(
                                config,
                                b_meta,
                                bootstrap,
                                mode=battle_mode,
                                cycle_bought_keys=cycle_bought_keys,
                                fresh_balance_state=fresh_balance_state,
                            )
                            if not bought_ok:
                                continue
                        else:
                            continue

                    try:
                        summon_res = await self.api.start_battle(boss_id=bid, mode=battle_mode, combo_mode=cmode)
                    except Exception as s_err:
                        if self._is_session_already_active_error(s_err):
                            if hasattr(self.api, "_bootstrap_cache"):
                                self.api._bootstrap_cache = None
                                self.api._bootstrap_cache_ts = 0.0
                            refreshed = await self._fetch_bootstrap_ready()
                            return False, refreshed, active_preset
                        if is_not_in_guild_error(s_err):
                            mark_account_not_in_guild(self.account_id)
                            _GUILD_REQUIRED_BOSS_MODES.add((bid, b_mode_key))
                        continue

                    if isinstance(summon_res, dict) and summon_res.get("success") is False:
                        if self._is_session_already_active_error(summon_res):
                            if hasattr(self.api, "_bootstrap_cache"):
                                self.api._bootstrap_cache = None
                                self.api._bootstrap_cache_ts = 0.0
                            refreshed = await self._fetch_bootstrap_ready()
                            return False, refreshed, active_preset
                        continue

                    if hasattr(self.api, "_bootstrap_cache"):
                        self.api._bootstrap_cache = None
                        self.api._bootstrap_cache_ts = 0.0
                    refreshed = await self._fetch_bootstrap_ready()
                    sess_obj = (summon_res.get("session") or summon_res) if isinstance(summon_res, dict) else {}
                    _, ref_battle = self._extract_battle(refreshed)
                    sess_id = str(
                        (
                            sess_obj.get("sessionId")
                            or sess_obj.get("fightId")
                            or sess_obj.get("battleId")
                            or sess_obj.get("id")
                        )
                        if isinstance(sess_obj, dict)
                        else ""
                    ).strip() or str(
                        (
                            ref_battle.get("sessionId")
                            or ref_battle.get("fightId")
                            or ref_battle.get("battleId")
                            or ref_battle.get("id")
                        )
                        if isinstance(ref_battle, dict)
                        else ""
                    ).strip() or f"ac_{self.account_id}_{bid}_{int(time.time())}"
                    logger.info(
                        "[Аккаунт %s] [AUTO_COMBO] Перехват очереди и призыв босса: boss_id=%s (%s), battle_mode=%s, combo_mode=%s, quota=%s/%s, session=%s",
                        self.account_id,
                        bid,
                        b_name,
                        battle_mode,
                        cmode,
                        done_val,
                        q_val,
                        sess_id,
                    )

                    c_hash = combo_row.get("combo_hash") or compute_combo_hash(seq)
                    await upsert_execution(
                        self.db_engine,
                        account_id=self.account_id,
                        session_id=sess_id,
                        date_msk=today_msk,
                        boss_id=bid,
                        boss_mode=battle_mode,
                        combo_mode=cmode,
                        combo_hash=c_hash,
                        status="in_progress",
                        current_step=0,
                        applied_steps=[],
                    )
                    if active_preset and active_preset.current_step_index < len(preset_steps):
                        cur_step = preset_steps[active_preset.current_step_index]
                        if int(cur_step.get("bossId") or 0) == bid:
                            active_preset = await self._advance_preset_step(
                                active_preset.id,
                                preset_steps,
                                status_note=f"Шаг {active_preset.current_step_index + 1} выполнен (Авто-комбо {cmode})",
                            )

                    await self._save_active_boss_context(
                        boss_id=bid,
                        boss_key=b_meta.get("key") or b_meta.get("bossKey"),
                        boss_name=b_name,
                        mode=battle_mode,
                        session_id=sess_id,
                        started_at=datetime.now(timezone.utc).isoformat(),
                    )
                    results["summoned_bosses"].append({
                        "bossId": bid,
                        "bossName": b_name,
                        "mode": battle_mode,
                        "comboMode": cmode,
                        "source": "auto_combo",
                    })
                    self._daily_limit_cache = None
                    return True, refreshed, active_preset
        except Exception as exc:
            logger.debug("Ошибка _try_summon_auto_combo_boss: %s", exc)
        return False, bootstrap, active_preset

    async def _try_summon_next_boss(
        self,
        bootstrap: Dict[str, Any],
        config: Any,
        prisons_data: Optional[Any],
        active_preset: Optional[BossPreset],
        preset_steps: List[Dict[str, Any]],
        results: Dict[str, Any],
        is_conveyor_transition: bool = False,
        force_manual: bool = False,
    ) -> Tuple[bool, Dict[str, Any], Optional[BossPreset]]:
        """
        Пытается призвать следующего босса (сначала из active_preset, затем из config.boss_targets).
        Возвращает (summoned_ok, refreshed_bootstrap, updated_active_preset).
        """
        today_msk = datetime.now(MSK_TZ).strftime("%Y-%m-%d")
        cfg_sig = self._build_boss_summon_signature(config, active_preset, preset_steps, bootstrap=bootstrap)
        if not force_manual and getattr(self, "_daily_limit_cache", None) == (today_msk, cfg_sig):
            logger.debug(
                "BossWorker: все боссы очереди достигли суточного лимита (%s), пропуск get_boss_list.",
                today_msk,
            )
            return False, bootstrap, active_preset

        if prisons_data is None:
            prisons_data = await self._fetch_prisons_safe()
        eval_by_id = await self._fetch_evaluated_bosses(bootstrap, prisons_data)
        cycle_bought_keys: Set[Tuple[int, str]] = set()
        fresh_balance_state: Dict[str, bool] = {"checked": False}
        reserved_by_boss = await self._get_auto_combo_reserved_wins(today_msk)

        # Приоритет 0: Готовые задачи Авто-комбо (до обычной автоатаки и пресетов)
        ac_summoned, bootstrap, active_preset = await self._try_summon_auto_combo_boss(
            bootstrap=bootstrap,
            config=config,
            eval_by_id=eval_by_id,
            active_preset=active_preset,
            preset_steps=preset_steps,
            results=results,
            today_msk=today_msk,
            cycle_bought_keys=cycle_bought_keys,
            fresh_balance_state=fresh_balance_state,
        )
        if ac_summoned:
            return True, bootstrap, active_preset

        # Приоритет A: Активный пресет боссов
        if active_preset:
            if isinstance(bootstrap, dict) and (
                bootstrap.get("pendingClaim")
                or bootstrap.get("pending_reward")
                or bootstrap.get("hasReward")
            ):
                claimed_pre, _ = await self._claim_pending_rewards(
                    bootstrap, results, None, [], set()
                )
                if claimed_pre > 0:
                    bootstrap = await self._fetch_bootstrap_ready()
                    eval_by_id = await self._fetch_evaluated_bosses(bootstrap, prisons_data)

            while active_preset and active_preset.current_step_index < len(preset_steps):
                step = preset_steps[active_preset.current_step_index]
                b_id_int = step["bossId"]
                b_meta = eval_by_id.get(b_id_int, {})
                b_mode = step["mode"]
                b_mode_key = str(b_mode or "pacansky").strip().lower()

                if is_account_not_in_guild(self.account_id) and (
                    is_brigade_boss_meta(b_meta, b_mode_key) or (b_id_int, b_mode_key) in _GUILD_REQUIRED_BOSS_MODES
                ):
                    block_reason = "Для атаки этого босса нужно состоять в бригаде"
                    logger.info(
                        f"Пресет '{active_preset.name}': пропуск шага {active_preset.current_step_index + 1}/{len(preset_steps)} "
                        f"(Босс ID={b_id_int} {step['bossName']}, режим {b_mode}): {block_reason}"
                    )
                    active_preset = await self._advance_preset_step(
                        active_preset.id,
                        preset_steps,
                        status_note=f"Шаг {active_preset.current_step_index + 1} пропущен ({block_reason})",
                    )
                    continue

                mode_access = (b_meta.get("modesAccess") or {}).get(b_mode, {})
                now_msk = datetime.now(MSK_TZ)
                blocked_reg = self._get_daily_buy_blocklist(config, now_msk)
                reserved_cnt = int(reserved_by_boss.get(b_id_int, 0))
                srv_limit = int(b_meta.get("dailyLimit") or 7)
                preset_free_limit = max(0, srv_limit - reserved_cnt) if reserved_cnt > 0 else None
                eligible, elig_reason = check_boss_attack_eligibility(
                    b_meta,
                    mode=b_mode,
                    now_msk=now_msk,
                    blocked_registry=blocked_reg,
                    user_limit=preset_free_limit,
                )
                if not eligible and reserved_cnt > 0 and int(b_meta.get("dailyWins") or 0) >= max(0, srv_limit - reserved_cnt):
                    elig_reason = f"Бронь Авто-комбо ({reserved_cnt} побед)"

                if eligible and int(b_meta.get("missingKeysCount") or 0) > 0:
                    await self._maybe_auto_buy_keys_for_boss(
                        config,
                        b_meta,
                        bootstrap,
                        mode=b_mode,
                        cycle_bought_keys=cycle_bought_keys,
                        fresh_balance_state=fresh_balance_state,
                    )

                is_locked = b_meta.get("isLocked", False)
                can_attack_boss = b_meta.get("canAttack", True)
                can_attack_mode = mode_access.get("canAttack", can_attack_boss)

                block_reason = None
                if not eligible:
                    block_reason = elig_reason
                elif is_locked:
                    block_reason = b_meta.get("unlockReason") or "Босс заблокирован"
                elif not can_attack_mode or not can_attack_boss:
                    block_reason = mode_access.get("reason") or b_meta.get("attackBlockReason") or "Невозможно атаковать"

                if block_reason:
                    logger.info(
                        f"Пресет '{active_preset.name}': пропуск шага {active_preset.current_step_index + 1}/{len(preset_steps)} "
                        f"(Босс ID={b_id_int} {step['bossName']}, режим {b_mode}): {block_reason}"
                    )
                    await self._log_action(
                        "boss_preset_step_skip",
                        "/api/boss/start-attack",
                        200,
                        True,
                        {
                            "preset_id": active_preset.id,
                            "step_index": active_preset.current_step_index,
                            "boss_id": b_id_int,
                            "boss": step["bossName"],
                            "boss_name": step["bossName"],
                            "mode": b_mode,
                            "skipped": True,
                            "reason": block_reason,
                        },
                    )
                    active_preset = await self._advance_preset_step(
                        active_preset.id,
                        preset_steps,
                        status_note=f"Шаг {active_preset.current_step_index + 1} пропущен ({block_reason})",
                    )
                    continue

                inv_cd_map = getattr(self, "_invalid_boss_mode_cooldowns", None)
                if isinstance(inv_cd_map, dict):
                    inv_until = inv_cd_map.get((b_id_int, b_mode_key), 0.0)
                    if inv_until > time.monotonic():
                        skip_reasons.append("invalid_boss_mode_cooldown")
                        continue

                if is_conveyor_transition:
                    await self._transition_pause()

                preset_summoned = False
                preset_err: Optional[Exception] = None
                preset_reject_msg = ""
                for _attempt in range(2):
                    try:
                        step_combo_mode = step.get("combo_mode") or step.get("comboMode") or None
                        logger.info(f"Пресет '{active_preset.name}': призыв босса ID={b_id_int} {step['bossName']} (режим {b_mode}, комбо {step_combo_mode})...")
                        if step_combo_mode:
                            summon_res = await self.api.start_battle(boss_id=b_id_int, mode=b_mode, combo_mode=step_combo_mode)
                        else:
                            summon_res = await self.api.start_battle(boss_id=b_id_int, mode=b_mode)
                        if summon_res.get("success") is not False:
                            sess_obj = (summon_res.get("session") or summon_res) if isinstance(summon_res, dict) else {}
                            await self._save_active_boss_context(
                                boss_id=b_id_int,
                                boss_key=b_meta.get("key") or b_meta.get("bossKey"),
                                boss_name=step.get("bossName") or b_meta.get("name"),
                                mode=b_mode,
                                session_id=sess_obj.get("sessionId") or sess_obj.get("id") if isinstance(sess_obj, dict) else None,
                                started_at=datetime.now(timezone.utc).isoformat(),
                            )
                            results["summoned_bosses"].append({"bossId": b_id_int, "mode": b_mode, "source": "preset"})
                            await self._log_action(
                                "boss_preset_step_summon",
                                "/api/boss/start-attack",
                                200,
                                True,
                                {
                                    "preset_id": active_preset.id,
                                    "step_index": active_preset.current_step_index,
                                    "boss_id": b_id_int,
                                    "boss_name": step["bossName"],
                                    "mode": b_mode,
                                },
                            )
                            if self.db_engine:
                                async with get_session(self.db_engine) as db_sess:
                                    p_obj = await db_sess.get(BossPreset, active_preset.id)
                                    if p_obj:
                                        p_obj.last_status = f"Выполняется: шаг {p_obj.current_step_index + 1}/{len(preset_steps)} ({step['bossName']})"
                                        db_sess.add(p_obj)
                                        await db_sess.commit()
                            await self._publish_presets_slice()
                            self._daily_limit_cache = None
                            refreshed = await self._fetch_bootstrap_ready()
                            return True, refreshed, active_preset

                        if self._is_pending_reward_error(summon_res) and _attempt == 0:
                            boot_now = await self.api.get_bootstrap(force=True)
                            claimed_now = 0
                            if isinstance(boot_now, dict):
                                claimed_now, _ = await self._claim_pending_rewards(
                                    boot_now, results, None, [], set()
                                )
                            if claimed_now > 0:
                                logger.info(
                                    "Пресет '%s': собрана награда (PENDING_REWARD), повторный запуск шага (босс ID=%s).",
                                    active_preset.name if active_preset else "?",
                                    b_id_int,
                                )
                                continue
                        preset_reject_msg = str((summon_res or {}).get("message") or (summon_res or {}).get("error") or "preset_start_rejected")
                        break
                    except Exception as err:
                        if self._is_pending_reward_error(err) and _attempt == 0:
                            try:
                                boot_now = await self.api.get_bootstrap(force=True)
                                claimed_now = 0
                                if isinstance(boot_now, dict):
                                    claimed_now, _ = await self._claim_pending_rewards(
                                        boot_now, results, None, [], set()
                                    )
                                if claimed_now > 0:
                                    logger.info(
                                        "Пресет '%s': собрана награда (PENDING_REWARD), повторный запуск шага (босс ID=%s).",
                                        active_preset.name if active_preset else "?",
                                        b_id_int,
                                    )
                                    continue
                            except Exception as claim_exc:
                                logger.debug("Ошибка добора PENDING_REWARD в пресете: %s", claim_exc)
                        preset_err = err
                        break

                if not preset_summoned:
                    if preset_err is None:
                        if self._is_session_already_active_error(preset_reject_msg):
                            logger.info("Пресет '%s': бой уже активен (Session already active) - выход без блок-листа.", active_preset.name)
                            refreshed = await self._fetch_bootstrap_ready()
                            return False, refreshed, active_preset
                        if is_not_in_guild_error(preset_reject_msg):
                            mark_account_not_in_guild(self.account_id)
                            _GUILD_REQUIRED_BOSS_MODES.add((b_id_int, b_mode_key))
                        elif not self._is_pending_reward_error(preset_reject_msg) and not self._is_transient_or_race_reason(preset_reject_msg):
                            await self._record_daily_buy_block(
                                config,
                                b_id_int,
                                b_mode,
                                preset_reject_msg,
                            )
                        active_preset = await self._advance_preset_step(
                            active_preset.id,
                            preset_steps,
                            status_note=f"Шаг {active_preset.current_step_index + 1} пропущен ({preset_reject_msg})",
                        )
                        continue
                    err = preset_err
                    if self._is_session_already_active_error(err):
                        logger.info("Пресет '%s': бой уже активен (Session already active) - выход без блок-листа.", active_preset.name)
                        refreshed = await self._fetch_bootstrap_ready()
                        return False, refreshed, active_preset
                    if is_not_in_guild_error(err):
                        mark_account_not_in_guild(self.account_id)
                        _GUILD_REQUIRED_BOSS_MODES.add((b_id_int, b_mode_key))
                        logger.info(f"Пресет '{active_preset.name}': пропуск бригадного шага (ID={b_id_int}) без блок-листа.")
                    elif self._is_business_start_rejection(err) and not self._is_pending_reward_error(err):
                        logger.info(f"Пресет '{active_preset.name}': штатный пропуск шага (ID={b_id_int}): {err}")
                        from core.admin_snapshot import format_http_error_short
                        await self._record_daily_buy_block(config, b_id_int, b_mode, format_http_error_short(err))
                    else:
                        logger.warning(f"Ошибка призыва босса в пресете (ID={b_id_int}): {err}")
                    await self._log_action(
                        "boss_preset_step_skip",
                        "/api/boss/start-attack",
                        200 if self._is_business_start_rejection(err) else 400,
                        True,
                        {
                            "preset_id": active_preset.id,
                            "step_index": active_preset.current_step_index,
                            "boss_id": b_id_int,
                            "boss": step["bossName"],
                            "boss_name": step["bossName"],
                            "mode": b_mode,
                            "skipped": True,
                            "reason": str(err),
                        },
                    )
                    active_preset = await self._advance_preset_step(
                        active_preset.id,
                        preset_steps,
                        status_note=f"Ошибка шага {active_preset.current_step_index + 1}: {err}",
                    )
                    continue

            return False, bootstrap, active_preset

        # Приоритет B: Очередь config.boss_targets при включенном авто-призыве
        # Всегда перечитываем актуальный конфиг из БД перед выбором и стартом новой атаки
        for _recheck in range(3):
            fresh_cfg = await self._load_fresh_boss_config()
            if fresh_cfg is not None:
                config = fresh_cfg

            is_summon_enabled = bool(getattr(config, "auto_boss_enabled", False) or getattr(config, "auto_boss_summon", False))
            raw_targets = getattr(config, "boss_targets", None) or []
            if not is_summon_enabled or not raw_targets:
                break

            normalized_targets: List[Dict[str, Any]] = []
            for raw_item in raw_targets:
                t = self._normalize_boss_target(raw_item)
                if t:
                    normalized_targets.append(t)

            if not normalized_targets:
                break

            # Строго поэтапный порядок ротации [0, 1, ..., N-1] без round-robin перепрыгиваний
            ordered_indices = list(range(len(normalized_targets)))

            restart_selection = False
            skip_reasons: List[str] = []
            for q_idx in ordered_indices:
                target = normalized_targets[q_idx]
                b_id_int = target["bossId"]
                b_mode = target["mode"]
                b_limit = int(target.get("limit") or 7)
                b_meta = eval_by_id.get(b_id_int, {})
                b_name = target.get("name") or b_meta.get("title") or b_meta.get("name") or f"Босс #{b_id_int}"
                daily_wins = int(b_meta.get("dailyWins") or 0)

                # Шаг А: строгая fail-closed проверка доступности и суточного лимита.
                # Если ключи уже есть (missingKeysCount == 0), суточный блок-лист докупки ключей
                # не должен блокировать атаку по очереди #1 -> #N.
                now_msk = datetime.now(MSK_TZ)
                blocked_reg = self._get_daily_buy_blocklist(config, now_msk)

                # Актуализируем нехватку ключей по свежему bootstrap/modesAccess до проверки
                modes_acc_map = b_meta.get("modesAccess") or {}
                m_obj = modes_acc_map.get(b_mode) if isinstance(modes_acc_map, dict) else None
                req_keys_cnt = (
                    int(m_obj.get("requiredKeysCount"))
                    if isinstance(m_obj, dict) and m_obj.get("requiredKeysCount") is not None
                    else int(b_meta.get("requiredKeysCount") or 0)
                )
                buy_spec = BossAPI.get_buyable_key_spec(b_id_int)
                req_key_bid = b_meta.get("requiredKeyBossId") or (buy_spec.get("keyBossId") if buy_spec else None)
                p_stats_map = (bootstrap.get("playerStats") or {}) if isinstance(bootstrap, dict) else {}
                keys_map_cur = p_stats_map.get("keys") if isinstance(p_stats_map, dict) else None
                owned_keys_cur = int(b_meta.get("ownedKeysCount") or b_meta.get("availableKeys") or 0)
                if (req_keys_cnt <= 0 and int(b_meta.get("missingKeysCount") or 0) <= 0) or not req_key_bid or int(b_id_int) in (2, 59):
                    missing_keys_cur = 0
                    b_meta["ownedKeysCount"] = 0
                    b_meta["missingKeysCount"] = 0
                    if int(b_meta.get("dailyWins") or 0) < int(b_meta.get("dailyLimit") or 7):
                        b_meta["canAttack"] = True
                        b_meta["attackBlockReason"] = None
                        if isinstance(m_obj, dict) and m_obj.get("available", True):
                            m_obj["canAttack"] = True
                            m_obj["reason"] = None
                elif req_key_bid and isinstance(keys_map_cur, dict):
                    if str(req_key_bid) in keys_map_cur or int(req_key_bid) in keys_map_cur:
                        owned_keys_cur = int(
                            keys_map_cur.get(str(req_key_bid))
                            if str(req_key_bid) in keys_map_cur
                            else keys_map_cur.get(int(req_key_bid)) or 0
                        )
                    else:
                        owned_keys_cur = 0
                    missing_keys_cur = max(0, req_keys_cnt - owned_keys_cur)
                    b_meta["ownedKeysCount"] = owned_keys_cur
                    b_meta["missingKeysCount"] = missing_keys_cur
                    if missing_keys_cur == 0:
                        b_meta["canAttack"] = True
                        b_meta["attackBlockReason"] = None
                        if isinstance(m_obj, dict) and m_obj.get("available", True):
                            m_obj["canAttack"] = True
                            m_obj["reason"] = None
                else:
                    missing_keys_cur = int(b_meta.get("missingKeysCount") or max(0, req_keys_cnt - owned_keys_cur))
                    b_meta["missingKeysCount"] = missing_keys_cur

                reserved_cnt = int(reserved_by_boss.get(b_id_int, 0))
                srv_limit = int(b_meta.get("dailyLimit") or b_limit or 7)
                effective_limit = min(b_limit, max(0, srv_limit - reserved_cnt)) if reserved_cnt > 0 else b_limit
                if reserved_cnt > 0 and daily_wins >= effective_limit:
                    logger.info(
                        f"Пропуск босса #{q_idx + 1} ID={b_id_int} ({b_name}, побед={daily_wins}/{srv_limit}): "
                        f"оставшиеся победы забронированы под Авто-комбо (бронь={reserved_cnt})."
                    )
                    skip_reasons.append("reserved_for_auto_combo")
                    continue

                eligible, elig_reason = check_boss_attack_eligibility(
                    b_meta,
                    mode=b_mode,
                    now_msk=now_msk,
                    blocked_registry=None,
                    user_limit=effective_limit,
                )
                if not eligible:
                    logger.info(
                        f"Пропуск босса #{q_idx + 1} ID={b_id_int} ({b_name}, режим={b_mode}, "
                        f"побед={daily_wins}/{b_limit}, ключи={owned_keys_cur}/{req_keys_cnt}): {elig_reason}."
                    )
                    skip_reasons.append(str(elig_reason or "ineligible"))
                    continue

                # Контрольная сверка перед покупкой ключей и отправкой запроса старта боя
                latest_cfg = await self._load_fresh_boss_config()
                if latest_cfg is not None:
                    latest_summon = bool(
                        getattr(latest_cfg, "auto_boss_enabled", False)
                        or getattr(latest_cfg, "auto_boss_summon", False)
                    )
                    if not latest_summon:
                        logger.info("Авто-призыв боссов был отключен до старта боя — отмена призыва.")
                        return False, bootstrap, active_preset
                    latest_targets = [
                        t for t in (self._normalize_boss_target(x) for x in (getattr(latest_cfg, "boss_targets", None) or [])) if t
                    ]
                    if latest_targets != normalized_targets:
                        logger.info("Конфигурация очереди боссов обновилась перед стартом боя — пересчет цели.")
                        config = latest_cfg
                        restart_selection = True
                        break

                b_mode_key = str(b_mode or "pacansky").strip().lower()
                if is_account_not_in_guild(self.account_id) and (
                    is_brigade_boss_meta(b_meta, b_mode_key) or (b_id_int, b_mode_key) in _GUILD_REQUIRED_BOSS_MODES
                ):
                    logger.debug(
                        "Пропуск бригадного босса #%s ID=%s (%s): аккаунт #%s не состоит в бригаде (кэш).",
                        q_idx + 1,
                        b_id_int,
                        b_name,
                        self.account_id,
                    )
                    skip_reasons.append("not_in_guild")
                    continue

                # Шаг Б/В: Just-in-Time докупка ключей строго перед атакой подтверждённого доступного босса
                bought_in_step = False
                if int(b_meta.get("missingKeysCount") or 0) > 0:
                    bought_ok = await self._maybe_auto_buy_keys_for_boss(
                        config,
                        b_meta,
                        bootstrap,
                        mode=b_mode,
                        user_limit=b_limit,
                        cycle_bought_keys=cycle_bought_keys,
                        fresh_balance_state=fresh_balance_state,
                    )
                    if not bought_ok:
                        skip_detail = getattr(self, "_last_buy_skip_reason", "") or "unknown_skip_reason"
                        logger.info(
                            f"Пропуск босса #{q_idx + 1} ID={b_id_int} ({b_name}, режим={b_mode}, "
                            f"побед={daily_wins}/{b_limit}, не хватает ключей={b_meta.get('missingKeysCount')}): "
                            f"{skip_detail}."
                        )
                        skip_reasons.append(str(skip_detail))
                        continue
                    bought_in_step = True

                mode_access = (b_meta.get("modesAccess") or {}).get(b_mode, {})
                if not b_meta.get("canAttack", True) or (mode_access and not mode_access.get("canAttack", True)):
                    reason = mode_access.get("reason") or b_meta.get("attackBlockReason") or "Недоступен для атаки"
                    logger.info(
                        f"Пропуск босса #{q_idx + 1} ID={b_id_int} ({b_name}, режим={b_mode}, "
                        f"побед={daily_wins}/{b_limit}): {reason}."
                    )
                    skip_reasons.append(str(reason))
                    continue

                inv_cd_map = getattr(self, "_invalid_boss_mode_cooldowns", None)
                if isinstance(inv_cd_map, dict):
                    inv_until = inv_cd_map.get((b_id_int, b_mode_key), 0.0)
                    if inv_until > time.monotonic():
                        skip_reasons.append("invalid_boss_mode_cooldown")
                        continue

                if is_conveyor_transition:
                    await self._transition_pause()

                try:
                    logger.info(
                        f"Авто-призыв босса: boss_id={b_id_int}, boss_name={b_name}, "
                        f"mode={b_mode}, queue_position={q_idx + 1}/{len(normalized_targets)}, "
                        f"daily_wins={daily_wins}/{b_limit}"
                    )
                    target_combo_mode = target.get("combo_mode") or target.get("comboMode") or None
                    if target_combo_mode:
                        summon_res = await self.api.start_battle(boss_id=b_id_int, mode=b_mode, combo_mode=target_combo_mode)
                    else:
                        summon_res = await self.api.start_battle(boss_id=b_id_int, mode=b_mode)
                    if summon_res.get("success") is not False:
                        sess_obj = (summon_res.get("session") or summon_res) if isinstance(summon_res, dict) else {}
                        await self._save_active_boss_context(
                            boss_id=b_id_int,
                            boss_key=b_meta.get("key") or b_meta.get("bossKey"),
                            boss_name=b_name,
                            mode=b_mode,
                            session_id=sess_obj.get("sessionId") or sess_obj.get("id") if isinstance(sess_obj, dict) else None,
                            started_at=datetime.now(timezone.utc).isoformat(),
                        )
                        results["summoned_bosses"].append({
                            "bossId": b_id_int,
                            "bossName": b_name,
                            "mode": b_mode,
                            "queuePosition": q_idx + 1,
                            "dailyWins": daily_wins,
                            "dailyLimit": b_limit,
                            "source": "auto_queue",
                        })
                        await self._log_action(
                            "boss_auto_summon",
                            "/api/boss/start-attack",
                            200,
                            True,
                            {
                                "boss_id": b_id_int,
                                "boss_name": b_name,
                                "mode": b_mode,
                                "queue_position": q_idx + 1,
                                "daily_wins": daily_wins,
                                "daily_limit": b_limit,
                            },
                        )
                        try:
                            from core.state_hub import state_hub as _global_hub
                            hub = self.state_hub or _global_hub
                            if hub is not None and hasattr(hub, "update_slice"):
                                boss_entry = hub.get_slice(self.account_id, "boss") if hasattr(hub, "get_slice") else None
                                patched_boss = dict(boss_entry.data) if (boss_entry is not None and isinstance(boss_entry.data, dict)) else {"success": True}
                                new_sess = dict(sess_obj) if isinstance(sess_obj, dict) else {}
                                new_sess.setdefault("bossId", b_id_int)
                                new_sess.setdefault("bossName", b_name)
                                new_sess.setdefault("title", b_name)
                                new_sess.setdefault("mode", b_mode)
                                if new_sess.get("currentHp") is None:
                                    fallback_hp = resolve_catalog_boss_max_hp(b_id_int, b_name, b_mode) or b_meta.get("hp") or b_meta.get("maxHp")
                                    if fallback_hp:
                                        new_sess["currentHp"] = int(fallback_hp)
                                        new_sess.setdefault("maxHp", int(fallback_hp))
                                patched_boss["session"] = new_sess
                                patched_boss["hasReward"] = False
                                hub.update_slice(self.account_id, "boss", patched_boss)
                            if hub is not None and hasattr(hub, "notify_mutation"):
                                hub.notify_mutation(self.account_id, "boss_summoned", reason="boss_summoned")
                            elif self.state_hub and hasattr(self.state_hub, "emit_change"):
                                self.state_hub.emit_change(self.account_id, ["boss"], reason="boss_summoned")
                        except Exception as sync_err:
                            logger.debug("Ошибка мгновенной синхронизации призыва босса: %s", sync_err)
                        next_cursor = q_idx
                        self._boss_queue_cursor = next_cursor
                        try:
                            setattr(config, "boss_queue_cursor", next_cursor)
                        except Exception:
                            pass
                        if self.db_engine is not None:
                            try:
                                async with get_session(self.db_engine) as db_sess:
                                    await db_sess.execute(
                                        update(BotConfig)
                                        .where(BotConfig.account_id == self.account_id)
                                        .values(boss_queue_cursor=next_cursor)
                                    )
                                    await db_sess.commit()
                            except Exception as cur_err:
                                logger.debug("Не удалось сохранить boss_queue_cursor: %s", cur_err)
                        self._daily_limit_cache = None
                        refreshed = await self._fetch_bootstrap_ready()
                        return True, refreshed, active_preset
                    err_msg_s = str((summon_res or {}).get("message") or (summon_res or {}).get("error") or "start_battle_rejected")
                    if self._is_session_already_active_error(summon_res) or self._is_session_already_active_error(err_msg_s):
                        logger.info(
                            "Авто-призыв босса ID=%s (%s): бой уже активен (Session already active) - выход без блок-листа.",
                            b_id_int,
                            b_name,
                        )
                        refreshed = await self._fetch_bootstrap_ready()
                        return False, refreshed, active_preset
                    if is_not_in_guild_error(err_msg_s):
                        mark_account_not_in_guild(self.account_id)
                        _GUILD_REQUIRED_BOSS_MODES.add((b_id_int, b_mode_key))
                        logger.info(
                            "Босс ID=%s (%s) требует бригаду - аккаунт #%s кэширован (not_in_guild) без блок-листа.",
                            b_id_int,
                            b_name,
                            self.account_id,
                        )
                        skip_reasons.append("not_in_guild")
                        continue
                    if "reward not claimed" in err_msg_s.lower():
                        logger.info("Призыв босса %s отложен (Reward not claimed) - пропуск без блок-листа.", b_id_int)
                        try:
                            boot_now = await self.api.get_bootstrap(force=True)
                            if isinstance(boot_now, dict):
                                await self._claim_pending_rewards(boot_now, {"rewards_claimed": 0, "errors": []}, None, [], set())
                        except Exception:
                            pass
                        continue
                    if "invalid boss or mode" in err_msg_s.lower():
                        inv_cd = getattr(self, "_invalid_boss_mode_cooldowns", None)
                        if inv_cd is None:
                            inv_cd = {}
                            self._invalid_boss_mode_cooldowns = inv_cd
                        inv_cd[(b_id_int, b_mode_key)] = time.monotonic() + 3600.0
                        logger.warning(
                            "[Аккаунт %s] Босс ID=%s (%s, mode=%s) отклонен как 'Invalid boss or mode' - кулдаун 60 мин.",
                            self.account_id,
                            b_id_int,
                            b_name,
                            b_mode,
                        )
                        skip_reasons.append("invalid_boss_or_mode")
                        continue
                    await self._record_daily_buy_block(
                        config,
                        b_id_int,
                        b_mode,
                        err_msg_s,
                    )
                except Exception as err:
                    err_body_s = str(getattr(getattr(err, "response", None), "text", "") or "")
                    if "invalid boss or mode" in f"{err} {err_body_s}".lower():
                        inv_cd = getattr(self, "_invalid_boss_mode_cooldowns", None)
                        if inv_cd is None:
                            inv_cd = {}
                            self._invalid_boss_mode_cooldowns = inv_cd
                        inv_cd[(b_id_int, b_mode_key)] = time.monotonic() + 3600.0
                        logger.warning(
                            "[Аккаунт %s] Босс ID=%s (%s, mode=%s) отклонен сервером (Invalid boss or mode) - кулдаун 60 мин.",
                            self.account_id,
                            b_id_int,
                            b_name,
                            b_mode,
                        )
                        skip_reasons.append("invalid_boss_or_mode")
                        continue
                    if self._is_session_already_active_error(err):
                        logger.info(
                            "Авто-призыв босса ID=%s (%s): бой уже активен (Session already active) - выход без блок-листа.",
                            b_id_int,
                            b_name,
                        )
                        refreshed = await self._fetch_bootstrap_ready()
                        return False, refreshed, active_preset
                    if is_not_in_guild_error(err):
                        mark_account_not_in_guild(self.account_id)
                        _GUILD_REQUIRED_BOSS_MODES.add((b_id_int, b_mode_key))
                        logger.info(
                            "Босс ID=%s (%s) требует бригаду - аккаунт #%s кэширован (not_in_guild) без блок-листа.",
                            b_id_int,
                            b_name,
                            self.account_id,
                        )
                        skip_reasons.append("not_in_guild")
                        continue
                    if "reward not claimed" in f"{err} {err_body_s}".lower():
                        logger.info("Призыв босса %s отложен (Reward not claimed) - пропуск без блок-листа.", b_id_int)
                        try:
                            boot_now = await self.api.get_bootstrap(force=True)
                            if isinstance(boot_now, dict):
                                await self._claim_pending_rewards(boot_now, {"rewards_claimed": 0, "errors": []}, None, [], set())
                        except Exception:
                            pass
                        continue
                    logger.warning(f"Не удалось призвать босса {b_id_int}, пробуем следующего: {err}")
                    if bought_in_step or self._is_business_start_rejection(err):
                        from core.admin_snapshot import format_http_error_short
                        await self._record_daily_buy_block(config, b_id_int, b_mode, format_http_error_short(err))
                    continue

            if not restart_selection:
                if (
                    len(skip_reasons) == len(normalized_targets)
                    and len(skip_reasons) > 0
                    and all(r == "daily_limit_reached" for r in skip_reasons)
                ):
                    final_sig = self._build_boss_summon_signature(config, active_preset, preset_steps, bootstrap=bootstrap)
                    self._daily_limit_cache = (today_msk, final_sig)
                    logger.info(
                        "BossWorker: все боссы очереди (%s шт.) достигли суточного лимита (%s) - пропуск get_boss_list до 00:00 МСК.",
                        len(normalized_targets),
                        today_msk,
                    )
                else:
                    self._daily_limit_cache = None
                break

        return False, bootstrap, active_preset

