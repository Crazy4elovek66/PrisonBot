from datetime import timedelta, timezone
from typing import Dict, Optional
from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        MSK_TZ = ZoneInfo("Europe/Moscow")
    except ZoneInfoNotFoundError:
        MSK_TZ = timezone(timedelta(hours=3))
except Exception:
    MSK_TZ = timezone(timedelta(hours=3))


THOUGHTS_MAX_LEN = 55
THOUGHTS_SEPARATOR = " | "
ADMIN_DEFAULT_THOUGHT = "Самые шустрые уже кайфуют @obwak_bot"
STATUS_GUARD_EXEMPT_TG_IDS: tuple[int, ...] = (437225657,)

SHORT_THOUGHT_SIGNATURES = (
    "Для своих @obwak_bot",
    "Качает @obwak_bot",
    "Кайфую с @obwak_bot",
    "Автопилот @obwak_bot",
)

FULL_THOUGHT_PHRASES = (
    "Все по красоте и на автомате @obwak_bot",
    "Хата качается сама, я отдыхаю @obwak_bot",
    "Я сплю, а боссы сами падают @obwak_bot",
    "Руками фармят только новички @obwak_bot",
)


class Settings(BaseSettings):
    # Game API Configuration
    API_BASE_URL: str = "https://oldprison-prod.luckygem.online"
    BOT_USERNAME: str = "oldprison_bot"
    WEBAPP_URL: str = "https://oldprison-prod.luckygem.online/"

    # Telegram MTProto Credentials
    TG_API_ID: int = 0
    TG_API_HASH: str = ""
    TG_PHONE: str = ""
    TG_SESSION_PATH: str = "storage/user_session"

    # Database Configuration
    DB_URL: str = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot"
    DB_POOL_SIZE: int = 8
    DB_MAX_OVERFLOW: int = 12
    DB_STATEMENT_TIMEOUT_MS: int = 15000
    MAINTENANCE_DELETE_BATCH_SIZE: int = 1000
    DB_POOL_TIMEOUT: int = Field(
        default=30,
        validation_alias=AliasChoices("DB_POOL_TIMEOUT", "DB_POOL_TIMEOUT_SEC"),
    )
    DB_POOL_RECYCLE: int = Field(
        default=1800,
        validation_alias=AliasChoices("DB_POOL_RECYCLE", "DB_POOL_RECYCLE_SEC"),
    )
    DB_POOL_PRE_PING: bool = True
    DB_IDLE_IN_TRANSACTION_TIMEOUT_MS: int = 15000
    DB_STATEMENT_TIMEOUT_MS: int = 20000
    DB_LOCK_TIMEOUT_MS: int = 5000

    # Background Worker Concurrency & Scheduler Jitter
    BOSS_WORKER_MAX_CONCURRENCY: int = 5
    ROUTINE_WORKER_MAX_CONCURRENCY: int = 4
    BG_DB_JOB_MAX_CONCURRENCY: int = 4
    SCHEDULER_START_JITTER_MAX_SEC: int = 15

    @field_validator("DB_POOL_SIZE")
    @classmethod
    def _validate_pool_size(cls, v: int) -> int:
        if int(v) < 2:
            raise ValueError("DB_POOL_SIZE must be >= 2")
        return int(v)

    @field_validator("DB_MAX_OVERFLOW")
    @classmethod
    def _validate_max_overflow(cls, v: int) -> int:
        if int(v) < 0:
            raise ValueError("DB_MAX_OVERFLOW must be >= 0")
        return int(v)

    @field_validator("DB_POOL_TIMEOUT")
    @classmethod
    def _validate_pool_timeout(cls, v: int) -> int:
        if int(v) < 5:
            raise ValueError("DB_POOL_TIMEOUT must be >= 5")
        return int(v)

    @field_validator("BOSS_WORKER_MAX_CONCURRENCY", "ROUTINE_WORKER_MAX_CONCURRENCY", "BG_DB_JOB_MAX_CONCURRENCY")
    @classmethod
    def _validate_worker_concurrency(cls, v: int) -> int:
        if int(v) < 1:
            raise ValueError("Worker max concurrency must be >= 1")
        return int(v)

    @field_validator(
        "DB_IDLE_IN_TRANSACTION_TIMEOUT_MS",
        "DB_STATEMENT_TIMEOUT_MS",
        "DB_LOCK_TIMEOUT_MS",
    )
    @classmethod
    def _validate_pg_timeouts_ms(cls, v: int) -> int:
        if int(v) < 1000:
            raise ValueError("PostgreSQL timeout in ms must be >= 1000")
        return int(v)

    @field_validator("DB_POOL_RECYCLE")
    @classmethod
    def _validate_pool_recycle(cls, v: int) -> int:
        if int(v) < 300:
            raise ValueError("DB_POOL_RECYCLE must be >= 300")
        return int(v)

    @field_validator("SCHEDULER_START_JITTER_MAX_SEC")
    @classmethod
    def _validate_scheduler_jitter(cls, v: int) -> int:
        if int(v) < 0:
            raise ValueError("SCHEDULER_START_JITTER_MAX_SEC must be >= 0")
        return int(v)

    @property
    def DB_POOL_TIMEOUT_SEC(self) -> int:
        return self.DB_POOL_TIMEOUT

    @property
    def DB_POOL_RECYCLE_SEC(self) -> int:
        return self.DB_POOL_RECYCLE

    # Client Emulation Settings
    CLIENT_PLATFORM: str = "web"
    CLIENT_LANGUAGE: str = "ru"
    CLIENT_COUNTRY: str = "RU"

    # Scheduler & Timing Settings
    ROUTINE_INTERVAL_MINUTES: int = 15
    JITTER_MIN_SEC: float = 1.5
    JITTER_MAX_SEC: float = 4.0
    INTERACTION_STEP_DELAY_MIN_SEC: float = 0.45
    INTERACTION_STEP_DELAY_MAX_SEC: float = 0.65

    @field_validator("INTERACTION_STEP_DELAY_MIN_SEC")
    @classmethod
    def _validate_interaction_delay_min(cls, v: float) -> float:
        if float(v) < 0.1:
            raise ValueError("INTERACTION_STEP_DELAY_MIN_SEC must be >= 0.1")
        return float(v)

    @model_validator(mode="after")
    def _validate_interaction_delay_range(self):
        if float(self.INTERACTION_STEP_DELAY_MAX_SEC) < float(self.INTERACTION_STEP_DELAY_MIN_SEC):
            raise ValueError("INTERACTION_STEP_DELAY_MAX_SEC must be >= INTERACTION_STEP_DELAY_MIN_SEC")
        return self

    # Business & Boss Settings
    BUSINESS_COLLECT_MIN_MINUTES: int = 480
    BOSS_INTERVAL_MINUTES: int = 10
    BOSS_ALLOW_PAID_WEAPONS: bool = False
    BOSS_ACTIVE_POLL_FAST_SEC: float = 2.0
    BOSS_ACTIVE_POLL_NORMAL_SEC: float = 4.0
    BOSS_ACTIVE_POLL_HEAVY_SEC: float = 8.0
    BOSS_ACTIVE_POLL_DEGRADED_MULTIPLIER: float = 2.5
    BOSS_ACTIVE_POLL_MIN_SEC: float = 1.5
    BOSS_BOOTSTRAP_REUSE_TTL_SEC: float = 4.0
    BOSS_WATCHED_SAFETY_INTERVAL_SEC: int = 30
    PRISONS_EVAL_CACHE_TTL_SEC: float = 300.0
    BOSS_FRIEND_DAMAGE_UI_INTERVAL_SEC: float = 15.0
    BOSS_FRIEND_DAMAGE_BG_INTERVAL_SEC: float = 60.0
    PLAYER_VIEW_CACHE_TTL_SEC: float = 900.0

    # Prison & Energy Settings
    PRISON_INTERVAL_MINUTES: int = 3
    PRISON_MIN_ENERGY: int = 0
    PRISON_TARGET_ID: int = 0  # 0 for highest unlocked prison, or specific prisonId
    PRISON_PREFER_NIGHT: bool = False
    PRISON_ALLOW_ENERGY_REFILL: bool = False  # strict prohibition on spending soap/chefir/rubles

    # Telegram Management Bot
    TG_BOT_TOKEN: str = ""
    TG_ADMIN_BOT_TOKEN: str = ""
    ADMIN_TG_ID: int = 0
    ADMIN_OBSERVER_ENABLED: bool = True
    ADMIN_OBSERVER_ERROR_SPIKE_COUNT: int = 5
    ADMIN_OBSERVER_ERROR_SPIKE_WINDOW_SEC: int = 300
    ADMIN_OBSERVER_ERROR_COOLDOWN_SEC: int = 900

    # Social & Events Settings
    SOCIAL_INTERVAL_MINUTES: int = 30
    NOTIFICATIONS_RETENTION_DAYS: int = 2
    NOTIFICATIONS_RETENTION_HOURS: int = 48

    # Web Dashboard & Mini App Server
    WEB_HOST: str = "0.0.0.0"
    WEB_PORT: int = 8080
    WEBAPP_PUBLIC_URL: str = ""
    WEB_ADMIN_TOKEN: str = "prison_local_admin"
    DEBUG: bool = False
    EXPOSE_API_DOCS: bool = False
    STATIC_HOTLINK_PROTECTION: bool = True
    CORS_ORIGINS: str = ""

    # Security & Encryption (Phase 1A + Sprint 3 Keyring)
    SECRETS_ENCRYPTION_KEY: str = ""
    SECRETS_ENCRYPTION_PREVIOUS_KEYS: str = ""
    SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK: bool = False
    WEB_COOKIE_SECRET: str = ""
    ADMIN_COOKIE_SECRET: str = ""
    TRUSTED_PROXIES: str = "127.0.0.1,::1,testclient"
    TG_INIT_DATA_MAX_AGE_SEC: int = 86400
    ALLOW_INSECURE_DEFAULT_TOKEN: bool = False
    API_RATE_LIMIT_ENABLED: bool = True
    API_RATE_LIMIT_PER_MIN: int = 60
    API_ONBOARDING_RATE_LIMIT_PER_MIN: int = 15

    # Asset Cache & Nginx X-Accel-Redirect
    ASSET_CACHE_DIR: str = "storage/asset_cache"
    ASSET_CACHE_MAX_MB: int = 2500
    ASSET_CACHE_MIN_FREE_GB: float = 5.0
    ASSET_CACHE_NGINX_ACCEL_PREFIX: str = ""

    # Official Telegram News Channel (@itheprison) & Media Cache
    NEWS_CHANNEL_USERNAME: str = "itheprison"
    NEWS_CACHE_TTL_SEC: int = 300
    NEWS_MEDIA_CACHE_MAX_MB: int = 64
    NEWS_PAGE_LIMIT_DEFAULT: int = 12

    # Multi-User Registration & Slots (Phase 3A)
    REGISTRATION_MODE: str = "open"  # "open" | "closed" | "invite_only"
    MAX_ACTIVE_USER_SLOTS: int = 10
    WAITLIST_ENABLED: bool = True
    PENDING_AUTH_SLOT_TTL_SECONDS: int = 3600
    CURRENT_TERMS_VERSION: str = "v1"
    STATUS_GUARD_INTERVAL_MINUTES: int = 3
    STATUS_GUARD_INTERVAL_SEC: int = 180

    # Read-only Telethon-парсер комбо из темы «Комбо» группы «КАПТЕРКА»
    SERVICE_SCANNER_ACCOUNT_ID: int = 30
    COMBO_CHAT_ENABLED: bool = True
    COMBO_CHAT_ID: int = -1002781727919
    COMBO_TOPIC_ID: int = 29540
    COMBO_SCAN_INTERVAL_SEC: int = 240
    COMBO_SCAN_LIMIT: int = 120

    # Guest Read-Only Demo Access
    DEMO_DEFAULT_ACCOUNT_ID: int = 30
    DEMO_ACCESS_DEFAULT_TTL_HOURS: int = 24

    # Diagnostic Snapshot I/O Timeout
    SNAPSHOT_IO_TIMEOUT_SEC: int = 15

    # S3-Compatible Off-Site PostgreSQL Backups (optional)
    S3_BACKUP_ENDPOINT_URL: str = ""
    S3_BACKUP_BUCKET: str = ""
    S3_BACKUP_REGION: str = "ru-central1"
    S3_BACKUP_ACCESS_KEY_ID: str = ""
    S3_BACKUP_SECRET_ACCESS_KEY: str = ""
    S3_BACKUP_PREFIX: str = "prisonbot/pg-backups"
    S3_BACKUP_RETENTION_DAYS: int = 14
    S3_BACKUP_ENCRYPT: bool = True

    # Graceful Shutdown & Server Health Probe Deadlines
    GRACEFUL_SHUTDOWN_TIMEOUT_SEC: int = 25
    SERVER_HEALTH_PROBE_DEADLINE_SEC: float = 10.0

    # ProxyPool Configuration
    PROXY_POOL_SOURCES: tuple[str, ...] = ()
    PROXY_POOL_FEED_SOURCES: tuple[tuple[str, Optional[str], bool], ...] = (
        ("https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/all.txt", None, True),
        ("https://raw.githubusercontent.com/stormsia/proxy-list/main/http.txt", "http", True),
        ("https://raw.githubusercontent.com/stormsia/proxy-list/main/socks5.txt", "socks5", True),
        ("https://raw.githubusercontent.com/proxygenerator1/ProxyGenerator/main/MostStable/socks5.txt", "socks5", True),
        ("https://raw.githubusercontent.com/proxygenerator1/ProxyGenerator/main/MostStable/http.txt", "http", True),
        ("https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt", "socks5", False),
        ("https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt", "http", False),
        ("https://raw.githubusercontent.com/ErcinDedeoglu/proxies/main/proxies/socks5.txt", "socks5", False),
        ("https://raw.githubusercontent.com/ErcinDedeoglu/proxies/main/proxies/http.txt", "http", False),
        ("https://raw.githubusercontent.com/zloi-user/hideip.me/main/socks5.txt", "socks5", False),
        ("https://raw.githubusercontent.com/zloi-user/hideip.me/main/http.txt", "http", False),
    )
    PROXY_POOL_COUNTRIES: tuple[str, ...] = ("DE", "NL", "FI", "PL", "CZ", "FR", "GB", "SE", "EE", "LV", "LT", "AT", "CH")
    PROXY_POOL_TARGET_SIZE: int = 8
    PROXY_POOL_MAX_LATENCY_MS: int = 350
    PROXY_POOL_TCP_TIMEOUT_SEC: float = 0.38
    PROXY_POOL_TCP_CONCURRENCY: int = 50
    PROXY_POOL_CHECK_INTERVAL_SEC: float = 180.0
    PROXY_POOL_CHECK_CONCURRENCY: int = 12
    PROXY_POOL_CANDIDATE_SAMPLE: int = 240
    PROXY_POOL_QUARANTINE_SEC: float = 1800.0
    PROXY_POOL_SOFT_QUARANTINE_SEC: float = 240.0
    PROXY_POOL_RUNTIME_DEGRADE_MS: float = 600.0
    PROXY_POOL_RUNTIME_FAIL_THRESHOLD: int = 2
    PROXY_POOL_SOURCE_CACHE_SEC: float = 600.0

    # Legal & Public Storefront (Robokassa moderation)
    LEGAL_EXECUTOR_NAME: str = ""
    LEGAL_EXECUTOR_INN: str = "344208863705"
    LEGAL_CONTACT_PHONE: str = ""
    LEGAL_CONTACT_EMAIL: str = "obwakbot@gmail.com"
    LEGAL_SUPPORT_TELEGRAM: str = "@wick_mode"
    SERVICE_BOT_USERNAME: str = "obwak_bot"
    LEGAL_CITY: str = ""
    PUBLIC_STOREFRONT_URL: str = "https://zvezdoed.space/obwak"

    # Robokassa Billing Configuration
    ROBOKASSA_MERCHANT_LOGIN: str = "obwakbot"
    ROBOKASSA_IS_TEST: bool = True
    ROBOKASSA_PASSWORD_1: str = ""
    ROBOKASSA_PASSWORD_2: str = ""
    ROBOKASSA_TEST_PASSWORD_1: str = ""
    ROBOKASSA_TEST_PASSWORD_2: str = ""
    ROBOKASSA_PAYMENT_URL: str = "https://auth.robokassa.ru/Merchant/Index.aspx"

    @field_validator("GRACEFUL_SHUTDOWN_TIMEOUT_SEC")
    @classmethod
    def _validate_graceful_shutdown_timeout(cls, v: int) -> int:
        val = int(v)
        if val < 5 or val > 120:
            raise ValueError("GRACEFUL_SHUTDOWN_TIMEOUT_SEC must be between 5 and 120")
        return val

    @field_validator("SERVER_HEALTH_PROBE_DEADLINE_SEC")
    @classmethod
    def _validate_health_probe_deadline(cls, v: float) -> float:
        val = float(v)
        if val < 1.0:
            raise ValueError("SERVER_HEALTH_PROBE_DEADLINE_SEC must be >= 1.0")
        return val

    @field_validator("SNAPSHOT_IO_TIMEOUT_SEC")
    @classmethod
    def _validate_snapshot_io_timeout(cls, v: int) -> int:
        if int(v) < 3:
            raise ValueError("SNAPSHOT_IO_TIMEOUT_SEC must be >= 3")
        return int(v)

    @field_validator("DEMO_DEFAULT_ACCOUNT_ID")
    @classmethod
    def _validate_demo_account_id(cls, v: int) -> int:
        if int(v) < 1:
            raise ValueError("DEMO_DEFAULT_ACCOUNT_ID must be >= 1")
        return int(v)

    @field_validator("DEMO_ACCESS_DEFAULT_TTL_HOURS")
    @classmethod
    def _validate_demo_ttl_hours(cls, v: int) -> int:
        if int(v) < 0:
            raise ValueError("DEMO_ACCESS_DEFAULT_TTL_HOURS must be >= 0")
        return int(v)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @property
    def default_headers(self) -> Dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "X-Language": self.CLIENT_LANGUAGE,
            "X-Country": self.CLIENT_COUNTRY,
            "X-Platform": self.CLIENT_PLATFORM,
            "Origin": self.API_BASE_URL,
            "Referer": f"{self.API_BASE_URL}/",
        }


settings = Settings()

BILLING_PLANS = (
    {"code": "plan_1m", "title": "1 месяц", "months": 1, "days": 30, "price_rub": 169, "per_month_rub": 169, "savings_rub": 0, "discount_pct": 0, "badge": ""},
    {"code": "plan_3m", "title": "3 месяца", "months": 3, "days": 90, "price_rub": 449, "per_month_rub": 150, "savings_rub": 58, "discount_pct": 11, "badge": ""},
    {"code": "plan_6m", "title": "6 месяцев", "months": 6, "days": 180, "price_rub": 799, "per_month_rub": 133, "savings_rub": 215, "discount_pct": 21, "badge": "Популярный"},
    {"code": "plan_12m", "title": "12 месяцев", "months": 12, "days": 365, "price_rub": 1490, "per_month_rub": 124, "savings_rub": 538, "discount_pct": 27, "badge": "Макс. выгода"},
)
