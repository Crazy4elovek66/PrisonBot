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
from workers.boss.melee import _extract_fight_session_key, _extract_fight_started_at


class BossRewardsMixin:
    """Сбор наград боссов, Pre/Post-Claim Diff, классификация исхода и длительность боя."""

    def _sync_boss_state_immediate(
        self,
        outcome: str,
        parsed: Optional[Dict[str, Any]] = None,
        extra_domains: Optional[List[str]] = None,
    ) -> None:
        """
        Мгновенно обновляет срез 'boss' в StateHub (обнуляя активную сессию) и рассылает
        SSE (slice_update + domain_sync) ДО отправки Telegram-уведомления.
        Работает строго по self.account_id без дополнительных HTTP-запросов к игре.
        """
        try:
            from core.state_hub import state_hub as _global_hub
            hub = getattr(self, "state_hub", None) or _global_hub
            if hub is None:
                return

            boss_entry = hub.get_slice(self.account_id, "boss") if hasattr(hub, "get_slice") else None
            if boss_entry is not None and isinstance(boss_entry.data, dict):
                cleared = dict(boss_entry.data)
            else:
                cleared = {"success": True}
            cleared["session"] = None
            cleared["hasReward"] = False
            cleared["activeBattle"] = None
            cleared["outcome"] = outcome
            cleared["lastFinishedAt"] = datetime.now(timezone.utc).isoformat()
            if hasattr(hub, "update_slice"):
                hub.update_slice(self.account_id, "boss", cleared)

            ev_type = "boss_finished" if outcome in ("victory", "defeat") else "boss_claimed"
            extra = ["profile", "talents", "notifications", "friends", "friends_stats"]
            if extra_domains:
                for ed in extra_domains:
                    if ed and ed not in extra:
                        extra.append(ed)
            if isinstance(parsed, dict) and any(
                str(d.get("kind") or d.get("type") or "").lower()
                in ("tattoo", "tattoo_set", "clothing", "clothing_set", "room", "camera", "complect")
                for d in (parsed.get("drops") or [])
            ):
                if "wardrobe" not in extra:
                    extra.append("wardrobe")
                try:
                    from web.routes import _flight_cache
                    _flight_cache.invalidate("wardrobe_overview", "profile", account_id=self.account_id)
                except Exception:
                    pass
            if hasattr(hub, "notify_mutation"):
                hub.notify_mutation(
                    self.account_id,
                    ev_type,
                    reason=f"boss_{outcome}",
                    extra_domains=extra,
                )
        except Exception as sync_err:
            logger.debug("Ошибка _sync_boss_state_immediate: %s", sync_err)

    async def _claim_pending_rewards(
        self,
        bootstrap: Dict[str, Any],
        results: Dict[str, Any],
        active_preset: Optional[BossPreset],
        preset_steps: List[Dict[str, Any]],
        claimed_keys_in_cycle: Set[str],
    ) -> Tuple[int, Optional[BossPreset]]:
        """Проверяет и забирает все доступные награды за боссов, возвращая количество собранных наград."""
        state, battle = self._extract_battle(bootstrap)
        battle = battle or {}
        has_reward = bool(
            bootstrap.get("hasReward")
            or battle.get("hasReward")
            or battle.get("rewardAvailable")
            or state == "reward"
            or (battle.get("currentHp") is not None and int(battle.get("currentHp", 1)) <= 0 and battle.get("claimId"))
        )
        unclaimed = bootstrap.get("unclaimedRewards") or []
        claim_ids: List[Optional[str]] = []

        if isinstance(unclaimed, list) and len(unclaimed) > 0:
            for item in unclaimed:
                if isinstance(item, dict):
                    raw_cid = item.get("claimId") or item.get("id")
                    if raw_cid is not None and str(raw_cid).strip():
                        claim_ids.append(str(raw_cid))
                elif item is not None and str(item).strip():
                    claim_ids.append(str(item))
        elif has_reward:
            cid = bootstrap.get("claimId") or battle.get("claimId") or (bootstrap.get("reward") or {}).get("claimId")
            claim_ids.append(str(cid) if cid else None)
        elif isinstance(bootstrap.get("pendingClaim"), dict) and (bootstrap["pendingClaim"].get("claimId") or bootstrap["pendingClaim"].get("id")):
            claim_ids.append(str(bootstrap["pendingClaim"].get("claimId") or bootstrap["pendingClaim"].get("id")))

        claimed_here = 0
        for cid in claim_ids:
            dedup_key = f"cid:{cid}" if cid else "__latest__"
            if dedup_key in claimed_keys_in_cycle:
                continue
            try:
                cur_mode_claim = str(
                    (battle.get("mode") if isinstance(battle, dict) else None)
                    or self._last_active_boss_mode
                    or ""
                ).lower().strip()
                if cur_mode_claim != "odin":
                    await self.record_friends_damage(bootstrap, boss_session_id=cid, force=True)
                before_prof = await self._fetch_profile_snapshot_safe()
                before_inv = await self._fetch_wardrobe_inventory_safe()
                logger.info(f"Сбор награды за босса (claimId={cid})...")
                claim_res = await self._claim_reward_with_retry(cid)
                logger.debug("[Аккаунт %s] Сырой ответ claim_reward (cid=%s): %s", self.account_id, cid, str(claim_res)[:500])
                if self._is_claim_not_ready(claim_res):
                    logger.info(f"Награда за босса (claimId={cid}) еще финализируется сервером (not_ready), повторим на следующем тике.")
                    continue
                claimed_keys_in_cycle.add(dedup_key)
                if hasattr(self, "on_boss_session_finished"):
                    self.on_boss_session_finished(cid)

                cached_ctx = {
                    "boss_id": self._last_active_boss_id,
                    "boss_name": self._last_active_boss_name,
                    "mode": self._last_active_boss_mode,
                    "started_at": (
                        datetime.fromtimestamp(self._last_battle_started_at, tz=timezone.utc).isoformat()
                        if self._last_battle_started_at
                        else None
                    ),
                }
                persisted_ctx = await self._load_active_boss_context()
                sess_arg = battle if (isinstance(battle, dict) and battle) else bootstrap
                resolved_meta = resolve_boss_battle_metadata(
                    session_payload=sess_arg,
                    claim_payload=claim_res if isinstance(claim_res, dict) else None,
                    cached_context=cached_ctx,
                    persisted_context=persisted_ctx,
                )
                if (resolved_meta.get("boss_name") or "Босс") == "Босс" and hasattr(self.api, "get_all_bosses"):
                    try:
                        all_bosses = await self.api.get_all_bosses()
                        if all_bosses:
                            resolved_meta = resolve_boss_battle_metadata(
                                session_payload=sess_arg,
                                claim_payload=claim_res if isinstance(claim_res, dict) else None,
                                cached_context=cached_ctx,
                                persisted_context=persisted_ctx,
                                catalog_map=all_bosses,
                            )
                    except Exception as gb_err:
                        logger.debug("Fallback get_all_bosses failed during claim resolve: %s", gb_err)

                resolved_boss_name = resolved_meta["boss_name"]
                resolved_mode = resolved_meta["mode"]
                resolved_boss_id = resolved_meta["boss_id"]
                last_hp = battle.get("currentHp") if isinstance(battle, dict) else None
                b_sess_id = resolved_meta["session_id"] or (battle.get("sessionId") if isinstance(battle, dict) else None) or cid or "latest"

                parsed = DropParser.parse_boss_claim(
                    claim_res if isinstance(claim_res, dict) else {},
                    boss_name=resolved_boss_name,
                    mode=resolved_mode,
                )
                if isinstance(parsed.get("meta_json"), dict):
                    if resolved_boss_id is not None:
                        parsed["meta_json"]["boss_id"] = resolved_boss_id
                    if resolved_boss_name and resolved_boss_name != "Босс":
                        parsed["meta_json"]["boss_name"] = resolved_boss_name
                    if resolved_mode:
                        parsed["meta_json"]["mode"] = resolved_mode
                    parsed["meta_json"]["session_id"] = b_sess_id
                outcome = self.classify_boss_outcome(
                    claim_res,
                    last_hp=last_hp,
                    battle=battle,
                    parsed=parsed,
                )
                if outcome == "victory" and before_prof is not None:
                    after_prof = await self._fetch_profile_snapshot_safe()
                    self._merge_profile_delta_rewards(parsed, before_prof, after_prof)
                    if not (parsed.get("rewards") or parsed.get("drops")):
                        await asyncio.sleep(1.5 if self.enable_jitter else 0.02)
                        after_prof_retry = await self._fetch_profile_snapshot_safe()
                        self._merge_profile_delta_rewards(parsed, before_prof, after_prof_retry)

                after_inv = None
                if outcome == "victory" and before_inv is not None:
                    after_inv = await self._fetch_wardrobe_inventory_safe()
                    self._merge_wardrobe_diff_drops(parsed, before_inv, after_inv)

                if outcome == "victory" and any(
                    isinstance(d, dict) and str(d.get("kind") or d.get("type") or "").lower()
                    in ("tattoo", "tattoo_set", "clothing", "clothing_set", "complect")
                    for d in (parsed.get("drops") or [])
                ):
                    if after_inv is None:
                        after_inv = await self._fetch_wardrobe_inventory_safe()
                    before_tt, before_cl = self._extract_wardrobe_sets(before_inv)
                    inv_tt, inv_cl = self._extract_wardrobe_sets(after_inv)
                    parsed["drops"] = DropParser.enrich_drops_with_set_progress(
                        parsed.get("drops") or [],
                        owned_tattoo_ids=inv_tt,
                        owned_clothing_ids=inv_cl,
                        raw_claim_payload=claim_res if isinstance(claim_res, dict) else None,
                        before_tattoo_ids=before_tt,
                        before_clothing_ids=before_cl,
                        already_completed_set_ids=self._completed_set_keys,
                    )
                    for dr in parsed.get("drops") or []:
                        if isinstance(dr, dict) and dr.get("set_completed") is True:
                            s_key = str(dr.get("set_id") or dr.get("setId") or dr.get("set_name") or "").strip()
                            if s_key:
                                self._completed_set_keys.add(s_key)
                    if isinstance(parsed.get("meta_json"), dict):
                        parsed["meta_json"]["reward_lines"] = DropParser.format_boss_rewards_lines(parsed)
                        parsed["meta_json"]["completed_sets"] = [
                            {
                                "set_id": dr.get("set_id") or dr.get("setId"),
                                "set_name": dr.get("set_name") or dr.get("setName") or dr.get("title") or "Комплект",
                                "owned_count": dr.get("owned_count"),
                                "total_parts": dr.get("total_parts"),
                                "bonus_text": dr.get("set_bonus_text") or "",
                                "kind": str(dr.get("kind") or "tattoo"),
                            }
                            for dr in (parsed.get("drops") or [])
                            if isinstance(dr, dict) and dr.get("set_completed") is True
                        ]
                    completed_sets_meta = []
                    seen_cs_meta = set()
                    for d in parsed.get("drops") or []:
                        if isinstance(d, dict) and d.get("set_completed") is True:
                            dk = (str(d.get("kind") or ""), str(d.get("set_id") or d.get("set_name") or "").lower())
                            if dk not in seen_cs_meta:
                                seen_cs_meta.add(dk)
                                completed_sets_meta.append({
                                    "set_id": d.get("set_id") or d.get("setId") or d.get("set_name"),
                                    "set_name": d.get("set_name") or d.get("setName") or "Комплект",
                                    "owned_count": d.get("owned_count"),
                                    "total_parts": d.get("total_parts"),
                                    "bonus_text": d.get("set_bonus_text") or "",
                                    "kind": str(d.get("kind") or "tattoo"),
                                })
                    if completed_sets_meta:
                        parsed.setdefault("meta_json", {})["completed_sets"] = completed_sets_meta
                        parsed.setdefault("meta", {})["completed_sets"] = completed_sets_meta

                if outcome == "victory" and not (parsed.get("rewards") or parsed.get("drops")):
                    logger.warning(
                        f"Победа над {resolved_boss_name}, но награды пустые после парсинга и дельты! claim_res={str(claim_res)[:600]}"
                    )
                    self._apply_catalog_fallback_rewards(
                        parsed,
                        boss_id=(battle.get("bossId") if isinstance(battle, dict) else None) or self._last_active_boss_id,
                        boss_name=resolved_boss_name,
                        mode=resolved_mode,
                    )

                logger.info(
                    "[Аккаунт %s] Итог боя с боссом '%s': outcome=%s, rewards=%d, drops=%d",
                    self.account_id,
                    resolved_boss_name,
                    outcome,
                    len(parsed.get("rewards") or []),
                    len(parsed.get("drops") or []),
                )
                logger.debug(
                    "[Аккаунт %s] Детали наград '%s': rewards=%s, drops=%s",
                    self.account_id,
                    resolved_boss_name,
                    parsed.get("rewards"),
                    parsed.get("drops"),
                )
                await self._log_action("claim_boss_reward", "/api/boss/claim", 200, True, {
                    "outcome": outcome,
                    "claim_res": claim_res,
                })

                if outcome == "defeat":
                    snap = await self._load_live_battle_snapshot()
                    b_id = (battle.get("bossId") if isinstance(battle, dict) else None) or self._last_active_boss_id
                    claim_rw_dict = claim_res.get("rewards") if isinstance(claim_res, dict) and isinstance(claim_res.get("rewards"), dict) else None
                    resolved_hp = resolve_defeat_boss_hp(
                        server_payload=claim_rw_dict or (claim_res if isinstance(claim_res, dict) else None),
                        battle=battle if isinstance(battle, dict) else None,
                        snapshot=snap,
                        boss_id=b_id,
                        boss_name=resolved_boss_name,
                        mode=resolved_mode,
                    )
                    rem_hp = resolved_hp["remaining_hp"]
                    max_hp = resolved_hp["max_hp"]
                    defeat_reason = (
                        (claim_res.get("message") if isinstance(claim_res, dict) else None)
                        or "Время боя вышло, босс не повержен"
                    )
                    defeat_key = f"boss_defeat_{b_sess_id}"
                    defeat_parsed = DropParser.parse_boss_defeat(
                        boss_name=resolved_boss_name,
                        mode=resolved_mode,
                        remaining_hp=rem_hp,
                        max_hp=max_hp,
                        reason=defeat_reason,
                        hp_percent=resolved_hp["hp_percent"],
                        hp_known=resolved_hp["hp_known"],
                        personal_damage=resolved_hp.get("personal_damage"),
                    )
                    defeat_parsed["event_key"] = defeat_key
                    self._sync_boss_state_immediate("defeat")
                    from bot.notifier import dispatch_notification
                    await dispatch_notification(
                        self.account_id,
                        defeat_parsed,
                        db_engine=self.db_engine,
                        state_hub=self.state_hub,
                    )
                    if defeat_key not in self._notified_victory_keys:
                        self._notified_victory_keys.add(defeat_key)
                        results.setdefault("defeats", []).append({
                            "boss_name": resolved_boss_name,
                            "mode": resolved_mode,
                            "remaining_hp": rem_hp,
                            "max_hp": max_hp,
                            "hp_percent": resolved_hp["hp_percent"],
                            "hp_known": resolved_hp["hp_known"],
                            "personal_damage": resolved_hp.get("personal_damage"),
                            "reason": defeat_reason,
                            "event_key": defeat_key,
                        })
                    if active_preset:
                        active_preset = await self.on_boss_fight_finished(
                            {
                                "outcome": "defeat",
                                "bossId": b_id,
                                "bossName": resolved_boss_name,
                                "mode": resolved_mode,
                                "remainingHp": rem_hp,
                                "maxHp": max_hp,
                                "personalDamage": resolved_hp.get("personal_damage"),
                                "sessionId": b_sess_id,
                            },
                            active_preset=active_preset,
                            preset_steps=preset_steps,
                        )
                    await self._clear_live_battle_snapshot()
                    await self._clear_active_boss_context()
                else:
                    claimed_here += 1
                    results["rewards_claimed"] += 1
                    if self.player_api is not None and hasattr(self.player_api, "invalidate_init_cache"):
                        try:
                            self.player_api.invalidate_init_cache()
                        except Exception:
                            pass
                    dur_sec = resolved_meta.get("duration_seconds")
                    dur_fmt = resolved_meta.get("duration_formatted")
                    if dur_sec is None:
                        fallback_sec, fallback_fmt = self._resolve_battle_duration(battle, b_sess_id)
                        if fallback_sec > 0:
                            dur_sec, dur_fmt = fallback_sec, fallback_fmt
                    meta_j = parsed.setdefault("meta_json", {})
                    if dur_sec is not None and int(dur_sec) > 0 and dur_fmt:
                        meta_j["duration_sec"] = int(dur_sec)
                        meta_j["duration_formatted"] = dur_fmt
                    else:
                        meta_j["duration_sec"] = None
                        meta_j["duration_formatted"] = None
                    event_key = f"boss_claim_{b_sess_id}"
                    parsed["event_key"] = event_key

                    self._sync_boss_state_immediate(outcome, parsed=parsed)

                    has_any_rewards = bool(parsed.get("rewards") or parsed.get("drops"))
                    if has_any_rewards:
                        from bot.notifier import dispatch_notification
                        vic_item_imm = {
                            "boss_name": resolved_boss_name,
                            "mode": resolved_mode,
                            "rewards": parsed.get("rewards") or [],
                            "drops": parsed.get("drops") or [],
                            "duration_sec": meta_j.get("duration_sec"),
                            "duration_formatted": meta_j.get("duration_formatted"),
                            "event_key": event_key,
                        }
                        tg_imm = format_boss_outcome_telegram_message([vic_item_imm], [])
                        disp_res = await dispatch_notification(
                            self.account_id,
                            parsed,
                            db_engine=self.db_engine,
                            notifier=self.notifier,
                            state_hub=self.state_hub,
                            tg_text=tg_imm,
                            dedup_keys=self._notified_tg_keys,
                        )
                        saved_notif = disp_res.get("saved")
                    else:
                        saved_notif = None
                        logger.warning(f"Пропуск пустого уведомления о победе над боссом '{resolved_boss_name}' (0 наград).")

                    await self._clear_live_battle_snapshot()
                    await self._clear_active_boss_context()
                    if has_any_rewards and saved_notif is not None and event_key not in self._notified_victory_keys:
                        self._notified_victory_keys.add(event_key)
                        results.setdefault("victories", []).append({
                            "boss_name": meta_j.get("boss_name") or parsed.get("meta", {}).get("boss_name") or resolved_boss_name,
                            "mode": resolved_mode,
                            "rewards": parsed.get("rewards") or [],
                            "drops": parsed.get("drops") or [],
                            "completed_sets": meta_j.get("completed_sets") or [],
                            "duration_sec": meta_j.get("duration_sec"),
                            "duration_formatted": meta_j.get("duration_formatted"),
                            "event_key": event_key,
                        })

                    if active_preset:
                        active_preset = await self._advance_preset_step(active_preset.id, preset_steps)

                await self._jitter()
            except Exception as e:
                err_low = str(e).lower()
                if any(m in err_low for m in ("не побежден", "время вышло", "пораж", "defeat", "not defeated")):
                    resolved_boss_name = self._resolve_boss_name(battle, bootstrap, fallback_id=self._last_active_boss_id)
                    if resolved_boss_name == "Босс" and self._last_active_boss_name:
                        resolved_boss_name = self._last_active_boss_name
                    resolved_mode = (battle.get("mode") if isinstance(battle, dict) else None) or self._last_active_boss_mode
                    b_id = (battle.get("bossId") if isinstance(battle, dict) else None) or self._last_active_boss_id
                    b_sess_id = (battle.get("sessionId") if isinstance(battle, dict) else None) or cid or "latest"
                    snap = await self._load_live_battle_snapshot()
                    resolved_hp = resolve_defeat_boss_hp(
                        battle=battle if isinstance(battle, dict) else None,
                        snapshot=snap,
                        boss_id=b_id,
                        boss_name=resolved_boss_name,
                        mode=resolved_mode,
                    )
                    rem_hp = resolved_hp["remaining_hp"]
                    max_hp = resolved_hp["max_hp"]
                    defeat_key = f"boss_defeat_{b_sess_id}"
                    defeat_parsed = DropParser.parse_boss_defeat(
                        boss_name=resolved_boss_name,
                        mode=resolved_mode,
                        remaining_hp=rem_hp,
                        max_hp=max_hp,
                        reason="Время боя вышло, босс не повержен",
                        hp_percent=resolved_hp["hp_percent"],
                        hp_known=resolved_hp["hp_known"],
                        personal_damage=resolved_hp.get("personal_damage"),
                    )
                    defeat_parsed["event_key"] = defeat_key
                    self._sync_boss_state_immediate("defeat")
                    from bot.notifier import dispatch_notification
                    await dispatch_notification(
                        self.account_id,
                        defeat_parsed,
                        db_engine=self.db_engine,
                        state_hub=self.state_hub,
                    )
                    if defeat_key not in self._notified_victory_keys:
                        self._notified_victory_keys.add(defeat_key)
                        results.setdefault("defeats", []).append({
                            "boss_name": resolved_boss_name,
                            "mode": resolved_mode,
                            "remaining_hp": rem_hp,
                            "max_hp": max_hp,
                            "hp_percent": resolved_hp["hp_percent"],
                            "hp_known": resolved_hp["hp_known"],
                            "personal_damage": resolved_hp.get("personal_damage"),
                            "reason": "Время боя вышло, босс не повержен",
                            "event_key": defeat_key,
                        })
                    await self._clear_live_battle_snapshot()
                else:
                    logger.error(f"Ошибка сбора награды за босса: {e}")
                    results["errors"].append(f"claim_reward: {str(e)}")
                    await self._log_action("claim_boss_reward", "/api/boss/claim", 500, False, {"error": str(e)})

        return claimed_here, active_preset


    @staticmethod
    def _is_claim_not_ready(claim_res: Any) -> bool:
        """Возвращает True, если сервер еще финализирует награду за босса (not_ready / Reward is being finalized)."""
        if not isinstance(claim_res, dict):
            return False
        if claim_res.get("success") is True:
            return False
        status = str(claim_res.get("status") or "").lower().strip()
        msg = str(claim_res.get("message") or "").lower()
        if status in ("not_ready", "pending", "processing", "finalizing", "reward_processing"):
            return True
        if "being finalized" in msg or "not ready" in msg or "not_ready" in msg:
            return True
        if claim_res.get("retryAfterMs") is not None and not claim_res.get("rewards") and not claim_res.get("drops"):
            return True
        return False


    async def _claim_reward_with_retry(self, cid: Optional[str], max_retries: int = 6) -> Any:
        """Вызывает claim_reward с коротким ретраем при статусе not_ready / Reward is being finalized."""
        claim_res = await self.api.claim_reward(cid)
        attempt = 0
        while self._is_claim_not_ready(claim_res) and attempt < max_retries:
            attempt += 1
            retry_ms = claim_res.get("retryAfterMs") if isinstance(claim_res, dict) else 1500
            try:
                raw_sec = float(retry_ms or 1500) / 1000.0
            except (TypeError, ValueError):
                raw_sec = 1.5
            delay = max(1.0, min(5.0, raw_sec)) if self.enable_jitter else min(0.05, raw_sec)
            logger.info(
                f"Награда (claimId={cid}) финализируется (попытка {attempt}/{max_retries}), ждем {delay:.2f}с..."
            )
            await asyncio.sleep(delay)
            claim_res = await self.api.claim_reward(cid)
        return claim_res


    async def _fetch_wardrobe_inventory_safe(self) -> Optional[Dict[str, Any]]:
        """Безопасно запрашивает инвентарь игрока (шмот, тату, хаты) для Pre/Post-Claim Diff."""
        try:
            if self.player_api is not None and hasattr(self.player_api, "get_wardrobe_inventory"):
                inv = await self.player_api.get_wardrobe_inventory()
                return inv if isinstance(inv, dict) else None
        except Exception as e:
            logger.debug(f"Не удалось получить wardrobe inventory для diff наград: {e}")
        return None


    @staticmethod
    def _extract_wardrobe_sets(inv: Optional[Dict[str, Any]]) -> Tuple[Optional[Set[int]], Optional[Set[int]]]:
        """Извлекает множества ownedTattoos и ownedClothing из ответа get_wardrobe_inventory()."""
        if not isinstance(inv, dict):
            return None, None
        raw_tt = inv.get("ownedTattoos") if "ownedTattoos" in inv else inv.get("tattoos")
        raw_cl = inv.get("ownedClothing") if "ownedClothing" in inv else inv.get("clothing")
        tt = {int(x) for x in (raw_tt or []) if str(x).isdigit()} if raw_tt is not None else None
        cl = {int(x) for x in (raw_cl or []) if str(x).isdigit()} if raw_cl is not None else None
        return tt, cl


    @staticmethod
    def _merge_wardrobe_diff_drops(
        parsed: Dict[str, Any],
        before_inv: Optional[Dict[str, Any]],
        after_inv: Optional[Dict[str, Any]],
    ) -> int:
        if not isinstance(before_inv, dict) or not isinstance(after_inv, dict):
            return 0
        new_cl = {int(x) for x in after_inv.get("ownedClothing", []) if str(x).isdigit()} - {int(x) for x in before_inv.get("ownedClothing", []) if str(x).isdigit()}
        new_tt = {int(x) for x in after_inv.get("ownedTattoos", []) if str(x).isdigit()} - {int(x) for x in before_inv.get("ownedTattoos", []) if str(x).isdigit()}
        new_cm = {int(x) for x in after_inv.get("ownedCameras", []) if str(x).isdigit()} - {int(x) for x in before_inv.get("ownedCameras", []) if str(x).isdigit()}
        if not (new_cl or new_tt or new_cm):
            return 0
        return DropParser.merge_inventory_diff_drops(parsed, new_cl, new_tt, new_cm)


    async def _fetch_profile_snapshot_safe(self) -> Optional[Dict[str, Any]]:
        """Безопасно запрашивает профиль игрока для вычисления дельты наград до/после claim."""
        try:
            if self.player_api is not None and hasattr(self.player_api, "init_player"):
                return await self.player_api.init_player()
            http = getattr(self.api, "http", None)
            if http is not None and hasattr(http, "post"):
                resp = await http.post("/api/player/init", json={})
                if getattr(resp, "status_code", 0) == 200:
                    return resp.json()
        except Exception as e:
            logger.debug(f"Не удалось получить снимок профиля для дельты наград: {e}")
        return None


    @staticmethod
    def _extract_profile_resources(profile_data: Optional[Dict[str, Any]]) -> Dict[str, int]:
        if not isinstance(profile_data, dict):
            return {}
        p = profile_data.get("player") if isinstance(profile_data.get("player"), dict) else profile_data
        cur_sub = p.get("currencies") if isinstance(p.get("currencies"), dict) else {}
        res_sub = p.get("resources") if isinstance(p.get("resources"), dict) else {}
        out: Dict[str, int] = {}
        for key in ("cigarettes", "sugar", "rubles", "paper", "soap", "authority", "keys", "respect", "energy", "signets", "chips"):
            val = cur_sub.get(key)
            if val is None:
                val = res_sub.get(key)
            if val is None:
                val = p.get(key)
            if val is not None:
                try:
                    out[key] = int(val)
                except (TypeError, ValueError):
                    pass
        return out


    @classmethod
    def _merge_profile_delta_rewards(
        cls,
        parsed: Dict[str, Any],
        before_prof: Optional[Dict[str, Any]],
        after_prof: Optional[Dict[str, Any]],
    ) -> None:
        """Дополняет parsed['rewards'] и meta_json['rewards'] ресурсами из дельты профиля без дублирования."""
        from core.drop_parser import CURRENCY_LABELS
        before_res = cls._extract_profile_resources(before_prof)
        after_res = cls._extract_profile_resources(after_prof)
        if not before_res or not after_res:
            return
        rewards = parsed.setdefault("rewards", [])
        existing_currencies = {str(r.get("currency")) for r in rewards if isinstance(r, dict)}
        added = False
        for c_key, after_val in after_res.items():
            before_val = before_res.get(c_key)
            if before_val is None:
                continue
            delta = after_val - before_val
            if delta > 0 and c_key not in existing_currencies:
                label = CURRENCY_LABELS.get(c_key, c_key)
                rewards.append({"currency": c_key, "label": label, "amount": delta})
                existing_currencies.add(c_key)
                added = True
        if added:
            meta_j = parsed.setdefault("meta_json", {})
            meta_j["reward_lines"] = DropParser.format_boss_rewards_lines(parsed)
            meta_j["rewards"] = [
                {
                    "type": "currency",
                    "key": rw["currency"],
                    "name": rw["label"],
                    "amount": rw["amount"],
                    "icon": f"assets/icons/{rw['currency']}.webp",
                }
                for rw in rewards
            ] + [
                {
                    "type": dr.get("kind") or dr.get("type") or "item",
                    "key": str(dr.get("itemId") or dr.get("setId") or dr.get("title") or "item"),
                    "name": dr.get("title") or dr.get("name") or "Предмет",
                    "amount": 1,
                    "icon": dr.get("imageUrl") or "",
                }
                for dr in (parsed.get("drops") or [])
            ]
            if meta_j["reward_lines"]:
                parsed["subtitle"] = "Босс повержен"


    def _record_battle_start(self, battle: Optional[Dict[str, Any]]) -> None:
        if not isinstance(battle, dict):
            return
        sess_id = str(battle.get("sessionId") or "")
        start_ts: Optional[float] = None
        for key in ("startedAt", "createdAt", "startTime"):
            if battle.get(key):
                dt = parse_iso_utc(battle.get(key))
                if dt is not None:
                    start_ts = dt.timestamp()
                    break
        if start_ts is None and battle.get("endsAt") and (battle.get("durationSec") or battle.get("battleDurationSec")):
            ends_dt = parse_iso_utc(battle.get("endsAt"))
            if ends_dt is not None:
                try:
                    dur = float(battle.get("durationSec") or battle.get("battleDurationSec"))
                    start_ts = ends_dt.timestamp() - dur
                except (TypeError, ValueError):
                    pass
        if start_ts is None:
            if sess_id and sess_id in self._battle_started_at_by_session:
                start_ts = self._battle_started_at_by_session[sess_id]
            else:
                start_ts = datetime.now(timezone.utc).timestamp()
        if sess_id:
            self._battle_started_at_by_session.setdefault(sess_id, start_ts)
        self._last_battle_started_at = start_ts


    async def _save_active_boss_context(
        self,
        *,
        boss_id: Optional[Any] = None,
        boss_key: Optional[str] = None,
        boss_name: Optional[str] = None,
        mode: Optional[str] = None,
        session_id: Optional[Any] = None,
        started_at: Optional[str] = None,
    ) -> None:
        """Персистентно сохраняет контекст активного боя в BotConfig.active_boss_context_json."""
        if not self.db_engine:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        existing = await self._load_active_boss_context()
        ctx = {
            "session_id": str(session_id) if session_id is not None else existing.get("session_id"),
            "boss_id": int(boss_id) if boss_id is not None and str(boss_id).isdigit() else existing.get("boss_id"),
            "boss_key": boss_key or existing.get("boss_key"),
            "boss_name": (boss_name if boss_name and boss_name != "Босс" else None) or existing.get("boss_name"),
            "mode": mode or existing.get("mode"),
            "started_at": started_at or existing.get("started_at") or now_iso,
            "updated_at": now_iso,
        }
        try:
            async with get_session(self.db_engine) as session:
                await session.execute(
                    update(BotConfig)
                    .where(BotConfig.account_id == self.account_id)
                    .values(active_boss_context_json=ctx)
                )
        except Exception as exc:
            logger.debug("Ошибка сохранения active_boss_context_json: %s", exc)


    async def _load_active_boss_context(self) -> Dict[str, Any]:
        """Загружает персистентный контекст активного боя из BotConfig.active_boss_context_json."""
        if not self.db_engine:
            return {}
        try:
            cfg = await get_or_create_config(self.account_id, self.db_engine)
            raw = getattr(cfg, "active_boss_context_json", None)
            if isinstance(raw, str):
                raw = json.loads(raw)
            return dict(raw) if isinstance(raw, dict) else {}
        except Exception:
            return {}


    async def _clear_active_boss_context(self) -> None:
        """Очищает персистентный контекст активного боя после завершения/сбора награды."""
        if not self.db_engine:
            return
        try:
            async with get_session(self.db_engine) as session:
                await session.execute(
                    update(BotConfig)
                    .where(BotConfig.account_id == self.account_id)
                    .values(active_boss_context_json={})
                )
        except Exception as exc:
            logger.debug("Ошибка очистки active_boss_context_json: %s", exc)


    def _resolve_battle_duration(self, battle: Optional[Dict[str, Any]], session_id: Optional[Any] = None) -> Tuple[int, str]:
        start_ts: Optional[float] = None
        if isinstance(battle, dict):
            for key in ("startedAt", "createdAt", "startTime"):
                if battle.get(key):
                    dt = parse_iso_utc(battle.get(key))
                    if dt is not None:
                        start_ts = dt.timestamp()
                        break
        sess_key = str(session_id or (battle.get("sessionId") if isinstance(battle, dict) else "") or "")
        if start_ts is None and sess_key and sess_key in self._battle_started_at_by_session:
            start_ts = self._battle_started_at_by_session.pop(sess_key)
        elif sess_key:
            self._battle_started_at_by_session.pop(sess_key, None)
        if start_ts is None:
            start_ts = self._last_battle_started_at
        self._last_battle_started_at = None
        if start_ts is None:
            dur_sec = 0
        else:
            dur_sec = max(0, int(datetime.now(timezone.utc).timestamp() - start_ts))
        h = dur_sec // 3600
        m = (dur_sec % 3600) // 60
        s = dur_sec % 60
        return dur_sec, f"{h:02d}:{m:02d}:{s:02d}"


    @staticmethod
    def _apply_catalog_fallback_rewards(
        parsed: Dict[str, Any],
        *,
        boss_id: Optional[Any] = None,
        boss_name: Optional[str] = None,
        mode: Optional[str] = None,
    ) -> None:
        """Fallback на гарантированные награды из bosses_catalog.json только при 100% подтверждённой победе."""
        from core.drop_parser import CURRENCY_LABELS
        items = _load_bosses_catalog() or FALLBACK_BOSSES
        if not items:
            return
        norm_mode = _normalize_boss_mode(mode) or "pacansky"
        norm_name = str(boss_name or "").strip().lower()
        target = None
        for b in items:
            if not isinstance(b, dict):
                continue
            if boss_id is not None and b.get("id") is not None and str(b.get("id")) == str(boss_id):
                target = b
                break
            if norm_name and str(b.get("name") or b.get("title") or "").strip().lower() == norm_name:
                target = b
                break
        if not target:
            return
        modes = target.get("modes") if isinstance(target.get("modes"), dict) else {}
        m_obj = modes.get(norm_mode) if isinstance(modes.get(norm_mode), dict) else {}
        gr = m_obj.get("globalReward") or target.get("globalReward")
        if not isinstance(gr, dict):
            return
        rewards = parsed.setdefault("rewards", [])
        if gr.get("authority") and int(gr["authority"]) > 0:
            rewards.append({"currency": "authority", "label": CURRENCY_LABELS.get("authority", "Авторитет"), "amount": int(gr["authority"])})
        if gr.get("keys") and int(gr["keys"]) > 0:
            rewards.append({"currency": "keys", "label": CURRENCY_LABELS.get("keys", "Ключи"), "amount": int(gr["keys"])})
        for cur in (gr.get("currencies") or []):
            if isinstance(cur, dict):
                ck = DropParser._normalize_currency(str(cur.get("type") or cur.get("currency") or ""))
                amt = int(cur.get("amount") or 0)
                if ck and amt > 0 and not any(r["currency"] == ck for r in rewards):
                    rewards.append({"currency": ck, "label": CURRENCY_LABELS.get(ck, ck), "amount": amt})
        if rewards:
            meta_j = parsed.setdefault("meta_json", {})
            meta_j["reward_lines"] = DropParser.format_boss_rewards_lines(parsed)
            meta_j["rewards"] = [
                {
                    "type": "currency",
                    "key": rw["currency"],
                    "name": rw["label"],
                    "amount": rw["amount"],
                    "icon": f"assets/icons/{rw['currency']}.webp",
                }
                for rw in rewards
            ]
            parsed["subtitle"] = "Босс повержен (по каталогу)"


    @staticmethod
    def classify_boss_outcome(
        claim_res: Optional[Dict[str, Any]],
        *,
        last_hp: Optional[Any] = None,
        battle: Optional[Dict[str, Any]] = None,
        parsed: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Строгая классификация исхода боя с боссом: victory | defeat.
        Уровень 1: Явный вердикт сервера (в т.ч. внутри claim_res['rewards']['result']).
        Уровень 2: Наличие реальных непустых наград / истечение таймера.
        Уровень 3: Быстрые победы с hp <= 0 (без ложных побед на голом status='claimed').
        """
        res = claim_res if isinstance(claim_res, dict) else {}
        sub_dicts = [res]
        for sub_k in ("rewards", "data", "result"):
            sub_v = res.get(sub_k)
            if isinstance(sub_v, dict):
                sub_dicts.append(sub_v)

        defeat_words = ("defeat", "lose", "loss", "lost", "timeout", "expired", "failed", "escaped")
        victory_words = ("win", "victory", "won", "killed", "defeated_boss")

        # Уровень 1: Явный вердикт сервера (в т.ч. вложенный rewards.result)
        for d in sub_dicts:
            for k in ("result", "outcome", "status"):
                raw_val = d.get(k)
                if isinstance(raw_val, str):
                    val_low = raw_val.lower().strip()
                    if val_low in defeat_words:
                        return "defeat"
                    if val_low in victory_words:
                        return "victory"
            if (
                d.get("isWin") is False
                or d.get("win") is False
                or d.get("isVictory") is False
                or d.get("victory") is False
                or d.get("won") is False
                or d.get("isDefeat") is True
            ):
                return "defeat"
            if (
                d.get("isWin") is True
                or d.get("win") is True
                or d.get("isVictory") is True
                or d.get("victory") is True
                or d.get("won") is True
                or d.get("bossDefeated") is True
            ):
                return "victory"
            msg_low = f"{d.get('message') or ''} {d.get('error') or ''}".lower()
            if any(m in msg_low for m in ("time expired", "boss escaped", "you lost", "battle failed", "время вышло", "не побежден")):
                return "defeat"

        # Уровень 2: Реальные непустые награды
        has_loot = bool(parsed and ((parsed.get("rewards") or []) or (parsed.get("drops") or [])))
        if has_loot:
            return "victory"

        # Проверка истечения таймера боя
        if isinstance(battle, dict) and battle.get("endsAt"):
            ends_dt = parse_iso_utc(battle.get("endsAt"))
            if ends_dt is not None and datetime.now(timezone.utc) >= ends_dt:
                if last_hp is None or int(last_hp) > 0:
                    return "defeat"

        if last_hp is not None and int(last_hp) > 0:
            return "defeat"

        return "victory" if (last_hp is not None and int(last_hp) <= 0) else "defeat"


    @staticmethod
    def _resolve_boss_name(battle: Optional[Dict[str, Any]], bootstrap: Optional[Dict[str, Any]] = None, fallback_id: Any = None) -> str:
        b = battle if isinstance(battle, dict) else {}
        bs = bootstrap if isinstance(bootstrap, dict) else {}
        for k in ("bossName", "title", "name"):
            v = b.get(k) or bs.get(k)
            if v and str(v).strip() and str(v).strip().lower() != "босс":
                return str(v).strip()
        bid = b.get("bossId") or bs.get("bossId") or fallback_id
        if bid is not None:
            for item in (_load_bosses_catalog() or FALLBACK_BOSSES):
                if str(item.get("id")) == str(bid):
                    nm = item.get("name") or item.get("title")
                    if nm:
                        return str(nm)
            return f"Босс #{bid}"
        return "Босс"

