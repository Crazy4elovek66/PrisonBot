"""
Центральный реестр фича-флагов и белого списка бета-тестеров (off / beta / public).
Хранит переопределения в GlobalSetting (PostgreSQL / SQLite) с легким in-memory кэшем.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from core.database import get_engine, get_session
from core.models import GlobalSetting

logger = logging.getLogger(__name__)

FEATURE_FLAGS_SETTING_KEY = "feature_flags_config"

STAGE_OFF = "off"
STAGE_BETA = "beta"
STAGE_PUBLIC = "public"
VALID_STAGES = (STAGE_OFF, STAGE_BETA, STAGE_PUBLIC)

DEFAULT_BETA_TESTERS: List[str] = ["crazy4elovek", "wick_mode"]

FEATURE_REGISTRY: Dict[str, Dict[str, str]] = {
    "beta_sandbox_badge": {
        "key": "beta_sandbox_badge",
        "title": "Индикатор бета-среды",
        "description": "Показывает компактный бейдж BETA в шапке WebApp для участников раннего тестирования.",
        "default_stage": STAGE_BETA,
    },
    "auto_combo": {
        "key": "auto_combo",
        "title": "Авто-комбо",
        "description": "Открывает подвкладку и автоматическое пробитие комбо в боях с боссами для всех пользователей.",
        "default_stage": STAGE_PUBLIC,
    },
    "subscriptions_billing": {
        "key": "subscriptions_billing",
        "title": "Подписки и оплата",
        "description": "Отображение тарифов и оплаты подписки в интерфейсе Mini App",
        "default_stage": STAGE_BETA,
    },
    "subscriptions_enforcement": {
        "key": "subscriptions_enforcement",
        "title": "Контроль платной подписки",
        "description": "Ограничивает запуск воркеров и ставит аккаунты на паузу при отсутствии активной подписки.",
        "default_stage": STAGE_OFF,
    },
}

_CACHE_TTL_SEC = 60.0
# (engine_id, loaded_monotonic, config_dict)
_FF_CACHE: Optional[Tuple[int, float, Dict[str, Any]]] = None


def invalidate_feature_flags_cache() -> None:
    """Сбрасывает in-memory кэш фича-флагов и белого списка тестеров."""
    global _FF_CACHE
    _FF_CACHE = None


def normalize_tester_identifier(raw: Any) -> str:
    """Убирает пробелы и ведущий '@', приводит username к нижнему регистру; числовые tg_id оставляет строкой."""
    val = str(raw or "").strip()
    if val.startswith("@"):
        val = val[1:].strip()
    return val.lower()


def _normalize_config(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    raw_testers = src.get("beta_testers")
    testers: List[str] = []
    if isinstance(raw_testers, list) and len(raw_testers) > 0:
        seen = set()
        for t in raw_testers:
            norm = normalize_tester_identifier(t)
            if norm and norm not in seen:
                seen.add(norm)
                testers.append(norm)
    else:
        testers = list(DEFAULT_BETA_TESTERS)

    raw_overrides = src.get("feature_overrides")
    overrides: Dict[str, str] = {}
    if isinstance(raw_overrides, dict):
        for k, v in raw_overrides.items():
            key = str(k or "").strip()
            stage = str(v or "").strip().lower()
            if key in FEATURE_REGISTRY and stage in VALID_STAGES:
                overrides[key] = stage

    return {
        "beta_testers": testers,
        "feature_overrides": overrides,
    }


def _current_config_sync() -> Dict[str, Any]:
    if _FF_CACHE is not None:
        return _FF_CACHE[2]
    return {"beta_testers": list(DEFAULT_BETA_TESTERS), "feature_overrides": {}}


async def load_feature_flags_config(
    engine: Optional[AsyncEngine] = None,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """Загружает конфигурацию фича-флагов из GlobalSetting с in-memory кэшем."""
    global _FF_CACHE
    eng = engine or get_engine()
    eng_id = id(eng)
    now_m = time.monotonic()

    if not force and _FF_CACHE is not None:
        c_eid, c_ts, c_data = _FF_CACHE
        if c_eid == eng_id and (now_m - c_ts) < _CACHE_TTL_SEC:
            return c_data

    cfg = {"beta_testers": list(DEFAULT_BETA_TESTERS), "feature_overrides": {}}
    try:
        async with get_session(eng) as session:
            row = (
                await session.execute(
                    select(GlobalSetting).where(GlobalSetting.key == FEATURE_FLAGS_SETTING_KEY)
                )
            ).scalar_one_or_none()
            if row is not None and row.value_json:
                parsed = json.loads(row.value_json)
                cfg = _normalize_config(parsed)
    except Exception as exc:
        logger.debug("[FEATURE_FLAGS] Ошибка чтения GlobalSetting: %s", exc)

    _FF_CACHE = (eng_id, now_m, cfg)
    return cfg


async def save_feature_flags_config(
    *,
    beta_testers: Optional[List[str]] = None,
    feature_overrides: Optional[Dict[str, Optional[str]]] = None,
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    """Сохраняет настройки фича-флагов в GlobalSetting и обновляет кэш."""
    global _FF_CACHE
    eng = engine or get_engine()
    current = await load_feature_flags_config(eng, force=True)
    merged: Dict[str, Any] = {
        "beta_testers": list(current["beta_testers"]),
        "feature_overrides": dict(current["feature_overrides"]),
    }

    if beta_testers is not None:
        norm_list: List[str] = []
        seen = set()
        for t in beta_testers:
            norm = normalize_tester_identifier(t)
            if norm and norm not in seen:
                seen.add(norm)
                norm_list.append(norm)
        merged["beta_testers"] = norm_list if norm_list else list(DEFAULT_BETA_TESTERS)

    if feature_overrides is not None:
        for k, v in feature_overrides.items():
            key = str(k or "").strip()
            if key not in FEATURE_REGISTRY:
                continue
            if v is None or str(v).strip().lower() in ("", "default", "reset"):
                merged["feature_overrides"].pop(key, None)
            else:
                st = str(v).strip().lower()
                if st not in VALID_STAGES:
                    raise ValueError(f"Недопустимая стадия фичи '{st}'")
                merged["feature_overrides"][key] = st

    normalized = _normalize_config(merged)
    payload_json = json.dumps(normalized, ensure_ascii=False)

    async with get_session(eng) as session:
        row = (
            await session.execute(
                select(GlobalSetting).where(GlobalSetting.key == FEATURE_FLAGS_SETTING_KEY)
            )
        ).scalar_one_or_none()
        if row is None:
            row = GlobalSetting(
                key=FEATURE_FLAGS_SETTING_KEY,
                value_json=payload_json,
                updated_at=datetime.utcnow(),
            )
            session.add(row)
        else:
            row.value_json = payload_json
            row.updated_at = datetime.utcnow()
        await session.commit()

    _FF_CACHE = (id(eng), time.monotonic(), normalized)
    return normalized


async def set_feature_override(
    feature_key: str,
    stage: Optional[str],
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    """Устанавливает переопределение стадии фичи ('off'|'beta'|'public'|None/'default')."""
    key = str(feature_key or "").strip()
    if key not in FEATURE_REGISTRY:
        raise KeyError(f"Неизвестная фича '{key}'")
    return await save_feature_flags_config(feature_overrides={key: stage}, engine=engine)


async def set_beta_testers(
    testers: List[str],
    engine: Optional[AsyncEngine] = None,
) -> Dict[str, Any]:
    """Обновляет белый список бета-тестеров в БД."""
    return await save_feature_flags_config(beta_testers=testers, engine=engine)


def get_beta_testers() -> List[str]:
    """Возвращает текущий список бета-тестеров из кэша или дефолта."""
    return list(_current_config_sync().get("beta_testers") or DEFAULT_BETA_TESTERS)


def is_beta_tester(
    tg_username: Optional[str] = None,
    tg_id: Optional[Any] = None,
) -> bool:
    """Проверяет, входит ли пользователь в белый список бета-тестеров (независимо от is_admin)."""
    testers = set(get_beta_testers())
    if tg_username:
        norm_u = normalize_tester_identifier(tg_username)
        if norm_u and norm_u in testers:
            return True
    if tg_id is not None and str(tg_id).strip():
        norm_id = normalize_tester_identifier(str(tg_id))
        if norm_id and norm_id in testers:
            return True
    return False


def get_effective_stage(feature_key: str) -> str:
    """Возвращает итоговую стадию фичи (override из БД -> default_stage из реестра -> 'off')."""
    key = str(feature_key or "").strip()
    cfg = _current_config_sync()
    overrides = cfg.get("feature_overrides") or {}
    if key in overrides and overrides[key] in VALID_STAGES:
        return overrides[key]
    meta = FEATURE_REGISTRY.get(key)
    if meta:
        return str(meta.get("default_stage") or STAGE_OFF)
    return STAGE_OFF


def is_feature_enabled(
    feature_key: str,
    *,
    tg_username: Optional[str] = None,
    tg_id: Optional[Any] = None,
) -> bool:
    """Проверяет доступность фичи для конкретного пользователя."""
    stage = get_effective_stage(feature_key)
    if stage == STAGE_PUBLIC:
        return True
    if stage == STAGE_BETA:
        return is_beta_tester(tg_username=tg_username, tg_id=tg_id)
    return False


def get_user_feature_snapshot(
    *,
    tg_username: Optional[str] = None,
    tg_id: Optional[Any] = None,
) -> Dict[str, Any]:
    """Возвращает словарь доступных фич и статус бета-тестера для WebApp."""
    tester = is_beta_tester(tg_username=tg_username, tg_id=tg_id)
    features = {
        key: is_feature_enabled(key, tg_username=tg_username, tg_id=tg_id)
        for key in FEATURE_REGISTRY
    }
    return {
        "is_beta_tester": tester,
        "features": features,
    }


def should_run_feature_for_account(feature_key: str, account: Any) -> bool:
    """Проверка доступности фичи для фоновых воркеров и планировщика по объекту Account."""
    if account is None:
        return get_effective_stage(feature_key) == STAGE_PUBLIC
    return is_feature_enabled(
        feature_key,
        tg_username=getattr(account, "owner_username", None),
        tg_id=getattr(account, "owner_tg_id", None),
    )


async def is_feature_enabled_for_account_id(
    feature_key: str,
    account_id: int,
    engine: Optional[AsyncEngine] = None,
) -> bool:
    """Асинхронно проверяет доступность фичи для account_id (с кэшем конфигурации)."""
    eng = engine or get_engine()
    await load_feature_flags_config(eng)
    stage = get_effective_stage(feature_key)
    if stage == STAGE_PUBLIC:
        return True
    if stage != STAGE_BETA or eng is None:
        return False
    try:
        from core.models import Account
        async with get_session(eng) as session:
            acc = await session.get(Account, int(account_id))
            return should_run_feature_for_account(feature_key, acc)
    except Exception:
        return False


def list_feature_flags_admin_view() -> List[Dict[str, Any]]:
    """Возвращает список фич с default/override/effective стадиями для админ-панели."""
    cfg = _current_config_sync()
    overrides = cfg.get("feature_overrides") or {}
    out: List[Dict[str, Any]] = []
    for key, meta in FEATURE_REGISTRY.items():
        override_stage = overrides.get(key)
        effective_stage = override_stage if override_stage in VALID_STAGES else meta["default_stage"]
        out.append(
            {
                "key": key,
                "title": meta["title"],
                "description": meta["description"],
                "default_stage": meta["default_stage"],
                "override_stage": override_stage,
                "effective_stage": effective_stage,
            }
        )
    return out
