"""Фасад обратной совместимости поверх модулей `core/drops/*`."""

from core.drops import (
    CLOTHING_ZONE_LABELS,
    CURRENCY_LABELS,
    MODE_TITLES,
    STASH_GEAR_NAMES,
    TATTOO_ZONE_LABELS,
    DropCatalogMixin,
    DropFormatterMixin,
    DropNormalizerMixin,
    DropParser,
    DropParsersMixin,
    DropStorageMixin,
    SetCatalogIndex,
    _STASHED_PREFIX_RE,
    _STASHED_SUFFIX_RE,
    _normalize_set_token,
    _parse_set_bonuses,
    clean_stashed_gear_name,
    enrich_drops_with_set_progress,
    format_set_bonus_text,
    is_stashed_gear_item,
    resolve_zone_label,
)
from core.drops import __all__ as __all__
