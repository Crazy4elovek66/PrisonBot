"""
Единый потокобезопасный (mtime) синглтон-кэш статических JSON-справочников игры в RAM.
Устраняет повторное синхронное чтение и дублирование в памяти:
- storage/bosses_catalog.json (~1.75 МБ)
- storage/tattoo_clothing_cache.json (~8.5 МБ)
- storage/collections_catalog.json
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_STORAGE_DIR = _PROJECT_ROOT / "storage"

_DEFAULT_BOSSES_PATH = _STORAGE_DIR / "bosses_catalog.json"
_DEFAULT_WARDROBE_PATH = _STORAGE_DIR / "tattoo_clothing_cache.json"
_DEFAULT_COLLECTIONS_PATH = _STORAGE_DIR / "collections_catalog.json"

_lock = threading.Lock()
_cache: Dict[str, Tuple[float, Any]] = {}


def _load_json_cached(path: Path, default: Any) -> Any:
    try:
        resolved = path.resolve()
        if not resolved.exists():
            return default
        mtime = resolved.stat().st_mtime
        key = str(resolved)
        with _lock:
            entry = _cache.get(key)
            if entry is not None and entry[0] == mtime:
                return entry[1]
        data = json.loads(resolved.read_text(encoding="utf-8"))
        with _lock:
            _cache[key] = (mtime, data)
        return data
    except Exception as exc:
        logger.warning("Ошибка чтения JSON-справочника %s: %s", path, exc)
        return default


def get_bosses_catalog(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    data = _load_json_cached(Path(path) if path else _DEFAULT_BOSSES_PATH, [])
    return data if isinstance(data, list) else []


def get_tattoo_clothing_cache(path: Optional[Path] = None) -> Dict[str, Any]:
    data = _load_json_cached(Path(path) if path else _DEFAULT_WARDROBE_PATH, {})
    return data if isinstance(data, dict) else {}


def get_collections_catalog(path: Optional[Path] = None) -> Any:
    return _load_json_cached(Path(path) if path else _DEFAULT_COLLECTIONS_PATH, {})


def clear_catalog_cache() -> None:
    with _lock:
        _cache.clear()
