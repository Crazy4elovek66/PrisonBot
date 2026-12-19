from datetime import datetime, timezone
from typing import Optional, Any
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    JSON,
    UniqueConstraint,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class Account(Base):
    __tablename__ = "accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    game_user_id = Column(BigInteger, nullable=True)
    nickname = Column(String(100), nullable=True)
    phone = Column(String(50), unique=True, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    owner_tg_id = Column(BigInteger, nullable=True, index=True)
    owner_username = Column(String(100), nullable=True)
    role = Column(String(20), default="user", nullable=False)
    status = Column(String(20), default="active", nullable=False)
    tier = Column(String(20), default="free", nullable=False)
    priority_score = Column(Integer, default=0, nullable=False)
    proxy_url = Column(Text, nullable=True)
    session_name = Column(String(120), nullable=True)
    expires_at = Column(DateTime, nullable=True)
    waitlist_joined_at = Column(DateTime, nullable=True)
    waitlist_notified_at = Column(DateTime, nullable=True)
    terms_accepted_at = Column(DateTime, nullable=True)
    terms_version = Column(String(32), nullable=True)
    subscription_paused_at = Column(DateTime(timezone=True), nullable=True)
    subscription_notified_at = Column(DateTime(timezone=True), nullable=True)
    paid_sub_paused_at = Column(DateTime(timezone=True), nullable=True, index=True)
    last_webapp_open_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        Index("ix_accounts_status_priority", "status", "priority_score", "waitlist_joined_at"),
    )

    session_data = relationship("SessionData", back_populates="account", uselist=False, cascade="all, delete-orphan")
    snapshots = relationship("PlayerSnapshot", back_populates="account", cascade="all, delete-orphan")
    action_logs = relationship("ActionLog", back_populates="account", cascade="all, delete-orphan")
    config = relationship("BotConfig", back_populates="account", uselist=False, cascade="all, delete-orphan")
    notifications = relationship("Notification", back_populates="account", cascade="all, delete-orphan")
    sent_friend_requests = relationship("SentFriendRequest", back_populates="account", cascade="all, delete-orphan")
    cached_raid_posts = relationship("CachedRaidPost", back_populates="account", cascade="all, delete-orphan")
    friend_stats = relationship("FriendStats", back_populates="account", cascade="all, delete-orphan")
    boss_friend_damage_logs = relationship("BossFriendDamageLog", back_populates="account", cascade="all, delete-orphan")
    friends_count_snapshots = relationship("FriendsCountSnapshot", back_populates="account", cascade="all, delete-orphan")
    boss_presets = relationship("BossPreset", back_populates="account", cascade="all, delete-orphan")
    boss_battle_snapshot = relationship("BossBattleSnapshot", back_populates="account", uselist=False, cascade="all, delete-orphan")


class SessionData(Base):
    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, unique=True)
    access_token = Column(Text, nullable=True)
    refresh_token = Column(Text, nullable=True)
    access_exp = Column(BigInteger, default=0, nullable=False)
    init_data = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    account = relationship("Account", back_populates="session_data")


class PlayerSnapshot(Base):
    __tablename__ = "player_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    level = Column(Integer, default=0, nullable=False)
    authority = Column(BigInteger, default=0, nullable=False, index=True)
    biceps = Column(BigInteger, default=0, nullable=False)
    energy = Column(Integer, default=0, nullable=False)
    max_energy = Column(Integer, default=0, nullable=False)
    cigarettes = Column(BigInteger, default=0, nullable=False)
    sugar = Column(BigInteger, default=0, nullable=False)
    rubles = Column(BigInteger, default=0, nullable=False)
    paper = Column(BigInteger, default=0, nullable=False)
    soap = Column(BigInteger, default=0, nullable=False)
    can_claim_toilet_paper = Column(Boolean, default=False, nullable=False)
    last_business_collect_time = Column(String(100), nullable=True)
    raw_payload = Column(JSON(none_as_null=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    account = relationship("Account", back_populates="snapshots")

    __table_args__ = (
        Index("idx_player_snapshots_acc_created", "account_id", "created_at"),
        Index(
            "idx_player_snapshots_acc_id_raw_notnull",
            "account_id",
            "id",
            postgresql_where=text("raw_payload IS NOT NULL"),
        ),
    )


class ActionLog(Base):
    __tablename__ = "action_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    action_type = Column(String(100), nullable=False)
    endpoint = Column(String(255), nullable=False)
    status_code = Column(Integer, nullable=True)
    success = Column(Boolean, default=True, nullable=False)
    details = Column(JSON(none_as_null=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    account = relationship("Account", back_populates="action_logs")

    __table_args__ = (
        Index("ix_action_logs_created_at", "created_at"),
        Index("idx_action_logs_acc_created", "account_id", "created_at"),
    )


class BotConfig(Base):
    __tablename__ = "bot_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, unique=True)
    is_paused = Column(Boolean, default=False, nullable=False)
    sleep_mode_enabled = Column(Boolean, default=False, nullable=False)
    sleep_start_hour = Column(Integer, default=2, nullable=False)
    sleep_end_hour = Column(Integer, default=7, nullable=False)

    # Routine
    auto_toilet_paper = Column(Boolean, default=False, nullable=False)
    auto_business = Column(Boolean, default=False, nullable=False)
    auto_beard = Column(Boolean, default=False, nullable=False)
    auto_podogrev = Column(Boolean, default=False, nullable=False)
    auto_podogrev_send = Column(Boolean, default=False, nullable=False)
    auto_katala = Column(Boolean, default=False, nullable=False)
    auto_biceps = Column(Boolean, default=False, nullable=False)
    auto_spit_balanda = Column(Boolean, default=False, nullable=False)
    auto_throw_yeast = Column(Boolean, default=False, nullable=False)
    auto_monthly_tasks = Column(Boolean, default=False, nullable=False)
    auto_kolsik = Column(Boolean, default=False, nullable=False)
    kolsik_currency = Column(String(20), default="paper", nullable=False)

    # Bosses
    auto_boss_enabled = Column(Boolean, default=False, nullable=False)
    auto_boss_hits = Column(Boolean, default=False, nullable=False)
    auto_boss_summon = Column(Boolean, default=False, nullable=False)
    boss_auto_melee = Column(Boolean, default=False, nullable=False)
    boss_allow_paid_weapons = Column(Boolean, default=False, nullable=False)
    boss_targets = Column(JSON, default=list, nullable=False)
    boss_auto_buy_keys = Column(Boolean, default=False, nullable=False)
    boss_auto_buy_keys_ids = Column(Text, default="[]", nullable=False)
    boss_auto_buy_min_rubles = Column(Integer, default=0, nullable=False)
    boss_auto_buy_min_paper = Column(Integer, default=0, nullable=False)
    boss_buy_blocklist = Column(JSON, default=dict, nullable=False)
    active_boss_context_json = Column(JSON, default=dict, nullable=False)
    skip_combo_confirm = Column(Boolean, default=False, nullable=False)

    # Prisons & Masters
    auto_prison = Column(Boolean, default=False, nullable=False)
    prison_target_id = Column(Integer, default=0, nullable=False)
    prison_prefer_night = Column(Boolean, default=False, nullable=False)
    prison_min_energy = Column(Integer, default=10, nullable=False)
    auto_masters = Column(Boolean, default=False, nullable=False)
    master_target_id = Column(Integer, default=1, nullable=False)

    # Social & Events
    auto_gifts = Column(Boolean, default=False, nullable=False)
    auto_friends = Column(Boolean, default=False, nullable=False)
    auto_events = Column(Boolean, default=False, nullable=False)

    # Games & Zaruby
    auto_poker_enabled = Column(Boolean, default=False, nullable=False)
    auto_fartovy_enabled = Column(Boolean, default=False, nullable=False)
    tg_fartovy_goat_bonus = Column(Boolean, default=True, nullable=False)
    fartovy_goat_bonus_notified = Column(Boolean, default=False, nullable=False)
    auto_zaruby_enabled = Column(Boolean, default=False, nullable=False)
    auto_zaruby_tier = Column(String(32), default="pacan", nullable=False)
    auto_sled_enabled = Column(Boolean, default=False, nullable=False)
    sled_push_power = Column(String(16), default="normal", nullable=False)
    auto_sled_buy_sled = Column(Boolean, default=False, nullable=False)
    sled_auto_build = Column(Boolean, default=False, nullable=False)
    sled_build_preset = Column(String(32), default="best_efficiency", nullable=False)
    sled_tracked_id = Column(Integer, default=None, nullable=True)
    sled_tracked_durability = Column(Integer, default=0, nullable=False)
    last_notified_menyala_cycle = Column(String(64), default="", nullable=False)

    # Friend Filters
    friend_accept_all = Column(Boolean, default=False, nullable=False)
    friend_filter_mode = Column(String(10), default="and", nullable=False)  # "and" | "or"
    friend_min_level = Column(Integer, default=0, nullable=False)
    friend_min_authority = Column(BigInteger, default=0, nullable=False)
    friend_min_biceps = Column(Integer, default=0, nullable=False)
    friend_min_talents = Column(Integer, default=0, nullable=False)
    friend_min_poison_damage = Column(Integer, default=0, nullable=False)
    friend_min_total_damage = Column(Integer, default=0, nullable=False)
    friend_auto_decline_below = Column(Boolean, default=False, nullable=False)
    friend_require_obshak = Column(Boolean, default=False, nullable=False)
    friend_min_obshak_type = Column(String(20), default="pacan", nullable=False)

    # Friend Outreach & Limits (Safe Auto-Friend Radar)
    auto_friend_outreach = Column(Boolean, default=False, nullable=False)
    auto_parse_news_raids = Column(Boolean, default=False, nullable=False)
    friend_outreach_daily_limit = Column(Integer, default=100, nullable=False)
    friend_outreach_min_damage = Column(BigInteger, default=0, nullable=False)
    friend_outreach_max_damage = Column(BigInteger, default=0, nullable=False)
    friend_outreach_only_active = Column(Boolean, default=True, nullable=False)
    friends_parser_tier = Column(String(20), default="accessible", nullable=False)
    friends_parser_min_authority = Column(BigInteger, default=0, nullable=False)
    friends_parser_max_authority = Column(BigInteger, default=0, nullable=False)
    raid_tg_channels = Column(JSON, default=list, nullable=False)
    guild_scan_cursor = Column(Integer, default=0, nullable=False)
    boss_queue_cursor = Column(Integer, default=0, nullable=False)
    outreach_criteria = Column(JSON, default=dict, nullable=False)

    # Friend Cleanup
    auto_friend_cleanup = Column(Boolean, default=False, nullable=False)
    friend_cleanup_inactive_days = Column(Integer, default=14, nullable=False)
    friend_cleanup_daily_limit = Column(Integer, default=5, nullable=False)
    friend_cleanup_trigger_threshold = Column(Integer, default=10, nullable=False)

    # Admin Status Guard (мысль персонажа)
    status_guard_enabled = Column(Boolean, default=False, nullable=False)
    status_guard_text = Column(String(55), default="", nullable=False)
    status_guard_interval_minutes = Column(Integer, default=3, nullable=False)
    status_guard_last_observed = Column(String(128), default="", nullable=False)
    status_guard_last_enforced_at = Column(DateTime, nullable=True)
    thoughts_custom_text = Column(String(128), default="", nullable=False)
    thoughts_short_signature = Column(String(64), default="", nullable=False)
    thoughts_full_phrase = Column(String(64), default="", nullable=False)
    thoughts_last_seen_text = Column(String(128), nullable=True)
    thoughts_last_checked_at = Column(DateTime, nullable=True)
    thoughts_last_applied_at = Column(DateTime, nullable=True)

    # Admin Control Plane
    admin_disabled_modules = Column(JSON, default=list, nullable=False)

    # Personal Telegram Notification Modules
    tg_notifications_enabled = Column(Boolean, default=True, nullable=False)
    tg_notify_modules = Column(JSON, default=dict, nullable=False)

    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    account = relationship("Account", back_populates="config")


class Notification(Base):
    __tablename__ = "notifications"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    category = Column(String(32), index=True, nullable=False)  # "bosses", "prisons", "business", "other"
    title = Column(String(255), nullable=False)
    subtitle = Column(String(255), nullable=True)
    rewards = Column(JSON, default=list, nullable=False)
    drops = Column(JSON, default=list, nullable=False)
    meta_json = Column(JSON, default=dict, nullable=False)
    is_read = Column(Boolean, default=False, index=True, nullable=False)
    event_key = Column(String(128), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True, nullable=False)

    __table_args__ = (
        Index("idx_notifications_acc_read_created", "account_id", "is_read", desc("created_at")),
        Index("idx_notifications_acc_created", "account_id", desc("created_at")),
    )

    account = relationship("Account", back_populates="notifications")


class SentFriendRequest(Base):
    __tablename__ = "sent_friend_requests"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    target_user_id = Column(BigInteger, nullable=False, index=True)
    target_nickname = Column(String(100), nullable=True)
    source = Column(String(50), default="radar", nullable=False)  # "raid", "radar", "import", "news_ad", "tg_channel", "guild", "weekly_top", "achievements"
    status = Column(String(32), default="sent", nullable=False)  # "sent", "accepted", "ignored", "failed"
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    resolved_at = Column(DateTime, nullable=True)

    account = relationship("Account", back_populates="sent_friend_requests")


class TrackedCandidate(Base):
    __tablename__ = "tracked_candidates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, nullable=False, unique=True)
    nickname = Column(String(100), nullable=True)
    photo_url = Column(Text, nullable=True)

    guild_id = Column(Integer, nullable=True)
    guild_name = Column(String(100), nullable=True)
    brigade_name = Column(String(128), nullable=True)
    has_obshak = Column(Boolean, default=False, nullable=False)
    obshak_type = Column(String(24), default="unknown", nullable=False)
    obshak_checked_at = Column(Float, nullable=True)

    level = Column(Integer, default=0, nullable=False)
    authority = Column(BigInteger, default=0, nullable=False, index=True)
    prev_authority = Column(BigInteger, default=0, nullable=False)
    authority_delta = Column(BigInteger, default=0, nullable=False)

    poison_damage = Column(Integer, default=0, nullable=False)
    gunshot_damage = Column(Integer, default=0, nullable=False)
    knife_damage = Column(Integer, default=0, nullable=False)
    total_damage = Column(BigInteger, default=0, nullable=False)
    prev_total_damage = Column(BigInteger, default=0, nullable=False)
    damage_delta = Column(BigInteger, default=0, nullable=False)
    camp_activity = Column(Integer, default=0, nullable=False)
    talents = Column(Integer, default=0, nullable=False)
    score = Column(Integer, default=0, index=True, nullable=False)
    enriched_at = Column(DateTime, nullable=True)

    source = Column(String(50), default="guild", nullable=False)  # "guild", "weekly_top", "tg_channel", "import", "news_ad", "achievements"
    is_active_recently = Column(Boolean, default=False, nullable=False)

    first_seen_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_seen_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_snapshot_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        Index("idx_tracked_candidates_obshak_seen", "obshak_type", "last_seen_at"),
        Index("ix_tracked_candidates_enriched_at", "enriched_at"),
        Index("ix_tracked_candidates_last_seen_at", "last_seen_at"),
        Index(
            "idx_tracked_candidates_obshak_pending",
            desc("authority"),
            desc("last_seen_at"),
            "user_id",
            postgresql_where=text(
                "obshak_checked_at IS NULL OR obshak_type IS NULL OR obshak_type IN ('', 'unknown')"
            ),
        ),
    )


class CachedRaidPost(Base):
    __tablename__ = "cached_raid_posts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    channel_username = Column(String(100), nullable=False, index=True)
    message_id = Column(Integer, nullable=False)
    title = Column(String(255), nullable=True)
    post_date = Column(DateTime, nullable=True)
    raw_preview = Column(Text, nullable=True)
    participants = Column(JSON, default=list, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True, nullable=False)

    account = relationship("Account", back_populates="cached_raid_posts")

    __table_args__ = (
        UniqueConstraint("account_id", "channel_username", "message_id", name="uq_cached_raid_post_msg"),
    )


class FriendStats(Base):
    __tablename__ = "friend_stats"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    nickname = Column(String(100), nullable=True)
    photo_url = Column(Text, nullable=True)

    level = Column(Integer, default=0, nullable=False)
    authority = Column(BigInteger, default=0, nullable=False, index=True)
    prev_authority = Column(BigInteger, default=0, nullable=False)

    biceps = Column(Integer, default=0, nullable=False)
    talents = Column(Integer, default=0, nullable=False)

    poison_damage = Column(Integer, default=0, nullable=False)
    gunshot_damage = Column(Integer, default=0, nullable=False)
    knife_damage = Column(Integer, default=0, nullable=False)

    total_damage_to_my_bosses = Column(BigInteger, default=0, nullable=False)
    boss_hits_count = Column(Integer, default=0, nullable=False)
    last_boss_hit_at = Column(DateTime, nullable=True)

    last_active_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    is_whitelisted = Column(Boolean, default=False, nullable=False)
    is_current_friend = Column(Boolean, default=True, index=True, nullable=False)

    first_seen_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    account = relationship("Account", back_populates="friend_stats")

    __table_args__ = (
        UniqueConstraint("account_id", "user_id", name="uq_friend_stats_acc_user"),
    )


class BossFriendDamageLog(Base):
    __tablename__ = "boss_friend_damage_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    boss_session_id = Column(String(128), nullable=False, index=True)
    boss_id = Column(Integer, nullable=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    recorded_damage = Column(BigInteger, default=0, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True, nullable=False)

    account = relationship("Account", back_populates="boss_friend_damage_logs")

    __table_args__ = (
        UniqueConstraint("account_id", "boss_session_id", "user_id", name="uq_boss_friend_dmg_session_user"),
        Index("idx_boss_friend_damage_acc_updated", "account_id", desc("updated_at")),
        Index("idx_boss_friend_damage_acc_created", "account_id", "created_at"),
    )


class FriendsCountSnapshot(Base):
    __tablename__ = "friends_count_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    friends_count = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True, nullable=False)

    account = relationship("Account", back_populates="friends_count_snapshots")


class BossBattleSnapshot(Base):
    __tablename__ = "boss_battle_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, unique=True)
    boss_id = Column(Integer, nullable=True)
    boss_name = Column(String(120), nullable=True)
    mode = Column(String(40), nullable=True)
    session_id = Column(String(128), nullable=True)
    current_hp = Column(BigInteger, default=0, nullable=False)
    max_hp = Column(BigInteger, default=0, nullable=False)
    total_damage = Column(BigInteger, default=0, nullable=False)
    personal_damage = Column(BigInteger, default=0, nullable=False)
    ends_at = Column(String(64), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    account = relationship("Account", back_populates="boss_battle_snapshot")


class BossPreset(Base):
    """
    Пресет боссов: список шагов (босс + режим + количество) с ежедневным расписанием по МСК.
    """
    __tablename__ = "boss_presets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    items = Column(JSON, nullable=False, default=list)  # [{"bossId": int, "bossName": str, "mode": str, "count": int}]
    daily_enabled = Column(Boolean, nullable=False, default=False)
    schedule_time_msk = Column(String(5), nullable=False, default="09:00")
    last_run_date_msk = Column(String(10), nullable=True)  # "YYYY-MM-DD"
    is_running = Column(Boolean, nullable=False, default=False)
    current_step_index = Column(Integer, nullable=False, default=0)
    last_status = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    account = relationship("Account", back_populates="boss_presets")


class DailyInteractionTarget(Base):
    """
    Суточный трекер целей авто-взаимодействий по МСК (biceps vs negative).
    Гарантирует правило игры: 1 негативное действие (Harknut или TossDroj) на игрока в сутки.
    """
    __tablename__ = "daily_interaction_targets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    day_msk = Column(String(16), nullable=False, index=True)
    action_group = Column(String(24), nullable=False)  # "biceps" | "negative"
    target_id = Column(BigInteger, nullable=False)
    action_type = Column(String(32), nullable=False)  # "UpgradeBiceps" | "Harknut" | "TossDroj"
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("account_id", "day_msk", "action_group", "target_id", name="uq_daily_interaction_target"),
    )


class KatalaGuardState(Base):
    """
    Персистентный суточный лимит (МСК) и Circuit Breaker на трату рублей для авто-Каталы.
    """
    __tablename__ = "katala_guard_state"

    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True)
    last_free_day_msk = Column(String(16), nullable=True)  # "YYYY-MM-DD"
    last_free_play_at = Column(String(64), nullable=True)
    rubles_guard_tripped = Column(Boolean, default=False, nullable=False)
    guard_reason = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class GameGuardState(Base):
    """
    Персистентный Circuit Breaker от траты мыла/рублей для Покера, Фартового и Колеса.
    """
    __tablename__ = "game_guard_state"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    game_key = Column(String(32), nullable=False)  # "poker" | "fartovy" | "wheel"
    guard_tripped = Column(Boolean, default=False, nullable=False)
    guard_reason = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("account_id", "game_key", name="uq_game_guard_account_key"),
    )


class FriendOutreachHistory(Base):
    """
    Персистентная история авто-рассылки заявок в друзья со скользящим окном 24ч (sent_at Unix ts).
    """
    __tablename__ = "friend_outreach_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True, default=1)
    target_id = Column(BigInteger, nullable=False, index=True)
    nickname = Column(String(128), nullable=True)
    source = Column(String(50), default="radar", nullable=False)
    damage = Column(BigInteger, default=0, nullable=False)
    authority = Column(BigInteger, default=0, nullable=False)
    status = Column(String(32), default="sent", nullable=False, index=True)
    error_message = Column(String(255), nullable=True)
    sent_at = Column(Float, nullable=False, index=True)
    accepted_at = Column(Float, nullable=True)

    __table_args__ = (
        UniqueConstraint("account_id", "target_id", name="uq_friend_outreach_account_target"),
    )


class IncomingFriendRequest(Base):
    """
    Учет входящих заявок в друзья для сквозной аналитики конверсии.
    """
    __tablename__ = "incoming_friend_requests"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True, default=1)
    user_id = Column(BigInteger, nullable=False, index=True)
    nickname = Column(String(128), nullable=True)
    status = Column(String(32), default="pending", nullable=False, index=True)  # "pending" | "accepted" | "declined"
    received_at = Column(Float, nullable=False)
    resolved_at = Column(Float, nullable=True)
    damage = Column(BigInteger, default=0, nullable=False)

    __table_args__ = (
        UniqueConstraint("account_id", "user_id", name="uq_incoming_friend_account_user"),
        Index("idx_incoming_friend_req_acc_status_id", "account_id", "status", desc("id")),
    )


class AdminAuditLog(Base):
    """Журнал аудита действий администратора в панели управления /admin."""
    __tablename__ = "admin_audit_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True, default=1)
    actor = Column(String(64), nullable=False)
    action = Column(String(64), nullable=False, index=True)
    target = Column(String(128), nullable=True)
    before_json = Column(JSON, nullable=True)
    after_json = Column(JSON, nullable=True)
    ip_address = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True, nullable=False)


class GlobalSetting(Base):
    """Глобальные настройки платформы (key-value)."""
    __tablename__ = "global_settings"

    key = Column(String(64), primary_key=True)
    value_json = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class AccountDailyStats(Base):
    """Суточная статистика аккаунта (МСК), в том числе урон от друзей по боссам."""
    __tablename__ = "account_daily_stats"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    date_msk = Column(String(10), nullable=False, index=True)
    friends_damage_received = Column(BigInteger, default=0, nullable=False)
    last_boss_fight_key = Column(String(128), nullable=True)
    last_boss_friends_damage = Column(BigInteger, default=0, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("account_id", "date_msk", name="uq_account_daily_stats_acc_date"),
    )


class SystemMetricsHistory(Base):
    """Таймлайн системных метрик (шаг 2 мин, автоочистка старше 48 часов)."""
    __tablename__ = "system_metrics_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    recorded_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    vps_ram_mb = Column(Float, nullable=True)
    swap_mb = Column(Float, nullable=True)
    bot_rss_mb = Column(Float, nullable=True)
    pg_pss_mb = Column(Float, nullable=True)
    cpu_pct = Column(Float, nullable=True)
    bot_cpu_pct = Column(Float, nullable=True)
    tasks_count = Column(Integer, nullable=False, default=0)
    sse_clients = Column(Integer, nullable=False, default=0)
    active_accounts = Column(Integer, nullable=False, default=0)
    errors_delta = Column(Integer, nullable=False, default=0)
    warnings_delta = Column(Integer, nullable=False, default=0)
    active_modules_json = Column(Text, nullable=False, default="[]")

    __table_args__ = (
        Index("idx_system_metrics_recorded_at", desc("recorded_at")),
    )


class DailyBossCombo(Base):
    """Суточная таблица комбо боссов на текущую дату МСК (общая для всей платформы)."""
    __tablename__ = "daily_boss_combos"

    id = Column(Integer, primary_key=True, autoincrement=True)
    day_msk = Column(String(10), nullable=False, index=True)  # "YYYY-MM-DD"
    boss_id = Column(Integer, nullable=False, index=True)
    boss_name = Column(String(120), nullable=False, default="")
    combo_mode = Column(String(32), nullable=False)  # "pacansky" | "blotnoy" | "avtoritetny"
    sequence_json = Column(Text, nullable=False, default="[]")
    rewards_json = Column(Text, nullable=False, default="{}")
    cost_rubles = Column(Integer, nullable=False, default=0)
    cost_breakdown_json = Column(Text, nullable=False, default="{}")
    source = Column(String(32), nullable=False, default="pending")  # "game_api" | "solved_live" | "community" | "pending"
    solver_name = Column(String(128), nullable=True)
    verification_status = Column(String(24), nullable=False, default="unverified")  # "solved_live" | "verified" | "unverified" | "conflict"
    confirmations_count = Column(Integer, nullable=False, default=0)
    conflict_variants_count = Column(Integer, nullable=False, default=0)
    combo_hash = Column(String(64), nullable=True)
    broken_at_step = Column(Integer, nullable=True)
    broken_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (
        UniqueConstraint("day_msk", "boss_id", "combo_mode", name="uq_daily_boss_combos_day_boss_mode"),
    )


class DailyComboReport(Base):
    """Независимые суточные голоса/репорты игроков по комбо из чата для кворума достоверности."""
    __tablename__ = "daily_combo_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    day_msk = Column(String(10), nullable=False, index=True)
    boss_id = Column(Integer, nullable=False, index=True)
    combo_mode = Column(String(32), nullable=False)
    sender_id = Column(BigInteger, nullable=False)
    sender_name = Column(String(128), nullable=True)
    message_id = Column(BigInteger, nullable=True)
    sequence_hash = Column(String(64), nullable=False)
    sequence_json = Column(Text, nullable=False, default="[]")
    reported_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (
        UniqueConstraint("day_msk", "boss_id", "combo_mode", "sender_id", name="uq_daily_combo_reports_day_boss_mode_sender"),
    )


class AutoComboSettings(Base):
    """Per-account настройки Авто-комбо и суточные квоты по боссам и режимам комбо."""
    __tablename__ = "auto_combo_settings"

    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True)
    enabled = Column(Boolean, default=False, nullable=False)
    max_rubles_per_combo = Column(Integer, nullable=True)
    allow_auto_buy_weapons = Column(Boolean, default=True, nullable=False)
    allow_auto_buy_keys = Column(Boolean, default=False, nullable=False)
    targets_json = Column(Text, default="[]", nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)


class ComboExecution(Base):
    """Пошаговый трекер исполнения Авто-комбо строго на 1 бой (account_id, session_id)."""
    __tablename__ = "combo_executions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    session_id = Column(String(128), nullable=False)
    date_msk = Column(String(10), nullable=False, index=True)
    boss_id = Column(Integer, nullable=False, index=True)
    boss_mode = Column(String(32), nullable=False, default="avtoritetny")
    combo_mode = Column(String(32), nullable=False, default="avtoritetny")
    combo_hash = Column(String(64), nullable=False, default="")
    status = Column(String(32), nullable=False, default="in_progress")
    current_step = Column(Integer, nullable=False, default=0)
    applied_steps_json = Column(Text, nullable=False, default="[]")
    error_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (
        UniqueConstraint("account_id", "session_id", name="uq_combo_executions_acc_session"),
    )


class PlatformSetting(Base):
    """Глобальные персистентные настройки платформы (слоты, режим регистрации, сезонные события)."""
    __tablename__ = "platform_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)


class DemoAccessGrant(Base):
    """Динамические гостевые Read-Only демо-доступы в WebApp по Telegram ID."""
    __tablename__ = "demo_access_grants"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(BigInteger, unique=True, index=True, nullable=False)
    donor_account_id = Column(Integer, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    note = Column(String(255), nullable=True)
    created_by = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class Payment(Base):
    """История платежных заказов (Robokassa InvId = id, 32-битный INTEGER)."""
    __tablename__ = "payments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(BigInteger, nullable=False)
    plan_code = Column(Text, nullable=False)
    duration_days = Column(Integer, nullable=False)
    amount_rub = Column(Numeric(10, 2), nullable=False)
    currency = Column(Text, nullable=False, default="RUB", server_default="RUB")
    provider = Column(Text, nullable=False, default="robokassa", server_default="robokassa")
    status = Column(Text, nullable=False, default="pending", server_default="pending")
    is_test = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    source = Column(Text, nullable=False, default="miniapp", server_default="miniapp")
    provider_payload = Column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=dict,
    )
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    paid_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_payments_telegram_created", "telegram_id", desc("created_at")),
        Index("idx_payments_status", "status"),
    )


class Subscription(Base):
    """Активная или истекшая подписка пользователя (1 Telegram ID = 1 подписка)."""
    __tablename__ = "subscriptions"

    telegram_id = Column(BigInteger, primary_key=True)
    plan_code = Column(Text, nullable=False)
    status = Column(Text, nullable=False, default="active", server_default="active")
    started_at = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    last_payment_id = Column(Integer, ForeignKey("payments.id"), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (
        Index("idx_subscriptions_expires_at", "expires_at"),
    )

