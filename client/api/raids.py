import asyncio
import logging
import math
import random
import re
import time
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional, Set

import httpx
from sqlalchemy import select, func, or_

from client.api.social import (
    SocialAPI,
    _has_explicit_obshak_field,
    calculate_level_from_authority,
    extract_player_combat_stats,
    parse_obshak_info,
)
from core.database import get_session
from core.models import SentFriendRequest, TrackedCandidate, BotConfig

logger = logging.getLogger(__name__)
_GLOBAL_DISCOVERY_LOCK = asyncio.Lock()
_GLOBAL_DISCOVERY_CURSOR_LOCK = asyncio.Lock()
_GLOBAL_DISCOVERY_LAST_RUN_MONO: float = 0.0
GLOBAL_DISCOVERY_COOLDOWN_SEC: float = 240.0
_GLOBAL_ENRICHMENT_LOCK = asyncio.Lock()
_IN_FLIGHT_ENRICHMENT_IDS: Set[int] = set()
_DUNGEON_ENDPOINT_COOLDOWNS: Dict[tuple[int, str], float] = {}
_DUNGEON_404_COOLDOWN_SEC = 3600.0
_DUNGEON_403_COOLDOWN_SEC = 6 * 3600.0


def _get_dungeon_cd_key(social_api: Any, endpoint_name: str) -> tuple[int, str]:
    acc_id = (
        getattr(getattr(getattr(social_api, "http", None), "auth_provider", None), "account_id", None)
        or id(social_api)
    )
    return (int(acc_id), str(endpoint_name))


def _is_dungeon_endpoint_on_cooldown(social_api: Any, endpoint_name: str) -> bool:
    now_m = time.monotonic()
    key = _get_dungeon_cd_key(social_api, endpoint_name)
    until = _DUNGEON_ENDPOINT_COOLDOWNS.get(key, 0.0)
    return until > now_m


def _handle_dungeon_endpoint_error(social_api: Any, endpoint_name: str, exc: Exception) -> None:
    if type(exc).__name__ == "GameClientClosedError":
        logger.info("[DISCOVERY] HTTP-клиент аккаунта остановлен при запросе %s", endpoint_name)
        return
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    key = _get_dungeon_cd_key(social_api, endpoint_name)
    now_m = time.monotonic()
    if status_code == 404:
        _DUNGEON_ENDPOINT_COOLDOWNS[key] = now_m + _DUNGEON_404_COOLDOWN_SEC
        logger.info("[DISCOVERY] %s вернул 404 для account_id=%s - установлен кулдаун 60 мин.", endpoint_name, key[0])
        return
    if status_code == 403:
        _DUNGEON_ENDPOINT_COOLDOWNS[key] = now_m + _DUNGEON_403_COOLDOWN_SEC
        logger.info("[DISCOVERY] %s вернул 403 - установлен кулдаун 6 ч.", endpoint_name)
        return
    logger.debug("[DISCOVERY] Ошибка запроса %s: %s", endpoint_name, exc)


def parse_damage_string(val_str: str) -> int:
    """Парсит строковый урон вида '600кк', '1.5ккк', '750т', '100m' в число."""
    if not val_str:
        return 0
    clean = str(val_str).lower().replace(" ", "").replace(",", ".")

    # 1. Сначала ищем число с явным суффиксом урона (ккк, млрд, b, кк, млн, m, к, тыс, t)
    m = re.search(r"([\d\.]+)\s*(ккк|млрд|b|кк|млн|m|к|тыс|t)", clean)
    if m:
        num = float(m.group(1))
        unit = m.group(2)
        if unit in ("ккк", "млрд", "b"):
            return int(num * 1_000_000_000)
        elif unit in ("кк", "млн", "m"):
            return int(num * 1_000_000)
        elif unit in ("к", "тыс", "t"):
            return int(num * 1_000)
        return int(num)

    # 2. Фолбэк: если суффикса нет, отрезаем начальную нумерацию списка вида "1.", "2)"
    clean_no_index = re.sub(r"^\d+[\.\)]", "", clean).strip()
    m2 = re.search(r"(\d+)", clean_no_index)
    if m2:
        return int(m2.group(1))
    return 0


# Реалистичные тиры авторитета для парсера кандидатов и бригад
PARSER_TIER_PRESETS: Dict[str, tuple[int, int]] = {
    "accessible": (0, 2_000_000),
    "mid": (200_000, 15_000_000),
    "top": (15_000_000, 0),
    "custom": (0, 0),
}


def resolve_authority_bounds(
    tier: Optional[str] = None,
    min_authority: int = 0,
    max_authority: int = 0,
) -> tuple[int, int]:
    """Разрешает границы авторитета из тира парсера и ручных порогов."""
    t_norm = str(tier or "accessible").lower().strip()
    if t_norm != "custom" and t_norm in PARSER_TIER_PRESETS and int(min_authority or 0) == 0 and int(max_authority or 0) == 0:
        return PARSER_TIER_PRESETS[t_norm]
    return max(0, int(min_authority or 0)), max(0, int(max_authority or 0))


def compute_candidate_score(
    cand: TrackedCandidate,
    now: datetime,
    min_damage: int = 0,
    max_damage: int = 0,
) -> int:
    """
    Балльная система ранжирования Candidate Score:
    - Свежие (< 6ч) кандидаты из tg_channel и news_ad получают наивысший приоритет.
    - Высокий вес игрокам с ростом боевого урона (damage_delta > 0) и активностью в лагере.
    - Бонус окну достижимости (Sweet Spot min_damage..max_damage).
    - Легкий логарифмический бонус за абсолютный урон.
    """
    score = 0
    age_hours = max(0.0, (now - (cand.last_seen_at or now)).total_seconds() / 3600.0)

    # 1. Теплые источники (игрок сам ищет друзей прямо сейчас)
    if cand.source == "tg_channel":
        score += 5000 if age_hours <= 6 else (2500 if age_hours <= 24 else 500)
    elif cand.source == "news_ad":
        score += 4500 if age_hours <= 6 else (2000 if age_hours <= 24 else 400)
    elif cand.source == "import":
        score += 3500 if age_hours <= 24 else 500

    # 2. Реальная боевая активность (рост урона по боссам)
    dmg_delta = cand.damage_delta or 0
    if dmg_delta > 0:
        score += 2500 + min(2000, int(dmg_delta // 10_000))
    elif cand.is_active_recently:
        score += 800

    # 3. Активность в бригаде и боевые статы
    if (cand.camp_activity or 0) > 0:
        score += 600
    weapon_sum = (cand.poison_damage or 0) + (cand.gunshot_damage or 0) + (cand.knife_damage or 0)
    if weapon_sum > 0:
        score += min(1500, weapon_sum // 5)

    # 4. Окно достижимости (Sweet Spot)
    tot_dmg = cand.total_damage or 0
    if min_damage > 0 and max_damage > 0 and min_damage <= tot_dmg <= max_damage:
        score += 1500

    # 5. Легкий бонус за абсолютный урон (логарифмический)
    if tot_dmg > 0:
        score += min(1000, int(math.log10(tot_dmg + 1) * 100))

    return score


class OutreachRateGuard:
    """
    Централизованный контроль лимитов и предохранитель (Circuit Breaker)
    для исходящих заявок в друзья и сканирований.
    """

    def __init__(self):
        self._circuit_open: bool = False
        self._circuit_reason: str = ""
        self._circuit_reset_at: float = 0.0
        self._consecutive_errors: int = 0
        self._last_guild_scan: float = 0.0
        self._last_tg_scan: float = 0.0
        self._last_weekly_top_scan: float = 0.0
        self._last_news_scan: float = 0.0

    def trip_circuit_breaker(self, reason: str, cooldown_seconds: int) -> None:
        """Активация предохранителя с заданной паузой."""
        self._circuit_open = True
        self._circuit_reason = reason
        self._circuit_reset_at = time.time() + cooldown_seconds
        logger.warning(f"Предохранитель (Circuit Breaker) АКТИВИРОВАН: {reason}. Пауза: {cooldown_seconds} сек.")

    def is_circuit_open(self) -> bool:
        """Проверка, активен ли предохранитель (с авто-сбросом по истечении времени)."""
        if self._circuit_open:
            if time.time() >= self._circuit_reset_at:
                self._circuit_open = False
                self._circuit_reason = ""
                self._consecutive_errors = 0
                return False
            return True
        return False

    def record_error(self, status_code: int) -> None:
        """Регистрация ошибки API (429 или подряд идущих 4xx/5xx)."""
        if status_code == 429:
            self.trip_circuit_breaker("429 Too Many Requests (cooldown 60 min)", 3600)
        elif status_code in (400, 401, 403, 500, 502, 503, 504):
            self._consecutive_errors += 1
            if self._consecutive_errors >= 3:
                self.trip_circuit_breaker("3 подряд ошибки API (cooldown 10 min)", 600)

    def record_success(self) -> None:
        """Сброс счетчика последовательных ошибок при успехе."""
        self._consecutive_errors = 0

    def record_friends_limit_reached(self) -> None:
        """Активация предохранителя на 24 часа при ответе игры о лимите друзей."""
        self.trip_circuit_breaker("Достигнут лимит друзей игры (cooldown 24ч)", 86400)

    async def get_daily_sent_count(self, account_id: int, db_engine: Any) -> int:
        """Единый подсчет отправленных заявок за последние 24 часа через social_repo (обе таблицы, sent + accepted)."""
        if not db_engine:
            raise RuntimeError("db_engine is required for quota check")
        from core.db.social_repo import count_outreach_sent_last_24h
        return await count_outreach_sent_last_24h(account_id=account_id, engine=db_engine)

    async def can_send(
        self,
        account_id: int,
        daily_limit: int,
        db_engine: Any,
    ) -> tuple[bool, int, Optional[str]]:
        """
        Проверка возможности отправки заявки в друзья (fail-closed при ошибке БД).
        Возвращает (allowed, remaining, reason).
        """
        if self.is_circuit_open():
            rem_sec = int(max(0, self._circuit_reset_at - time.time()))
            return False, 0, f"Предохранитель активен: {self._circuit_reason}. До сброса: {rem_sec} сек."

        effective_limit = max(1, int(daily_limit or 100))
        try:
            sent = await self.get_daily_sent_count(account_id, db_engine)
        except Exception as e:
            logger.warning(f"Ошибка подсчета суточных заявок (fail-closed): {e}")
            return False, 0, f"Ошибка проверки суточного лимита заявок: {e}"
        if sent >= effective_limit:
            return False, 0, f"Суточный лимит заявок исчерпан ({sent}/{effective_limit})"

        remaining = max(0, effective_limit - sent)
        return True, remaining, None

    def can_scan_guilds(self, force: bool = False) -> tuple[bool, int]:
        """Проверка кулдауна сканирования бригад (300 сек)."""
        if force:
            return True, 0
        now = time.time()
        elapsed = now - self._last_guild_scan
        if elapsed < 300:
            return False, int(300 - elapsed)
        return True, 0

    def record_guild_scan(self) -> None:
        self._last_guild_scan = time.time()

    def can_scan_tg(self, force: bool = False) -> tuple[bool, int]:
        """Проверка кулдауна сканирования TG-каналов (900 сек)."""
        if force:
            return True, 0
        now = time.time()
        elapsed = now - self._last_tg_scan
        if elapsed < 900:
            return False, int(900 - elapsed)
        return True, 0

    def record_tg_scan(self) -> None:
        self._last_tg_scan = time.time()

    def can_scan_weekly_top(self, force: bool = False) -> tuple[bool, int]:
        """Проверка кулдауна сканирования топа (900 сек)."""
        if force:
            return True, 0
        now = time.time()
        elapsed = now - self._last_weekly_top_scan
        if elapsed < 900:
            return False, int(900 - elapsed)
        return True, 0

    def record_weekly_top_scan(self) -> None:
        self._last_weekly_top_scan = time.time()

    def can_scan_news(self, force: bool = False) -> tuple[bool, int]:
        """Проверка кулдауна сканирования новостей (600 сек)."""
        if force:
            return True, 0
        now = time.time()
        elapsed = now - self._last_news_scan
        if elapsed < 600:
            return False, int(600 - elapsed)
        return True, 0

    def record_news_scan(self) -> None:
        self._last_news_scan = time.time()

    async def get_safety_status(
        self,
        account_id: int,
        daily_limit: int,
        db_engine: Any,
    ) -> Dict[str, Any]:
        """Получение сводки статуса безопасности и лимитов."""
        circuit_open = self.is_circuit_open()
        effective_limit = max(1, int(daily_limit or 100))
        sent = await self.get_daily_sent_count(account_id, db_engine)
        remaining = max(0, effective_limit - sent)
        _, g_cd = self.can_scan_guilds()
        _, tg_cd = self.can_scan_tg()
        _, top_cd = self.can_scan_weekly_top()
        _, news_cd = self.can_scan_news()

        reset_iso = None
        if circuit_open and self._circuit_reset_at > 0:
            reset_iso = datetime.utcfromtimestamp(self._circuit_reset_at).isoformat()

        return {
            "sentLast24h": sent,
            "dailyLimit": effective_limit,
            "remaining24h": remaining,
            "circuitOpen": circuit_open,
            "circuitReason": self._circuit_reason if circuit_open else "",
            "circuitResetAt": reset_iso,
            "guildScanCooldownSec": g_cd,
            "tgScanCooldownSec": tg_cd,
            "weeklyTopCooldownSec": top_cd,
            "newsScanCooldownSec": news_cd,
        }


from core.db.social_repo import _extract_camp_activity, _safe_int


def _extract_guild_list(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        items = raw.get("items") or raw.get("list") or raw.get("guilds") or raw.get("data") or []
    else:
        items = []
    if not isinstance(items, list):
        return []
    return [g for g in items if isinstance(g, dict) and _safe_int(g.get("guildId") or g.get("id")) > 0]


def _extract_guild_members(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        nested_guild = raw.get("guild")
        nested_members = nested_guild.get("members") if isinstance(nested_guild, dict) else None
        items = (
            raw.get("members")
            or nested_members
            or raw.get("players")
            or raw.get("users")
            or raw.get("items")
            or raw.get("list")
            or raw.get("data")
            or []
        )
    else:
        items = []
    if not isinstance(items, list):
        return []
    return [m for m in items if isinstance(m, dict)]


async def _fetch_guild_members_with_retry(social_api: Any, gid: int, max_retries: int = 2) -> Any:
    """Запрашивает участников бригады с экспоненциальным backoff/jitter при 429/502-504/таймаутах."""
    from client.api.social import SocialAPI
    from client.auth_provider import AuthError
    from client.http_client import GameClientClosedError
    from core.server_health import GameMaintenanceError

    use_no_retry = type(social_api) is SocialAPI
    for attempt in range(max_retries + 1):
        try:
            if use_no_retry:
                return await social_api.get_guild_members(gid, max_retries=0)
            return await social_api.get_guild_members(gid)
        except (AuthError, GameMaintenanceError, GameClientClosedError):
            raise
        except Exception as err:
            status_code = None
            retry_after = None
            resp = getattr(err, "response", None)
            if resp is not None:
                status_code = getattr(resp, "status_code", None)
                hdrs = getattr(resp, "headers", None)
                if hdrs:
                    ra_raw = hdrs.get("Retry-After")
                    if ra_raw is not None:
                        try:
                            retry_after = float(str(ra_raw).strip())
                        except (TypeError, ValueError):
                            retry_after = None
            err_str = str(err).lower()
            is_retryable = (
                isinstance(err, (asyncio.TimeoutError, TimeoutError))
                or status_code in (429, 502, 503, 504)
                or any(tok in err_str for tok in ("429", "too many requests", "timeout", "502", "503", "504"))
            )
            if not is_retryable or attempt >= max_retries:
                raise
            base_delay = (1.5 * (2 ** attempt)) + random.uniform(0.15, 0.55)
            delay = min(15.0, max(base_delay, retry_after or 0.0))
            logger.warning(
                "Повтор запроса участников бригады %s (попытка %d/%d) через %.2fс: %s",
                gid,
                attempt + 1,
                max_retries + 1,
                delay,
                err,
            )
            await asyncio.sleep(delay)


class RaidsAPI:
    """
    Клиент-агрегатор для раздела «Рейды и Новости»:
    1. Игровой радар активных дамагеров из официального API игры (GET /api/weekly-top/top)
       и локальной базы TrackedCandidate с детектором роста за 6-24ч.
    2. Сканер активных бригад (GET /api/guild/recruitment/list, GET /api/guild/{id}/members).
    3. Парсер текстовых постов рейдов из Telegram-каналов и чатов.
    """

    def __init__(self, external_token: Optional[str] = None):
        self.external_token = external_token
        self._news_cache: Optional[Dict[str, Any]] = None
        self._news_cache_time: float = 0
        self._raids_cache: Optional[Dict[str, Any]] = None
        self._raids_cache_time: float = 0
        self.rate_guard = OutreachRateGuard()
        self._guild_cursor: int = 0

    async def get_news(self, limit: int = 20, force_refresh: bool = False) -> Dict[str, Any]:
        """Возвращает пустую ленту (внешний ProPrisonBot удален; новости читаются через news_feed_service)."""
        return {"posts": []}

    async def get_raids(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Возвращает базовый локальный контейнер рейдов (без внешнего ProPrisonBot)."""
        return {
            "sourceStatus": "ok",
            "sourceMessage": "Рейды из Telegram-каналов и радар активных игроков",
            "isPaywalled": False,
            "raids": [],
        }

    async def scan_active_guilds(
        self,
        social_api: SocialAPI,
        db_engine: Any,
        account_id: int = 1,
        max_guilds: int = 20,
        delay_range: tuple[float, float] = (0.25, 0.55),
        force: bool = False,
        tier: str = "accessible",
        min_authority: int = 0,
        max_authority: int = 0,
        rescan_ttl_sec: int = 24 * 3600,
    ) -> Dict[str, Any]:
        """
        Автономный игровой сканер активных бригад с глобальным персистентным курсором и TTL:
        1. Проверяет кулдаун (300с) и предохранитель 429.
        2. Собирает список бригад из /api/guild/recruitment/list и /api/dungeons/guild-damage.
        3. Фильтрует уже недавно просканированные бригады (TTL 24ч) и выбирает до max_guilds с ротацией.
        4. Запрашивает участников каждой бригады /api/guild/{id}/members.
        5. Пачкой сохраняет кандидатов через bulk_upsert_tracked_candidates и обновляет глобальный курсор.
        """
        from core.db.social_repo import (
            bulk_upsert_tracked_candidates,
            get_discovery_cursor_state,
            save_discovery_cursor_state,
        )

        can_run, rem_cd = self.rate_guard.can_scan_guilds(force=force)
        if not can_run:
            return {
                "success": False,
                "status": "cooldown",
                "cooldownSeconds": rem_cd,
                "message": f"Кулдаун сканирования бригад: подождите {rem_cd} сек перед повторным запуском.",
            }
        if self.rate_guard.is_circuit_open() and not force:
            return {
                "success": False,
                "status": "circuit_open",
                "message": "Сканирование бригад временно на паузе (защита от 429).",
            }

        raw_guilds: List[Any] = []
        try:
            rec_res = await social_api.get_recruitment_list(limit=100)
            if isinstance(rec_res, list):
                raw_guilds.extend(rec_res)
            elif isinstance(rec_res, dict):
                data_part = rec_res.get("data")
                if isinstance(data_part, list):
                    raw_guilds.extend(data_part)
                else:
                    raw_guilds.extend(
                        rec_res.get("items")
                        or rec_res.get("list")
                        or rec_res.get("guilds")
                        or []
                    )
        except Exception as e:
            logger.warning("[DISCOVERY] Ошибка получения списка набора бригад: %s", e)

        if hasattr(social_api, "get_dungeon_guild_damage"):
            if _is_dungeon_endpoint_on_cooldown(social_api, "guild_damage"):
                logger.debug("[DISCOVERY] Пропуск /api/dungeons/guild-damage: активен кулдаун")
            else:
                try:
                    dg_res = await social_api.get_dungeon_guild_damage(top_n=50)
                    if isinstance(dg_res, dict):
                        dg_items = dg_res.get("items") or dg_res.get("guilds") or dg_res.get("data") or []
                        if isinstance(dg_items, list):
                            raw_guilds.extend(dg_items)
                    elif isinstance(dg_res, list):
                        raw_guilds.extend(dg_res)
                except Exception as e:
                    _handle_dungeon_endpoint_error(social_api, "guild_damage", e)

        guild_by_id: Dict[int, Dict[str, Any]] = {}
        for g in raw_guilds:
            if not isinstance(g, dict):
                continue
            gid = _safe_int(g.get("guildId") or g.get("id"))
            if gid <= 0:
                continue
            gname = g.get("name") or g.get("guildName") or f"Бригада #{gid}"
            m_count = _safe_int(g.get("membersCount") or g.get("memberCount") or g.get("members") or 0)
            emblem = g.get("emblem") if isinstance(g.get("emblem"), dict) else {}
            g_level = _safe_int(g.get("level") or emblem.get("lvl") or 1, 1)
            max_members = max(1, _safe_int(g.get("maxMembers") or 50, 50))
            prev_g = guild_by_id.get(gid)
            if prev_g is None or m_count > prev_g["membersCount"]:
                guild_by_id[gid] = {
                    "guildId": gid,
                    "name": str(gname),
                    "membersCount": m_count,
                    "level": g_level,
                    "hasOpenSlots": m_count < max_members,
                }

        guild_items = list(guild_by_id.values())
        if not guild_items:
            return {
                "success": True,
                "status": "no_guilds",
                "scannedGuilds": 0,
                "totalSeen": 0,
                "newAdded": 0,
                "message": "Бригады для сканирования не найдены в ответе игры.",
            }

        t_norm = str(tier or "accessible").lower().strip()
        if t_norm == "accessible":
            tiered_guilds = [g for g in guild_items if g["membersCount"] >= 2 and g["level"] <= 40]
            guild_items.sort(key=lambda x: (not x["hasOpenSlots"], x["level"], -x["membersCount"], x["guildId"]))
            valid_guilds = tiered_guilds if len(tiered_guilds) >= 3 else guild_items
        elif t_norm == "mid":
            tiered_guilds = [g for g in guild_items if g["membersCount"] >= 2 and 10 <= g["level"] <= 50]
            guild_items.sort(key=lambda x: (-x["level"], -x["membersCount"], x["guildId"]))
            valid_guilds = tiered_guilds if len(tiered_guilds) >= 3 else guild_items
        else:
            guild_items.sort(key=lambda x: (-x["level"], -x["membersCount"], x["guildId"]))
            valid_guilds = guild_items

        # Короткая критическая секция: только чтение/резервирование среза и сдвиг курсора (без сети и сна)
        async with _GLOBAL_DISCOVERY_CURSOR_LOCK:
            cursor_state = await get_discovery_cursor_state(db_engine) if db_engine else {"guild_cursor": self._guild_cursor, "guild_scanned_at": {}}
            cursor = int(cursor_state.get("guild_cursor") or self._guild_cursor or 0)
            scanned_map: Dict[str, float] = dict(cursor_state.get("guild_scanned_at") or {})
            now_ts = time.time()

            total_g = len(valid_guilds)
            if cursor >= total_g:
                cursor = 0

            # Выбираем до max_guilds, пропуская недавно просканированные (TTL)
            selected_guilds: List[Dict[str, Any]] = []
            last_selected_pos: Optional[int] = None
            checked = 0
            idx_pos = cursor
            while checked < total_g and len(selected_guilds) < max_guilds:
                pos_mod = idx_pos % total_g
                g_cand = valid_guilds[pos_mod]
                last_ts = float(scanned_map.get(str(g_cand["guildId"])) or 0.0)
                if rescan_ttl_sec <= 0 or (now_ts - last_ts) >= rescan_ttl_sec:
                    selected_guilds.append(g_cand)
                    last_selected_pos = pos_mod
                idx_pos = (idx_pos + 1) % total_g
                checked += 1

            # Если все бригады в пределах TTL - все равно берем следующий срез по курсору, не простаивая
            if not selected_guilds:
                count_to_scan = min(max_guilds, total_g)
                selected_guilds = [valid_guilds[(cursor + i) % total_g] for i in range(count_to_scan)]
                next_cursor = (cursor + count_to_scan) % total_g
            else:
                next_cursor = ((last_selected_pos if last_selected_pos is not None else cursor) + 1) % total_g

            self._guild_cursor = next_cursor
            for g_sel in selected_guilds:
                scanned_map[str(g_sel["guildId"])] = now_ts
            if db_engine:
                cursor_state["guild_cursor"] = next_cursor
                cursor_state["guild_scanned_at"] = scanned_map
                await save_discovery_cursor_state(cursor_state, db_engine)

        # Сетевые запросы и паузы выполняются строго вне _GLOBAL_DISCOVERY_CURSOR_LOCK
        scanned_count = 0
        total_seen = 0
        total_new_added = 0
        rate_limited = False
        collected_players: List[Dict[str, Any]] = []
        scanned_gids_ts: Dict[str, float] = {}

        for idx, g_info in enumerate(selected_guilds):
            if idx > 0 and delay_range[1] > 0:
                await asyncio.sleep(random.uniform(delay_range[0], delay_range[1]))

            gid = g_info["guildId"]
            try:
                m_res = await _fetch_guild_members_with_retry(social_api, gid)
                members = _extract_guild_members(m_res)
            except Exception as e:
                resp = getattr(e, "response", None)
                sc = getattr(resp, "status_code", None)
                err_low = str(e).lower()
                if sc == 429 or "429" in err_low or "too many" in err_low:
                    logger.warning("[DISCOVERY] Получен 429 при сканировании бригады %s, прерываем батч с сохранением курсора", gid)
                    self.rate_guard.record_error(429)
                    rate_limited = True
                    break
                logger.warning("[DISCOVERY] Не удалось получить участников бригады %s: %s", gid, e)
                continue

            scanned_count += 1
            scanned_gids_ts[str(gid)] = time.time()
            for m in members:
                if not isinstance(m, dict):
                    continue
                uid = _safe_int(m.get("userId") or m.get("id"))
                if uid <= 0:
                    continue
                row_copy = dict(m)
                row_copy.setdefault("guildId", gid)
                row_copy.setdefault("guildName", g_info["name"])
                collected_players.append(row_copy)

        if collected_players and db_engine:
            stats = await bulk_upsert_tracked_candidates(
                collected_players,
                source="guild",
                engine=db_engine,
                return_stats=True,
            )
            total_seen = int(stats.get("total_seen") or 0)
            total_new_added = int(stats.get("new_added") or 0)
        else:
            total_seen = len(collected_players)

        if db_engine:
            async with _GLOBAL_DISCOVERY_CURSOR_LOCK:
                latest_state = await get_discovery_cursor_state(db_engine)
                merged_map = dict(latest_state.get("guild_scanned_at") or {})
                merged_map.update(scanned_gids_ts)
                latest_state["guild_scanned_at"] = merged_map
                latest_state["last_guild_scan_ts"] = time.time()
                src_stats = dict(latest_state.get("source_stats") or {})
                prev_g_st = dict(src_stats.get("guilds") or {})
                src_stats["guilds"] = {
                    "total_seen": int(prev_g_st.get("total_seen") or 0) + total_seen,
                    "new_added": int(prev_g_st.get("new_added") or 0) + total_new_added,
                    "last_batch_seen": total_seen,
                    "last_batch_new": total_new_added,
                    "last_run_at": datetime.utcnow().isoformat() + "Z",
                }
                latest_state["source_stats"] = src_stats
                await save_discovery_cursor_state(latest_state, db_engine)

        self.rate_guard.record_guild_scan()
        logger.info(
            "[DISCOVERY] source=guilds scanned_guilds=%s total_seen=%s new_added=%s cursor=%s/%s rate_limited=%s",
            scanned_count,
            total_seen,
            total_new_added,
            next_cursor,
            total_g,
            rate_limited,
        )

        total_c = 0
        active_c = 0
        if db_engine:
            async with get_session(db_engine) as session:
                t_stmt = select(func.count(TrackedCandidate.id))
                a_stmt = select(func.count(TrackedCandidate.id)).where(
                    TrackedCandidate.is_active_recently == True,
                )
                total_c = int((await session.execute(t_stmt)).scalar() or 0)
                active_c = int((await session.execute(a_stmt)).scalar() or 0)

        return {
            "success": not rate_limited,
            "status": "rate_limited" if rate_limited else "ok",
            "scannedGuilds": scanned_count,
            "totalSeen": total_seen,
            "newAdded": total_new_added,
            "nextCursor": next_cursor,
            "totalCandidates": total_c,
            "activeCandidates": active_c,
            "message": f"Просканировано {scanned_count} бригад (+{total_new_added} новых из {total_seen}). В базе: {total_c}.",
        }

    async def get_active_players_radar(
        self,
        social_api: SocialAPI,
        player_api: Optional[Any] = None,
        db_engine: Optional[Any] = None,
        account_id: int = 1,
        current_user_id: Optional[int] = None,
        friend_ids: Optional[Set[int]] = None,
        sent_user_ids: Optional[Set[int]] = None,
        source: str = "all",
        min_damage: int = 0,
        max_damage: int = 0,
        limit: int = 50,
        exclude_friends: bool = False,
        tier: Optional[str] = None,
        min_authority: int = 0,
        max_authority: int = 0,
    ) -> List[Dict[str, Any]]:
        """
        Игровой радар активных дамагеров:
        1. Если доступна локальная база TrackedCandidate, выбирает игроков с учетом детектора активности.
        2. Если база пуста или не задана, запрашивает weekly-top напрямую и кэширует кандидатов.
        3. Применяет фильтры min_damage, max_damage, min_authority, max_authority, tier, source
           и вычисляет актуальный статус дружбы ('friend' | 'sent' | 'none').
        """
        friends = friend_ids or set()
        sent = sent_user_ids or set()
        auth_min, auth_max = (
            resolve_authority_bounds(tier, min_authority, max_authority)
            if (tier is not None or min_authority > 0 or max_authority > 0)
            else (0, 0)
        )

        candidates: List[Dict[str, Any]] = []

        if db_engine:
            try:
                async with get_session(db_engine) as session:
                    stmt = select(TrackedCandidate)

                    if source == "active":
                        stmt = stmt.where(
                            or_(
                                TrackedCandidate.is_active_recently == True,
                                TrackedCandidate.authority_delta > 0,
                            )
                        )
                    elif source == "guild":
                        stmt = stmt.where(TrackedCandidate.source == "guild")
                    elif source == "weekly_top":
                        stmt = stmt.where(TrackedCandidate.source == "weekly_top")

                    if min_damage > 0:
                        stmt = stmt.where(TrackedCandidate.total_damage >= min_damage)
                    if max_damage > 0:
                        stmt = stmt.where(TrackedCandidate.total_damage <= max_damage)
                    if auth_min > 0:
                        stmt = stmt.where(TrackedCandidate.authority >= auth_min)
                    if auth_max > 0:
                        stmt = stmt.where(TrackedCandidate.authority <= auth_max)

                    stmt = stmt.order_by(
                        TrackedCandidate.score.desc(),
                        TrackedCandidate.damage_delta.desc(),
                        TrackedCandidate.total_damage.desc(),
                        TrackedCandidate.authority_delta.desc(),
                        TrackedCandidate.authority.desc(),
                    )

                    res = await session.execute(stmt)
                    rows = res.scalars().all()

                    for row in rows:
                        uid_int = int(row.user_id)
                        if current_user_id and uid_int == int(current_user_id):
                            continue

                        is_friend = uid_int in friends
                        if exclude_friends and is_friend:
                            continue

                        friend_status = "friend" if is_friend else "sent" if uid_int in sent else "none"

                        lvl = row.level or 0
                        auth = int(row.authority or 0)
                        if (lvl <= 1 or lvl == 0) and auth > 0:
                            lvl = calculate_level_from_authority(auth)

                        candidates.append({
                            "userId": uid_int,
                            "nickname": row.nickname or f"Игрок {uid_int}",
                            "level": lvl,
                            "authority": auth,
                            "prevAuthority": row.prev_authority,
                            "authorityDelta": row.authority_delta,
                            "damageDelta": row.damage_delta,
                            "campActivity": row.camp_activity,
                            "talents": row.talents,
                            "score": row.score,
                            "isActiveRecently": bool(row.is_active_recently or (row.damage_delta > 0) or (row.authority_delta > 0)),
                            "damage": row.total_damage,
                            "rank": None,
                            "photoUrl": row.photo_url,
                            "guildId": row.guild_id,
                            "guildName": row.guild_name,
                            "friendStatus": friend_status,
                            "source": row.source,
                            "poisonDamage": int(row.poison_damage or 0),
                            "gunshotDamage": int(row.gunshot_damage or 0),
                            "knifeDamage": int(row.knife_damage or 0),
                        })

                        if len(candidates) >= limit:
                            break
            except Exception as e:
                logger.warning(f"Ошибка выборки кандидатов из TrackedCandidate: {e}")

        # Если из локальной БД не нашли кандидатов (или БД не подключена) и источник all/weekly_top,
        # запрашиваем официальный еженедельный топ игры
        if not candidates and source in ("all", "weekly_top"):
            try:
                top_res = await social_api.get_weekly_top(limit=100)
                raw_top = top_res.get("top", []) if isinstance(top_res, dict) else []
            except Exception as e:
                logger.warning(f"Не удалось загрузить еженедельный топ игроков: {e}")
                raw_top = []

            now = datetime.utcnow()
            for entry in raw_top:
                if not isinstance(entry, dict):
                    continue
                uid = entry.get("userId") or entry.get("id")
                if not uid or (current_user_id and int(uid) == int(current_user_id)):
                    continue

                uid_int = int(uid)
                dmg = int(entry.get("damage") or entry.get("totalDamage") or 0)
                if min_damage > 0 and dmg < min_damage:
                    continue
                if max_damage > 0 and dmg > max_damage:
                    continue

                is_friend = uid_int in friends
                if exclude_friends and is_friend:
                    continue

                friend_status = "friend" if is_friend else "sent" if uid_int in sent else "none"

                authority = int(entry.get("authority") or 0)
                if auth_min > 0 and authority < auth_min:
                    continue
                if auth_max > 0 and authority > auth_max:
                    continue
                lvl = int(entry.get("level") or entry.get("lvl") or 0)
                if lvl == 0 and authority > 0:
                    lvl = calculate_level_from_authority(authority)

                nick = entry.get("nickname") or entry.get("name") or f"Игрок {uid_int}"
                photo = entry.get("photoUrl") or entry.get("avatarUrl")

                # Кэшируем кандидата в локальную базу TrackedCandidate, если db_engine передан
                score_val = 0
                if db_engine:
                    try:
                        async with get_session(db_engine) as session:
                            c_stmt = select(TrackedCandidate).where(
                                TrackedCandidate.user_id == uid_int,
                            )
                            c_exist = (await session.execute(c_stmt)).scalar_one_or_none()
                            if not c_exist:
                                c_exist = TrackedCandidate(
                                    user_id=uid_int,
                                    nickname=nick,
                                    photo_url=photo,
                                    level=lvl,
                                    authority=authority,
                                    prev_authority=authority,
                                    authority_delta=0,
                                    total_damage=dmg,
                                    prev_total_damage=dmg,
                                    damage_delta=0,
                                    poison_damage=0,
                                    gunshot_damage=0,
                                    knife_damage=0,
                                    camp_activity=0,
                                    talents=0,
                                    source="weekly_top",
                                    is_active_recently=(dmg > 0),
                                    first_seen_at=now,
                                    last_seen_at=now,
                                    last_snapshot_at=now,
                                )
                                c_exist.score = compute_candidate_score(c_exist, now, min_damage=min_damage, max_damage=max_damage)
                                session.add(c_exist)
                                await session.commit()
                                score_val = c_exist.score
                            else:
                                score_val = c_exist.score
                    except Exception as e:
                        logger.warning(f"Ошибка сохранения кандидата из топа: {e}")

                candidates.append({
                    "userId": uid_int,
                    "nickname": nick,
                    "level": lvl,
                    "authority": authority,
                    "prevAuthority": authority,
                    "authorityDelta": 0,
                    "damageDelta": 0,
                    "campActivity": 0,
                    "talents": 0,
                    "score": score_val,
                    "isActiveRecently": (dmg > 0),
                    "damage": dmg,
                    "rank": entry.get("rank"),
                    "photoUrl": photo,
                    "guildId": None,
                    "guildName": None,
                    "friendStatus": friend_status,
                    "source": "weekly_top",
                    "poisonDamage": 0,
                    "gunshotDamage": 0,
                    "knifeDamage": 0,
                })

                if len(candidates) >= limit:
                    break

        if player_api and db_engine and candidates:
            try:
                candidates = await self.enrich_candidates_batch(
                    player_api=player_api,
                    db_engine=db_engine,
                    candidates=candidates,
                    account_id=account_id,
                    max_enrich=min(limit, 50),
                    min_damage=min_damage,
                    max_damage=max_damage,
                    social_api=social_api,
                )
            except Exception as e:
                logger.warning(f"Ошибка точечного обогащения кандидатов Радара: {e}")

        return candidates

    async def sync_weekly_top_and_achievements(
        self,
        social_api: SocialAPI,
        db_engine: Any,
        account_id: int = 1,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Массовая синхронизация TrackedCandidate со всеми подтвержденными топами игры:
        - GET /api/weekly-top/top?limit=100
        - GET /api/weekly-top/achievements?limit=100
        - GET /api/friend/top100
        - GET /api/prisons/tops-all (dayTop + nightTop по всем тюрьмам)
        - GET /api/masters + GET /api/masters/{id}/top (ротация мастеров)
        - GET /api/dungeons/run/ratings
        """
        from core.db.social_repo import (
            bulk_upsert_tracked_candidates,
            get_discovery_cursor_state,
            save_discovery_cursor_state,
        )

        can_run, rem_cd = self.rate_guard.can_scan_weekly_top(force=force)
        if not can_run:
            return {
                "success": False,
                "status": "cooldown",
                "cooldownSeconds": rem_cd,
                "message": f"Кулдаун сканирования топа: подождите {rem_cd} сек.",
            }
        if self.rate_guard.is_circuit_open() and not force:
            return {
                "success": False,
                "status": "circuit_open",
                "message": "Сканирование топов на паузе (защита от 429).",
            }

        top_entries: List[tuple[Dict[str, Any], str]] = []

        def _append_items(raw_items: Any, src_label: str) -> None:
            if isinstance(raw_items, list):
                for it in raw_items:
                    if isinstance(it, dict):
                        top_entries.append((it, src_label))

        try:
            top_res = await social_api.get_weekly_top(limit=100)
            items = top_res.get("top") or top_res.get("items") or [] if isinstance(top_res, dict) else top_res
            _append_items(items, "weekly_top")
        except Exception as e:
            logger.warning("[DISCOVERY] Ошибка загрузки weekly_top: %s", e)

        try:
            ach_res = await social_api.get_top_achievements(limit=100)
            items = ach_res.get("achievements") or ach_res.get("top") or ach_res.get("items") or [] if isinstance(ach_res, dict) else ach_res
            _append_items(items, "achievements")
        except Exception as e:
            logger.warning("[DISCOVERY] Ошибка загрузки top_achievements: %s", e)

        if hasattr(social_api, "get_friend_top100"):
            try:
                f100_res = await social_api.get_friend_top100()
                items = f100_res.get("data") or f100_res.get("items") or f100_res.get("top") or [] if isinstance(f100_res, dict) else f100_res
                _append_items(items, "weekly_top")
            except Exception as e:
                logger.debug("[DISCOVERY] Ошибка загрузки /api/friend/top100: %s", e)

        if hasattr(social_api, "get_prisons_tops_all"):
            try:
                pt_res = await social_api.get_prisons_tops_all()
                tops_list = pt_res.get("tops") if isinstance(pt_res, dict) else []
                if isinstance(tops_list, list):
                    for pr in tops_list:
                        if not isinstance(pr, dict):
                            continue
                        for key_name in ("dayTop", "nightTop"):
                            val = pr.get(key_name)
                            if isinstance(val, dict):
                                top_entries.append((val, "weekly_top"))
                            elif isinstance(val, list):
                                _append_items(val, "weekly_top")
            except Exception as e:
                logger.debug("[DISCOVERY] Ошибка загрузки /api/prisons/tops-all: %s", e)

        if hasattr(social_api, "get_dungeon_run_ratings"):
            if _is_dungeon_endpoint_on_cooldown(social_api, "run_ratings"):
                logger.debug("[DISCOVERY] Пропуск /api/dungeons/run/ratings: активен кулдаун")
            else:
                try:
                    dr_res = await social_api.get_dungeon_run_ratings()
                    items = (
                        dr_res.get("items") or dr_res.get("ratings") or dr_res.get("players") or dr_res.get("data") or []
                        if isinstance(dr_res, dict)
                        else dr_res
                    )
                    _append_items(items, "weekly_top")
                except Exception as e:
                    _handle_dungeon_endpoint_error(social_api, "run_ratings", e)

        if hasattr(social_api, "get_masters_list") and hasattr(social_api, "get_master_top"):
            try:
                m_res = await social_api.get_masters_list()
                m_items = m_res.get("masters") or m_res.get("data") or m_res.get("items") or [] if isinstance(m_res, dict) else m_res
                master_ids = [
                    _safe_int(m.get("id") or m.get("masterId"))
                    for m in (m_items if isinstance(m_items, list) else [])
                    if isinstance(m, dict) and _safe_int(m.get("id") or m.get("masterId")) > 0
                ]
                if master_ids:
                    c_state = await get_discovery_cursor_state(db_engine) if db_engine else {"masters_cursor": 0}
                    m_cur = int(c_state.get("masters_cursor") or 0) % len(master_ids)
                    batch_m = [master_ids[(m_cur + i) % len(master_ids)] for i in range(min(3, len(master_ids)))]
                    for mid in batch_m:
                        try:
                            mt_res = await social_api.get_master_top(mid)
                            mt_items = (
                                mt_res.get("data") or mt_res.get("top") or mt_res.get("items") or []
                                if isinstance(mt_res, dict)
                                else mt_res
                            )
                            _append_items(mt_items, "weekly_top")
                        except Exception as me:
                            logger.debug("[DISCOVERY] Ошибка загрузки /api/masters/%s/top: %s", mid, me)
                    if db_engine:
                        c_state["masters_cursor"] = (m_cur + len(batch_m)) % len(master_ids)
                        await save_discovery_cursor_state(c_state, db_engine)
            except Exception as e:
                logger.debug("[DISCOVERY] Ошибка загрузки /api/masters: %s", e)

        if not top_entries or not db_engine:
            self.rate_guard.record_weekly_top_scan()
            return {"success": True, "synced": len(top_entries), "totalSeen": len(top_entries), "newAdded": 0}

        merged_by_uid: Dict[int, Dict[str, Any]] = {}
        for entry, src in top_entries:
            uid_int = _safe_int(entry.get("userId") or entry.get("id"))
            if uid_int <= 0:
                continue
            dmg = _safe_int(entry.get("damage") or entry.get("totalDamage"))
            authority = _safe_int(entry.get("authority"))
            lvl = _safe_int(entry.get("level") or entry.get("lvl"))
            if lvl == 0 and authority > 0:
                lvl = calculate_level_from_authority(authority)
            nick = entry.get("nickname") or entry.get("name") or f"Игрок {uid_int}"
            photo = entry.get("photoUrl") or entry.get("avatarUrl")
            prev = merged_by_uid.get(uid_int)
            if prev is None:
                merged_by_uid[uid_int] = {
                    "userId": uid_int,
                    "totalDamage": dmg,
                    "authority": authority,
                    "level": lvl,
                    "nickname": nick,
                    "photoUrl": photo,
                    "source": src,
                }
            else:
                if dmg > prev["totalDamage"]:
                    prev["totalDamage"] = dmg
                if authority > prev["authority"]:
                    prev["authority"] = authority
                if lvl > prev["level"]:
                    prev["level"] = lvl
                if not prev["photoUrl"] and photo:
                    prev["photoUrl"] = photo

        rows_for_upsert = list(merged_by_uid.values())
        stats = await bulk_upsert_tracked_candidates(
            rows_for_upsert,
            source="weekly_top",
            engine=db_engine,
            return_stats=True,
        )
        synced_count = int(stats.get("total_seen") or 0)
        new_added = int(stats.get("new_added") or 0)

        try:
            c_state = await get_discovery_cursor_state(db_engine)
            c_state["last_tops_scan_ts"] = time.time()
            src_stats = dict(c_state.get("source_stats") or {})
            prev_t_st = dict(src_stats.get("tops") or {})
            src_stats["tops"] = {
                "total_seen": int(prev_t_st.get("total_seen") or 0) + synced_count,
                "new_added": int(prev_t_st.get("new_added") or 0) + new_added,
                "last_batch_seen": synced_count,
                "last_batch_new": new_added,
                "last_run_at": datetime.utcnow().isoformat() + "Z",
            }
            c_state["source_stats"] = src_stats
            await save_discovery_cursor_state(c_state, db_engine)
        except Exception:
            pass

        self.rate_guard.record_weekly_top_scan()
        logger.info(
            "[DISCOVERY] source=tops total_seen=%s new_added=%s",
            synced_count,
            new_added,
        )
        return {
            "success": True,
            "synced": synced_count,
            "totalSeen": synced_count,
            "newAdded": new_added,
        }

    async def run_discovery_cycle(
        self,
        social_api: SocialAPI,
        db_engine: Any,
        account_id: int = 1,
        max_guilds: int = 20,
        tier: str = "accessible",
        force: bool = False,
    ) -> Dict[str, Any]:
        """Быстрый цикл глобального Discovery (топы + бригады) с глобальным lock и cooldown."""
        global _GLOBAL_DISCOVERY_LAST_RUN_MONO
        if not force and _GLOBAL_DISCOVERY_LOCK.locked():
            return {"status": "skipped", "reason": "global_discovery_locked"}

        async with _GLOBAL_DISCOVERY_LOCK:
            now_m = time.monotonic()
            if (
                not force
                and _GLOBAL_DISCOVERY_LAST_RUN_MONO > 0.0
                and (now_m - _GLOBAL_DISCOVERY_LAST_RUN_MONO) < GLOBAL_DISCOVERY_COOLDOWN_SEC
            ):
                rem = max(1, int(GLOBAL_DISCOVERY_COOLDOWN_SEC - (now_m - _GLOBAL_DISCOVERY_LAST_RUN_MONO)))
                return {"status": "skipped", "reason": "global_discovery_cooldown", "cooldownSeconds": rem}
            _GLOBAL_DISCOVERY_LAST_RUN_MONO = now_m
            tops_res: Dict[str, Any] = {}
            guilds_res: Dict[str, Any] = {}
            if social_api is not None:
                tops_res = await self.sync_weekly_top_and_achievements(
                    social_api=social_api,
                    db_engine=db_engine,
                    account_id=account_id,
                )
                guilds_res = await self.scan_active_guilds(
                    social_api=social_api,
                    db_engine=db_engine,
                    account_id=account_id,
                    max_guilds=max_guilds,
                    tier=tier,
                )
            return {"tops": tops_res, "guilds": guilds_res}

    async def scan_news_for_candidates(
        self,
        game_http_client: Any,
        db_engine: Any,
        account_id: int = 1,
        player_api: Optional[Any] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Извлекает кандидатов из локально кэшированных TG-постов рейдов без обращений к внешнему ProPrisonBot.
        """
        can_run, rem_cd = self.rate_guard.can_scan_news(force=force)
        if not can_run:
            return {
                "success": False,
                "status": "cooldown",
                "cooldownSeconds": rem_cd,
                "message": f"Кулдаун сканирования: подождите {rem_cd} сек.",
            }

        texts: List[str] = []
        if db_engine:
            try:
                async with get_session(db_engine) as session:
                    rows = (await session.execute(
                        select(CachedRaidPost.raw_preview).where(CachedRaidPost.account_id == account_id).limit(30)
                    )).scalars().all()
                    texts = [str(t) for t in rows if t]
            except Exception as e:
                logger.debug("Ошибка чтения CachedRaidPost для кандидатов: %s", e)

        if not texts or not db_engine:
            self.rate_guard.record_news_scan()
            return {"success": True, "foundCandidates": 0}

        now = datetime.utcnow()
        found_count = 0

        parsed_blocks = []
        for text_block in texts:
            parsed_blocks.append(await self.parse_raid_text(text_block, player_api=player_api))

        seen_in_tx: Dict[int, TrackedCandidate] = {}
        async with get_session(db_engine) as session:
            for parsed in parsed_blocks:
                participants = parsed.get("participants", [])

                for p in participants:
                    uid_int = int(p.get("userId"))
                    claimed_dmg = int(p.get("claimedDamage") or 0)
                    nick = p.get("nickname") or f"Игрок {uid_int}"
                    level = int(p.get("level") or 0)
                    authority = int(p.get("authority") or 0)
                    photo = p.get("photoUrl")

                    cand = seen_in_tx.get(uid_int)
                    if not cand:
                        stmt = select(TrackedCandidate).where(
                            TrackedCandidate.user_id == uid_int,
                        )
                        cand = (await session.execute(stmt)).scalar_one_or_none()

                    if not cand:
                        cand = TrackedCandidate(
                            user_id=uid_int,
                            nickname=nick,
                            photo_url=photo,
                            level=level,
                            authority=authority,
                            prev_authority=authority,
                            authority_delta=0,
                            total_damage=claimed_dmg,
                            prev_total_damage=claimed_dmg,
                            damage_delta=0,
                            poison_damage=0,
                            gunshot_damage=0,
                            knife_damage=0,
                            source="news_ad",
                            is_active_recently=True,
                            first_seen_at=now,
                            last_seen_at=now,
                            last_snapshot_at=now,
                        )
                        cand.score = compute_candidate_score(cand, now)
                        session.add(cand)
                        seen_in_tx[uid_int] = cand
                    else:
                        seen_in_tx[uid_int] = cand
                        cand.last_seen_at = now
                        cand.nickname = nick or cand.nickname
                        if photo:
                            cand.photo_url = photo
                        if level > 0:
                            cand.level = max(cand.level, level)
                        if claimed_dmg > 0:
                            cand.total_damage = max(cand.total_damage, claimed_dmg)
                        cand.is_active_recently = True
                        cand.score = compute_candidate_score(cand, now)

                    found_count += 1
            await session.commit()

        self.rate_guard.record_news_scan()
        return {"success": True, "foundCandidates": found_count}

    async def enrich_candidates_batch(
        self,
        player_api: Any,
        db_engine: Any,
        candidates: List[Dict[str, Any]],
        account_id: int = 1,
        max_enrich: int = 15,
        min_damage: int = 0,
        max_damage: int = 0,
        social_api: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """
        Точечное обогащение топ-кандидатов перед отправкой заявки:
        Запрашивает player_api.get_player_view(uid), get_player_summary(uid) и сверяет со входящими заявками
        для получения реальных authority, level, talents и weaponDamage (без подстановки 250/60/30).
        """
        if not player_api or not db_engine or not candidates:
            return candidates

        sem = asyncio.Semaphore(3)
        now = datetime.utcnow()
        to_enrich = []

        # Подтягиваем реальные weaponDamage из входящих заявок (/api/friendship/requests), если игрок есть там
        incoming_req_map: Dict[int, Dict[str, Any]] = {}
        if social_api and hasattr(social_api, "get_friend_requests"):
            try:
                req_res = await social_api.get_friend_requests(page=0, page_size=50)
                req_list = (
                    req_res
                    if isinstance(req_res, list)
                    else req_res.get("requests", [])
                    if isinstance(req_res, dict)
                    else []
                )
                for req_item in req_list:
                    if isinstance(req_item, dict):
                        r_uid = req_item.get("userId") or req_item.get("fromUserId") or req_item.get("id")
                        if r_uid:
                            incoming_req_map[int(r_uid)] = req_item
            except Exception as e:
                logger.debug(f"Не удалось получить входящие заявки при обогащении радара: {e}")

        to_enrich_snaps: List[Dict[str, Any]] = []
        cand_map = {int(c["userId"]): c for c in candidates if c.get("userId")}
        async with get_session(db_engine) as session:
            for c in candidates[:max_enrich]:
                uid = c.get("userId")
                if not uid:
                    continue
                stmt = select(TrackedCandidate).where(
                    TrackedCandidate.user_id == int(uid),
                )
                cand = (await session.execute(stmt)).scalar_one_or_none()
                if cand:
                    has_fake_floor = (cand.poison_damage == 250 and cand.gunshot_damage == 60 and cand.knife_damage == 30)
                    has_zero_weapons = (
                        (cand.poison_damage or 0) == 0
                        and (cand.gunshot_damage or 0) == 0
                        and (cand.knife_damage or 0) == 0
                    )
                    has_incoming_match = int(uid) in incoming_req_map and (cand.poison_damage or 0) == 0
                    needs = (
                        cand.enriched_at is None
                        or (now - cand.enriched_at).total_seconds() >= 24 * 3600
                        or (cand.authority or 0) == 0
                        or has_fake_floor
                        or has_zero_weapons
                        or has_incoming_match
                    )
                    if needs:
                        to_enrich_snaps.append({
                            "user_id": int(cand.user_id),
                            "poison_damage": cand.poison_damage,
                            "gunshot_damage": cand.gunshot_damage,
                            "knife_damage": cand.knife_damage,
                            "authority": cand.authority,
                            "level": cand.level,
                            "nickname": cand.nickname,
                            "photo_url": cand.photo_url,
                            "talents": cand.talents,
                        })
                    else:
                        # Синхронизируем реальные статы из кэша БД в in-memory структуру
                        target_c = cand_map.get(int(cand.user_id))
                        if target_c:
                            target_c["authority"] = int(cand.authority or 0)
                            c_lvl = cand.level or 0
                            if (c_lvl <= 1 or c_lvl == 0) and cand.authority > 0:
                                c_lvl = calculate_level_from_authority(cand.authority)
                            target_c["level"] = c_lvl
                            target_c["talents"] = int(cand.talents or 0)
                            target_c["poisonDamage"] = int(cand.poison_damage or 0)
                            target_c["gunshotDamage"] = int(cand.gunshot_damage or 0)
                            target_c["knifeDamage"] = int(cand.knife_damage or 0)

        if not to_enrich_snaps:
            return candidates

        updates_by_uid: Dict[int, Dict[str, Any]] = {}

        async def _enrich_one(snap: Dict[str, Any]):
            uid_val = int(snap["user_id"])
            async with sem:
                try:
                    p_view = await player_api.get_player_view(uid_val)
                    p_summary = None
                    if hasattr(player_api, "get_player_summary"):
                        try:
                            p_summary = await player_api.get_player_summary(uid_val)
                        except Exception:
                            p_summary = None

                    p_data = p_view.get("data") if isinstance(p_view.get("data"), dict) else p_view
                    inc_data = incoming_req_map.get(uid_val)

                    merged_payload: Dict[str, Any] = {}
                    if isinstance(p_data, dict):
                        merged_payload.update(p_data)
                    if isinstance(inc_data, dict):
                        for k, v in inc_data.items():
                            if k not in merged_payload or not merged_payload[k]:
                                merged_payload[k] = v

                    ext = extract_player_combat_stats(merged_payload, summary_payload=p_summary)
                    upd: Dict[str, Any] = {"enriched_at": now}

                    new_auth = ext["authority"] if ext["authority"] > 0 else int(snap.get("authority") or 0)
                    upd["authority"] = new_auth
                    if ext["level"] > 0:
                        upd["level"] = ext["level"]
                    elif int(snap.get("level") or 0) <= 1 and new_auth > 0:
                        upd["level"] = calculate_level_from_authority(new_auth)

                    if isinstance(p_data, dict):
                        upd["nickname"] = p_data.get("nickname") or p_data.get("name") or snap.get("nickname")
                        upd["photo_url"] = p_data.get("photoUrl") or p_data.get("avatarUrl") or snap.get("photo_url")
                        g_obj = p_data.get("guild")
                        if isinstance(g_obj, dict) and g_obj.get("name"):
                            upd["brigade_name"] = str(g_obj["name"])
                        elif p_data.get("guildName") or p_data.get("brigadeName"):
                            upd["brigade_name"] = str(p_data.get("guildName") or p_data.get("brigadeName"))

                    from client.api.player import extract_obshak_from_payload
                    ob_has, ob_type = extract_obshak_from_payload(merged_payload)
                    if ob_type != "unknown":
                        upd["has_obshak"] = bool(ob_has)
                        upd["obshak_type"] = ob_type
                        upd["obshak_checked_at"] = time.time()

                    if ext["talents"] > 0:
                        upd["talents"] = ext["talents"]

                    was_fake = (snap["poison_damage"] == 250 and snap["gunshot_damage"] == 60 and snap["knife_damage"] == 30)
                    cur_p = 0 if was_fake else int(snap["poison_damage"] or 0)
                    cur_g = 0 if was_fake else int(snap["gunshot_damage"] or 0)
                    cur_k = 0 if was_fake else int(snap["knife_damage"] or 0)

                    upd["poison_damage"] = ext["poisonDamage"] if ext["poisonDamage"] > 0 else cur_p
                    upd["gunshot_damage"] = ext["gunshotDamage"] if ext["gunshotDamage"] > 0 else cur_g
                    upd["knife_damage"] = ext["knifeDamage"] if ext["knifeDamage"] > 0 else cur_k
                    updates_by_uid[uid_val] = upd
                except Exception as e:
                    logger.debug(f"Ошибка точечного обогащения игрока {uid_val}: {e}")
                await asyncio.sleep(random.uniform(0.1, 0.25))

        tasks = [_enrich_one(snap) for snap in to_enrich_snaps]
        await asyncio.gather(*tasks, return_exceptions=True)

        if updates_by_uid:
            async with get_session(db_engine) as session:
                rows_db = (
                    await session.execute(
                        select(TrackedCandidate).where(TrackedCandidate.user_id.in_(list(updates_by_uid.keys())))
                    )
                ).scalars().all()
                for cand in rows_db:
                    upd = updates_by_uid.get(int(cand.user_id))
                    if not upd:
                        continue
                    for field, val in upd.items():
                        setattr(cand, field, val)
                    cand.score = compute_candidate_score(cand, now, min_damage=min_damage, max_damage=max_damage)
                    target_c = cand_map.get(int(cand.user_id))
                    if target_c:
                        target_c["authority"] = int(cand.authority or 0)
                        target_c["level"] = int(cand.level or 0)
                        target_c["nickname"] = cand.nickname
                        target_c["photoUrl"] = cand.photo_url
                        target_c["talents"] = int(cand.talents or 0)
                        target_c["poisonDamage"] = int(cand.poison_damage or 0)
                        target_c["gunshotDamage"] = int(cand.gunshot_damage or 0)
                        target_c["knifeDamage"] = int(cand.knife_damage or 0)
                        target_c["score"] = cand.score
                await session.commit()

        return candidates

    async def parse_raid_text(
        self,
        raw_text: str,
        player_api: Optional[Any] = None,
        friend_ids: Optional[Set[int]] = None,
        sent_user_ids: Optional[Set[int]] = None,
        current_user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Парсер скопированного текстового сообщения о рейде:
        Извлекает ID игроков, заявленный урон, названия и имена.
        Обогащает профили найденных игроков через player_api.get_player_view.
        """
        if not raw_text:
            return {"title": "Импортированный рейд", "participants": []}

        friends = friend_ids or set()
        sent = sent_user_ids or set()

        # Поиск 64-битных и обычных цифровых ID (например 9000000000141538 или 437225657)
        id_pattern = re.compile(r"\b(9\d{15}|\d{6,12})\b")
        found_ids = set(id_pattern.findall(raw_text))

        # Поиск ссылок вида vk.com/id123456 или t.me/...
        vk_pattern = re.compile(r"vk\.com/id(\d+)")
        for m in vk_pattern.findall(raw_text):
            found_ids.add(m)

        if current_user_id:
            found_ids.discard(str(current_user_id))

        # Попытка извлечь заголовок / бригаду из первой строки
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        first_line = lines[0] if lines else "Импортированный рейд"

        # Извлечение урона для каждого игрока по строкам
        player_damage_map = {}
        for line in lines:
            line_ids = id_pattern.findall(line) + vk_pattern.findall(line)
            if line_ids:
                dmg = parse_damage_string(line)
                for lid in line_ids:
                    player_damage_map[lid] = dmg

        participants = []
        sem = asyncio.Semaphore(5)

        async def _enrich_participant(uid_str: str) -> Dict[str, Any]:
            uid = int(uid_str)
            nick = f"Игрок {uid}"
            level = 0
            authority = 0
            photo = None
            claimed_dmg = player_damage_map.get(uid_str, 0)

            if player_api:
                try:
                    async with sem:
                        p_view = await player_api.get_player_view(uid)
                        p_data = p_view.get("data") if isinstance(p_view.get("data"), dict) else p_view
                        if isinstance(p_data, dict):
                            nick = p_data.get("nickname") or p_data.get("name") or nick
                            authority = int(p_data.get("resources", {}).get("authority") or p_data.get("authority") or 0)
                            level = int(p_data.get("level") or p_data.get("lvl") or 0)
                            photo = p_data.get("photoUrl") or p_data.get("avatarUrl")
                except Exception as e:
                    logger.debug(f"Не удалось загрузить инфо игрока {uid}: {e}")

            if level == 0 and authority > 0:
                level = calculate_level_from_authority(authority)

            friend_status = "friend" if uid in friends else "sent" if uid in sent else "none"

            return {
                "userId": uid,
                "nickname": nick,
                "level": level,
                "authority": authority,
                "claimedDamage": claimed_dmg,
                "photoUrl": photo,
                "friendStatus": friend_status,
            }

        tasks = [_enrich_participant(uid_str) for uid_str in list(found_ids)[:50]]
        enriched = await asyncio.gather(*tasks, return_exceptions=True)

        for p in enriched:
            if isinstance(p, dict) and p.get("userId"):
                participants.append(p)

        # Сортируем по заявленному урону или авторитету
        participants.sort(key=lambda x: (x.get("claimedDamage", 0), x.get("authority", 0)), reverse=True)

        return {
            "title": first_line[:100],
            "totalFound": len(participants),
            "participants": participants,
        }

    async def collect_top_brigades_candidates(
        self,
        social_api: Any,
        db_engine: Any,
        account_id: int = 1,
        top_brigades_limit: int = 15,
        self_id: Optional[int] = None,
        delay_sec: float = 0.35,
    ) -> Dict[str, Any]:
        """
        Живой сбор участников из топа/списка бригад игры (GET /api/guild/recruitment/list + /api/guild/{id}/members).
        Сохраняет кандидатов в tracked_candidates с каноническим source='brigades' и brigade_name.
        """
        if not social_api or not db_engine:
            return {"success": False, "collected": 0, "brigades_scanned": 0}

        try:
            raw_list = await social_api.get_recruitment_list(limit=max(20, int(top_brigades_limit)))
        except Exception as e:
            logger.warning("Ошибка загрузки списка бригад: %s", e)
            return {"success": False, "collected": 0, "brigades_scanned": 0, "error": str(e)}

        guilds = _extract_guild_list(raw_list)[:top_brigades_limit]

        now = datetime.utcnow()
        collected = 0
        brigades_scanned = 0
        seen_uids: Set[int] = set()

        for idx, g in enumerate(guilds):
            if idx > 0 and delay_sec > 0:
                await asyncio.sleep(delay_sec + random.uniform(0.05, 0.2))
            gid = _safe_int(g.get("guildId") or g.get("id"))
            if gid <= 0:
                continue
            g_name = str(g.get("name") or f"Бригада #{gid}").strip()

            try:
                m_raw = await _fetch_guild_members_with_retry(social_api, gid)
            except Exception as ge:
                logger.warning("Ошибка опроса бригады %s (%s) - пропуск: %s", gid, g_name, ge)
                continue

            brigades_scanned += 1
            members = _extract_guild_members(m_raw)
            if not members:
                continue

            async with get_session(db_engine) as session:
                for m in members:
                    uid = _safe_int(m.get("userId") or m.get("id"))
                    if uid <= 0:
                        continue
                    if (self_id is not None and uid == int(self_id)) or uid in seen_uids:
                        continue
                    seen_uids.add(uid)

                    nick = str(m.get("nickname") or m.get("name") or f"Игрок {uid}").strip()
                    authority = _safe_int(m.get("authority"))
                    level = _safe_int(m.get("level"))
                    if level == 0 and authority > 0:
                        level = calculate_level_from_authority(authority)
                    camp_obj = m.get("campActivity") if isinstance(m.get("campActivity"), dict) else {}
                    camp_total = _extract_camp_activity(m)
                    act_rating = _safe_int(m.get("activityRating"))
                    dmg = _safe_int(m.get("bossDamage") or m.get("totalDamage") or camp_obj.get("damage") or act_rating)

                    cand = (
                        await session.execute(
                            select(TrackedCandidate).where(
                                TrackedCandidate.user_id == uid,
                            )
                        )
                    ).scalar_one_or_none()

                    from client.api.player import extract_obshak_from_payload
                    ob_has, ob_type = extract_obshak_from_payload(m)

                    if not cand:
                        cand = TrackedCandidate(
                            user_id=uid,
                            nickname=nick,
                            photo_url=m.get("photoUrl") or m.get("avatarUrl"),
                            guild_id=gid,
                            guild_name=g_name,
                            brigade_name=g_name,
                            level=level,
                            authority=authority,
                            total_damage=dmg,
                            camp_activity=camp_total,
                            source="brigades",
                            is_active_recently=(act_rating > 0 or camp_total > 0),
                            has_obshak=bool(ob_has) if ob_type != "unknown" else None,
                            obshak_type=ob_type,
                            obshak_checked_at=time.time() if ob_type != "unknown" else None,
                            first_seen_at=now,
                            last_seen_at=now,
                            last_snapshot_at=now,
                        )
                        session.add(cand)
                    else:
                        cand.last_seen_at = now
                        cand.nickname = nick or cand.nickname
                        cand.guild_id = gid
                        cand.guild_name = g_name
                        cand.brigade_name = g_name
                        cand.source = "brigades"
                        if dmg > int(cand.total_damage or 0):
                            cand.total_damage = dmg
                        if authority > int(cand.authority or 0):
                            cand.authority = authority
                        if act_rating > 0 or camp_total > 0:
                            cand.is_active_recently = True
                        if ob_type != "unknown":
                            cand.has_obshak = bool(ob_has)
                            cand.obshak_type = ob_type
                            cand.obshak_checked_at = time.time()
                    collected += 1
                await session.commit()

        return {
            "success": True,
            "collected": collected,
            "players_saved": collected,
            "brigades_scanned": brigades_scanned,
            "guilds_scanned": brigades_scanned,
        }

    async def enrich_candidates_profiles_and_obshak(
        self,
        player_api: Any,
        db_engine: Any,
        account_id: int = 1,
        user_ids: Optional[List[int]] = None,
        max_profiles: int = 35,
        delay_sec: float = 0.25,
        ttl_seconds: float = 7 * 86400.0,
        prioritized_sources: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Единое обогащение профилей кандидатов с глобальной координацией in_flight_user_ids:
        за 1 запрос get_player_view(uid) обновляет nickname, authority, level, total_damage,
        brigade_name, has_obshak, obshak_type и obshak_checked_at.
        """
        if not player_api or not db_engine:
            return {"success": False, "checked": 0, "updated": 0, "with_obshak": 0, "rate_limited": False}

        from client.api.player import extract_obshak_from_payload
        from core.db.social_repo import (
            count_candidates_needing_enrichment,
            get_candidates_needing_profile_enrichment,
        )

        now_ts = time.time()
        limit_n = max(1, min(60, int(max_profiles or 35)))
        checked = 0
        updated = 0
        with_obshak = 0
        failed_or_skipped = 0
        rate_limited = False
        claimed_ids: List[int] = []

        async with _GLOBAL_ENRICHMENT_LOCK:
            if user_ids:
                clean_ids = [int(u) for u in user_ids if u and int(u) not in _IN_FLIGHT_ENRICHMENT_IDS]
                if clean_ids:
                    async with get_session(db_engine) as session:
                        rows = (
                            await session.execute(
                                select(TrackedCandidate).where(
                                    TrackedCandidate.user_id.in_(clean_ids),
                                )
                            )
                        ).scalars().all()
                        claimed_ids = [
                            int(r.user_id) for r in rows
                            if (getattr(r, "obshak_type", "unknown") in (None, "", "unknown"))
                            or (getattr(r, "obshak_checked_at", None) is None)
                            or ((now_ts - float(r.obshak_checked_at)) > ttl_seconds)
                        ][:limit_n]
            else:
                prio_cands = await get_candidates_needing_profile_enrichment(
                    account_id=account_id,
                    limit=limit_n,
                    ttl_sec=int(ttl_seconds),
                    prioritized_sources=prioritized_sources,
                    engine=db_engine,
                    exclude_user_ids=set(_IN_FLIGHT_ENRICHMENT_IDS),
                )
                claimed_ids = [
                    int(c.user_id)
                    for c in prio_cands
                    if getattr(c, "user_id", None) is not None and int(c.user_id) not in _IN_FLIGHT_ENRICHMENT_IDS
                ]

            if claimed_ids:
                _IN_FLIGHT_ENRICHMENT_IDS.update(claimed_ids)

        if not claimed_ids:
            return {"success": True, "checked": 0, "updated": 0, "with_obshak": 0, "rate_limited": False}

        try:
            async with get_session(db_engine) as session:
                rows_db = (
                    await session.execute(
                        select(TrackedCandidate).where(
                            TrackedCandidate.user_id.in_(claimed_ids),
                        )
                    )
                ).scalars().all()
                by_uid_snap = {
                    int(r.user_id): {
                        "authority": _safe_int(r.authority),
                        "level": _safe_int(r.level),
                        "total_damage": _safe_int(r.total_damage),
                    }
                    for r in rows_db
                }

            updates_by_uid: Dict[int, Dict[str, Any]] = {}
            for idx, uid in enumerate(claimed_ids):
                snap = by_uid_snap.get(uid)
                if not snap:
                    continue
                if idx > 0 and delay_sec > 0:
                    await asyncio.sleep(delay_sec)
                try:
                    pv = await player_api.get_player_view(uid)
                    checked += 1
                    p_data = pv.get("data") if isinstance(pv, dict) and isinstance(pv.get("data"), dict) else pv
                    if not isinstance(p_data, dict) or not p_data:
                        updates_by_uid[uid] = {
                            "has_obshak": False,
                            "obshak_type": "none",
                            "obshak_checked_at": time.time(),
                            "enriched_at": datetime.utcnow(),
                        }
                        failed_or_skipped += 1
                        continue

                    ob_has, ob_type = extract_obshak_from_payload(p_data)
                    if ob_type == "unknown":
                        ob_has, ob_type = False, "none"
                    upd: Dict[str, Any] = {
                        "has_obshak": bool(ob_has),
                        "obshak_type": str(ob_type),
                        "obshak_checked_at": time.time(),
                        "enriched_at": datetime.utcnow(),
                    }
                    if ob_has:
                        with_obshak += 1

                    p_nick = p_data.get("nickname") or p_data.get("name")
                    if p_nick:
                        upd["nickname"] = str(p_nick)[:100]
                    ext = extract_player_combat_stats(p_data)
                    cur_auth = snap["authority"]
                    if _safe_int(ext.get("authority")) > cur_auth:
                        cur_auth = _safe_int(ext["authority"])
                        upd["authority"] = cur_auth
                    if _safe_int(ext.get("level")) > snap["level"]:
                        upd["level"] = _safe_int(ext["level"])
                    elif snap["level"] <= 1 and cur_auth > 0:
                        upd["level"] = calculate_level_from_authority(cur_auth)
                    if _safe_int(ext.get("totalDamage")) > snap["total_damage"]:
                        upd["total_damage"] = _safe_int(ext["totalDamage"])
                    g_obj = p_data.get("guild")
                    if isinstance(g_obj, dict) and g_obj.get("name"):
                        upd["brigade_name"] = str(g_obj["name"])[:128]
                    elif p_data.get("guildName") or p_data.get("brigadeName"):
                        upd["brigade_name"] = str(p_data.get("guildName") or p_data.get("brigadeName"))[:128]
                    updates_by_uid[uid] = upd
                    updated += 1
                except Exception as exc:
                    resp = getattr(exc, "response", None)
                    sc = getattr(resp, "status_code", None)
                    err_str = str(exc).lower()
                    if sc == 429 or "429" in err_str or "too many" in err_str:
                        rate_limited = True
                        break
                    if sc in (400, 404) or "404" in err_str or "not found" in err_str:
                        updates_by_uid[uid] = {
                            "has_obshak": False,
                            "obshak_type": "none",
                            "obshak_checked_at": time.time(),
                            "enriched_at": datetime.utcnow(),
                        }
                        failed_or_skipped += 1
                        logger.debug("[ENRICHMENT] Профиль %s недоступен (%s), помечен проверенным", uid, sc or exc)
                        continue
                    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError, asyncio.TimeoutError)):
                        failed_or_skipped += 1
                        logger.warning("[ENRICHMENT] Сетевой таймаут/сбой на uid=%s (%s), прерываем батч", uid, exc)
                        break
                    failed_or_skipped += 1
                    logger.debug("[ENRICHMENT] Ошибка обогащения профиля %s: %s", uid, exc)

            if updates_by_uid:
                async with get_session(db_engine) as session:
                    rows_db = (
                        await session.execute(
                            select(TrackedCandidate).where(
                                TrackedCandidate.user_id.in_(list(updates_by_uid.keys())),
                            )
                        )
                    ).scalars().all()
                    for cand in rows_db:
                        upd = updates_by_uid.get(int(cand.user_id))
                        if not upd:
                            continue
                        for field, val in upd.items():
                            setattr(cand, field, val)
                    await session.commit()
        finally:
            async with _GLOBAL_ENRICHMENT_LOCK:
                _IN_FLIGHT_ENRICHMENT_IDS.difference_update(claimed_ids)

        remaining = 0
        try:
            remaining = await count_candidates_needing_enrichment(db_engine)
        except Exception:
            pass

        logger.info(
            "[ENRICHMENT] account_id=%s checked=%s updated=%s with_obshak=%s skipped=%s remaining=%s rate_limited=%s",
            account_id,
            checked,
            updated,
            with_obshak,
            failed_or_skipped,
            remaining,
            rate_limited,
        )

        return {
            "success": True,
            "checked": checked,
            "updated": updated,
            "with_obshak": with_obshak,
            "failed_or_skipped": failed_or_skipped,
            "remaining": remaining,
            "rate_limited": rate_limited,
        }

    async def enrich_candidates_obshak(
        self,
        player_api: Any,
        db_engine: Any,
        account_id: int = 1,
        user_ids: Optional[List[int]] = None,
        max_profiles: int = 15,
        delay_sec: float = 0.45,
        ttl_seconds: float = 86400.0,
    ) -> Dict[str, Any]:
        """Совместимая обёртка над единым обогащением профилей и общака."""
        return await self.enrich_candidates_profiles_and_obshak(
            player_api=player_api,
            db_engine=db_engine,
            account_id=account_id,
            user_ids=user_ids,
            max_profiles=max_profiles,
            delay_sec=delay_sec,
            ttl_seconds=ttl_seconds,
        )
