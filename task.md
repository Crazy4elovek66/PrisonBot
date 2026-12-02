# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 3Б - ПОЛНЫЙ ПЕРЕВОД СЛОЯ БД, МИГРАЦИЙ, ВСЕХ 463+ АВТОТЕСТОВ И GITHUB ACTIONS CI НА POSTGRESQL 18 (`asyncpg`) С СКРИПТОМ БЕЗОПАСНОГО ПЕРЕЕЗДА VPS

Ты выступаешь в роли Senior Principal Database & Backend архитектора (Python / AsyncIO / SQLAlchemy 2.0 / PostgreSQL 18 / `asyncpg` / FastAPI / GitHub Actions / Pytest).

На локальном ноутбуке разработчика уже установлен и запущен **PostgreSQL 18.7** (`127.0.0.1:5432`, суперпользователь `postgres`, пароль `postgres`) и созданы две базы данных: `prisonbot` и `prisonbot_test`.

Цель **Фазы 3Б** - полностью перевести слой базы данных, схему/миграции, обслуживание БД, **все 463+ автотестов** и GitHub Actions CI на настоящий **PostgreSQL 18 (`postgresql+asyncpg`)**, а также подготовить надежный скрипт переноса данных с существующего SQLite на боевом VPS (`scripts/migrate_sqlite_to_postgres.py`) без потери истории и без простоя.

**Жесткие ограничения и правила безопасности:**
- **Zero-Downtime Bridge на момент деплоя Фазы 3Б:** на боевом VPS прямо сейчас еще крутится `/opt/prisonbot/storage/prison_bot.db`, и PostgreSQL 18 будет установлен на VPS сразу ПОСЛЕ деплоя этого релиза. Поэтому в `core/db/engine.py`, `core/db/migrations.py` и `deploy.yml` на время переезда необходимо сохранить минимальную обратную совместимость, если в `.env` на VPS еще указан `sqlite+aiosqlite` (с выводом `WARNING` о необходимости запуска `scripts/migrate_sqlite_to_postgres.py`), чтобы `git push` гарантированно прошел health-check на VPS. При этом **100% всех автотестов (`pytest`) и GitHub Actions CI** обязаны выполняться строго на **настоящем PostgreSQL 18** (ни один рабочий/тестовый прогон `pytest` не использует SQLite, кроме одного изолированного теста самого скрипта переноса `migrate_sqlite_to_postgres.py`!).
- **Строгие внешние ключи (`ForeignKey`) в PostgreSQL:** в отличие от SQLite, PostgreSQL всегда проверяет `FOREIGN KEY`. Все тесты, вставляющие дочерние сущности (`BotConfig`, `PlayerSnapshot`, `Notification`, `ActionLog`, `BossPreset`, `SessionData`, `FriendStats` и т.д.), обязаны иметь существующую запись в `accounts` (через хелпер `ensure_test_account(eng, 1)`).
- **Никаких утечек event loop в `asyncpg` + `pytest-asyncio`:** при запуске под `PYTEST_CURRENT_TEST` (или `use_null_pool=True`) движок PostgreSQL обязан использовать `NullPool`, а в продакшене - пул соединений (`pool_size=10`, `max_overflow=20`, `pool_pre_ping=True`, `pool_recycle=1800`).
- **НЕ изменять** файлы фронтенда (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json` вручную и логику игровых воркеров/таймеров.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели и внутренних архитектурных деталей.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Зависимости и конфигурация PostgreSQL (`requirements.txt`, `core/config.py`, `.env.example`):**
   - Добавить `asyncpg>=0.30.0` в `requirements.txt` и установить его в текущее Python-окружение (`pip install asyncpg`).
   - В `core/config.py` добавить настройки пула PostgreSQL:
     - `DB_POOL_SIZE: int = 10`
     - `DB_MAX_OVERFLOW: int = 20`
     - `DB_POOL_RECYCLE_SEC: int = 1800`
     - сохранить дефолт `DB_URL` совместимым на время переезда VPS (либо читать из `.env`), документировав `postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot` в `.env.example`.

2. **Полная поддержка PostgreSQL 18 в слое БД (`core/db/*`, `core/models.py`, `core/scheduler.py`, `core/admin_telemetry.py`, `web/admin_routes.py`):**
   - **`core/db/engine.py`:**
     - `normalize_db_url(db_url)` поддерживает `postgresql+asyncpg://...`, автоматически нормализует `postgres://` и `postgresql://` в `postgresql+asyncpg://`, и определяет `is_postgres_url(url)` / `is_sqlite_url(url)`;
     - `get_engine(db_url=None, *, use_null_pool=None, connect_args=None)`:
       - для PostgreSQL в проде настраивает `pool_size=settings.DB_POOL_SIZE`, `max_overflow=settings.DB_MAX_OVERFLOW`, `pool_pre_ping=True`, `pool_recycle=settings.DB_POOL_RECYCLE_SEC`;
       - для PostgreSQL под `PYTEST_CURRENT_TEST` (или `use_null_pool=True`) использует `poolclass=NullPool` (исключает `RuntimeError: Event loop is closed` между тестами `pytest-asyncio`);
       - для legacy SQLite (временный мост до переезда VPS) логирует однократный `WARNING` и сохраняет прежние PRAGMA.
   - **`core/db/migrations.py` и `init_db()`:**
     - Заменить SQLite-специфичный `PRAGMA table_info(...)` на единый диалекто-независимый хелпер `_get_table_columns(sync_conn, table_name)` через `sqlalchemy.inspect(sync_conn).get_columns(table_name)` (работает одинаково в PostgreSQL 18 и в legacy SQLite, включая пользовательские `search_path`-схемы в тестах!).
     - Устранить все несовместимости типов и синтаксиса SQL в миграциях и `init_db()`:
       - `DATETIME` -> `TIMESTAMP` (в PostgreSQL) / `DATETIME` (в SQLite) через хелпер `_sql_type(dialect, ...)`!
       - `BOOLEAN NOT NULL DEFAULT 1` / `DEFAULT 0` -> `BOOLEAN NOT NULL DEFAULT TRUE` / `DEFAULT FALSE`;
       - `UPDATE bot_configs SET auto_masters = FALSE WHERE auto_prison = TRUE AND auto_masters = TRUE` (в PostgreSQL нельзя сравнивать `BOOLEAN` с `0`/`1`!);
       - `REAL` для Unix-таймстампов (`friend_outreach_history.accepted_at`, `monthly_tasks_schedule.updated_at`) -> `DOUBLE PRECISION` (иначе 32-битный `REAL` в PG теряет точность epoch-секунд!);
       - `INTEGER` для крупных балансов ресурсов в `daily_resource_snapshots` (`cigarettes`, `sugar`, `rubles`, `paper`, `soap`, `stew`, опциональные колонки) -> `BIGINT`;
       - в `core/db/snapshots_repo.py` заменить `INSERT OR IGNORE INTO daily_resource_snapshots ...` на стандартный `INSERT INTO daily_resource_snapshots (...) VALUES (...) ON CONFLICT (...) DO NOTHING` (проверить актуальный `PRIMARY KEY` таблицы `daily_resource_snapshots` на диске - с учетом `account_id`, если добавлен в Фазе 2А!) и убрать лишний `PRAGMA table_info` при каждом чтении/записи;
       - в `core/db/games_repo.py:upsert_monthly_tasks()` удалить ошибочно скопированный `PRAGMA table_info(daily_resource_snapshots)` и убедиться, что `ON CONFLICT (year_month, day_num) DO UPDATE SET ...` работает чисто на PostgreSQL 18.
   - **`core/models.py`:**
     - Проверить все колонки на совместимость с PostgreSQL 18:
       - отсутствие `server_default="0"` / `"1"` для `Boolean` (только `False`/`True` или `text("false")`/`text("true")`);
       - все ID пользователей Telegram/игры и крупные суммы урона/HP/ресурсов имеют тип `BigInteger`;
       - `DateTime` колонки везде согласованы (naive UTC `datetime.utcnow` - убедиться, что нигде не передается timezone-aware `datetime` в `TIMESTAMP WITHOUT TIME ZONE`, иначе `asyncpg` выбросит `DataError: can't subtract offset-naive and offset-aware datetimes`! Добавить аудит всех записей `DateTime` по проекту).
   - **`core/db/maintenance.py`, `core/scheduler.py`, `core/admin_telemetry.py`, `web/admin_routes.py`:**
     - Добавить `measure_db_size_mb(engine)` (async): на PostgreSQL выполняет `SELECT pg_database_size(current_database())` и возвращает размер в МБ (на legacy SQLite делегирует `_measure_sqlite_files_mb`);
     - `compact_database(engine)`: на PostgreSQL под `AUTOCOMMIT` выполняет `VACUUM (ANALYZE)` (без `PRAGMA wal_checkpoint`!) и возвращает контракт `{before_mb, after_mb, saved_mb, vacuum_performed: True, engine: "postgresql"}`;
     - В `core/scheduler.py:_prune_db_records_job()`: для PostgreSQL вызывать `prune_old_records()` и `compact_database()` без `PRAGMA wal_checkpoint(TRUNCATE)`;
     - В `core/admin_telemetry.py:collect_system_telemetry()`: определять размер БД через `await measure_db_size_mb(engine)` (чтобы в админке `/admin` корректно отображался размер базы PostgreSQL, а не `0.0 MB`).

3. **Скрипт безопасного переноса данных `scripts/migrate_sqlite_to_postgres.py` и скрипт установки VPS `scripts/setup_postgres_vps.sh`:**
   - Создать `scripts/migrate_sqlite_to_postgres.py`:
     - CLI-параметры: `--sqlite` (путь к `storage/prison_bot.db`), `--postgres` (URL целевой БД PostgreSQL), `--truncate-target` (очистить целевые таблицы перед импортом для идемпотентного повторного запуска), `--verify-only` (только сверка количества строк);
     - Инициализирует схему целевой БД через `init_db(pg_engine)`;
     - Переносит все таблицы в строго топологическом порядке (`accounts` первой, затем все зависимые таблицы по `Base.metadata.sorted_tables`, затем raw-таблицы `daily_resource_snapshots` и `monthly_tasks_schedule`);
     - Корректно конвертирует типы из SQLite в PostgreSQL (`0/1` -> `bool`, ISO-строки дат -> naive UTC `datetime`, JSON-строки -> `dict`/`list`);
     - Синхронизирует все PostgreSQL sequences (`SELECT setval(pg_get_serial_sequence(..., 'id'), COALESCE(MAX(id), 1), MAX(id) IS NOT NULL)`) после вставки явных `id`, чтобы следующие `INSERT` не ловили `UniqueViolationError`;
     - В конце сверяет точное совпадение `COUNT(*)` по каждой таблице и выводит сводную таблицу (возвращает код `0` при 100% совпадении, код `1` при расхождении).
   - Создать `scripts/setup_postgres_vps.sh` (для ручного запуска на Ubuntu 24.04 VPS после деплоя):
     - Устанавливает PostgreSQL 18 из официального репозитория PGDG (`postgresql-18`), создает роль `prisonbot` с надежным сгенерированным паролем, базу `prisonbot`, применяет экономный конфиг памяти (`shared_buffers=128MB`, `work_mem=4MB`, `max_connections=60`, `effective_cache_size=384MB`) в `/etc/postgresql/18/main/conf.d/99-prisonbot.conf` и печатает готовую строку `DB_URL=...` для `/opt/prisonbot/.env`.

4. **100% перевод всех 463+ автотестов и GitHub Actions CI на PostgreSQL 18:**
   - Создать `tests/_db_helpers.py` и `tests/conftest.py`:
     - `get_test_db_url()` читает `TEST_DB_URL` из env (по умолчанию `postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot_test`);
     - `create_test_pg_engine()` создает уникальную изолированную схему `t_<hex10>` в `prisonbot_test` и возвращает `AsyncEngine` с `NullPool` и `connect_args={"server_settings": {"search_path": f"{schema},public"}}` (плюс сохраняет `eng._test_pg_schema = schema`);
     - `dispose_test_pg_engine(eng)` выполняет `DROP SCHEMA IF EXISTS <schema> CASCADE` и `await eng.dispose()`;
     - `ensure_test_account(eng, account_id=1, ...)` создает тестовый `Account` (через `ON CONFLICT DO NOTHING` / проверку наличия) для соблюдения `FOREIGN KEY` в PostgreSQL;
     - `tests/conftest.py` при старте и завершении сессии pytest подчищает возможные зависшие схемы `t_*` и сбрасывает `reset_engine_cache()`.
   - Перевести **все 30+ существующих тестовых файлов** с `sqlite+aiosqlite` на `tests/_db_helpers.py` (настоящий PostgreSQL 18!).
   - Обновить `.github/workflows/deploy.yml`:
     - в job `test` добавить сервисный контейнер `postgres:18` с healthcheck `pg_isready`, `POSTGRES_USER: postgres`, `POSTGRES_PASSWORD: postgres`, `POSTGRES_DB: prisonbot_test` и переменной `TEST_DB_URL: postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot_test`;
     - в job `deploy` (SSH-скрипт бэкапа) проверять `DB_URL` в `/opt/prisonbot/.env`: если `postgresql` - делать `pg_dump` в `/opt/prisonbot/backups/prisonbot_YYYYMMDD_HHMMSS.sql.gz` (хранить последние 5), иначе на время переезда сохранять бэкап SQLite.

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `scripts/migrate_sqlite_to_postgres.py` - утилита переноса и сверки данных из SQLite в PostgreSQL 18.
- `scripts/setup_postgres_vps.sh` - скрипт установки и настройки PostgreSQL 18 на Ubuntu VPS.
- `tests/_db_helpers.py` - фабрика изолированных PostgreSQL-схем (`create_test_pg_engine`, `dispose_test_pg_engine`, `ensure_test_account`, `get_test_db_url`).
- `tests/conftest.py` - сессионная очистка временных тестовых схем `t_*` в `prisonbot_test` и сброс кэша движка.
- `tests/test_phase3b_postgres.py` - целевые тесты PostgreSQL 18 (пул/NullPool, миграции на старой схеме PG, `BIGINT`, `DOUBLE PRECISION`, `ForeignKey`, `VACUUM (ANALYZE)`, `pg_database_size`, end-to-end перенос через `scripts/migrate_sqlite_to_postgres.py`).

### Изменяемые файлы
- `requirements.txt` - добавление `asyncpg>=0.30.0`.
- `core/config.py` - добавление `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_RECYCLE_SEC`.
- `core/models.py` - аудит и выравнивание типов/дефолтов для PostgreSQL 18 (без поломки существующих имен колонок).
- `core/db/engine.py`, `core/db/migrations.py`, `core/db/snapshots_repo.py`, `core/db/games_repo.py`, `core/db/maintenance.py`, `core/db/accounts_repo.py`, `core/db/social_repo.py`, `core/db/config_repo.py`, `core/db/__init__.py`, `core/database.py` - полная поддержка PostgreSQL 18 + временный bridge для VPS до запуска миграции.
- `core/scheduler.py`, `core/admin_telemetry.py`, `web/admin_routes.py` - `measure_db_size_mb()` и PG-обслуживание вместо `PRAGMA wal_checkpoint`.
- `.github/workflows/deploy.yml` - `services: postgres:18` в CI и поддержка `pg_dump`-бэкапов на VPS.
- Все существующие файлы в `tests/` (30+ файлов), где использовался `sqlite+aiosqlite` - перевод на PostgreSQL 18 через `tests/_db_helpers.py`.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Движок и пулы соединений (`core/db/engine.py`)
1. `normalize_db_url(db_url: str) -> str`:
   - `postgres://...` -> `postgresql+asyncpg://...`
   - `postgresql://...` (без драйвера) -> `postgresql+asyncpg://...`
   - `postgresql+asyncpg://...` -> без изменений
   - `sqlite...` -> прежняя резолюция пути относительно `PROJECT_ROOT` (временный мост для VPS).
2. `get_engine(db_url=None, *, use_null_pool=None, connect_args=None) -> AsyncEngine`:
   - Для PostgreSQL:
     - если `use_null_pool is True` или (`use_null_pool is None` и `os.environ.get("PYTEST_CURRENT_TEST")`): передавать `poolclass=NullPool`;
     - иначе передавать `pool_size=settings.DB_POOL_SIZE`, `max_overflow=settings.DB_MAX_OVERFLOW`, `pool_pre_ping=True`, `pool_recycle=settings.DB_POOL_RECYCLE_SEC`.
   - Защититься от `TypeError` при передаче `connect_args`: если `connect_args` не `None`, прокидывать его в `create_async_engine`.

### 3.2. Диалекто-безопасные миграции и `DateTime` аудит (`core/db/migrations.py`, `core/db/*`)
1. В `core/db/migrations.py`:
   - Написать хелпер `_get_columns(sync_conn, table_name: str) -> set[str]` через `sqlalchemy.inspect(sync_conn).get_columns(table_name)`.
   - Написать хелпер `_is_pg(sync_conn) -> bool` (`sync_conn.dialect.name == "postgresql"`).
   - Во всех `_migrate_*` функциях (`_migrate_accounts`, `_migrate_bot_configs`, `_migrate_notifications`, `_migrate_tracked_candidates`, `_migrate_sent_friend_requests`, `_migrate_boss_presets`):
     - `DATETIME` -> `"TIMESTAMP"` для PG;
     - `REAL` -> `"DOUBLE PRECISION"` для PG;
     - `BOOLEAN ... DEFAULT 1` / `DEFAULT 0` -> `"BOOLEAN NOT NULL DEFAULT TRUE"` / `"DEFAULT FALSE"` для PG;
     - `UPDATE bot_configs SET auto_masters = FALSE WHERE auto_prison = TRUE AND auto_masters = TRUE` (работает в PG и SQLite 3.23+!).
2. **Аудит timezone-aware `datetime` (критично для `asyncpg`!):**
   - `asyncpg` строго запрещает записывать timezone-aware `datetime(..., tzinfo=timezone.utc)` в колонки `TIMESTAMP WITHOUT TIME ZONE` (`DateTime` без `timezone=True`)!
   - Проверить по всему проекту (`workers/*`, `web/*`, `core/*`, `client/*`, `tests/*`), где в ORM-модели (`created_at`, `updated_at`, `resolved_at`, `expires_at`, `last_seen_at`, `waitlist_joined_at`, `waitlist_notified_at` и др.) может записываться `datetime.now(timezone.utc)` вместо `datetime.utcnow()` / `.replace(tzinfo=None)`.
   - Исправить все найденные места (привести к naive UTC `datetime.now(timezone.utc).replace(tzinfo=None)`), чтобы исключить `asyncpg.exceptions.DataError` в продакшене и тестах!

### 3.3. Изоляция тестов на PostgreSQL 18 (`tests/_db_helpers.py`, `tests/conftest.py`)
1. Схема `create_test_pg_engine()`:
   ```python
   async def create_test_pg_engine() -> AsyncEngine:
       url = get_test_db_url()
       schema = f"t_{uuid.uuid4().hex[:10]}"
       admin_eng = create_async_engine(url, poolclass=NullPool)
       try:
           async with admin_eng.begin() as conn:
               await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
       finally:
           await admin_eng.dispose()

       eng = create_async_engine(
           url,
           poolclass=NullPool,
           connect_args={"server_settings": {"search_path": f"{schema},public"}},
       )
       setattr(eng, "_test_pg_schema", schema)
       return eng
   ```
2. `dispose_test_pg_engine(eng)`:
   - закрывает `eng` (`await eng.dispose()`);
   - если на `eng` задан `_test_pg_schema`, подключается к `get_test_db_url()` и выполняет `DROP SCHEMA IF EXISTS "<schema>" CASCADE`.
3. **Важно про `search_path` и `init_db()`:**
   - При использовании `search_path = "<schema>,public"` в `Base.metadata.create_all` и `sqlalchemy.inspect(conn).get_columns(table_name)` убедиться, что `public` схема в `prisonbot_test` пуста (никаких таблиц в `public`), иначе `inspect` может увидеть таблицу из `public`! В `tests/conftest.py` при старте pytest-сессии очищать `public` или ставить `search_path = "{schema}"` (только уникальная схема без `,public` - это еще чище и безопаснее!).
4. При переводе существующих тестов (особенно `test_boss_worker.py`, `test_web_api.py`, `test_raids_api.py`, `test_admin_panel.py`, `test_phase2a_db_and_registry.py`, `test_phase3a_multiuser_auth_and_slots.py`):
   - гарантировать `await dispose_test_pg_engine(eng)` в `finally` (или через async fixture `yield`), чтобы в `prisonbot_test` не копились схемы;
   - добавлять `await ensure_test_account(eng, 1)` (и `2`, если тест мультиаккаунтный) там, где тест вставляет дочерние строки без явного создания `Account`.

### 3.4. Скрипт переноса `scripts/migrate_sqlite_to_postgres.py`
1. Открывает исходный SQLite через стандартный `sqlite3` (read-only `uri=True` или обычный `connect`) и целевой PostgreSQL через `get_engine(pg_url, use_null_pool=True)`.
2. Вызывает `await init_db(pg_engine)`.
3. Если передан `--truncate-target`: выполняет `TRUNCATE TABLE ... RESTART IDENTITY CASCADE` для всех переносимых таблиц.
4. Переносит данные батчами (`500` строк) по всем таблицам из `Base.metadata.sorted_tables` + `daily_resource_snapshots` + `monthly_tasks_schedule`, приводя `bool` / `datetime` / `JSON` значения к типам PostgreSQL.
5. Для каждой таблицы с целочисленным первичным ключом `id` выполняет `SELECT setval(pg_get_serial_sequence(:tbl, 'id'), COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM <tbl>`.
6. Сверяет `COUNT(*)` в SQLite и PostgreSQL по каждой таблице и печатает отчет.

### 3.5. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Подготовлена полноценная поддержка PostgreSQL 18 для высоконагруженной многопользовательской работы, обновлен механизм обслуживания базы данных и добавлена утилита безопасного переноса данных.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase3b_postgres.py` и добиться **100% прохождения всех 463+ тестов на реальном PostgreSQL 18**:

1. **Проверка PostgreSQL 18 движка, пулов и `normalize_db_url`:**
   - `normalize_db_url("postgres://u:p@h:5432/db") == "postgresql+asyncpg://u:p@h:5432/db"`.
   - Проверка `SELECT current_setting('server_version_num')` -> версия >= 160000 (локально 180007).
   - Проверка `NullPool` под `PYTEST_CURRENT_TEST` и `AsyncAdaptedQueuePool` при `use_null_pool=False`.
2. **Проверка идемпотентных миграций на реальном PostgreSQL 18:**
   - В изолированной схеме создать урезанные старые таблицы (`accounts`, `bot_configs`, `notifications`, `daily_resource_snapshots`) без новых колонок -> запустить `init_db(eng)` -> проверить добавление всех колонок с правильными типами (`BIGINT`, `TIMESTAMP`, `BOOLEAN`, `DOUBLE PRECISION`), повторный `init_db(eng)` идемпотентен.
3. **Проверка PG-специфичных инвариантов:**
   - `daily_resource_snapshots` выдерживает `BIGINT` балансы (`> 3_000_000_000`, например `cigarettes = 5_000_000_000`) и идемпотентный `ON CONFLICT DO NOTHING`.
   - `monthly_tasks_schedule` сохраняет точный `DOUBLE PRECISION` timestamp (`updated_at`) без потери миллисекунд и обновляется через `ON CONFLICT DO UPDATE`.
   - `ForeignKey` реально срабатывает в PostgreSQL (попытка вставить `PlayerSnapshot(account_id=999999)` без `Account` вызывает `IntegrityError`).
   - `measure_db_size_mb(eng) > 0` и `compact_database(eng)` успешно выполняет `VACUUM (ANALYZE)` и возвращает `vacuum_performed=True`.
4. **End-to-End тест утилиты `scripts/migrate_sqlite_to_postgres.py`:**
   - Создать во временной папке `tmp_path / "legacy.db"` небольшой синтетический SQLite-файл с заполненными записями в `accounts` (id=1, id=5), `sessions`, `bot_configs`, `player_snapshots`, `notifications`, `boss_presets`, `daily_resource_snapshots`, `monthly_tasks_schedule`.
   - Запустить функцию миграции в изолированную схему PostgreSQL 18 -> проверить:
     - 100% совпадение количества строк по всем таблицам;
     - корректные типы (`bool`, `datetime`, `dict` JSON);
     - синхронизацию sequences: следующая вставка нового `Account` получает `id >= 6` (не конфликтует с `id=5`!);
     - повторный запуск с `truncate_target=True` идемпотентен.
5. **Полный регрессионный прогон на PostgreSQL 18:**
   - Проверка отсутствия `sqlite+aiosqlite` в обычных тестах (`tests/`, кроме самого `test_phase3b_postgres.py` для теста мигратора).
   - `node --check web/static/app.js && for f in web/static/js/*.js; do node --check "$f"; done && node --check web/static/sw.js && node --check web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> **0 failed** (все 463+ тестов зеленые на реальном PostgreSQL 18.7!).
   - После прогона в `prisonbot_test` не осталось висячих схем `t_*`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Установка `asyncpg` и перевод слоя БД (`core/db/*`, `core/models.py`, `core/scheduler.py`, `core/admin_telemetry.py`) на PostgreSQL 18**:
  - Добавить `asyncpg>=0.30.0` в `requirements.txt`, выполнить `pip install asyncpg` и проверить подключение к `postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot_test`.
  - Обновить `core/config.py`, `core/db/engine.py`, `core/db/migrations.py`, `core/db/snapshots_repo.py`, `core/db/games_repo.py`, `core/db/maintenance.py`, `core/models.py`, `core/scheduler.py`, `core/admin_telemetry.py` и провести аудит naive/aware `DateTime` по всему проекту (сохранив временный SQLite-bridge до переезда VPS).
- [ ] **Шаг 2. Создание `scripts/migrate_sqlite_to_postgres.py`, `scripts/setup_postgres_vps.sh` и обновление `.github/workflows/deploy.yml`**:
  - Реализовать утилиту переноса и сверки SQLite -> PostgreSQL 18 (с `setval` последовательностей) и скрипт установки PG 18 на Ubuntu VPS.
  - Добавить `services: postgres:18` и `TEST_DB_URL` в `.github/workflows/deploy.yml`, а также поддержку `pg_dump`-бэкапов в SSH-деплое.
- [ ] **Шаг 3. Перевод всех 30+ тестовых файлов на PostgreSQL 18 и создание `tests/test_phase3b_postgres.py`**:
  - Создать `tests/_db_helpers.py` и `tests/conftest.py` (изолированные схемы `t_*` + `NullPool` + `ensure_test_account`).
  - Перевести все тесты в `tests/` с SQLite на PostgreSQL 18, устранив все ошибки `ForeignKeyViolationError` / `DataError` / `PRAGMA`.
  - Написать `tests/test_phase3b_postgres.py` (включая end-to-end тест `migrate_sqlite_to_postgres.py`) и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая фронтенд (`web/static/*`), `ASSET_VERSION`, `sw.js` и `version.json`.
- [ ] **Шаг 4. Полная верификация на PostgreSQL 18.7 и очистка**:
  - Прогнать `node --check` по всем JS-файлам и полный `python -m pytest -q tests/` (`0 failed` на PostgreSQL 18.7).
  - Убедиться, что в БД `prisonbot_test` не осталось висячих временных схем `t_*`.
  - Удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести: перечень устраненных несовместимостей SQLite -> PostgreSQL 18, список переведенных тестовых файлов, результаты `pytest` на PostgreSQL 18.7, готовность `scripts/migrate_sqlite_to_postgres.py` и `scripts/setup_postgres_vps.sh`, а также рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase3b_postgres.py tests/test_db_optimization.py tests/test_phase2a_db_and_registry.py tests/test_phase3a_multiuser_auth_and_slots.py tests/test_ci_workflow.py
python -m pytest -q tests/
git status --short
```