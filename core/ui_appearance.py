import json
import logging
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_engine, get_session
from core.models import GlobalSetting

logger = logging.getLogger(__name__)

UI_APPEARANCE_KEY = "ui_appearance"
VALID_SEASONS = ("none", "winter")

DEFAULT_UI_APPEARANCE: Dict[str, Any] = {
    "season": "none",
    "winter_snow": True,
    "winter_garland": False,
}

# Кэш вида (engine_id, dict_payload) чтобы не смешивать разные test engines
_APPEARANCE_CACHE: Optional[Tuple[int, Dict[str, Any]]] = None


def invalidate_ui_appearance_cache() -> None:
    """Сбрасывает in-memory кэш сезонной настройки."""
    global _APPEARANCE_CACHE
    _APPEARANCE_CACHE = None


def normalize_ui_appearance(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Нормализует объект настроек сезонного оформления к строгой схеме."""
    src = raw if isinstance(raw, dict) else {}
    season = str(src.get("season") or "none").strip().lower()
    if season not in VALID_SEASONS:
        season = "none"
    winter_snow = bool(src.get("winter_snow", True))
    winter_garland = bool(src.get("winter_garland", False))
    return {
        "season": season,
        "winter_snow": winter_snow,
        "winter_garland": winter_garland,
    }


async def _read_from_session(session: AsyncSession) -> Dict[str, Any]:
    row = (
        await session.execute(
            select(GlobalSetting).where(GlobalSetting.key == UI_APPEARANCE_KEY)
        )
    ).scalar_one_or_none()
    if row is None or not row.value_json:
        return dict(DEFAULT_UI_APPEARANCE)
    try:
        parsed = json.loads(row.value_json)
    except Exception:
        return dict(DEFAULT_UI_APPEARANCE)
    return normalize_ui_appearance(parsed)


async def get_ui_appearance(
    session: Optional[AsyncSession] = None,
    *,
    engine: Optional[Any] = None,
) -> Dict[str, Any]:
    """Возвращает текущие глобальные настройки сезонного оформления (с fail-open fallback)."""
    global _APPEARANCE_CACHE
    if session is not None:
        try:
            return await _read_from_session(session)
        except Exception as e:
            logger.debug("Ошибка чтения ui_appearance из сессии: %s", e)
            return dict(DEFAULT_UI_APPEARANCE)

    eng = engine or get_engine()
    eng_id = id(eng)
    if _APPEARANCE_CACHE is not None and _APPEARANCE_CACHE[0] == eng_id:
        return dict(_APPEARANCE_CACHE[1])

    try:
        async with get_session(eng) as db_sess:
            data = await _read_from_session(db_sess)
            _APPEARANCE_CACHE = (eng_id, dict(data))
            return dict(data)
    except Exception as e:
        logger.debug("Ошибка чтения ui_appearance из БД (fallback to default): %s", e)
        return dict(DEFAULT_UI_APPEARANCE)


async def set_ui_appearance(
    session: Optional[AsyncSession] = None,
    *,
    season: str,
    winter_snow: Optional[bool] = None,
    winter_garland: Optional[bool] = None,
    engine: Optional[Any] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Сохраняет глобальные настройки сезонного оформления и сбрасывает кэш."""
    norm_season = str(season or "").strip().lower()
    if norm_season not in VALID_SEASONS:
        raise ValueError(f"Unsupported season: {season}")

    async def _apply(db_sess: AsyncSession) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        row = (
            await db_sess.execute(
                select(GlobalSetting).where(GlobalSetting.key == UI_APPEARANCE_KEY)
            )
        ).scalar_one_or_none()
        if row is not None and row.value_json:
            try:
                before = normalize_ui_appearance(json.loads(row.value_json))
            except Exception:
                before = dict(DEFAULT_UI_APPEARANCE)
        else:
            before = dict(DEFAULT_UI_APPEARANCE)

        after = {
            "season": norm_season,
            "winter_snow": before["winter_snow"] if winter_snow is None else bool(winter_snow),
            "winter_garland": before["winter_garland"] if winter_garland is None else bool(winter_garland),
        }
        payload_str = json.dumps(after, ensure_ascii=False)
        if row is None:
            row = GlobalSetting(
                key=UI_APPEARANCE_KEY,
                value_json=payload_str,
                updated_at=datetime.utcnow(),
            )
            db_sess.add(row)
        else:
            row.value_json = payload_str
            row.updated_at = datetime.utcnow()
        await db_sess.commit()
        return before, after

    if session is not None:
        res = await _apply(session)
        invalidate_ui_appearance_cache()
        return res

    eng = engine or get_engine()
    async with get_session(eng) as db_sess:
        res = await _apply(db_sess)
    invalidate_ui_appearance_cache()
    return res
