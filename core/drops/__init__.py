from typing import Any, Dict, List

from core.drops.catalog import DropCatalogMixin, SetCatalogIndex
from core.drops.constants import (
    CLOTHING_ZONE_LABELS,
    CURRENCY_LABELS,
    MODE_TITLES,
    STASH_GEAR_NAMES,
    TATTOO_ZONE_LABELS,
    _STASHED_PREFIX_RE,
    _STASHED_SUFFIX_RE,
    _normalize_set_token,
    _parse_set_bonuses,
    clean_stashed_gear_name,
    format_set_bonus_text,
    is_stashed_gear_item,
    resolve_zone_label,
)
from core.drops.formatters import DropFormatterMixin
from core.drops.normalizer import DropNormalizerMixin
from core.drops.parsers import DropParsersMixin
from core.drops.storage import DropStorageMixin


class DropParser(
    DropCatalogMixin,
    DropNormalizerMixin,
    DropFormatterMixin,
    DropParsersMixin,
    DropStorageMixin,
):
    """Парсер и нормализатор наград, дропа и уведомлений."""

    _cosmetic_cache_loaded: bool = False
    _tattoo_by_id: Dict[int, Dict[str, Any]] = {}
    _clothing_by_id: Dict[int, Dict[str, Any]] = {}
    _camera_by_id: Dict[int, Dict[str, Any]] = {}
    _clothing_set_ids: Dict[str, List[int]] = {}
    _tattoo_set_ids: Dict[str, List[int]] = {}
    _collection_item_map: Dict[str, str] = {}
    _collection_image_map: Dict[str, str] = {}
    _collection_catalog_loaded: bool = False
    _last_prune_ts: float = 0.0
    clean_stashed_gear_name = staticmethod(clean_stashed_gear_name)


enrich_drops_with_set_progress = DropParser.enrich_drops_with_set_progress

__all__ = [
    "CLOTHING_ZONE_LABELS",
    "TATTOO_ZONE_LABELS",
    "STASH_GEAR_NAMES",
    "CURRENCY_LABELS",
    "MODE_TITLES",
    "_STASHED_PREFIX_RE",
    "_STASHED_SUFFIX_RE",
    "resolve_zone_label",
    "is_stashed_gear_item",
    "clean_stashed_gear_name",
    "_parse_set_bonuses",
    "format_set_bonus_text",
    "_normalize_set_token",
    "SetCatalogIndex",
    "DropCatalogMixin",
    "DropNormalizerMixin",
    "DropFormatterMixin",
    "DropParsersMixin",
    "DropStorageMixin",
    "DropParser",
    "enrich_drops_with_set_progress",
]
