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
from workers.boss.melee import MELEE_CONFIG, _extract_fight_session_key


def compute_adaptive_battle_poll_interval(
    current_hp: Optional[int],
    max_hp: Optional[int],
    server_degraded: bool = False,
) -> float:
    """
    Вычисляет адаптивный интервал опроса активного боя с боссом:
    - быстрый (2.0с) при малом HP или в фазе добивания (<= 20%);
    - умеренный (4.0с) для средних боссов (<= 1_000_000 HP);
    - редкий (8.0с) для жирных боссов (> 1_000_000 HP);
    - с backoff-множителем при деградации игрового сервера.
    """
    from core.config import settings

    fast_sec = float(getattr(settings, "BOSS_ACTIVE_POLL_FAST_SEC", 2.0))
    normal_sec = float(getattr(settings, "BOSS_ACTIVE_POLL_NORMAL_SEC", 4.0))
    heavy_sec = float(getattr(settings, "BOSS_ACTIVE_POLL_HEAVY_SEC", 8.0))
    degraded_mult = float(getattr(settings, "BOSS_ACTIVE_POLL_DEGRADED_MULTIPLIER", 2.5))
    min_sec = float(getattr(settings, "BOSS_ACTIVE_POLL_MIN_SEC", 1.5))

    cur = int(current_hp) if current_hp is not None else None
    mx = int(max_hp) if max_hp is not None else None

    if (cur is not None and cur <= 50_000) or (mx is not None and mx <= 100_000):
        base = fast_sec
    elif cur is not None and mx is not None and mx > 0 and (cur / mx) <= 0.20:
        base = fast_sec
    elif mx is not None and mx <= 1_000_000:
        base = normal_sec
    else:
        base = heavy_sec

    if server_degraded:
        base *= degraded_mult

    return max(min_sec, round(base, 2))



class BossWatcherMixin:
    """BattleWatcher тики, буфер bootstrap, снимки боя и урон друзей."""

    def _publish_boss_hp_to_hub(self, state: str, battle: Dict[str, Any]) -> None:
        """Пушит свежее ХП активного босса строго в канал своего account_id в LiveStateHub."""
        if not self.state_hub or not isinstance(battle, dict):
            return
        cur_hp = battle.get("currentHp")
        max_hp = battle.get("maxHp")
        boss_entry = self.state_hub.get_slice(self.account_id, "boss")
        if boss_entry and isinstance(boss_entry.data, dict):
            patched = dict(boss_entry.data)
            sess = dict(patched.get("session") or {})
        else:
            patched = {"success": True}
            sess = dict(battle)
        sess.update({
            "currentHp": cur_hp,
            "maxHp": max_hp or sess.get("maxHp"),
            "personalDamage": battle.get("personalDamage", sess.get("personalDamage")),
            "endsAt": battle.get("endsAt", sess.get("endsAt")),
        })
        patched["session"] = sess
        patched["state"] = state
        self.state_hub.update_slice(self.account_id, "boss", patched)

    async def watch_active_battle_tick(self) -> Dict[str, Any]:
        """
        Легковесный тик мониторинга активного боя (под общим _cycle_lock):
        делает только быстрый GET /api/boss/bootstrap без тяжелых каталогов,
        обновляет HP/урон в StateHub и сигнализирует планировщику, если нужно действие
        (готовый удар, победа/сбор награды или поражение).
        """
        if self._cycle_lock.locked():
            return {"active": True, "needs_action": False, "skipped": "locked"}

        async with self._cycle_lock:
            if resolve_boss_worker_attr("server_health_monitor", server_health_monitor).is_maintenance:
                return {"active": True, "needs_action": False, "skipped": "maintenance"}
            if self.db_engine is not None or hasattr(self, "_load_fresh_boss_config"):
                try:
                    pre_cfg = await self._load_fresh_boss_config()
                    if pre_cfg is not None and not is_worker_active(pre_cfg):
                        logger.debug("BattleWatcher: планировщик на паузе/в режиме сна - пропуск bootstrap.")
                        return {"active": False, "needs_action": False, "skipped": "paused"}
                except Exception as cfg_err:
                    logger.debug("[Аккаунт %s] BattleWatcher: ошибка чтения конфигурации: %s", self.account_id, cfg_err)
            try:
                bootstrap = await self._fetch_bootstrap_ready()
            except GameMaintenanceError:
                return {"active": True, "needs_action": False, "skipped": "maintenance"}
            except Exception as e:
                logger.debug(f"BattleWatcher tick bootstrap error: {e}")
                return {"active": True, "needs_action": False, "error": str(e)}

            state, battle = self._extract_battle(bootstrap)
            cur_hp = battle.get("currentHp") if isinstance(battle, dict) else None
            max_hp = battle.get("maxHp") if isinstance(battle, dict) else None

            if state in ("reward", "reward_processing", "defeat", "lost", "timeout", "failed"):
                return {"active": True, "needs_action": True, "current_hp": cur_hp, "max_hp": max_hp}

            if state in ("active", "in_progress") and isinstance(battle, dict):
                if cur_hp is not None and int(cur_hp) <= 0:
                    return {"active": True, "needs_action": True, "current_hp": 0, "max_hp": max_hp}

                self._publish_boss_hp_to_hub(state, battle)

                await self._save_live_battle_snapshot(battle)

                now_ts = datetime.now(timezone.utc).timestamp()
                melee_ready = any(now_ts >= float(ts) for ts in self.melee_ready_at.values())
                can_auto_melee = True
                if melee_ready and self.db_engine is not None:
                    try:
                        cfg = await self._load_fresh_boss_config()
                        if cfg is not None:
                            can_auto_melee = (
                                is_worker_active(cfg)
                                and not resolve_boss_worker_attr("is_night_mode_active", is_night_mode_active)(cfg)
                                and bool(
                                    getattr(cfg, "boss_auto_melee", False)
                                    or getattr(cfg, "auto_boss_enabled", False)
                                )
                            )
                    except Exception:
                        can_auto_melee = True

                return {
                    "active": True,
                    "needs_action": bool(melee_ready and can_auto_melee),
                    "current_hp": cur_hp,
                    "max_hp": max_hp,
                }

            return {"active": False, "needs_action": False}


    def _store_bootstrap_cache(self, bootstrap: Dict[str, Any]) -> None:
        if isinstance(bootstrap, dict) and bootstrap:
            self._last_bootstrap_data = dict(bootstrap)
            self._last_bootstrap_mono = time.monotonic()


    def invalidate_bootstrap_cache(self) -> None:
        self._last_bootstrap_data = None
        self._last_bootstrap_mono = 0.0


    def _get_reusable_active_bootstrap(self) -> Optional[Dict[str, Any]]:
        if not self._last_bootstrap_data:
            return None
        ttl = max(0.0, float(settings.BOSS_BOOTSTRAP_REUSE_TTL_SEC))
        if (time.monotonic() - self._last_bootstrap_mono) >= ttl:
            return None
        state, battle = self._extract_battle(self._last_bootstrap_data)
        if state not in ("active", "in_progress") or not isinstance(battle, dict):
            return None
        cur_hp = battle.get("currentHp")
        if cur_hp is None:
            return None
        try:
            if int(cur_hp) <= 0:
                return None
        except (TypeError, ValueError):
            return None
        return dict(self._last_bootstrap_data)


    async def _fetch_bootstrap_ready(self) -> Dict[str, Any]:
        """Получает bootstrap; при промежуточном статусе 'reward_processing' ждёт и повторяет запрос."""
        bootstrap = await self.api.get_bootstrap()
        for _ in range(3):
            if not isinstance(bootstrap, dict):
                break
            state = str(bootstrap.get("state") or "").lower()
            if state != "reward_processing":
                break
            retry_ms = int(bootstrap.get("retryAfterMs") or 1000)
            wait_sec = min(2.5, max(0.2, retry_ms / 1000.0)) if self.enable_jitter else 0.01
            await asyncio.sleep(wait_sec)
            bootstrap = await self.api.get_bootstrap()
        if isinstance(bootstrap, dict):
            self._store_bootstrap_cache(bootstrap)
            return bootstrap
        return {}


    async def _save_live_battle_snapshot(
        self,
        battle: Optional[Dict[str, Any]],
        boss_name: Optional[str] = None,
        override_hp: Optional[int] = None,
    ) -> None:
        """Сохраняет последний валидный снимок живого боя (current_hp > 0, max_hp > 1) в память и SQLite."""
        if not isinstance(battle, dict):
            return
        cur_hp = int(override_hp if override_hp is not None else (battle.get("currentHp") or 0))
        max_hp = int(battle.get("maxHp") or 0)
        b_id = battle.get("bossId") or self._last_active_boss_id
        b_mode = battle.get("mode") or self._last_active_boss_mode
        b_name = boss_name or battle.get("title") or battle.get("bossName") or self._last_active_boss_name
        if max_hp <= 1:
            cat_max = resolve_catalog_boss_max_hp(boss_id=b_id, boss_name=b_name, mode=b_mode)
            if cat_max:
                max_hp = cat_max
        if cur_hp <= 0 or max_hp <= 1:
            return

        snap = {
            "boss_id": int(b_id) if b_id is not None else None,
            "boss_name": str(b_name) if b_name else None,
            "mode": str(b_mode) if b_mode else None,
            "session_id": str(battle.get("sessionId")) if battle.get("sessionId") is not None else None,
            "current_hp": cur_hp,
            "max_hp": max_hp,
            "total_damage": int(battle.get("totalDamage") or 0),
            "personal_damage": int(battle.get("personalDamage") or 0),
            "ends_at": str(battle.get("endsAt")) if battle.get("endsAt") else None,
        }
        self._last_live_battle_snapshot = snap
        if not self.db_engine:
            return
        try:
            async with get_session(self.db_engine) as session:
                stmt = select(BossBattleSnapshot).where(BossBattleSnapshot.account_id == self.account_id)
                existing = (await session.execute(stmt)).scalar_one_or_none()
                if existing is None:
                    existing = BossBattleSnapshot(account_id=self.account_id, **snap)
                    session.add(existing)
                else:
                    for k, v in snap.items():
                        setattr(existing, k, v)
                await session.commit()
        except Exception as e:
            logger.debug("Ошибка сохранения снимка боя: %s", e)


    async def _load_live_battle_snapshot(self) -> Optional[Dict[str, Any]]:
        """Загружает последний валидный снимок живого боя из памяти или SQLite."""
        if self._last_live_battle_snapshot and self._last_live_battle_snapshot.get("current_hp", 0) > 0:
            return self._last_live_battle_snapshot
        if not self.db_engine:
            return None
        try:
            async with get_session(self.db_engine) as session:
                stmt = select(BossBattleSnapshot).where(BossBattleSnapshot.account_id == self.account_id)
                row = (await session.execute(stmt)).scalar_one_or_none()
                if row and int(row.current_hp or 0) > 0 and int(row.max_hp or 0) > 1:
                    snap = {
                        "boss_id": row.boss_id,
                        "boss_name": row.boss_name,
                        "mode": row.mode,
                        "session_id": row.session_id,
                        "current_hp": int(row.current_hp),
                        "max_hp": int(row.max_hp),
                        "total_damage": int(row.total_damage or 0),
                        "personal_damage": int(row.personal_damage or 0),
                        "ends_at": row.ends_at,
                    }
                    self._last_live_battle_snapshot = snap
                    return snap
        except Exception as e:
            logger.debug("Ошибка загрузки снимка боя: %s", e)
        return None


    async def _clear_live_battle_snapshot(self) -> None:
        """Очищает снимок боя строго после фиксации его исхода."""
        self._last_live_battle_snapshot = None
        if not self.db_engine:
            return
        try:
            async with get_session(self.db_engine) as session:
                stmt = select(BossBattleSnapshot).where(BossBattleSnapshot.account_id == self.account_id)
                row = (await session.execute(stmt)).scalar_one_or_none()
                if row is not None:
                    await session.delete(row)
                    await session.commit()
        except Exception as e:
            logger.debug("Ошибка очистки снимка боя: %s", e)


    @staticmethod
    def _extract_battle(bootstrap: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, Any]]]:
        """Нормализует состояние боя из ответа /api/boss/bootstrap (session | currentBattle | activeBoss)."""
        if not isinstance(bootstrap, dict):
            return "idle", None
        state = str(bootstrap.get("state") or "idle").lower()
        battle = None
        for key in ("session", "currentBattle", "activeBoss"):
            cand = bootstrap.get(key)
            if isinstance(cand, dict) and cand:
                battle = cand
                break
        return state, battle


    async def record_friends_damage(
        self,
        bootstrap: Dict[str, Any],
        boss_session_id: Optional[str] = None,
        boss_id: Optional[int] = None,
        *,
        force: bool = False,
    ) -> int:
        """
        Сбор и дедуплицированная запись реального урона друзей по boss_session_id
        в BossFriendDamageLog и обновление FriendStats.
        """
        if not self.db_engine:
            return 0

        state, session_data = self._extract_battle(bootstrap)
        session_data = session_data or {}
        sess_id = (
            boss_session_id
            or session_data.get("sessionId")
            or session_data.get("id")
            or bootstrap.get("sessionId")
            or bootstrap.get("claimId")
        )
        if not sess_id:
            b_id = boss_id or session_data.get("bossId") or bootstrap.get("bossId") or 0
            t_start = session_data.get("startedAt") or bootstrap.get("generatedAt") or ""
            sess_id = f"{b_id}:{t_start}" if t_start else None

        if not sess_id:
            return 0

        b_id_int = boss_id or session_data.get("bossId") or bootstrap.get("bossId")
        try:
            b_id_int = int(b_id_int) if b_id_int is not None else None
        except (ValueError, TypeError):
            b_id_int = None

        cur_hp = session_data.get("hp") if session_data.get("hp") is not None else session_data.get("currentHp")
        hp_finished = False
        if cur_hp is not None:
            try:
                hp_finished = int(cur_hp) <= 0
            except (TypeError, ValueError):
                hp_finished = False
        is_battle_finished = (
            state in ("reward", "reward_processing", "defeat", "lost", "timeout", "failed")
            or hp_finished
            or bool(boss_session_id is not None or bootstrap.get("hasReward"))
        )

        if not force and not is_battle_finished:
            has_ui = bool(
                self.state_hub
                and hasattr(self.state_hub, "has_active_subscribers")
                and self.state_hub.has_active_subscribers(self.account_id)
            )
            interval_sec = float(
                settings.BOSS_FRIEND_DAMAGE_UI_INTERVAL_SEC
                if has_ui
                else settings.BOSS_FRIEND_DAMAGE_BG_INTERVAL_SEC
            )
            if (
                self._last_friend_dmg_sess_id == str(sess_id)
                and (time.monotonic() - self._last_friend_dmg_mono) < interval_sec
            ):
                return 0

        friend_damage_items: List[Dict[str, Any]] = []
        try:
            fd_res = await self.api.get_friend_damage()
            self._last_friend_dmg_sess_id = str(sess_id)
            self._last_friend_dmg_mono = time.monotonic()
            if isinstance(fd_res, dict):
                items = fd_res.get("items") or fd_res.get("damage") or []
                if isinstance(items, list):
                    friend_damage_items.extend(items)
            elif isinstance(fd_res, list):
                friend_damage_items.extend(fd_res)
        except Exception as e:
            logger.debug(f"Не удалось получить friend_damage от API: {e}")

        reward_data = bootstrap.get("reward") or {}
        fd_obj = bootstrap.get("friendDamage") if isinstance(bootstrap.get("friendDamage"), dict) else {}
        top_dmg = (
            fd_obj.get("items")
            or reward_data.get("topDamage")
            or bootstrap.get("topDamage")
            or bootstrap.get("friendDamageItems")
            or []
        )
        if isinstance(top_dmg, list):
            friend_damage_items.extend(top_dmg)

        if not friend_damage_items:
            return 0

        user_damage_map: Dict[int, Dict[str, Any]] = {}
        for item in friend_damage_items:
            if not isinstance(item, dict):
                continue
            uid = item.get("userId") or item.get("id")
            if not uid:
                continue
            try:
                uid_int = int(uid)
            except (ValueError, TypeError):
                continue

            dmg = int(item.get("damage") or item.get("totalDamage") or item.get("recordedDamage") or 0)
            if dmg <= 0:
                continue

            existing = user_damage_map.get(uid_int)
            if existing is None or dmg > existing["damage"]:
                user_damage_map[uid_int] = {
                    "damage": dmg,
                    "nickname": item.get("nickname") or item.get("name"),
                    "photoUrl": item.get("photoUrl") or item.get("avatarUrl"),
                }

        if not user_damage_map:
            return 0

        now = datetime.utcnow()
        updated_friends = 0

        try:
            uids = list(user_damage_map.keys())
            async with get_session(self.db_engine) as session:
                logs_rows = (
                    await session.execute(
                        select(BossFriendDamageLog).where(
                            BossFriendDamageLog.account_id == self.account_id,
                            BossFriendDamageLog.boss_session_id == str(sess_id),
                            BossFriendDamageLog.user_id.in_(uids),
                        )
                    )
                ).scalars().all()
                logs_by_uid = {int(r.user_id): r for r in logs_rows}

                fs_rows = (
                    await session.execute(
                        select(FriendStats).where(
                            FriendStats.account_id == self.account_id,
                            FriendStats.user_id.in_(uids),
                        )
                    )
                ).scalars().all()
                fs_by_uid = {int(r.user_id): r for r in fs_rows}

                from core.models import Account as _Acc
                acc_row = (await session.execute(select(_Acc.game_user_id).where(_Acc.id == self.account_id))).scalar_one_or_none()
                self_guid = int(acc_row) if acc_row else None

                log_upsert_rows = []
                fs_insert_rows = []

                for uid_int, data in user_damage_map.items():
                    current_dmg = data["damage"]
                    nick = data["nickname"]
                    photo = data["photoUrl"]

                    log_entry = logs_by_uid.get(uid_int)
                    if not log_entry:
                        is_new_hit = True
                        delta = current_dmg
                        log_upsert_rows.append({
                            "account_id": self.account_id,
                            "boss_session_id": str(sess_id),
                            "boss_id": b_id_int,
                            "user_id": uid_int,
                            "recorded_damage": current_dmg,
                            "created_at": now,
                            "updated_at": now,
                        })
                    else:
                        is_new_hit = False
                        delta = max(0, current_dmg - int(log_entry.recorded_damage or 0))
                        if delta > 0:
                            log_upsert_rows.append({
                                "account_id": self.account_id,
                                "boss_session_id": str(sess_id),
                                "boss_id": b_id_int,
                                "user_id": uid_int,
                                "recorded_damage": current_dmg,
                                "created_at": getattr(log_entry, "created_at", None) or now,
                                "updated_at": now,
                            })

                    f_stat = fs_by_uid.get(uid_int)
                    if not f_stat:
                        fs_insert_rows.append({
                            "account_id": self.account_id,
                            "user_id": uid_int,
                            "nickname": nick or f"Игрок {uid_int}",
                            "photo_url": photo,
                            "level": 0,
                            "authority": 0,
                            "prev_authority": 0,
                            "biceps": 0,
                            "talents": 0,
                            "poison_damage": 0,
                            "gunshot_damage": 0,
                            "knife_damage": 0,
                            "total_damage_to_my_bosses": delta,
                            "boss_hits_count": 1 if is_new_hit else 0,
                            "last_boss_hit_at": now if delta > 0 or is_new_hit else None,
                            "last_active_at": now,
                            "is_whitelisted": False,
                            "is_current_friend": True,
                            "first_seen_at": now,
                            "updated_at": now,
                        })
                    else:
                        if nick and (not f_stat.nickname or f_stat.nickname.startswith("Игрок")):
                            f_stat.nickname = nick
                        if photo:
                            f_stat.photo_url = photo
                        if is_new_hit:
                            f_stat.boss_hits_count = int(f_stat.boss_hits_count or 0) + 1
                        if delta > 0:
                            f_stat.total_damage_to_my_bosses = int(f_stat.total_damage_to_my_bosses or 0) + delta
                            f_stat.last_boss_hit_at = now
                            f_stat.last_active_at = now
                        f_stat.updated_at = now

                    updated_friends += 1

                bind = session.get_bind()
                dialect_name = str(getattr(getattr(bind, "dialect", None), "name", "postgresql") or "postgresql").lower()
                if dialect_name == "sqlite":
                    from sqlalchemy.dialects.sqlite import insert as _dialect_insert
                else:
                    from sqlalchemy.dialects.postgresql import insert as _dialect_insert
                from sqlalchemy import case as _sa_case

                if log_upsert_rows:
                    stmt_ins = _dialect_insert(BossFriendDamageLog).values(log_upsert_rows)
                    stmt_upsert = stmt_ins.on_conflict_do_update(
                        index_elements=["account_id", "boss_session_id", "user_id"],
                        set_={
                            "recorded_damage": _sa_case(
                                (stmt_ins.excluded.recorded_damage > BossFriendDamageLog.recorded_damage, stmt_ins.excluded.recorded_damage),
                                else_=BossFriendDamageLog.recorded_damage,
                            ),
                            "updated_at": stmt_ins.excluded.updated_at,
                        },
                    )
                    await session.execute(stmt_upsert)

                if fs_insert_rows:
                    stmt_fs_ins = _dialect_insert(FriendStats).values(fs_insert_rows)
                    stmt_fs_upsert = stmt_fs_ins.on_conflict_do_update(
                        index_elements=["account_id", "user_id"],
                        set_={
                            "total_damage_to_my_bosses": FriendStats.total_damage_to_my_bosses + stmt_fs_ins.excluded.total_damage_to_my_bosses,
                            "boss_hits_count": FriendStats.boss_hits_count + stmt_fs_ins.excluded.boss_hits_count,
                            "last_boss_hit_at": _sa_case(
                                (stmt_fs_ins.excluded.last_boss_hit_at.isnot(None), stmt_fs_ins.excluded.last_boss_hit_at),
                                else_=FriendStats.last_boss_hit_at,
                            ),
                            "last_active_at": stmt_fs_ins.excluded.last_active_at,
                            "updated_at": stmt_fs_ins.excluded.updated_at,
                        },
                    )
                    await session.execute(stmt_fs_upsert)

                await session.commit()

                friends_dmg_total = sum(
                    int(d["damage"])
                    for uid_k, d in user_damage_map.items()
                    if self_guid is None or uid_k != self_guid
                )
            from core.daily_stats import record_daily_friends_damage
            await record_daily_friends_damage(
                self.account_id,
                str(sess_id),
                friends_dmg_total,
                engine=self.db_engine,
            )
        except Exception as e:
            logger.warning(f"Ошибка записи урона друзей по боссу: {e}")

        return updated_friends

