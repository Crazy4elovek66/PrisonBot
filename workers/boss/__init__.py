from workers.boss.auto_combo import BossAutoComboMixin
from workers.boss.common import resolve_boss_worker_attr
from workers.boss.formatting import (
    MODE_ALIASES,
    _normalize_boss_mode,
    format_boss_outcome_telegram_message,
    resolve_catalog_boss_max_hp,
    resolve_defeat_boss_hp,
)
from workers.boss.melee import (
    MELEE_CONFIG,
    BossMeleeMixin,
    _extract_fight_session_key,
    _extract_fight_started_at,
    compute_melee_weapon_cooldowns,
)
from workers.boss.rewards import BossRewardsMixin
from workers.boss.summon import BossSummonMixin
from workers.boss.watcher import BossWatcherMixin, compute_adaptive_battle_poll_interval

__all__ = [
    "resolve_boss_worker_attr",
    "format_boss_outcome_telegram_message",
    "MODE_ALIASES",
    "_normalize_boss_mode",
    "resolve_catalog_boss_max_hp",
    "resolve_defeat_boss_hp",
    "MELEE_CONFIG",
    "_extract_fight_session_key",
    "_extract_fight_started_at",
    "compute_melee_weapon_cooldowns",
    "compute_adaptive_battle_poll_interval",
    "BossAutoComboMixin",
    "BossMeleeMixin",
    "BossWatcherMixin",
    "BossRewardsMixin",
    "BossSummonMixin",
]
