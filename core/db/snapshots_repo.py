from datetime import datetime, timedelta
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import MSK_TZ
from core.db.engine import get_session
from core.models import Notification, PlayerSnapshot

TRACKED_SNAPSHOT_FIELDS = (
    "level",
    "authority",
    "biceps",
    "energy",
    "max_energy",
    "cigarettes",
    "sugar",
    "rubles",
    "paper",
    "soap",
    "can_claim_toilet_paper",
)

_DAILY_RESOURCE_KEYS = ("cigarettes", "sugar", "rubles", "paper", "soap", "stew")
_REQUIRED_DAILY_RESOURCE_KEYS = ("cigarettes", "sugar", "rubles", "paper", "soap")
_OPTIONAL_DAILY_EXTRA_KEYS = (
    "match_red",
    "match_green",
    "match_blue",
    "wheel_tickets",
    "poker_chips",
    "weapon_poison",
    "weapon_gunshot",
    "weapon_knife",
)
_last_known_resources: Dict[int, Dict[str, Any]] = {}


def clear_last_known_resources(account_id: int) -> None:
    """Удаляет кэш последних известных ресурсов для указанного account_id."""
    _last_known_resources.pop(int(account_id), None)

_DROP_NOTIFICATION_CATEGORIES = {
    "boss", "bosses", "prison", "prisons", "business",
    "katala", "wheel", "poker", "fartovy", "daily", "monthly", "zaruby", "sled",
}


async def cleanup_old_notifications(
    session_or_engine: Optional[Any] = None,
    retention_hours: int = 48,
) -> int:
    """Удаляет уведомления старше retention_hours часов (по умолчанию 48 часов)."""
    from sqlalchemy.ext.asyncio import AsyncSession

    hours = max(1, int(retention_hours or 48))
    cutoff = datetime.utcnow() - timedelta(hours=hours)
    if isinstance(session_or_engine, AsyncSession):
        res = await session_or_engine.execute(
            delete(Notification).where(Notification.created_at < cutoff)
        )
        await session_or_engine.commit()
        return int(res.rowcount or 0)

    async with get_session(session_or_engine) as session:
        res = await session.execute(
            delete(Notification).where(Notification.created_at < cutoff)
        )
        await session.commit()
        return int(res.rowcount or 0)


async def prune_old_notifications(
    engine: Optional[AsyncEngine] = None,
    days: Optional[int] = None,
    retention_hours: int = 48,
) -> int:
    """Удаляет устаревшие уведомления (по умолчанию политика скользящего окна 48 часов)."""
    hours = int(days) * 24 if days is not None else int(retention_hours or 48)
    return await cleanup_old_notifications(engine, retention_hours=hours)


def _normalize_snapshot_payload(snapshot_data: Dict[str, Any]) -> Dict[str, Any]:
    """Нормализует словарь из RoutineWorker/routes (/api/player/init) или прямой dict модели."""
    data = snapshot_data if isinstance(snapshot_data, dict) else {}
    currencies = data.get("currencies") if isinstance(data.get("currencies"), dict) else {}
    raw_payload = data.get("raw_payload") if "raw_payload" in data else (data if data else None)
    if raw_payload in (None, "", "null", {}):
        raw_payload = None
    return {
        "level": int(data.get("level", 0) or 0),
        "authority": int(data.get("authority", 0) or 0),
        "biceps": int(data.get("biceps", 0) or 0),
        "energy": int(data.get("energy", 0) or 0),
        "max_energy": int(data.get("max_energy", data.get("maxEnergy", 0)) or 0),
        "cigarettes": int(data.get("cigarettes", currencies.get("cigarettes", 0)) or 0),
        "sugar": int(data.get("sugar", currencies.get("sugar", 0)) or 0),
        "rubles": int(data.get("rubles", currencies.get("rubles", 0)) or 0),
        "paper": int(data.get("paper", currencies.get("paper", 0)) or 0),
        "soap": int(data.get("soap", currencies.get("soap", 0)) or 0),
        "can_claim_toilet_paper": bool(
            data.get("can_claim_toilet_paper", data.get("canClaimToiletPaper", False))
        ),
        "last_business_collect_time": str(
            data.get("last_business_collect_time", data.get("lastBusinessCollectTime", "")) or ""
        ),
        "raw_payload": raw_payload,
    }


async def save_player_snapshot(
    engine: Optional[AsyncEngine],
    account_id: int,
    snapshot_data: Dict[str, Any],
    *,
    heartbeat_minutes: int = 15,
    force_insert: bool = False,
    created_at: Optional[Any] = None,
) -> tuple:
    """
    Умная событийная запись PlayerSnapshot (CDC + Heartbeat):
    - При любом изменении отслеживаемых игровых полей или истечении heartbeat_minutes создает новую строку
      и очищает тяжелое поле raw_payload у предыдущих строк аккаунта.
    - При идентичных данных в пределах heartbeat_minutes не создает дубликат и возвращает (latest, False).
    """
    norm = _normalize_snapshot_payload(snapshot_data)
    raw_dict = snapshot_data if isinstance(snapshot_data, dict) else {}
    has_energy_key = "energy" in raw_dict
    has_max_energy_key = ("max_energy" in raw_dict) or ("maxEnergy" in raw_dict)
    now_utc = created_at or datetime.utcnow()

    async with get_session(engine) as session:
        latest = (
            await session.execute(
                select(PlayerSnapshot)
                .where(PlayerSnapshot.account_id == account_id)
                .order_by(PlayerSnapshot.created_at.desc(), PlayerSnapshot.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if latest is not None:
            if not has_energy_key:
                norm["energy"] = int(latest.energy or 0)
            if not has_max_energy_key or (int(norm.get("max_energy") or 0) <= 0 and int(latest.max_energy or 0) > 0):
                norm["max_energy"] = int(latest.max_energy or 0)
                if not has_energy_key or int(norm.get("energy") or 0) == 0:
                    norm["energy"] = int(latest.energy or 0)

        should_insert = force_insert or latest is None
        if not should_insert and latest is not None:
            for field in TRACKED_SNAPSHOT_FIELDS:
                if getattr(latest, field) != norm[field]:
                    should_insert = True
                    break
            if not should_insert:
                hb_delta = timedelta(minutes=max(1, int(heartbeat_minutes)))
                if latest.created_at is None or (now_utc - latest.created_at) >= hb_delta:
                    should_insert = True

        if not should_insert and latest is not None:
            return latest, False

        new_snap = PlayerSnapshot(
            account_id=account_id,
            level=norm["level"],
            authority=norm["authority"],
            biceps=norm["biceps"],
            energy=norm["energy"],
            max_energy=norm["max_energy"],
            cigarettes=norm["cigarettes"],
            sugar=norm["sugar"],
            rubles=norm["rubles"],
            paper=norm["paper"],
            soap=norm["soap"],
            can_claim_toilet_paper=norm["can_claim_toilet_paper"],
            last_business_collect_time=norm["last_business_collect_time"],
            raw_payload=norm["raw_payload"],
            created_at=now_utc,
        )
        session.add(new_snap)
        await session.flush()

        await session.execute(
            update(PlayerSnapshot)
            .where(
                PlayerSnapshot.account_id == account_id,
                PlayerSnapshot.id < new_snap.id,
                PlayerSnapshot.raw_payload.is_not(None),
            )
            .values(raw_payload=None)
        )
        await session.commit()
        return new_snap, True


def _extract_optional_daily_extras(resources: object) -> Dict[str, int]:
    if not isinstance(resources, dict):
        return {}
    aliases = {
        "match_red": ("match_red", "fartovy_red", "red_matches", "pink_matches"),
        "match_green": ("match_green", "fartovy_green", "green_matches", "black_matches"),
        "match_blue": ("match_blue", "wheel_blue_matches", "blue_matches"),
        "wheel_tickets": ("wheel_tickets", "fortune_tickets"),
        "poker_chips": ("poker_chips", "pokerChips", "chips"),
        "weapon_poison": ("weapon_poison", "poison_count", "poison"),
        "weapon_gunshot": ("weapon_gunshot", "gunshot_count", "gunshot"),
        "weapon_knife": ("weapon_knife", "knife_count", "knife"),
    }
    extras: Dict[str, int] = {}
    for canonical, cand_keys in aliases.items():
        for ck in cand_keys:
            raw = resources.get(ck)
            if raw is None or isinstance(raw, bool):
                continue
            try:
                val = int(raw)
            except (TypeError, ValueError):
                continue
            if val >= 0:
                extras[canonical] = val
                break
    return extras


def _validate_daily_resources(resources: object) -> Optional[dict]:
    """Проверяет, что словарь ресурсов содержит базовые ключи с целыми значениями >= 0 (stew и доп. ключи опциональны)."""
    if not isinstance(resources, dict):
        return None
    out = {}
    for k in _DAILY_RESOURCE_KEYS:
        raw = resources.get(k)
        if raw is None:
            if k in _REQUIRED_DAILY_RESOURCE_KEYS:
                return None
            raw = 0
        if isinstance(raw, bool):
            return None
        try:
            val = int(raw)
        except (TypeError, ValueError):
            return None
        if val < 0:
            return None
        out[k] = val
    out.update(_extract_optional_daily_extras(resources))
    return out


async def get_daily_resource_baseline(
    day_msk: str,
    engine: Optional[AsyncEngine] = None,
    account_id: int = 1,
) -> Optional[dict]:
    """Возвращает сохранённый базовый снимок ресурсов за указанную московскую дату (YYYY-MM-DD) для account_id."""
    if account_id is None or int(account_id) <= 0:
        raise ValueError("account_id must be a positive integer")
    acc_id = int(account_id)
    async with get_session(engine) as session:
        res = await session.execute(
            text(
                "SELECT day_msk, cigarettes, sugar, rubles, paper, soap, stew, "
                "match_red, match_green, match_blue, wheel_tickets, poker_chips, "
                "weapon_poison, weapon_gunshot, weapon_knife, captured_at "
                "FROM daily_resource_snapshots WHERE account_id = :account_id AND day_msk = :day_msk"
            ),
            {"account_id": acc_id, "day_msk": day_msk},
        )
        row = res.fetchone()
        if not row:
            return None
        return {
            "day_msk": row[0],
            "cigarettes": int(row[1]),
            "sugar": int(row[2]),
            "rubles": int(row[3]),
            "paper": int(row[4]),
            "soap": int(row[5]),
            "stew": int(row[6] or 0),
            "match_red": int(row[7]) if row[7] is not None else None,
            "match_green": int(row[8]) if row[8] is not None else None,
            "match_blue": int(row[9]) if row[9] is not None else None,
            "wheel_tickets": int(row[10]) if row[10] is not None else None,
            "poker_chips": int(row[11]) if row[11] is not None else None,
            "weapon_poison": int(row[12]) if row[12] is not None else None,
            "weapon_gunshot": int(row[13]) if row[13] is not None else None,
            "weapon_knife": int(row[14]) if row[14] is not None else None,
            "captured_at": str(row[15]),
        }


_BASELINE_INFLIGHT_KEYS: set = set()
_BASELINE_BG_TASKS: set = set()


def schedule_daily_resource_baseline(
    day_msk: str,
    resources: dict,
    *,
    engine: Optional[AsyncEngine] = None,
    account_id: int = 1,
) -> Optional[Any]:
    """Безопасно планирует фоновую фиксацию суточного снимка с дедупликацией по (account_id, day_msk)."""
    import asyncio

    try:
        acc_id = int(account_id or 1)
        if acc_id <= 0:
            return None
        key = (acc_id, str(day_msk))
        if key in _BASELINE_INFLIGHT_KEYS:
            return None
        loop = asyncio.get_running_loop()
    except Exception:
        return None

    _BASELINE_INFLIGHT_KEYS.add(key)

    async def _runner() -> None:
        try:
            await ensure_daily_resource_baseline(
                day_msk,
                dict(resources),
                engine=engine,
                account_id=acc_id,
            )
        except Exception as exc:
            logger.warning("ensure_daily_resource_baseline background error (account_id=%s, day=%s): %s", acc_id, day_msk, exc)
        finally:
            _BASELINE_INFLIGHT_KEYS.discard(key)

    task = loop.create_task(_runner())
    _BASELINE_BG_TASKS.add(task)
    task.add_done_callback(lambda t: _BASELINE_BG_TASKS.discard(t))
    return task


async def ensure_daily_resource_baseline(
    day_msk: str,
    resources: dict,
    captured_at: Optional[str] = None,
    engine: Optional[AsyncEngine] = None,
    account_id: int = 1,
) -> Optional[dict]:
    """
    Атомарно (INSERT OR IGNORE) фиксирует базовый снимок ресурсов за day_msk, если его ещё нет,
    и лениво инициализирует ранее отсутствовавшие (NULL) колонки текущим значением без ложной дельты.
    """
    valid = _validate_daily_resources(resources)
    if valid is None:
        return None

    if account_id is None or int(account_id) <= 0:
        raise ValueError("account_id must be a positive integer")
    acc_id = int(account_id)
    _last_known_resources[acc_id] = {k: valid[k] for k in _DAILY_RESOURCE_KEYS}
    cap_ts = captured_at or datetime.now(MSK_TZ).isoformat()
    cutoff_day = (datetime.now(MSK_TZ) - timedelta(days=90)).strftime("%Y-%m-%d")

    async with get_session(engine) as session:
        await session.execute(
            text(
                "INSERT INTO daily_resource_snapshots "
                "(account_id, day_msk, cigarettes, sugar, rubles, paper, soap, stew, "
                "match_red, match_green, match_blue, wheel_tickets, poker_chips, "
                "weapon_poison, weapon_gunshot, weapon_knife, captured_at) "
                "VALUES (:account_id, :day_msk, :cigarettes, :sugar, :rubles, :paper, :soap, :stew, "
                ":match_red, :match_green, :match_blue, :wheel_tickets, :poker_chips, "
                ":weapon_poison, :weapon_gunshot, :weapon_knife, :captured_at) "
                "ON CONFLICT (account_id, day_msk) DO NOTHING"
            ),
            {
                "account_id": acc_id,
                "day_msk": day_msk,
                "cigarettes": valid["cigarettes"],
                "sugar": valid["sugar"],
                "rubles": valid["rubles"],
                "paper": valid["paper"],
                "soap": valid["soap"],
                "stew": valid["stew"],
                "match_red": valid.get("match_red"),
                "match_green": valid.get("match_green"),
                "match_blue": valid.get("match_blue"),
                "wheel_tickets": valid.get("wheel_tickets"),
                "poker_chips": valid.get("poker_chips"),
                "weapon_poison": valid.get("weapon_poison"),
                "weapon_gunshot": valid.get("weapon_gunshot"),
                "weapon_knife": valid.get("weapon_knife"),
                "captured_at": cap_ts,
            },
        )
        # Если строка уже существовала до миграции и новые колонки были NULL - инициализируем их текущим значением
        for extra_col in _OPTIONAL_DAILY_EXTRA_KEYS:
            if extra_col in valid:
                await session.execute(
                    text(
                        f"UPDATE daily_resource_snapshots SET {extra_col} = :val "
                        f"WHERE account_id = :account_id AND day_msk = :day_msk AND {extra_col} IS NULL"
                    ),
                    {"val": valid[extra_col], "account_id": acc_id, "day_msk": day_msk},
                )
        await session.execute(
            text("DELETE FROM daily_resource_snapshots WHERE account_id = :account_id AND day_msk < :cutoff_day"),
            {"account_id": acc_id, "cutoff_day": cutoff_day},
        )
        await session.commit()

    return await get_daily_resource_baseline(day_msk, engine=engine, account_id=acc_id)


async def compute_daily_resource_deltas(
    current_resources: dict,
    now_msk=None,
    engine: Optional[AsyncEngine] = None,
    account_id: int = 1,
) -> Optional[dict]:
    """
    Фиксирует/читает суточную базу по MSK_TZ (YYYY-MM-DD) и возвращает:
    {day_msk, captured_at, baseline: {...}, deltas: {...}}.
    """
    valid = _validate_daily_resources(current_resources)
    if valid is None:
        return None

    if now_msk is None:
        now_dt = datetime.now(MSK_TZ)
    elif now_msk.tzinfo is None:
        now_dt = now_msk.replace(tzinfo=MSK_TZ)
    else:
        now_dt = now_msk.astimezone(MSK_TZ)

    day_msk = now_dt.strftime("%Y-%m-%d")
    baseline_row = await ensure_daily_resource_baseline(
        day_msk,
        valid,
        captured_at=now_dt.isoformat(),
        engine=engine,
        account_id=account_id,
    )
    if not baseline_row:
        return None

    out_keys = list(_DAILY_RESOURCE_KEYS if (isinstance(current_resources, dict) and "stew" in current_resources) else _REQUIRED_DAILY_RESOURCE_KEYS)
    for extra_col in _OPTIONAL_DAILY_EXTRA_KEYS:
        if extra_col in valid and baseline_row.get(extra_col) is not None:
            out_keys.append(extra_col)

    baseline = {k: int(baseline_row[k]) for k in out_keys}
    deltas = {k: int(valid[k]) - baseline[k] for k in out_keys}
    return {
        "day_msk": day_msk,
        "captured_at": baseline_row["captured_at"],
        "baseline": baseline,
        "deltas": deltas,
    }


def validate_notification_payload(
    category: str,
    title: str,
    message: Optional[str],
    drops: Optional[List[Dict[str, Any]]] = None,
    meta: Optional[Dict[str, Any]] = None,
    rewards: Optional[List[Dict[str, Any]]] = None,
) -> tuple[bool, str]:
    """
    Единый строгий валидатор уведомлений до записи в БД и отправки в Telegram.
    Блокирует пустые заголовки, пустые дропы для игровых наград и безымянные заглушки боссов.
    """
    clean_title = str(title or "").strip()
    clean_msg = str(message or "").strip()
    if not clean_title or clean_title in {"Уведомление", "Босс", "Событие"}:
        return False, "empty_or_placeholder_title"

    meta_dict = meta if isinstance(meta, dict) else {}
    if meta_dict.get("is_alert") is True:
        if not clean_msg and not clean_title:
            return False, "empty_alert_body"
        return True, "ok"

    cat = str(category or "").strip().lower()
    is_defeat = meta_dict.get("type") == "boss_defeat" or "поражение" in clean_title.lower()
    is_auto_combo = (
        meta_dict.get("type") == "auto_combo_done"
        or str(meta_dict.get("event_type") or "").strip().lower() == "auto_combo_done"
        or "авто-комбо" in clean_title.lower()
    )

    if cat in _DROP_NOTIFICATION_CATEGORIES and not is_defeat and not is_auto_combo:
        has_real_reward = any(
            isinstance(r, dict) and float(r.get("amount") or 0) > 0
            for r in (rewards or [])
        )
        has_real_drop = any(
            isinstance(d, dict) and (
                d.get("title") or d.get("name") or d.get("itemId") or d.get("id") or float(d.get("amount") or 0) > 0
            )
            for d in (drops or [])
        )
        if not has_real_reward and not has_real_drop:
            return False, "empty_drops"

    if cat in ("boss", "bosses") and not is_defeat:
        lower_t = clean_title.lower()
        if (lower_t == "победа над боссом: босс" or lower_t.startswith("победа над боссом: босс (")) and not meta_dict.get("boss_id"):
            return False, "unresolved_boss_name"

    return True, "ok"
