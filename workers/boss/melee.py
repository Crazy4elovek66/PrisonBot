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

logger = logging.getLogger("workers.boss_worker")


MELEE_CONFIG = {
    "punchChest": {
        "last_time_key": "lastPunchChestTime",
        "cooldown_key": "punchChestCooldownSec",
        "default_cooldown": 28800,
    },
    "kickBalls": {
        "last_time_key": "lastKickBallsTime",
        "cooldown_key": "kickBallsCooldownSec",
        "default_cooldown": 28800,
    },
    "pokeEyes": {
        "last_time_key": "lastPokeEyesTime",
        "cooldown_key": "pokeEyesCooldownSec",
        "default_cooldown": 28800,
    },
    "kneeEar": {
        "last_time_key": "lastKneeEarTime",
        "cooldown_key": "kneeEarCooldownSec",
        "default_cooldown": 28800,
    },
}

_MELEE_CANONICAL_BY_LOWER: Dict[str, str] = {k.lower(): k for k in MELEE_CONFIG}

# Per-account & per-session кэш серверного КД рукопашки: (account_id, session_key, weapon_key.lower()) -> ready_at_utc_ts
_MELEE_COOLDOWN_BY_ACCOUNT: Dict[Tuple[int, str, str], float] = {}


def normalize_melee_weapon_key(weapon: Optional[str]) -> str:
    """Приводит имя рукопашного удара к каноническому виду из MELEE_CONFIG (case-insensitive)."""
    raw = str(weapon or "").strip()
    if not raw:
        return ""
    return _MELEE_CANONICAL_BY_LOWER.get(raw.lower(), raw)


def _extract_melee_cooldown_target(msg: Optional[str]) -> Optional[str]:
    """Извлекает имя удара (в нижнем регистре) из ответа 'Перезарядка kneeear (осталось: ...)'."""
    import re
    m = re.search(r"перезарядка\s+([a-zA-Z0-9_]+)", str(msg or ""), flags=re.IGNORECASE)
    return m.group(1).strip().lower() if m else None


def _parse_melee_cooldown_from_message(msg: Optional[str]) -> float:
    """Парсит остаток КД вида 'Перезарядка kneeear (осталось: 06:59:44)' в секунды."""
    import re
    text = str(msg or "")
    m_hms = re.search(r"(\d{1,3}):(\d{2}):(\d{2})", text)
    if m_hms:
        h, m, s = int(m_hms.group(1)), int(m_hms.group(2)), int(m_hms.group(3))
        return float(h * 3600 + m * 60 + s)
    m_ms = re.search(r"осталось\s*[:\-]?\s*(\d{1,3}):(\d{2})", text, flags=re.IGNORECASE)
    if m_ms:
        m, s = int(m_ms.group(1)), int(m_ms.group(2))
        return float(m * 60 + s)
    return 0.0


def _extract_fight_session_key(session_data: Optional[Dict[str, Any]]) -> Optional[str]:
    """Возвращает детерминированный ключ активной боевой сессии (sessionId или составной ключ)."""
    if not isinstance(session_data, dict) or not session_data:
        return None
    for id_key in ("sessionId", "fightId", "battleId", "id"):
        raw_id = session_data.get(id_key)
        if raw_id is not None and str(raw_id).strip():
            return f"sid:{str(raw_id).strip()}"

    boss_id = session_data.get("bossId") or session_data.get("boss_id") or session_data.get("bossKey") or session_data.get("key")
    mode = str(session_data.get("mode") or "").strip().lower()
    start_dt = parse_iso_utc(session_data.get("startedAt") or session_data.get("createdAt") or session_data.get("startTime"))
    end_dt = parse_iso_utc(session_data.get("endTime") or session_data.get("expiresAt") or session_data.get("endsAt"))
    ts_part = ""
    if start_dt is not None:
        ts_part = f"s{int(start_dt.timestamp())}"
    elif end_dt is not None:
        ts_part = f"e{int(end_dt.timestamp())}"
    if boss_id is None and not ts_part:
        return None
    return f"boss:{boss_id}:{mode}:{ts_part}"


def _extract_fight_started_at(
    session_data: Optional[Dict[str, Any]],
    now_utc: Optional[datetime] = None,
) -> Optional[datetime]:
    """Извлекает UTC-время старта текущего боя (startedAt/createdAt или endTime - duration)."""
    if not isinstance(session_data, dict) or not session_data:
        return None
    for key in ("startedAt", "createdAt", "startTime"):
        dt = parse_iso_utc(session_data.get(key))
        if dt is not None:
            return dt

    end_dt = parse_iso_utc(session_data.get("endTime") or session_data.get("expiresAt") or session_data.get("endsAt"))
    if end_dt is not None:
        raw_dur = (
            session_data.get("durationSeconds")
            or session_data.get("fightDurationSeconds")
            or session_data.get("duration")
        )
        if raw_dur is None:
            return None
        try:
            dur_sec = float(raw_dur)
        except (TypeError, ValueError):
            return None
        if dur_sec <= 0:
            return None
        candidate_start = end_dt - timedelta(seconds=dur_sec)
        ref_now = now_utc or datetime.now(timezone.utc)
        if candidate_start > ref_now + timedelta(seconds=5):
            return None
        return candidate_start
    return None


def compute_melee_weapon_cooldowns(
    weapons_data: Optional[Dict[str, Any]],
    fight_started_at: Optional[datetime],
    now_utc: Optional[datetime] = None,
    weapon_stats_effective: Optional[Dict[str, Any]] = None,
    available_weapons: Optional[List[str]] = None,
) -> Dict[str, float]:
    """
    Вычисляет остаток КД (в секундах) для каждого рукопашного удара строго в рамках текущего боя.
    Если lastTime отсутствует или относится к прошлому бою (lastTime < fight_started_at - 5s) -> 0.0 (готов).
    """
    now_ref = now_utc or datetime.now(timezone.utc)
    w_data = weapons_data if isinstance(weapons_data, dict) else {}
    w_stats = weapon_stats_effective if isinstance(weapon_stats_effective, dict) else {}
    targets = available_weapons if available_weapons is not None else list(MELEE_CONFIG.keys())
    cooldowns: Dict[str, float] = {}
    w_data_lower = {str(k).lower(): v for k, v in w_data.items()}
    w_stats_lower = {str(k).lower(): v for k, v in w_stats.items()}

    for w in targets:
        cfg = MELEE_CONFIG.get(w)
        if not cfg:
            continue
        raw_entry = w_data.get(w)
        if not isinstance(raw_entry, dict):
            raw_entry = w_data_lower.get(w.lower())
        w_entry = raw_entry if isinstance(raw_entry, dict) else {}
        if w_entry:
            if w_entry.get("ready") is True or w_entry.get("isReady") is True:
                cooldowns[w] = 0.0
                continue
            rem_explicit = w_entry.get("cooldownRemaining") if w_entry.get("cooldownRemaining") is not None else w_entry.get("remainingSeconds")
            if rem_explicit is not None:
                try:
                    cooldowns[w] = max(0.0, float(rem_explicit))
                    continue
                except (TypeError, ValueError):
                    pass

        cd_key_low = cfg["cooldown_key"].lower()
        cd_raw = (
            w_stats.get(cfg["cooldown_key"])
            or w_stats_lower.get(cd_key_low)
            or w_data.get(cfg["cooldown_key"])
            or w_data_lower.get(cd_key_low)
            or cfg["default_cooldown"]
        )
        try:
            cooldown_sec = float(cd_raw)
        except (TypeError, ValueError):
            cooldown_sec = float(cfg["default_cooldown"])
        if cooldown_sec <= 0:
            cooldown_sec = float(cfg["default_cooldown"])

        last_key_low = cfg["last_time_key"].lower()
        last_raw = w_data.get(cfg["last_time_key"]) or w_data_lower.get(last_key_low) or w_entry.get("lastTime")
        last_dt = parse_iso_utc(last_raw)
        if last_dt is None:
            cooldowns[w] = 0.0
            continue
        if (
            fight_started_at is not None
            and fight_started_at <= (now_ref + timedelta(seconds=5))
            and last_dt < (fight_started_at - timedelta(seconds=180))
            and (now_ref - last_dt).total_seconds() >= 180.0
        ):
            cooldowns[w] = 0.0
            continue

        cooldowns[w] = max(0.0, (last_dt + timedelta(seconds=cooldown_sec) - now_ref).total_seconds())

    return cooldowns



def clear_melee_cooldowns_for_account(account_id: int, new_session_key: Optional[str] = None) -> int:
    """Очищает кэш серверного КД рукопашки для аккаунта (при смене или завершении боя)."""
    acc_id = int(account_id or 0)
    keep_sess = str(new_session_key) if new_session_key is not None else None
    removed = 0
    for cache_key in list(_MELEE_COOLDOWN_BY_ACCOUNT.keys()):
        if cache_key[0] == acc_id and (keep_sess is None or cache_key[1] != keep_sess):
            _MELEE_COOLDOWN_BY_ACCOUNT.pop(cache_key, None)
            removed += 1
    return removed


class BossMeleeMixin:
    """Управление рукопашными ударами и расчетом КД оружия."""

    def on_boss_session_finished(self, session_id: Optional[str] = None) -> None:
        """Единая очистка состояния рукопашки при завершении боя или сборе награды."""
        clear_melee_cooldowns_for_account(int(getattr(self, "account_id", 0) or 0), new_session_key=None)
        self._reset_melee_fight_state(None)

    def _reset_melee_fight_state(self, new_session_key: Optional[str] = None) -> None:
        """Сбрасывает все кэшированные КД и reject-таймеры рукопашки при смене или завершении боя."""
        self._active_melee_session_key = new_session_key
        self._melee_synced_session_key = None
        self._melee_next_ready_at.clear()
        self.melee_ready_at = {w: 0.0 for w in MELEE_CONFIG}
        self._melee_reject_session_key = new_session_key
        self._melee_reject_until.clear()
        self._scheduled_melee_target_ts = None
        acc_id = int(getattr(self, "account_id", 0) or 0)
        clear_melee_cooldowns_for_account(acc_id, new_session_key=new_session_key)
        if new_session_key is None and self.on_melee_reschedule is not None:
            try:
                self.on_melee_reschedule(0.0)
            except Exception:
                pass


    def _schedule_melee_wakeup(
        self,
        ready_dt: Optional[datetime],
        now_utc: datetime,
        config: Optional[Any] = None,
        end_dt: Optional[datetime] = None,
        extra_pad_sec: float = 1.5,
    ) -> Optional[float]:
        """Ставит точный таймер пробуждения на min(next_ready_at) + 1.5s без лишних пересозданий."""
        if ready_dt is None or ready_dt <= now_utc:
            return None
        if end_dt is not None and ready_dt >= end_dt:
            return None
        wait_sec = max(5.0, (ready_dt - now_utc).total_seconds() + extra_pad_sec)
        target_ts = ready_dt.timestamp()
        if self.on_melee_reschedule is not None and not getattr(config, "is_paused", False):
            if config is None or getattr(config, "boss_auto_melee", False) or getattr(config, "auto_boss_enabled", False):
                if self._scheduled_melee_target_ts is None or abs(self._scheduled_melee_target_ts - target_ts) > 5.0:
                    try:
                        self.on_melee_reschedule(wait_sec)
                        self._scheduled_melee_target_ts = target_ts
                    except Exception:
                        pass
        return wait_sec


    async def trigger_auto_melee(
        self,
        bootstrap: Optional[Dict[str, Any]] = None,
        config: Optional[Any] = None,
        weapons_state: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Выполняет все готовые (не на перезарядке в рамках текущего боя) бесплатные рукопашные удары
        и синхронизирует состояние кулдаунов в LiveStateHub.
        """
        results: Dict[str, Any] = {
            "hits_performed": [],
            "rewards_claimed": 0,
            "killed": False,
            "boss_hp_remaining": None,
            "next_melee_ready_at": None,
            "next_melee_wait_sec": None,
            "errors": [],
        }
        now_mono = time.monotonic()
        if now_mono < float(getattr(self, "_melee_rate_limit_until", 0.0) or 0.0):
            rem_rl = max(5.0, float(self._melee_rate_limit_until) - now_mono)
            results["next_melee_wait_sec"] = rem_rl
            rl_dt = datetime.now(timezone.utc) + timedelta(seconds=rem_rl)
            results["next_melee_ready_at"] = rl_dt.isoformat()
            self._schedule_melee_wakeup(rl_dt, datetime.now(timezone.utc), config=config, extra_pad_sec=0.0)
            return results

        try:
            if bootstrap is None:
                bootstrap = await self._fetch_bootstrap_ready()
            state, battle = self._extract_battle(bootstrap)
            current_hp = battle.get("currentHp") if battle else None
            if state not in ("active", "in_progress") or battle is None or current_hp is None or int(current_hp) <= 0:
                self._reset_melee_fight_state(None)
                return results
            now_utc = datetime.now(timezone.utc)
            end_dt = parse_iso_utc(battle.get("endTime") or battle.get("expiresAt") or battle.get("endsAt"))
            if end_dt is not None and now_utc >= end_dt:
                self._reset_melee_fight_state(None)
                return results
            results["boss_hp_remaining"] = current_hp

            current_session_key = _extract_fight_session_key(battle)
            raw_sess_id = str(
                battle.get("sessionId")
                or battle.get("fightId")
                or battle.get("battleId")
                or battle.get("id")
                or ""
            ).strip() if isinstance(battle, dict) else ""
            exec_lookup_id = raw_sess_id or (str(current_session_key) if current_session_key else "")
            if getattr(self, "db_engine", None) is not None and exec_lookup_id:
                try:
                    from core.db.combo_repo import get_execution_by_session
                    from core.feature_flags import is_feature_enabled_for_account_id
                    if await is_feature_enabled_for_account_id("auto_combo", self.account_id, engine=self.db_engine):
                        combo_exec = await get_execution_by_session(self.db_engine, self.account_id, exec_lookup_id)
                        if combo_exec and combo_exec.get("status") in ("in_progress", "paused_waiting_fix"):
                            logger.debug(
                                "Авто-рукопашка заблокирована Авто-комбо (status=%s, session=%s).",
                                combo_exec.get("status"),
                                exec_lookup_id,
                            )
                            results["auto_combo_locked"] = True
                            return results
                except Exception as combo_lock_err:
                    logger.debug("Ошибка проверки замка Авто-комбо в melee: %s", combo_lock_err)

            if current_session_key != self._active_melee_session_key:
                self._reset_melee_fight_state(current_session_key)
            if self._melee_reject_session_key != current_session_key:
                self._melee_reject_session_key = current_session_key
                self._melee_reject_until.clear()

            fight_started_at = _extract_fight_started_at(battle, now_utc)
            weapons_data = weapons_state if isinstance(weapons_state, dict) else await self.api.get_weapons()
        except Exception as e:
            logger.warning(f"trigger_auto_melee: ошибка чтения состояния боя/оружия: {e}")
            results["errors"].append(str(e))
            return results

        equipped_slots = weapons_data.get("equippedSlots") or []
        equipped_types_low = {
            str(slot_item.get("type") if isinstance(slot_item, dict) else slot_item).strip().lower()
            for slot_item in equipped_slots
            if slot_item
        }
        weapon_stats_effective = bootstrap.get("weaponStatsEffective") or {}
        now_utc = datetime.now(timezone.utc)
        now_ts = now_utc.timestamp()
        now_mono = time.monotonic()
        acc_id = int(getattr(self, "account_id", 0) or 0)

        available_melee = [w for w in MELEE_CONFIG if w.lower() in equipped_types_low] if equipped_types_low else list(MELEE_CONFIG.keys())
        computed_cd = compute_melee_weapon_cooldowns(
            weapons_data,
            fight_started_at=fight_started_at,
            now_utc=now_utc,
            weapon_stats_effective=weapon_stats_effective,
            available_weapons=available_melee,
        )

        ready_hits: List[str] = []
        earliest_ready_dt: Optional[datetime] = None
        for w in available_melee:
            cfg = MELEE_CONFIG[w]
            w_low = w.lower()
            rem_server = float(computed_cd.get(w, 0.0))
            reject_until_mono = (
                max(
                    float(self._melee_reject_until.get(w, 0.0) or 0.0),
                    float(self._melee_reject_until.get(w_low, 0.0) or 0.0),
                )
                if self._melee_reject_session_key == current_session_key
                else 0.0
            )
            rem_reject = max(0.0, reject_until_mono - now_mono) if reject_until_mono > now_mono else 0.0
            sess_cache_key = str(current_session_key or "")
            local_ready_ts = max(
                float(self.melee_ready_at.get(w, 0.0) or 0.0),
                float(self.melee_ready_at.get(w_low, 0.0) or 0.0),
                float(_MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, sess_cache_key, w_low), 0.0) or 0.0),
                float(_MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, "", w_low), 0.0) or 0.0),
            )
            rem_local = max(0.0, local_ready_ts - now_ts) if local_ready_ts > now_ts else 0.0

            effective_rem = max(rem_server, rem_reject, rem_local)
            if effective_rem <= 0.0:
                self.melee_ready_at[w] = 0.0
                self._melee_next_ready_at.pop(w, None)
                ready_hits.append(w)
                logger.info(
                    f"Авто-рукопашка: удар {w} ГОТОВ "
                    f"(last={weapons_data.get(cfg['last_time_key'])}, session={current_session_key})"
                )
            else:
                ready_dt = now_utc + timedelta(seconds=effective_rem)
                self._melee_next_ready_at[w] = ready_dt
                self.melee_ready_at[w] = ready_dt.timestamp()
                logger.info(f"Авто-рукопашка: удар {w} на КД (осталось {effective_rem:.1f}s)")
                if earliest_ready_dt is None or ready_dt < earliest_ready_dt:
                    earliest_ready_dt = ready_dt

        self._melee_synced_session_key = current_session_key

        if not ready_hits:
            if earliest_ready_dt is not None:
                wait_sec = self._schedule_melee_wakeup(earliest_ready_dt, now_utc, config=config, end_dt=end_dt, extra_pad_sec=1.5)
                results["next_melee_ready_at"] = earliest_ready_dt.isoformat()
                results["next_melee_wait_sec"] = wait_sec
            return results

        now_iso = datetime.now(timezone.utc).isoformat()
        battle_ended = False
        rate_limited = False
        for weapon_name in ready_hits:
            if time.monotonic() < float(getattr(self, "_melee_rate_limit_until", 0.0) or 0.0):
                rate_limited = True
                break
            try:
                logger.info(f"Нанесение авто-рукопашного удара {weapon_name} по боссу...")
                hit_res = await self.api.hit_boss(weapon_name, count=1)
                if isinstance(hit_res, dict) and hit_res.get("success") is False:
                    err_msg = str(hit_res.get("message") or hit_res.get("error") or "rejected")
                    low_msg = err_msg.lower()
                    if any(m in low_msg for m in ("завершен", "повержен", "не найден", "not found", "no active", "ended", "убит")):
                        battle_ended = True
                        self._reset_melee_fight_state(None)
                        break
                    is_insufficient = ("недостаточно" in low_msg or "insufficient" in low_msg)
                    msg_cd = _parse_melee_cooldown_from_message(err_msg)
                    eff_backoff = max(msg_cd, 300.0 if is_insufficient else 120.0)
                    self._melee_reject_session_key = current_session_key
                    self._melee_reject_until[weapon_name] = time.monotonic() + eff_backoff
                    self._melee_reject_until[weapon_name.lower()] = time.monotonic() + eff_backoff
                    rej_dt = datetime.now(timezone.utc) + timedelta(seconds=eff_backoff)
                    self._melee_next_ready_at[weapon_name] = rej_dt
                    rej_ts = rej_dt.timestamp()
                    self.melee_ready_at[weapon_name] = max(self.melee_ready_at.get(weapon_name, 0.0), rej_ts)
                    if msg_cd > 0 or is_insufficient:
                        sess_cache_key = str(current_session_key or "")
                        _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, sess_cache_key, weapon_name.lower())] = max(
                            _MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, sess_cache_key, weapon_name.lower()), 0.0),
                            rej_ts,
                        )
                        if msg_cd > 0:
                            _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, "", weapon_name.lower())] = max(
                                _MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, "", weapon_name.lower()), 0.0),
                                rej_ts,
                            )
                        parsed_target = _extract_melee_cooldown_target(err_msg)
                        if parsed_target:
                            _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, sess_cache_key, parsed_target)] = max(
                                _MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, sess_cache_key, parsed_target), 0.0),
                                rej_ts,
                            )
                            if msg_cd > 0:
                                _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, "", parsed_target)] = max(
                                    _MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, "", parsed_target), 0.0),
                                    rej_ts,
                                )
                    continue

                self._melee_reject_until.pop(weapon_name, None)
                self._melee_reject_until.pop(weapon_name.lower(), None)
                new_hp = hit_res.get("currentHp")
                if new_hp is not None:
                    results["boss_hp_remaining"] = new_hp
                    if int(new_hp) > 0:
                        await self._save_live_battle_snapshot(battle, override_hp=int(new_hp))
                results["hits_performed"].append({"weapon": weapon_name, "response": hit_res})
                await self._log_action(
                    "boss_melee_hit",
                    "/api/boss/use-weapon",
                    200,
                    True,
                    {"weapon": weapon_name, "response": hit_res},
                )
                # Обновим локальную метку времени последнего удара для state_hub и _melee_next_ready_at
                last_key = MELEE_CONFIG[weapon_name]["last_time_key"]
                weapons_data[last_key] = now_iso
                cd_sec = float(
                    weapon_stats_effective.get(MELEE_CONFIG[weapon_name]["cooldown_key"])
                    or weapons_data.get(MELEE_CONFIG[weapon_name]["cooldown_key"])
                    or MELEE_CONFIG[weapon_name]["default_cooldown"]
                )
                next_ready_dt = datetime.now(timezone.utc) + timedelta(seconds=cd_sec)
                self._melee_next_ready_at[weapon_name] = next_ready_dt
                self.melee_ready_at[weapon_name] = next_ready_dt.timestamp()

                hit_state = str(hit_res.get("state") or "").lower()
                if (new_hp is not None and int(new_hp) <= 0) or hit_res.get("bossDefeated") or hit_state in ("reward", "reward_processing"):
                    results["killed"] = True
                    if hit_res.get("claimId"):
                        try:
                            before_prof = await self._fetch_profile_snapshot_safe()
                            before_inv = await self._fetch_wardrobe_inventory_safe()
                            claim_res = await self._claim_reward_with_retry(str(hit_res["claimId"]))
                            if not self._is_claim_not_ready(claim_res):
                                after_prof = await self._fetch_profile_snapshot_safe() if before_prof else None
                                after_inv = await self._fetch_wardrobe_inventory_safe() if before_inv is not None else None
                                results["rewards_claimed"] += 1
                                results["claim_id"] = str(hit_res["claimId"])
                                results["claim_response"] = claim_res
                                results["claim_before_profile"] = before_prof
                                results["claim_after_profile"] = after_prof
                                results["claim_before_wardrobe"] = before_inv
                                results["claim_after_wardrobe"] = after_inv
                        except Exception as claim_err:
                            logger.debug("Ошибка сбора награды после авто-удара (claimId=%s): %s", hit_res.get("claimId"), claim_err)
                    self.on_boss_session_finished(None)
                    break
                await self._jitter()
            except httpx.HTTPStatusError as err:
                err_text = err.response.text
                status_code = err.response.status_code
                msg_cd_pre = _parse_melee_cooldown_from_message(err_text) if status_code in (400, 404, 409) else 0.0
                if msg_cd_pre > 0:
                    logger.info(f"Авто-удар {weapon_name} на серверной перезарядке ({int(msg_cd_pre)}с): {err_text}")
                else:
                    logger.warning(f"Сервер отклонил авто-удар {weapon_name} (HTTP {status_code}): {err_text}")
                    results["errors"].append(f"hit_{weapon_name} (HTTP {status_code}): {err_text}")
                    await self._log_action(
                        "boss_melee_hit",
                        "/api/boss/use-weapon",
                        status_code,
                        False,
                        {"weapon": weapon_name, "error": err_text},
                    )
                if status_code == 429:
                    retry_hdr = err.response.headers.get("Retry-After") if hasattr(err.response, "headers") else None
                    try:
                        retry_sec = float(retry_hdr) if retry_hdr else 60.0
                    except (TypeError, ValueError):
                        retry_sec = 60.0
                    rl_backoff = max(60.0, retry_sec)
                    self._melee_rate_limit_until = time.monotonic() + rl_backoff
                    rl_dt = datetime.now(timezone.utc) + timedelta(seconds=rl_backoff)
                    self._melee_next_ready_at[weapon_name] = rl_dt
                    self.melee_ready_at[weapon_name] = rl_dt.timestamp()
                    self._schedule_melee_wakeup(rl_dt, datetime.now(timezone.utc), config=config, end_dt=end_dt, extra_pad_sec=0.0)
                    results["next_melee_ready_at"] = rl_dt.isoformat()
                    results["next_melee_wait_sec"] = rl_backoff
                    rate_limited = True
                    break
                if status_code in (400, 404, 409):
                    low_err = (err_text or "").lower()
                    if any(m in low_err for m in ("завершен", "повержен", "не найден", "not found", "no active", "ended", "уже убит")):
                        battle_ended = True
                        self._reset_melee_fight_state(None)
                        break
                    is_insufficient = ("недостаточно" in low_err or "insufficient" in low_err)
                    msg_cd = _parse_melee_cooldown_from_message(err_text)
                    parsed_cd = 120.0
                    if not is_insufficient and msg_cd <= 0:
                        try:
                            fresh_w = await self.api.get_weapons()
                            if isinstance(fresh_w, dict):
                                weapons_data.update(fresh_w)
                                recomputed = compute_melee_weapon_cooldowns(
                                    weapons_data,
                                    fight_started_at=fight_started_at,
                                    now_utc=datetime.now(timezone.utc),
                                    weapon_stats_effective=weapon_stats_effective,
                                    available_weapons=[weapon_name],
                                )
                                parsed_cd = float(recomputed.get(weapon_name, 0.0))
                        except Exception as cd_err:
                            logger.debug("Ошибка пересчёта КД оружия %s после отказа: %s", weapon_name, cd_err)
                    eff_backoff = max(msg_cd, parsed_cd, 300.0 if is_insufficient else 120.0)
                    self._melee_reject_session_key = current_session_key
                    self._melee_reject_until[weapon_name] = time.monotonic() + eff_backoff
                    self._melee_reject_until[weapon_name.lower()] = time.monotonic() + eff_backoff
                    rej_dt = datetime.now(timezone.utc) + timedelta(seconds=eff_backoff)
                    self._melee_next_ready_at[weapon_name] = rej_dt
                    rej_ts = rej_dt.timestamp()
                    self.melee_ready_at[weapon_name] = max(
                        self.melee_ready_at.get(weapon_name, 0.0),
                        rej_ts,
                    )
                    if msg_cd > 0 or is_insufficient:
                        sess_cache_key = str(current_session_key or "")
                        _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, sess_cache_key, weapon_name.lower())] = max(
                            _MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, sess_cache_key, weapon_name.lower()), 0.0),
                            rej_ts,
                        )
                        if msg_cd > 0:
                            _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, "", weapon_name.lower())] = max(
                                _MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, "", weapon_name.lower()), 0.0),
                                rej_ts,
                            )
                        parsed_target = _extract_melee_cooldown_target(err_text)
                        if parsed_target:
                            _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, sess_cache_key, parsed_target)] = max(
                                _MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, sess_cache_key, parsed_target), 0.0),
                                rej_ts,
                            )
                            if msg_cd > 0:
                                _MELEE_COOLDOWN_BY_ACCOUNT[(acc_id, "", parsed_target)] = max(
                                    _MELEE_COOLDOWN_BY_ACCOUNT.get((acc_id, "", parsed_target), 0.0),
                                    rej_ts,
                                )
            except Exception as e:
                logger.error(f"Ошибка при авто-ударе {weapon_name}: {e}")
                results["errors"].append(f"hit_{weapon_name}: {str(e)}")
                await self._log_action(
                    "boss_melee_hit",
                    "/api/boss/use-weapon",
                    500,
                    False,
                    {"weapon": weapon_name, "error": str(e)},
                )
                self._melee_reject_session_key = current_session_key
                self._melee_reject_until[weapon_name] = time.monotonic() + 120.0
                rej_dt = datetime.now(timezone.utc) + timedelta(seconds=120.0)
                self._melee_next_ready_at[weapon_name] = rej_dt
                self.melee_ready_at[weapon_name] = max(
                    self.melee_ready_at.get(weapon_name, 0.0),
                    rej_dt.timestamp(),
                )

        if self.state_hub and results["hits_performed"]:
            boss_entry = self.state_hub.get_slice(self.account_id, "boss")
            if boss_entry and isinstance(boss_entry.data, dict):
                patched = dict(boss_entry.data)
                ts_map = dict(patched.get("meleeTimestamps") or {})
                for hit in results["hits_performed"]:
                    ts_map[MELEE_CONFIG[hit["weapon"]]["last_time_key"]] = now_iso
                patched["meleeTimestamps"] = ts_map
                if results["boss_hp_remaining"] is not None and isinstance(patched.get("session"), dict):
                    sess_copy = dict(patched["session"])
                    sess_copy["currentHp"] = results["boss_hp_remaining"]
                    patched["session"] = sess_copy
                self.state_hub.update_slice(self.account_id, "boss", patched)
                if hasattr(self.state_hub, "emit_change"):
                    self.state_hub.emit_change(
                        self.account_id,
                        ["boss"],
                        patch={"boss": {"meleeTimestamps": ts_map}},
                        reason="boss_auto_melee",
                    )

        if (
            not results["killed"]
            and not battle_ended
            and not rate_limited
            and results["boss_hp_remaining"] is not None
            and int(results["boss_hp_remaining"]) > 0
            and available_melee
        ):
            after_utc = datetime.now(timezone.utc)
            next_dt: Optional[datetime] = None
            for w in available_melee:
                w_dt = self._melee_next_ready_at.get(w)
                if w_dt is not None and w_dt > after_utc:
                    if next_dt is None or w_dt < next_dt:
                        next_dt = w_dt
            if next_dt is not None and next_dt > after_utc:
                wait_sec = self._schedule_melee_wakeup(next_dt, after_utc, config=config, end_dt=end_dt, extra_pad_sec=1.5)
                results["next_melee_ready_at"] = next_dt.isoformat()
                results["next_melee_wait_sec"] = wait_sec

        return results


    execute_ready_melee_hits = trigger_auto_melee


    async def on_boss_fight_finished(
        self,
        fight_result: Dict[str, Any],
        active_preset: Optional[BossPreset] = None,
        preset_steps: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[BossPreset]:
        """
        Обработчик завершения боя с боссом (victory | defeat):
        - На поражении логирует уведомление с остатком HP и останавливает активный пресет.
        - На победе продвигает шаг пресета или завершает его с is_running=False.
        """
        outcome = str((fight_result or {}).get("outcome") or "victory").lower()
        boss_name = str((fight_result or {}).get("bossName") or "Босс")
        mode = (fight_result or {}).get("mode")

        if outcome == "defeat":
            snap = await self._load_live_battle_snapshot()
            resolved_hp = resolve_defeat_boss_hp(
                server_payload=fight_result,
                battle=fight_result,
                snapshot=snap,
                boss_id=(fight_result or {}).get("bossId") or self._last_active_boss_id,
                boss_name=boss_name,
                mode=mode,
            )
            rem_hp = resolved_hp["remaining_hp"]
            max_hp = resolved_hp["max_hp"]
            session_id = (fight_result or {}).get("sessionId") or (snap or {}).get("session_id") or f"{boss_name}:{rem_hp or 'unknown'}"
            if self.db_engine:
                parsed = DropParser.parse_boss_defeat(
                    boss_name=boss_name,
                    mode=mode,
                    remaining_hp=rem_hp,
                    max_hp=max_hp,
                    hp_percent=resolved_hp["hp_percent"],
                    hp_known=resolved_hp["hp_known"],
                    personal_damage=resolved_hp.get("personal_damage"),
                )
                parsed["event_key"] = f"boss_defeat_{session_id}"
                self._sync_boss_state_immediate("defeat")
                from bot.notifier import dispatch_notification
                await dispatch_notification(
                    self.account_id,
                    parsed,
                    db_engine=self.db_engine,
                    state_hub=self.state_hub,
                )
            await self._clear_live_battle_snapshot()

            if active_preset and self.db_engine:
                total = len(preset_steps or []) or self._count_total_steps(active_preset.items)
                step_num = min(total or 1, int(active_preset.current_step_index or 0) + 1)
                async with get_session(self.db_engine) as db_sess:
                    p_obj = await db_sess.get(BossPreset, active_preset.id)
                    if p_obj and p_obj.is_running:
                        p_obj.is_running = False
                        p_obj.last_status = f"Остановлен (поражение: {boss_name}, шаг {step_num}/{total})"
                        db_sess.add(p_obj)
                        await db_sess.commit()
                await self._log_action(
                    "boss_preset_stopped_defeat",
                    "/api/v1/boss/presets",
                    200,
                    False,
                    {"preset_id": active_preset.id, "boss_name": boss_name, "remaining_hp": rem_hp},
                )
                await self._publish_presets_slice()
            return None

        # Victory outcome when called explicitly
        if active_preset and preset_steps is not None:
            return await self._advance_preset_step(active_preset.id, preset_steps)
        return active_preset

