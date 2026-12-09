# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ГЛУБОКИЙ READ-ONLY АУДИТ БАЗЫ ДАННЫХ POSTGRESQL 18 И SQL-ЗАПРОСОВ

Ты выступаешь в роли Senior Principal Database & Backend Performance инженера (PostgreSQL 18 / SQLAlchemy 2.0 Async / asyncpg / Python 3.11 / FastAPI).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18, 8 активных аккаунтов, 170 фоновых задач):**
- Общий аудит ранее показал стабильную работу БД (`~80 МБ`, `1 active / 10 idle` соединений), но выявил аномально высокое число полных сканирований (`seq_scan`) на таблицах `tracked_candidates` (`~99k`), `incoming_friend_requests` (`~31k`) и `notifications` (`~12k`).
- Перед внесением каких-либо индексов или правок в запросы необходимо провести **отдельный глубокий READ-ONLY аудит БД и слоя доступа к данным**, чтобы получить точные доказательства (реальные планы выполнения `EXPLAIN`, статистику индексов, частоту обращений из воркеров и роутеров, настройки пула соединений и параметры PostgreSQL) и на их основе составить точечное ТЗ на оптимизацию.

**Жесткие ограничения:**
- **СТРОГО READ-ONLY:** не изменять ни один файл в репозитории, не трогать `version.json`, `RELEASE_NOTES.md`, не выполнять `CREATE INDEX` / `ALTER TABLE` / `VACUUM` / `UPDATE` / `DELETE` на VPS и не перезапускать сервисы.
- Все SQL-запросы на VPS (`ssh vps`) должны быть строго читающими (`SELECT`, `EXPLAIN (ANALYZE, BUFFERS) SELECT ...` - никогда не запускать `EXPLAIN ANALYZE` на мутирующих запросах!).
- Не выводить в отчет токены, пароли, строки подключения и персональные секреты.
- Во всем отчете использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Инвентаризация схемы, индексов и статистики PostgreSQL 18 на VPS
1. Снять полную картину по всем пользовательским таблицам `prisonbot` в PostgreSQL 18:
   - размеры таблиц и индексов (`pg_table_size`, `pg_indexes_size`, `pg_total_relation_size`);
   - соотношение `seq_scan` / `seq_tup_read` vs `idx_scan` / `idx_tup_fetch`;
   - статистика записей (`n_tup_ins`, `n_tup_upd`, `n_tup_del`, `n_tup_hot_upd`), `n_live_tup`, `n_dead_tup` и последние даты `last_autovacuum` / `last_autoanalyze`.
2. Снять полный список существующих индексов (`pg_indexes` + `pg_stat_user_indexes`):
   - выявить **неиспользуемые** (`idx_scan = 0`) или **дублирующие** (перекрывающиеся по префиксу колонок) индексы;
   - проверить cache hit ratio (`pg_stat_database` и `pg_statio_user_tables`) - насколько эффективно данные и индексы сидят в `shared_buffers`.
3. Проверить наличие расширения `pg_stat_statements` и ключевые параметры конфигурации PostgreSQL (`shared_buffers`, `work_mem`, `effective_cache_size`, `max_connections`, `random_page_cost`, `autovacuum_*`).

### 1.2. Статический аудит SQL-запросов и ORM-паттернов в коде
1. Проверить все места обращений к БД в `core/models.py`, `core/db/*.py`, `core/drops/storage.py`, `core/daily_stats.py`, `core/admin_snapshot.py`, `web/routers/*.py`, `web/admin_routes.py`, `workers/*.py`:
   - Найти **точные запросы**, генерирующие массовые `seq_scan` на `tracked_candidates`, `incoming_friend_requests`, `notifications` и других таблицах с высоким `seq_tup_read`.
   - Проверить наличие **N+1 запросов** (запросы к БД внутри циклов `for` по списку кандидатов, друзей, аккаунтов или уведомлений).
   - Проверить избыточные `COUNT(*)` / `SELECT *` без `WHERE`/`LIMIT` (например, периодический поллинг админки, `StateHub`, `SocialWorker`, `FriendOutreachWorker`, `RoutineWorker`).
   - Проверить загрузку тяжелых колонок (`raw_payload`, `meta_json`, JSON/TEXT поля) там, где нужны только отдельные поля или счетчики.
2. Проверить настройки SQLAlchemy Engine и пула соединений в `core/db/engine.py` (`pool_size`, `max_overflow`, `pool_pre_ping`, `pool_recycle`, время жизни сессий, нет ли удержания открытой транзакции БД во время внешних HTTP-запросов к игровому серверу!).

### 1.3. Верификация реальных планов выполнения (`EXPLAIN`)
1. Для топ-5..8 самых частых и потенциально тяжелых `SELECT`-запросов (особенно по `tracked_candidates`, `incoming_friend_requests`, `notifications`, `player_snapshots`, `daily_interaction_targets`, `boss_friend_damage_logs`) выполнить на VPS `EXPLAIN (ANALYZE, BUFFERS) SELECT ...` и зафиксировать:
   - фактический план (`Seq Scan` vs `Index Scan` vs `Bitmap Heap Scan`, `Sort`, `Filter`);
   - `Execution Time`, `Planning Time`, количество прочитанных буферов (`shared hit` / `read`) и отброшенных фильтром строк (`Rows Removed by Filter`).

---

## 2. КОНФИГУРАЦИЯ

### Проверяемые области (строго read-only)
- Схема и миграции: `core/models.py`, `core/db/migrations.py`, `core/db/engine.py`.
- Репозитории и сервисы БД: `core/db/accounts_repo.py`, `core/db/config_repo.py`, `core/db/games_repo.py`, `core/db/maintenance.py`, `core/db/snapshots_repo.py`, `core/db/social_repo.py`, `core/drops/storage.py`, `core/daily_stats.py`, `core/admin_snapshot.py`.
- Потребители БД: `web/routers/*.py`, `web/admin_routes.py`, `workers/*.py`.
- Продакшен PostgreSQL 18 на VPS (`ssh vps`, база `prisonbot`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### Структура итогового отчета аудита БД
Сформировать четкий, структурированный отчет строго с фактами и цифрами:
1. **Здоровье PostgreSQL 18 и конфиг:** `shared_buffers`, `work_mem`, `effective_cache_size`, cache hit ratio, состояние `autovacuum` и `dead_tuples`, наличие `pg_stat_statements`.
2. **Топ таблиц по нагрузке и `seq_scan`:** таблица с `total_size`, `n_live_tup`, `seq_scan`, `seq_tup_read`, `idx_scan`, `n_tup_upd/del`.
3. **Ревизия текущих индексов:** список всех индексов по проблемным таблицам + список неиспользуемых (`idx_scan = 0`) или дублирующихся индексов.
4. **Источники лишней нагрузки в коде (файлы и строки):**
   - какие именно функции/воркеры бьют по `tracked_candidates`, `incoming_friend_requests`, `notifications` и др.;
   - найденные N+1, лишние `COUNT(*)`, чтение тяжелых полей, удержание открытых сессий БД во время сетевых запросов (если есть).
5. **Результаты `EXPLAIN (ANALYZE, BUFFERS)`:** реальные цифры времени и буферов для ключевых запросов.
6. **Точечный план оптимизации (`P0` / `P1` / `P2`):**
   - какие именно составные индексы нужно добавить (с точными колонками и порядком колонок под `WHERE` + `ORDER BY`);
   - какие индексы можно безопасно удалить (если есть дубли);
   - какие запросы в Python/SQLAlchemy стоит переписать (батч вместо N+1, проекция колонок, кэширование счетчиков) без изменения логики и активности бота;
   - стоит ли тюнить параметры PostgreSQL 18 на 2 ГБ VPS.

---

## 4. ТЕСТИРОВАНИЕ

Изменения в код и БД не вносятся, поэтому `pytest` запускать не требуется. Каждая рекомендация в итоговом отчете должна опираться на реальный вывод `pg_stat_*`, `EXPLAIN (ANALYZE, BUFFERS)` и ссылки на конкретные файлы и строки кода.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Сбор метрик PostgreSQL 18 на VPS (`ssh vps`, read-only)**:
  - Снять статистику таблиц (`pg_stat_user_tables` + размеры), индексов (`pg_stat_user_indexes` + `pg_indexes`), cache hit ratio и параметры конфигурации PostgreSQL.
- [ ] **Шаг 2. Статический аудит кода БД и пула соединений**:
  - Проверить `core/models.py`, `core/db/engine.py`, `core/db/*.py`, `core/drops/storage.py`, `workers/*.py`, `web/routers/*.py` на причины `seq_scan`, N+1, тяжелые выборки и удержание сессий во время HTTP-вызовов.
- [ ] **Шаг 3. Замер планов `EXPLAIN (ANALYZE, BUFFERS)`**:
  - Выполнить безопасные `EXPLAIN (ANALYZE, BUFFERS) SELECT ...` на VPS для выявленных горячих запросов.
- [ ] **Шаг 4. Итоговый отчет и план точечной оптимизации**:
  - Представить сводный отчет с таблицами, конкретными ссылками на код и приоритизированным списком изменений для следующего ТЗ.

### Справочные команды read-only диагностики PostgreSQL 18

```bash
# 1. Полная статистика таблиц (размеры, seq_scan, seq_tup_read, idx_scan, dead_tup, autovacuum)
ssh vps 'sudo -u postgres psql -d prisonbot -c "SELECT relname, pg_size_pretty(pg_total_relation_size(relid)) AS total, pg_size_pretty(pg_indexes_size(relid)) AS idx_sz, n_live_tup AS live, n_dead_tup AS dead, seq_scan, seq_tup_read, idx_scan, idx_tup_fetch, last_autovacuum::date AS vac FROM pg_stat_user_tables ORDER BY seq_tup_read DESC LIMIT 15;"'

# 2. Все индексы и статистика их использования (поиск неиспользуемых и дублей)
ssh vps 'sudo -u postgres psql -d prisonbot -c "SELECT s.relname AS tbl, s.indexrelname AS idx, pg_size_pretty(pg_relation_size(s.indexrelid)) AS sz, s.idx_scan, s.idx_tup_read, i.indexdef FROM pg_stat_user_indexes s JOIN pg_indexes i ON i.schemaname = s.schemaname AND i.tablename = s.relname AND i.indexname = s.indexrelname ORDER BY s.relname, s.idx_scan ASC;"'

# 3. Cache hit ratio и ключевые настройки PostgreSQL 18
ssh vps 'sudo -u postgres psql -d prisonbot -c "SELECT datname, round(100.0 * blks_hit / NULLIF(blks_hit + blks_read, 0), 2) AS hit_ratio_pct, tup_returned, tup_fetched, tup_inserted, tup_updated, tup_deleted, deadlocks FROM pg_stat_database WHERE datname = '\''prisonbot'\'';"'
ssh vps 'sudo -u postgres psql -d prisonbot -c "SELECT name, setting, unit FROM pg_settings WHERE name IN ('\''shared_buffers'\'','\''work_mem'\'','\''effective_cache_size'\'','\''maintenance_work_mem'\'','\''max_connections'\'','\''random_page_cost'\'','\''shared_preload_libraries'\'');"'
```