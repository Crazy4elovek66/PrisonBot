from typing import Optional, Set
from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.exc import NoSuchTableError


def _is_pg(sync_conn) -> bool:
    dialect = getattr(sync_conn, "dialect", None)
    return getattr(dialect, "name", "") == "postgresql"


def _get_columns(sync_conn, table_name: str) -> Set[str]:
    """Диалекто-независимое получение множества колонок таблицы (PostgreSQL 18 + legacy SQLite)."""
    try:
        cols = sa_inspect(sync_conn).get_columns(table_name)
        return {str(c["name"]) for c in cols}
    except NoSuchTableError:
        return set()
    except Exception:
        return set()


def _sql_type(sync_conn, col_type: str) -> str:
    """Адаптирует DDL-тип колонки под целевой диалект (PostgreSQL / SQLite)."""
    if not _is_pg(sync_conn):
        return col_type
    res = col_type
    res = res.replace("DATETIME", "TIMESTAMP")
    res = res.replace("REAL", "DOUBLE PRECISION")
    res = res.replace("BOOLEAN DEFAULT 1 NOT NULL", "BOOLEAN DEFAULT TRUE NOT NULL")
    res = res.replace("BOOLEAN DEFAULT 0 NOT NULL", "BOOLEAN DEFAULT FALSE NOT NULL")
    res = res.replace("BOOLEAN NOT NULL DEFAULT 1", "BOOLEAN NOT NULL DEFAULT TRUE")
    res = res.replace("BOOLEAN NOT NULL DEFAULT 0", "BOOLEAN NOT NULL DEFAULT FALSE")
    return res


def _migrate_bot_configs(connection) -> None:
    """Автоматическая миграция новых колонок BotConfig при необходимости."""
    existing_cols = _get_columns(connection, "bot_configs")
    if not existing_cols:
        return

    col_defs = [
        ("friend_accept_all", "BOOLEAN DEFAULT 1 NOT NULL"),
        ("friend_min_level", "INTEGER DEFAULT 0 NOT NULL"),
        ("friend_min_authority", "BIGINT DEFAULT 0 NOT NULL"),
        ("friend_min_biceps", "INTEGER DEFAULT 0 NOT NULL"),
        ("friend_min_talents", "INTEGER DEFAULT 0 NOT NULL"),
        ("friend_min_poison_damage", "INTEGER DEFAULT 0 NOT NULL"),
        ("friend_min_total_damage", "INTEGER DEFAULT 0 NOT NULL"),
        ("last_notified_menyala_cycle", "VARCHAR(64) DEFAULT '' NOT NULL"),
        ("friend_auto_decline_below", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("friend_require_obshak", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("friend_min_obshak_type", "VARCHAR(20) DEFAULT 'pacan' NOT NULL"),
        ("auto_kolsik", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("kolsik_currency", "VARCHAR(20) DEFAULT 'paper' NOT NULL"),
        ("auto_boss_enabled", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_friend_outreach", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("friend_outreach_daily_limit", "INTEGER DEFAULT 100 NOT NULL"),
        ("friend_outreach_min_damage", "BIGINT DEFAULT 0 NOT NULL"),
        ("friend_outreach_max_damage", "BIGINT DEFAULT 0 NOT NULL"),
        ("friend_outreach_only_active", "BOOLEAN DEFAULT 1 NOT NULL"),
        ("raid_tg_channels", "JSON DEFAULT '[]' NOT NULL"),
        ("guild_scan_cursor", "INTEGER DEFAULT 0 NOT NULL"),
        ("boss_queue_cursor", "INTEGER DEFAULT 0 NOT NULL"),
        ("friend_filter_mode", "VARCHAR(10) DEFAULT 'and' NOT NULL"),
        ("auto_parse_news_raids", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_friend_cleanup", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("friend_cleanup_inactive_days", "INTEGER DEFAULT 14 NOT NULL"),
        ("friend_cleanup_daily_limit", "INTEGER DEFAULT 5 NOT NULL"),
        ("friend_cleanup_trigger_threshold", "INTEGER DEFAULT 10 NOT NULL"),
        ("auto_podogrev_send", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_katala", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_biceps", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_spit_balanda", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_throw_yeast", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_monthly_tasks", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("boss_auto_melee", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("friends_parser_tier", "VARCHAR(20) DEFAULT 'accessible' NOT NULL"),
        ("friends_parser_min_authority", "BIGINT DEFAULT 0 NOT NULL"),
        ("friends_parser_max_authority", "BIGINT DEFAULT 0 NOT NULL"),
        ("auto_poker_enabled", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_fartovy_enabled", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_zaruby_enabled", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("auto_zaruby_tier", "VARCHAR(32) DEFAULT 'pacan' NOT NULL"),
        ("auto_sled_enabled", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("sled_push_power", "VARCHAR(16) DEFAULT 'normal' NOT NULL"),
        ("auto_sled_buy_sled", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("sled_auto_build", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("sled_build_preset", "VARCHAR(32) DEFAULT 'best_efficiency' NOT NULL"),
        ("sled_tracked_id", "INTEGER"),
        ("sled_tracked_durability", "INTEGER DEFAULT 0 NOT NULL"),
        ("outreach_criteria", "JSON DEFAULT '{}' NOT NULL"),
        ("boss_auto_buy_keys", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("boss_auto_buy_keys_ids", "TEXT DEFAULT '[]' NOT NULL"),
        ("boss_auto_buy_min_rubles", "INTEGER DEFAULT 0 NOT NULL"),
        ("boss_auto_buy_min_paper", "INTEGER DEFAULT 0 NOT NULL"),
        ("boss_buy_blocklist", "JSON DEFAULT '{}' NOT NULL"),
        ("active_boss_context_json", "JSON DEFAULT '{}' NOT NULL"),
        ("status_guard_enabled", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("status_guard_text", "VARCHAR(55) DEFAULT '' NOT NULL"),
        ("status_guard_interval_minutes", "INTEGER DEFAULT 10 NOT NULL"),
        ("status_guard_last_observed", "VARCHAR(128) DEFAULT '' NOT NULL"),
        ("status_guard_last_enforced_at", "DATETIME"),
        ("thoughts_custom_text", "VARCHAR(128) DEFAULT '' NOT NULL"),
        ("thoughts_short_signature", "VARCHAR(64) DEFAULT '' NOT NULL"),
        ("thoughts_full_phrase", "VARCHAR(64) DEFAULT '' NOT NULL"),
        ("thoughts_last_seen_text", "VARCHAR(128)"),
        ("thoughts_last_checked_at", "DATETIME"),
        ("thoughts_last_applied_at", "DATETIME"),
        ("admin_disabled_modules", "TEXT DEFAULT '[]' NOT NULL"),
        ("tg_notifications_enabled", "BOOLEAN DEFAULT 1 NOT NULL"),
        ("tg_notify_modules", "JSON DEFAULT '{}' NOT NULL"),
        ("skip_combo_confirm", "BOOLEAN DEFAULT 0 NOT NULL"),
    ]

    for col_name, col_type in col_defs:
        if col_name not in existing_cols:
            ddl_type = _sql_type(connection, col_type)
            connection.execute(text(f"ALTER TABLE bot_configs ADD COLUMN {col_name} {ddl_type};"))

    # Миграция старого дефолтного лимита 25 / 50 -> 100 (если не настраивался пользователем вручную)
    if "friend_outreach_daily_limit" in existing_cols:
        connection.execute(
            text("UPDATE bot_configs SET friend_outreach_daily_limit = 100 WHERE friend_outreach_daily_limit IS NULL OR friend_outreach_daily_limit <= 0 OR friend_outreach_daily_limit IN (25, 50);")
        )

    # XOR-нормализация взаимоисключающих целей энергии при миграции
    if "auto_prison" in existing_cols and "auto_masters" in existing_cols:
        connection.execute(
            text("UPDATE bot_configs SET auto_masters = FALSE WHERE auto_prison = TRUE AND auto_masters = TRUE;")
        )


def normalize_energy_target_flags(
    auto_prison: bool,
    auto_masters: bool,
    prev_auto_prison: bool = False,
    prev_auto_masters: bool = False,
) -> tuple[bool, bool, Optional[str]]:
    """
    Гарантирует XOR-инвариант целей энергии: одновременно активен максимум один режим
    (`auto_prison` или `auto_masters`). Возвращает `(auto_prison, auto_masters, disabled_conflict_target)`.
    """
    ap = bool(auto_prison)
    am = bool(auto_masters)
    if ap and am:
        if not prev_auto_masters and am and prev_auto_prison:
            return False, True, "auto_prison"
        if not prev_auto_prison and ap and prev_auto_masters:
            return True, False, "auto_masters"
        # Если оба пришли True одновременно (из старого клиента или БД) - приоритет auto_prison
        return True, False, "auto_masters"
    return ap, am, None


def _migrate_notifications(connection) -> None:
    """Автоматическая миграция новых колонок Notification при необходимости."""
    existing_cols = _get_columns(connection, "notifications")
    if not existing_cols:
        return

    if "event_key" not in existing_cols:
        connection.execute(text("ALTER TABLE notifications ADD COLUMN event_key VARCHAR(128);"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_notifications_event_key ON notifications (event_key);"))
    if "meta_json" not in existing_cols:
        connection.execute(text("ALTER TABLE notifications ADD COLUMN meta_json JSON DEFAULT '{}' NOT NULL;"))
    connection.execute(text("DROP INDEX IF EXISTS idx_notifications_created_at;"))
    connection.execute(text("DROP INDEX IF EXISTS idx_notifications_is_read;"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_notifications_created_at ON notifications (created_at);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_notifications_is_read ON notifications (is_read);"))


def _migrate_tracked_candidates(connection) -> None:
    """Автоматическая миграция новых колонок TrackedCandidate при необходимости."""
    existing_cols = _get_columns(connection, "tracked_candidates")
    if not existing_cols:
        return

    col_defs = [
        ("prev_total_damage", "BIGINT DEFAULT 0 NOT NULL"),
        ("damage_delta", "BIGINT DEFAULT 0 NOT NULL"),
        ("camp_activity", "INTEGER DEFAULT 0 NOT NULL"),
        ("talents", "INTEGER DEFAULT 0 NOT NULL"),
        ("score", "INTEGER DEFAULT 0 NOT NULL"),
        ("enriched_at", "DATETIME"),
        ("brigade_name", "VARCHAR(128)"),
        ("has_obshak", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("obshak_type", "VARCHAR(24) DEFAULT 'unknown' NOT NULL"),
        ("obshak_checked_at", "REAL"),
    ]

    for col_name, col_type in col_defs:
        if col_name not in existing_cols:
            ddl_type = _sql_type(connection, col_type)
            connection.execute(text(f"ALTER TABLE tracked_candidates ADD COLUMN {col_name} {ddl_type};"))

    if "account_id" in existing_cols:
        connection.execute(
            text(
                """
                DELETE FROM tracked_candidates a
                USING (
                    SELECT id,
                           ROW_NUMBER() OVER (
                               PARTITION BY user_id
                               ORDER BY COALESCE(EXTRACT(EPOCH FROM enriched_at), 0) DESC,
                                        COALESCE(EXTRACT(EPOCH FROM last_seen_at), 0) DESC,
                                        COALESCE(score, 0) DESC,
                                        id DESC
                           ) AS rn
                    FROM tracked_candidates
                ) b
                WHERE a.id = b.id AND b.rn > 1;
                """
            )
        )
        connection.execute(text("ALTER TABLE tracked_candidates DROP CONSTRAINT IF EXISTS uq_tracked_candidate_acc_user;"))
        connection.execute(text("DROP INDEX IF EXISTS idx_tracked_candidates_acc_obshak_seen;"))
        connection.execute(text("DROP INDEX IF EXISTS ix_tracked_candidates_account_id;"))
        connection.execute(text("ALTER TABLE tracked_candidates DROP COLUMN IF EXISTS account_id;"))

    connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_tracked_candidates_user_id ON tracked_candidates (user_id);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS idx_tracked_candidates_obshak_seen ON tracked_candidates (obshak_type, last_seen_at);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_tracked_candidates_score ON tracked_candidates (score);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_tracked_candidates_enriched_at ON tracked_candidates (enriched_at);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_tracked_candidates_last_seen_at ON tracked_candidates (last_seen_at);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_tracked_candidates_authority ON tracked_candidates (authority);"))

    # Сброс устаревших фиктивных значений урона 250/60/30, нулевых оружейных статов и нулевого авторитета для переобогащения реальными данными
    connection.execute(
        text(
            "UPDATE tracked_candidates "
            "SET poison_damage = 0, gunshot_damage = 0, knife_damage = 0, enriched_at = NULL "
            "WHERE poison_damage = 250 AND gunshot_damage = 60 AND knife_damage = 30;"
        )
    )
    connection.execute(
        text(
            "UPDATE tracked_candidates "
            "SET enriched_at = NULL "
            "WHERE authority = 0 OR (poison_damage = 0 AND gunshot_damage = 0 AND knife_damage = 0);"
        )
    )


def _migrate_sent_friend_requests(connection) -> None:
    """Автоматическая миграция новых колонок SentFriendRequest и friend_outreach_history при необходимости."""
    existing_cols = _get_columns(connection, "sent_friend_requests")
    if existing_cols and "resolved_at" not in existing_cols:
        ddl_type = _sql_type(connection, "DATETIME")
        connection.execute(text(f"ALTER TABLE sent_friend_requests ADD COLUMN resolved_at {ddl_type};"))

    hist_cols = _get_columns(connection, "friend_outreach_history")
    if hist_cols and "accepted_at" not in hist_cols:
        ddl_type = _sql_type(connection, "REAL")
        connection.execute(text(f"ALTER TABLE friend_outreach_history ADD COLUMN accepted_at {ddl_type};"))


def _migrate_boss_presets(connection) -> None:
    """Автоматическая миграция колонок таблицы boss_presets при необходимости."""
    existing_cols = _get_columns(connection, "boss_presets")
    if not existing_cols:
        return

    col_defs = [
        ("schedule_time_msk", "VARCHAR(5) DEFAULT '09:00' NOT NULL"),
        ("last_run_date_msk", "VARCHAR(10)"),
        ("is_running", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("current_step_index", "INTEGER DEFAULT 0 NOT NULL"),
        ("last_status", "VARCHAR(255)"),
    ]

    for col_name, col_type in col_defs:
        if col_name not in existing_cols:
            ddl_type = _sql_type(connection, col_type)
            connection.execute(text(f"ALTER TABLE boss_presets ADD COLUMN {col_name} {ddl_type};"))


def _migrate_accounts(connection) -> None:
    """Автоматическая идемпотентная миграция многопользовательских колонок таблицы accounts."""
    existing_cols = _get_columns(connection, "accounts")
    if not existing_cols:
        return

    col_defs = [
        ("owner_tg_id", "BIGINT"),
        ("owner_username", "VARCHAR(100)"),
        ("role", "VARCHAR(20) DEFAULT 'user' NOT NULL"),
        ("status", "VARCHAR(20) DEFAULT 'active' NOT NULL"),
        ("tier", "VARCHAR(20) DEFAULT 'free' NOT NULL"),
        ("priority_score", "INTEGER DEFAULT 0 NOT NULL"),
        ("proxy_url", "TEXT"),
        ("session_name", "VARCHAR(120)"),
        ("expires_at", "DATETIME"),
        ("waitlist_joined_at", "DATETIME"),
        ("waitlist_notified_at", "DATETIME"),
        ("terms_accepted_at", "DATETIME"),
        ("terms_version", "VARCHAR(32)"),
        ("subscription_paused_at", "TIMESTAMPTZ" if _is_pg(connection) else "DATETIME"),
        ("paid_sub_paused_at", "TIMESTAMPTZ" if _is_pg(connection) else "DATETIME"),
        ("subscription_notified_at", "TIMESTAMPTZ" if _is_pg(connection) else "DATETIME"),
        ("last_webapp_open_at", "TIMESTAMPTZ" if _is_pg(connection) else "DATETIME"),
    ]

    for col_name, col_type in col_defs:
        if col_name not in existing_cols:
            ddl_type = _sql_type(connection, col_type)
            connection.execute(text(f"ALTER TABLE accounts ADD COLUMN {col_name} {ddl_type};"))


def _migrate_cleanup_obsolete_boss_targets(connection) -> None:
    """Удаляет устаревший boss_id=1 (старый Кирпич [Пац]) из сохраненных очередей и пресетов всех аккаунтов."""
    import json
    from core.db.config_repo import normalize_boss_targets

    bot_cfg_cols = _get_columns(connection, "bot_configs") or set()
    if "boss_targets" in bot_cfg_cols:
        rows = connection.execute(text("SELECT id, boss_targets FROM bot_configs WHERE boss_targets IS NOT NULL")).fetchall()
        for row_id, raw_val in rows:
            parsed = raw_val
            if isinstance(raw_val, str):
                try:
                    parsed = json.loads(raw_val)
                except Exception:
                    continue
            if not isinstance(parsed, list):
                continue
            cleaned = normalize_boss_targets(parsed)
            if len(cleaned) != len(parsed):
                connection.execute(
                    text("UPDATE bot_configs SET boss_targets = :val WHERE id = :id"),
                    {"val": json.dumps(cleaned, ensure_ascii=False), "id": row_id},
                )

    preset_cols = _get_columns(connection, "boss_presets") or set()
    if "items" in preset_cols:
        p_rows = connection.execute(text("SELECT id, items FROM boss_presets WHERE items IS NOT NULL")).fetchall()
        for p_id, raw_items in p_rows:
            parsed_items = raw_items
            if isinstance(raw_items, str):
                try:
                    parsed_items = json.loads(raw_items)
                except Exception:
                    continue
            if not isinstance(parsed_items, list):
                continue
            filtered = [
                it for it in parsed_items
                if not (isinstance(it, dict) and int(it.get("bossId") or it.get("boss_id") or it.get("id") or 0) == 1)
            ]
            if len(filtered) != len(parsed_items):
                connection.execute(
                    text("UPDATE boss_presets SET items = :val WHERE id = :id"),
                    {"val": json.dumps(filtered, ensure_ascii=False), "id": p_id},
                )


def _migrate_cleanup_garbage_status_texts(connection) -> None:
    """Сбрасывает синтетические мусорные строки (>= 15 одинаковых символов, например 'B'*55) в bot_configs."""
    from client.api.player import _is_garbage_status_message

    bot_cfg_cols = _get_columns(connection, "bot_configs") or set()
    target_cols = [
        c for c in ("status_guard_text", "thoughts_custom_text", "thoughts_last_seen_text", "status_guard_last_observed")
        if c in bot_cfg_cols
    ]
    if not target_cols:
        return

    sel_cols = ", ".join(target_cols)
    rows = connection.execute(text(f"SELECT id, {sel_cols} FROM bot_configs")).fetchall()
    for row in rows:
        row_id = row[0]
        updates = {}
        for idx, col in enumerate(target_cols, start=1):
            val = row[idx]
            if isinstance(val, str) and _is_garbage_status_message(val):
                updates[col] = None if col == "thoughts_last_seen_text" else ""
        if updates:
            set_sql = ", ".join(f"{k} = :{k}" for k in updates)
            updates["id"] = row_id
            connection.execute(text(f"UPDATE bot_configs SET {set_sql} WHERE id = :id"), updates)

    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_accounts_owner_tg_id ON accounts (owner_tg_id);"))
    connection.execute(
        text("CREATE INDEX IF NOT EXISTS ix_accounts_status_priority ON accounts (status, priority_score, waitlist_joined_at);")
    )


def _migrate_performance_indexes(connection) -> None:
    """Создает составные/частичные индексы производительности и удаляет дубликаты в PostgreSQL 18."""
    stmts = (
        "CREATE INDEX IF NOT EXISTS idx_notifications_acc_read_created ON notifications (account_id, is_read, created_at DESC);",
        "CREATE INDEX IF NOT EXISTS idx_notifications_acc_created ON notifications (account_id, created_at DESC);",
        "CREATE INDEX IF NOT EXISTS idx_boss_friend_damage_acc_updated ON boss_friend_damage_logs (account_id, updated_at DESC);",
        "CREATE INDEX IF NOT EXISTS idx_player_snapshots_acc_id_raw_notnull ON player_snapshots (account_id, id) WHERE raw_payload IS NOT NULL;",
        "CREATE INDEX IF NOT EXISTS idx_incoming_friend_req_acc_status_id ON incoming_friend_requests (account_id, status, id DESC);",
        "CREATE INDEX IF NOT EXISTS idx_system_metrics_recorded_at ON system_metrics_history (recorded_at DESC);",
        "CREATE INDEX IF NOT EXISTS idx_tracked_candidates_obshak_pending ON tracked_candidates (authority DESC, last_seen_at DESC, user_id) WHERE obshak_checked_at IS NULL OR obshak_type IS NULL OR obshak_type IN ('', 'unknown');",
        "DROP INDEX IF EXISTS ix_player_snapshots_account_created;",
        "DROP INDEX IF EXISTS ix_action_logs_account_created;",
        "DROP INDEX IF EXISTS ix_tracked_candidates_user_id;",
    )
    for sql in stmts:
        connection.execute(text(sql))


def _migrate_daily_boss_combos(connection) -> None:
    """Создает общую суточную таблицу daily_boss_combos, daily_combo_reports и индексы (PostgreSQL 18 + legacy SQLite)."""
    id_col = "SERIAL PRIMARY KEY" if _is_pg(connection) else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ts_col = "TIMESTAMPTZ DEFAULT NOW() NOT NULL" if _is_pg(connection) else "DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL"
    connection.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS daily_boss_combos (
                id {id_col},
                day_msk VARCHAR(10) NOT NULL,
                boss_id INTEGER NOT NULL,
                boss_name VARCHAR(120) NOT NULL DEFAULT '',
                combo_mode VARCHAR(32) NOT NULL,
                sequence_json TEXT NOT NULL DEFAULT '[]',
                rewards_json TEXT NOT NULL DEFAULT '{{}}',
                cost_rubles INTEGER NOT NULL DEFAULT 0,
                cost_breakdown_json TEXT NOT NULL DEFAULT '{{}}',
                source VARCHAR(32) NOT NULL DEFAULT 'pending',
                solver_name VARCHAR(128) DEFAULT NULL,
                verification_status VARCHAR(24) NOT NULL DEFAULT 'unverified',
                confirmations_count INTEGER NOT NULL DEFAULT 0,
                conflict_variants_count INTEGER NOT NULL DEFAULT 0,
                created_at {"TIMESTAMPTZ DEFAULT NULL" if _is_pg(connection) else "DATETIME DEFAULT NULL"},
                updated_at {ts_col}
            )
            """
        )
    )
    existing_combo_cols = _get_columns(connection, "daily_boss_combos")
    created_col_def = "TIMESTAMPTZ DEFAULT NULL" if _is_pg(connection) else "DATETIME DEFAULT NULL"
    for col_name, col_def in (
        ("verification_status", "VARCHAR(24) NOT NULL DEFAULT 'unverified'"),
        ("confirmations_count", "INTEGER NOT NULL DEFAULT 0"),
        ("conflict_variants_count", "INTEGER NOT NULL DEFAULT 0"),
        ("combo_hash", "VARCHAR(64) DEFAULT NULL"),
        ("broken_at_step", "INTEGER DEFAULT NULL"),
        ("broken_at", created_col_def),
        ("created_at", created_col_def),
    ):
        if existing_combo_cols and col_name not in existing_combo_cols:
            connection.execute(text(f"ALTER TABLE daily_boss_combos ADD COLUMN {col_name} {col_def}"))

    # Backfill created_at для уже сохраненных комбинаций из самого раннего репорта или updated_at
    connection.execute(
        text(
            """
            UPDATE daily_boss_combos AS c
            SET created_at = COALESCE(
                (SELECT MIN(r.reported_at)
                 FROM daily_combo_reports AS r
                 WHERE r.day_msk = c.day_msk AND r.boss_id = c.boss_id AND r.combo_mode = c.combo_mode),
                c.updated_at
            )
            WHERE c.created_at IS NULL AND c.sequence_json IS NOT NULL AND c.sequence_json <> '[]'
            """
        )
    )

    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_daily_boss_combos_day_msk ON daily_boss_combos (day_msk);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_daily_boss_combos_boss_id ON daily_boss_combos (boss_id);"))
    connection.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_boss_combos_day_boss_mode ON daily_boss_combos (day_msk, boss_id, combo_mode);")
    )

    connection.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS daily_combo_reports (
                id {id_col},
                day_msk VARCHAR(10) NOT NULL,
                boss_id INTEGER NOT NULL,
                combo_mode VARCHAR(32) NOT NULL,
                sender_id BIGINT NOT NULL,
                sender_name VARCHAR(128) DEFAULT NULL,
                message_id BIGINT DEFAULT NULL,
                sequence_hash VARCHAR(64) NOT NULL,
                sequence_json TEXT NOT NULL DEFAULT '[]',
                reported_at {ts_col}
            )
            """
        )
    )
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_daily_combo_reports_day_msk ON daily_combo_reports (day_msk);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_daily_combo_reports_boss_id ON daily_combo_reports (boss_id);"))
    connection.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_combo_reports_day_boss_mode_sender "
            "ON daily_combo_reports (day_msk, boss_id, combo_mode, sender_id);"
        )
    )
    _migrate_auto_combo(connection)


def _migrate_auto_combo(connection) -> None:
    """Создает таблицы auto_combo_settings и combo_executions (PostgreSQL 18 + legacy SQLite)."""
    id_col = "SERIAL PRIMARY KEY" if _is_pg(connection) else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ts_col = "TIMESTAMPTZ DEFAULT NOW() NOT NULL" if _is_pg(connection) else "DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL"
    bool_false = "FALSE" if _is_pg(connection) else "0"
    bool_true = "TRUE" if _is_pg(connection) else "1"

    connection.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS auto_combo_settings (
                account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
                enabled BOOLEAN NOT NULL DEFAULT {bool_false},
                max_rubles_per_combo INTEGER DEFAULT NULL,
                allow_auto_buy_weapons BOOLEAN NOT NULL DEFAULT {bool_true},
                allow_auto_buy_keys BOOLEAN NOT NULL DEFAULT {bool_false},
                targets_json TEXT NOT NULL DEFAULT '[]',
                updated_at {ts_col}
            )
            """
        )
    )

    connection.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS combo_executions (
                id {id_col},
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                session_id VARCHAR(128) NOT NULL,
                date_msk VARCHAR(10) NOT NULL,
                boss_id INTEGER NOT NULL,
                boss_mode VARCHAR(32) NOT NULL DEFAULT 'avtoritetny',
                combo_mode VARCHAR(32) NOT NULL DEFAULT 'avtoritetny',
                combo_hash VARCHAR(64) NOT NULL DEFAULT '',
                status VARCHAR(32) NOT NULL DEFAULT 'in_progress',
                current_step INTEGER NOT NULL DEFAULT 0,
                applied_steps_json TEXT NOT NULL DEFAULT '[]',
                error_reason TEXT DEFAULT NULL,
                created_at {ts_col},
                updated_at {ts_col}
            )
            """
        )
    )
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_combo_executions_account_id ON combo_executions (account_id);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_combo_executions_date_msk ON combo_executions (date_msk);"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_combo_executions_boss_id ON combo_executions (boss_id);"))
    connection.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_combo_executions_acc_session "
            "ON combo_executions (account_id, session_id);"
        )
    )

    # Одноразовая идемпотентная миграция v3.32.0: перевод auto_combo из бета-режима в публичный доступ
    import json as _json
    mig_key = "auto_combo_public_v3320_migrated"
    raw_ff = connection.execute(
        text("SELECT value_json FROM global_settings WHERE key = 'feature_flags_config'"),
    ).scalar_one_or_none()
    if raw_ff:
        already = connection.execute(
            text("SELECT value_json FROM global_settings WHERE key = :k"),
            {"k": mig_key},
        ).scalar_one_or_none()
        if already is None:
            parsed_ff = _json.loads(raw_ff)
            if isinstance(parsed_ff, dict) and isinstance(parsed_ff.get("feature_overrides"), dict):
                if parsed_ff["feature_overrides"].get("auto_combo") == "beta":
                    parsed_ff["feature_overrides"].pop("auto_combo", None)
                    connection.execute(
                        text("UPDATE global_settings SET value_json = :v, updated_at = CURRENT_TIMESTAMP WHERE key = 'feature_flags_config'"),
                        {"v": _json.dumps(parsed_ff, ensure_ascii=False)},
                    )
            connection.execute(
                text("INSERT INTO global_settings (key, value_json, updated_at) VALUES (:k, '1', CURRENT_TIMESTAMP) ON CONFLICT (key) DO NOTHING"),
                {"k": mig_key},
            )

