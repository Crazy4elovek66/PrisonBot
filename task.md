# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 4 - ОПТИМИЗАЦИЯ БД И ALEMBIC, СНЯТИЕ O(N^2) И БЛОКИРОВОК EVENT LOOP, КОНТРОЛЬ ПАМЯТИ, ДЕПЛОЙ ПО SHA И S3-БЭКАПЫ

Ты выступаешь в роли Senior Python Backend Engineer, PostgreSQL Performance Engineer и DevOps / SRE Architect. Твоя задача - выполнить финальный Спринт 4 технической стабилизации проекта «Общак Бот» (`PrisonBot`): оптимизировать PostgreSQL 18 и очистку данных (`PlayerSnapshot`, JSON `null`, батчевый `maintenance.py`, индексы и пул), внедрить управляемые миграции `Alembic`, устранить `O(N^2)`-алгоритмы, `N+1` запросы и синхронные блокировки `event loop`, ограничить рост памяти в глобальных словарях и кэшах (цель - стабилизация RSS и предсказуемое масштабирование на 1-2 vCPU / 2-4 GB RAM), перевести CI/CD деплой на точный `GITHUB_SHA` с откатом, а также реализовать off-site бэкапы PostgreSQL в S3-совместимое хранилище.

**ВАЖНЫЕ ОГРАНИЧЕНИЯ СПРИНТА:**
- **БЕСШОВНЫЙ ДЕПЛОЙ НА ЖИВУЮ БД POSTGRESQL 18:** продакшен уже содержит боевые таблицы и 32+ активных аккаунта. Переход на `Alembic` обязан быть идемпотентным и безопасным для уже существующей схемы (без потери данных, без деструктивных `DROP` и без падения на уже существующих таблицах/колонках/индексах).
- **ОБРАТНАЯ СОВМЕСТИМОСТЬ ТЕСТОВ:** тестовые хелперы (`tests/_db_helpers.py`, `init_db`) и весь текущий набор из 868+ тестов обязаны продолжить работать быстро и чисто.
- **БЕЗ БИЛЛИНГА:** платежные шлюзы и тарифы в этом спринте не добавляются.
- **ЧИСТОТА РЕПОЗИТОРИЯ:** не изменять отслеживаемые файлы в `storage/`, не использовать внешнюю сеть в тестах, очистить кэши перед завершением.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### Проблемы, устраняемые в Спринте 4
1. **Раздувание БД, JSON `null` в `PlayerSnapshot` и тяжелые операции `maintenance.py`:**
   - В `PlayerSnapshot` (и смежных таблицах снапшотов/логов) попадают избыточные/пустые JSON `null`-полезные нагрузки или дублирующие записи без реальных изменений состояния; тяжелые `DELETE` при очистке старых строк выполняются одним большим запросом, вызывая всплески WAL, блокировки и деградацию пула.
   - Отсутствуют/неполны составные индексы под горячие выборки по `(account_id, created_at)` и статусам.
   - Параметры пула SQLAlchemy / `asyncpg` требуют защиты от зависших запросов (`statement_timeout` / `command_timeout`) и контроля пиковых соединений под ограниченную RAM.
2. **Отсутствие версионированных миграций `Alembic`:**
   - Изменения схемы БД выполняются ручными `ALTER TABLE ... IF NOT EXISTS` в `init_db()` при старте процесса, что затрудняет аудит схемы, откаты и безопасные обновления в продакшене.
3. **Алгоритмические узкие места `O(N^2)`, `N+1` запросы и синхронный I/O в `event loop`:**
   - В горячих циклах обработки списков (аудит друзей, синхронизация каталогов, статистика боссов, маршруты профиля/рейдов) встречаются вложенные линейные обходы `O(N^2)` и `N+1` запросы к БД.
   - Синхронный файловый и дисковый I/O (`open`, `read_bytes`/`write_bytes`, `json.load`/`dump`, обход каталогов, архивация) в `async`-коде (`asset_cache.py`, `catalog_sync.py`, `admin_snapshot.py`, воркеры) периодически блокирует `event loop`, вызывая задержки SSE, HTTP и таймеров.
4. **Неограниченный рост in-memory словарей и высокий RSS (~410-560 MB+):**
   - По кодовой базе накопились модульные и глобальные словари/кэши (кулдауны покупок, кэши мастеров/бизнесов, временные состояния воркеров, `_SingleFlightCache`, `StateHub`, кэши профилей/ассетов) без ограничения размера (`maxsize`), TTL-очистки и удаления записей при удалении/остановке аккаунта.
   - В админском диагностическом слепке (`core/admin_snapshot.py`) не хватает прозрачной телеметрии по размерам ключевых in-memory структур и состоянию пула БД.
5. **Хрупкий деплой и отсутствие off-site S3 бэкапов:**
   - В `.github/workflows/deploy.yml` обновление сервера опирается на `git pull` ветки вместо детерминированного `GITHUB_SHA`, отсутствует автоматический прогон миграций и автоматический откат при сбое healthcheck после рестарта.
   - Бэкапы БД либо локальны на том же VPS, либо отсутствуют вне сервера - при потере диска VPS теряются все данные и аккаунты.

### Ожидаемый бизнес-результат
- Стабильный низкий и предсказуемый RSS без утечек памяти при длительной работе 24/7.
- Чистая, быстрая БД PostgreSQL 18 с управляемыми миграциями `Alembic` и батчевой очисткой без блокировок.
- Отсутствие лагов `event loop` и `O(N^2)`-деградации при масштабировании с 32 до 100+ аккаунтов.
- Воспроизводимый деплой по точному `SHA` с автооткатом и автоматические off-site S3 бэкапы с проверяемым восстановлением.

---

## 2. КОНФИГУРАЦИЯ

### Затрагиваемые файлы и модули
- **БД, снапшоты и обслуживание:** `core/models.py`, `core/database.py`, `core/db/engine.py`, `core/maintenance.py`, `core/db/*_repo.py`.
- **Alembic:** `alembic.ini` (новый), `alembic/env.py` (новый), `alembic/script.py.mako` (новый), `alembic/versions/` (baseline + миграция индексов/чистки JSON `null`), `requirements.txt`.
- **Event loop и `O(N^2)` / `N+1`:** `core/asset_cache.py`, `core/catalog_sync.py`, `core/admin_snapshot.py`, `web/routers/assets.py`, `web/routers/profile.py`, `web/routers/friends.py` / `web/routers/raids.py`, `workers/boss/*`, `workers/friend_outreach_worker.py`.
- **Память и глобальные словари:** `core/cache_utils.py` (новый или единый `BoundedTTLCache` / `BoundedCache`), `core/state_hub.py`, `web/deps.py`, `workers/boss/summon.py`, `workers/boss/melee.py`, `web/routers/prisons.py`, `web/routers/profile.py`, `core/lifecycle_manager.py`, `core/admin_snapshot.py`.
- **CI/CD и S3-бэкапы:** `.github/workflows/deploy.yml`, `scripts/backup_pg_to_s3.py` (новый), `core/config.py`, `.env.example`, `RELEASE_NOTES.md` (метка `<!-- bump: minor -->` или `<!-- bump: patch -->` - сохранить `<!-- bump: patch -->`, если не ломаем API).

### Новые параметры конфигурации (`core/config.py`, `.env.example`)
- **БД и таймауты:**
  - `DB_POOL_SIZE: int = 8` (адекватный дефолт для 1-2 vCPU VPS, переопределяемый через `.env`)
  - `DB_MAX_OVERFLOW: int = 12`
  - `DB_STATEMENT_TIMEOUT_MS: int = 15000` (защита от зависших SQL-запросов)
  - `MAINTENANCE_DELETE_BATCH_SIZE: int = 1000`
- **S3-совместимые бэкапы (все опциональны, не блокируют старт бота, если бэкап не настроен):**
  - `S3_BACKUP_ENDPOINT_URL: str = ""` (например, `https://storage.yandexcloud.net` или `https://s3.timeweb.cloud`)
  - `S3_BACKUP_BUCKET: str = ""`
  - `S3_BACKUP_REGION: str = "ru-central1"`
  - `S3_BACKUP_ACCESS_KEY_ID: str = ""`
  - `S3_BACKUP_SECRET_ACCESS_KEY: str = ""`
  - `S3_BACKUP_PREFIX: str = "prisonbot/pg-backups"`
  - `S3_BACKUP_RETENTION_DAYS: int = 14`
  - `S3_BACKUP_ENCRYPT: bool = True` (опциональное шифрование архива перед отправкой через `SECRETS_ENCRYPTION_KEY`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Лечение `PlayerSnapshot` (JSON `null`), батчевый `maintenance.py` и тюнинг пула PostgreSQL
1. **Предотвращение мусорных JSON `null` и дедупликация в `PlayerSnapshot`:**
   - Проинспектировать все места записи в `PlayerSnapshot` (и смежные JSON-поля моделей): запретить сохранение `JSON 'null'` / пустых словарей там, где ожидается реальный объект или SQL `NULL` (использовать `none_as_null=True` на `JSON`/`JSONB`-колонках SQLAlchemy или нормализацию перед записью).
   - Убедиться, что при неизменном состоянии (или чаще заданного минимального интервала) не плодятся избыточные дубли снапшотов.
   - Добавить в `maintenance.py` (и в миграцию) безопасную очистку/нормализацию исторических строк с JSON `'null'` батчами.
2. **Батчевое удаление без долгих блокировок (`core/maintenance.py`):**
   - Перевести все операции очистки старых записей (`action_logs`, `player_snapshots`, `boss_friend_damage_logs`, старые уведомления и др.) на порционное удаление по `ctid` / `id` с `LIMIT :batch_size` (`MAINTENANCE_DELETE_BATCH_SIZE`, по умолчанию `1000`) и короткими `commit` + `await asyncio.sleep(0.05)` между батчами, чтобы не держать длинные блокировки и не забивать WAL/пул.
3. **Защита пула и индексы (`core/db/engine.py`, `core/models.py`):**
   - Проверить настройки `create_async_engine`: `pool_pre_ping=True`, `pool_recycle`, `pool_timeout`, передача `command_timeout` / `server_settings={"statement_timeout": ...}` для `asyncpg` (с аккуратной совместимостью для тестов).
   - Проверить и добавить недостающие составные индексы для горячих запросов (например, `(account_id, created_at)` в `action_logs`, `player_snapshots`, `boss_friend_damage_logs`, уведомлениях) с `if_not_exists=True`.

### 3.2. Внедрение `Alembic` с бесшовным переходом для существующего продакшена
1. **Инициализация async-конфигурации `Alembic` (`alembic.ini`, `alembic/env.py`, `requirements.txt`):**
   - Добавить `alembic` в `requirements.txt`.
   - Настроить `alembic/env.py` на чтение `DATABASE_URL` из `core.config.settings` и `target_metadata = Base.metadata` с поддержкой `asyncpg` (`async_engine_from_config`).
2. **Baseline + безопасная миграция индексов и JSON `null` (`alembic/versions/`):**
   - Создать базовую ревизию `0001_baseline_schema`, которая идемпотентно фиксирует текущую схему (если таблицы уже существуют на проде - не падает, а корректно фиксирует состояние), и ревизию `0002_sprint4_indexes_and_snapshot_cleanup` с добавлением недостающих индексов (`CREATE INDEX IF NOT EXISTS ...`) и безопасной нормализацией JSON `'null'` -> SQL `NULL`.
   - Добавить вспомогательный CLI/флаг (например, в `scripts/run_migrations.py` или прямо в `alembic/env.py` / `deploy.yml`), который на уже существующей БД без таблицы `alembic_version` корректно определяет наличие таблицы `accounts`, выполняет `alembic stamp 0001_baseline_schema`, а затем `alembic upgrade head`. На чистой БД выполняется полный `alembic upgrade head`.
   - Сохранить `init_db()` рабочим для тестовых схем `pytest`, устранив дублирование ручных `ALTER TABLE` там, где они перенесены в миграции.

### 3.3. Устранение `O(N^2)`, `N+1` и синхронных блокировок `event loop`
1. **Аудит и вынос блокирующего файлового I/O в `asyncio.to_thread`:**
   - Проверить горячие `async def` функции в `core/asset_cache.py`, `core/catalog_sync.py`, `core/admin_snapshot.py`, `web/routers/assets.py`, `telegram/session_manager.py` и воркерах.
   - Вынести чтение/запись файлов на диск (`Path.read_bytes`, `write_bytes`, `read_text`, `write_text`, `json.dump`/`load` больших файлов вроде `tattoo_clothing_cache.json`, `os.scandir`/`rglob`, gzip/сжатие) в `await asyncio.to_thread(...)` (с атомарной записью через временный файл + `os.replace` для JSON-кэшей, чтобы не бить файлы при рестарте).
2. **Снятие `O(N^2)` и `N+1` запросов:**
   - Провести аудит циклов в аудите друзей (`web/routers/friends.py`, `workers/friend_outreach_worker.py`, `core/db/social_repo.py`), каталогах (`core/catalog_sync.py`), боссах (`workers/boss/*`) и агрегации состояния (`web/routers/profile.py`, `web/routers/system.py`).
   - Заменить вложенные линейные поиски (`for x in list_a: ... any(y for y in list_b ...)` / `item in big_list`) на индексацию через `dict`/`set` (`O(1)` lookup).
   - Заменить `N+1` SQL-запросы внутри циклов по аккаунтам/друзьям на батчевые запросы (`IN (...)` / `GROUP BY`).

### 3.4. Ограничение памяти и аудит глобальных словарей (контроль RSS)
1. **Единая утилита `BoundedTTLCache` (`core/cache_utils.py`):**
   - Реализовать легкий потокобезопасный (в рамках asyncio) `BoundedTTLCache(maxsize, ttl_sec)` на `OrderedDict` с вытеснением по LRU при превышении `maxsize`, ленивой и периодической очисткой просроченных записей (`prune()`), а также методом `clear_account(account_id)` / `evict_prefix(...)`.
2. **Перевод глобальных/модульных словарей на `BoundedTTLCache` и очистка при удалении аккаунта:**
   - Провести инвентаризацию модульных словарей по проекту (включая `_TEMP_BUY_COOLDOWN` в `workers/boss/summon.py`, кэши кулдаунов в `workers/boss/melee.py`, `web/routers/prisons.py`, `web/routers/profile.py`, `_SingleFlightCache` в `web/deps.py`, кэши в `core/state_hub.py`, `core/asset_cache.py`, `telegram/webview.py`, `web/auth.py`).
   - Перевести неограниченные словари на `BoundedTTLCache` (или ограничить `maxsize` + `TTL`), и при остановке/удалении аккаунта в `core/lifecycle_manager.py` вызывать централизованную очистку per-account записей из кэшей и `StateHub`.
3. **Телеметрия памяти в диагностическом слепке (`core/admin_snapshot.py`):**
   - Добавить в админский слепок компактный блок `memory_diagnostics`: текущий RSS процесса (через `resource.getrusage` / `/proc/self/status` на Linux), количество активных рантаймов, размеры ключевых кэшей/словарей (счетчики записей) и статистику пула соединений SQLAlchemy (`pool.size()`, `checkedin()`, `checkedout()`, `overflow()`).

### 3.5. Деплой по точному `GITHUB_SHA` с автооткатом (`.github/workflows/deploy.yml`)
1. **Детерминированный деплой по `SHA`:**
   - Перед обновлением сохранять `PREV_SHA=$(git rev-parse HEAD)`.
   - Вместо `git pull origin main` выполнять:
     ```bash
     git fetch origin "$TARGET_SHA" --depth=50 || git fetch origin
     git reset --hard "$TARGET_SHA"
     ```
     где `TARGET_SHA="${{ github.sha }}"`.
   - Устанавливать зависимости (`pip install -r requirements.txt` при изменении `requirements.txt` или быстро с кэшем), затем запускать безопасную миграцию БД (`python scripts/run_migrations.py`) **до** перезапуска `prisonbot.service`.
2. **Post-deploy healthcheck и автоматический откат:**
   - После `systemctl restart prisonbot.service` в цикле (до 30 секунд) проверять `systemctl is-active --quiet prisonbot.service` и HTTP-ответ локального health-эндпоинта (например, `curl -fsS http://127.0.0.1:8000/health` или актуальный путь healthcheck в `web/app.py`).
   - Если сервис не поднялся или healthcheck не прошел: вывести последние 60 строк `journalctl -u prisonbot.service`, автоматически откатить код на `PREV_SHA`, перезапустить сервис и завершить workflow с ошибкой (`exit 1`).

### 3.6. Off-site бэкапы PostgreSQL 18 в S3-совместимое хранилище (`scripts/backup_pg_to_s3.py`)
1. **Скрипт резервного копирования (`scripts/backup_pg_to_s3.py`):**
   - Использует `pg_dump` (формат `--format=custom` или сжатый `.sql.gz`, читает параметры подключения из `DATABASE_URL` без утечки пароля в `ps` - передача пароля строго через `PGPASSWORD` в `env`).
   - Если `S3_BACKUP_ENCRYPT=True`, шифрует итоговый файл бэкапа потоково или через `core/crypto.py` (Fernet/AES-GCM на базе `SECRETS_ENCRYPTION_KEY`) с понятным расширением `.enc` и поддержкой расшифровки в режиме `--decrypt`.
   - Загружает артефакт в S3-совместимое хранилище (использовать `boto3` с `endpoint_url=S3_BACKUP_ENDPOINT_URL`, добавить `boto3` в `requirements.txt` либо оформить как легкий клиент; обеспечить корректную работу с любым S3-провайдером: Yandex Object Storage, Selectel, Timeweb, Cloudflare R2, MinIO).
   - Поддерживает ротацию старых бэкапов по `S3_BACKUP_RETENTION_DAYS` (удаление объектов старше `N` дней в префиксе `S3_BACKUP_PREFIX`, но с защитой "всегда оставлять минимум 3 последних бэкапа", чтобы сбой новых бэкапов не стер старые).
   - Поддерживает флаги `--dry-run`, `--local-only` (сохранить и проверить дамп локально без S3), `--verify-restore` (развернуть дамп во временную тестовую схему/БД для проверки валидности дампа и удалить ее) и `--list`.
   - Убедиться, что пароли БД и S3-ключи никогда не попадают в stdout/логи.

---

## 4. ТЕСТИРОВАНИЕ

Создать регрессионный файл `tests/test_sprint4_db_memory_alembic_and_ops.py`, покрывающий все ключевые изменения спринта:

1. **Тест `PlayerSnapshot` и батчевого `maintenance.py` (на PostgreSQL):**
   - Проверка, что запись `PlayerSnapshot` с `None` не сохраняет строковый JSON `'null'`, а сохраняет SQL `NULL` (или валидный объект).
   - Вставка > 2500 устаревших записей (или настройка `batch_size=50` на 130 записях) -> батчевая очистка `maintenance.py` удаляет ровно устаревшие записи за несколько батчей, не трогая свежие.
2. **Тест `Alembic` и `scripts/run_migrations.py` (на изолированной тестовой схеме/БД):**
   - Проверка прогона миграций на чистой тестовой схеме (`upgrade head`) и сценария существующей БД без `alembic_version` (автоматический `stamp` базовой ревизии + `upgrade head` без ошибок на существующих таблицах и индексах).
3. **Тест `BoundedTTLCache` и очистки памяти:**
   - Проверка `maxsize` (LRU-вытеснение), истечения `TTL`, метода `prune()` и `clear_account(account_id)`.
   - Проверка, что ключевые кэши (`_SingleFlightCache`, `StateHub`, кулдауны покупок/мастеров/бизнесов) не растут бесконечно при добавлении тысяч ключей и корректно чистятся при остановке/удалении аккаунта.
   - Проверка наличия и структуры блока `memory_diagnostics` в `core/admin_snapshot.py`.
4. **Тест неблокирующего I/O и отсутствия `O(N^2)`:**
   - Проверка, что тяжелые файловые операции в `asset_cache.py` / `catalog_sync.py` выполняются через `asyncio.to_thread` (атомарная запись JSON-кэша без порчи файла) и не блокируют параллельную asyncio-задачу.
   - Юнит-тест производительности на большом объеме (например, 2000 друзей/записей) для оптимизированных функций аудита/сопоставления (выполняется за миллисекунды).
5. **Тест `scripts/backup_pg_to_s3.py` (полностью офлайн, с моком S3 и `pg_dump`):**
   - Проверка формирования команды `pg_dump` без пароля в аргументах CLI (`PGPASSWORD` только в `env`).
   - Проверка цикла шифрования и обратной расшифровки бэкапа (байт-в-байт совпадение).
   - Проверка политики ротации `retention_days` с защитой "минимум 3 последних бэкапа никогда не удаляются".
6. **Тест контракта `.github/workflows/deploy.yml`:**
   - Парсинг YAML `.github/workflows/deploy.yml`: проверка использования `github.sha` (отсутствие слепого `git pull`), наличия шага миграций, healthcheck и блока отката на `PREV_SHA`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] Проинспектировать `core/models.py`, `core/db/engine.py`, `core/maintenance.py`, `core/admin_snapshot.py`, `core/state_hub.py`, `web/deps.py`, `core/asset_cache.py`, `core/catalog_sync.py` и `.github/workflows/deploy.yml`.
- [ ] Исправить запись JSON `null` в `PlayerSnapshot`, перевести очистку в `core/maintenance.py` на батчевое удаление с `MAINTENANCE_DELETE_BATCH_SIZE`, добавить составные индексы и `statement_timeout` в `core/db/engine.py`.
- [ ] Настроить `Alembic` (`alembic.ini`, `alembic/env.py`, `0001_baseline_schema`, `0002_sprint4_indexes_and_snapshot_cleanup`, `scripts/run_migrations.py`) с идемпотентным переходом для существующей БД.
- [ ] Вынести синхронный файловый I/O в горячих async-путях в `asyncio.to_thread` с атомарной записью кэшей; устранить `O(N^2)` и `N+1` в горячих циклах.
- [ ] Реализовать `core/cache_utils.py` (`BoundedTTLCache`), перевести неограниченные глобальные словари на ограниченные кэши с очисткой по `account_id` в `lifecycle_manager.py`, добавить `memory_diagnostics` в `core/admin_snapshot.py`.
- [ ] Обновить `.github/workflows/deploy.yml` (деплой по `github.sha`, авто-миграции, healthcheck и автооткат на `PREV_SHA`).
- [ ] Создать `scripts/backup_pg_to_s3.py` с шифрованием, S3-загрузкой, ротацией (минимум 3 копии) и режимами `--dry-run` / `--local-only` / `--verify-restore`, обновить `core/config.py`, `.env.example`, `requirements.txt`.
- [ ] Написать `tests/test_sprint4_db_memory_alembic_and_ops.py` и обновить `RELEASE_NOTES.md` с меткой `<!-- bump: patch -->` (нейтральный стиль без эмодзи).
- [ ] Прогнать проверку синтаксиса, целевые тесты Спринта 4 и полный прогон `pytest`, очистить `.pytest_cache` / `__pycache__`, проверить `git status -s` (без грязных файлов в `storage/`).

### Команды проверки
```bash
python -B -m compileall -q main.py bot client core telegram web workers scripts alembic
python -m pytest -q tests/test_sprint4_db_memory_alembic_and_ops.py tests/test_db_pool_and_background_fixes.py tests/test_db_pool_resilience.py tests/test_sprint1_isolation_and_test_safety.py tests/test_sprint2_money_lifecycle_and_prod_fixes.py tests/test_sprint3_security_telethon_and_slots.py
python -m pytest -q tests/
git status -s
```