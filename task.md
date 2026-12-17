# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСКОРЕНИЕ ЛОКАЛЬНЫХ ТЕСТОВ И CI PIPELINE (PYTEST-XDIST, БЫСТРАЯ ИЗОЛЯЦИЯ PG18, SMART CI)

Ты выступаешь в роли Senior Python / Pytest / PostgreSQL / DevOps Performance Engineer. Твоя задача - кратно ускорить локальный прогон тестового сьюта (с `~12` минут до `~1.5-2.5` минут) и CI в GitHub Actions (до `~30-40` секунд для фронтовых/админских правок и `~1.5-2` минут для полного бэкенд-прогона), сохранив **100% тестового покрытия, полную изоляцию между тестами и 0 ослабленных или пропущенных проверок**.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Базовая точка (по результатам read-only аудита):**
  - Полный локальный прогон: `913 passed, 4 warnings` за `718.61s` (`11м 58с`).
  - Главные узкие места:
    1. `create_test_pg_engine()` и `init_db()` вызываются `266-275` раз на `NullPool`, каждый раз создавая/удаляя схему и прогоняя `create_all` + 8 миграций (`~38-55%` всего времени).
    2. Отсутствует параллельный запуск (`pytest-xdist`), а в `tests/_db_helpers.py:92-102` есть `pg_terminate_backend` по `current_database()`, который мешает параллельной работе воркеров в общей БД.
    3. `.github/workflows/deploy.yml` гоняет полный `pytest` на любой коммит (даже при правке 5 строк CSS в `web/static/`) и использует `postgres:18` с дефолтным `fsync=on` на диск раннера.
    4. Два теста `PrisonWorker` (`test_prison_worker_night_mode` - `32.45s` и `test_prison_tg_notification_only_on_full_circle` - `13.22s`) сжигают `~45s` на реальных `asyncio.sleep`.
- **Цель:**
  1. Внедрить параллельный запуск через `pytest-xdist` (`-n auto`) с полной изоляцией тестовых БД PostgreSQL по `PYTEST_XDIST_WORKER` (`prisonbot_test_gw0`, `gw1`, ...).
  2. Ускорить жизненный цикл тестовой БД: однократная инициализация схемы на воркер (`init_db`) + мгновенный `TRUNCATE ... RESTART IDENTITY CASCADE` между тестами + пул соединений внутри теста вместо `NullPool` (при полном сохранении режима `isolated_schema=True` для DDL/миграционных тестов и без ошибок `attached to a different loop`).
  3. Убрать лишние реальные ожидания в 2 самых медленных тестах `PrisonWorker` через `monkeypatch` без изменения проверяемой бизнес-логики и `assert`.
  4. Разделить `.github/workflows/deploy.yml` через `dorny/paths-filter@v3` на **Fast Frontend/Docs Path** (`~30-40s`) и **Full Backend Path** (`pytest -n auto` на ускоренном `postgres:18` с `tmpfs` и `synchronous_commit=off`).
- **Жесткие ограничения:**
  - **100% сохранение покрытия:** количество пройденных тестов в полном прогоне должно остаться `>= 913 passed, 0 failed, 0 skipped`. Запрещено удалять, пропускать (`skip`/`xfail`) или ослаблять существующие тесты.
  - **Нулевой риск для продакшена:** изменения в `core/db/engine.py` (если потребуются для fast-path уже инициализированной тестовой схемы) не должны влиять на продакшен-работу `init_db()` ни при каких условиях.
  - Не трогать `web/static/app.js` (бюджет `< 1200` строк) и каталог `storage/`.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) строго запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `requirements.txt` (добавить `pytest-xdist`)
  - `tests/_db_helpers.py` (изоляция БД по `PYTEST_XDIST_WORKER`, гибридный режим: fast worker-scoped schema + `TRUNCATE ... RESTART IDENTITY CASCADE` по умолчанию и `isolated_schema=True` для DDL-тестов)
  - `core/db/engine.py` (минимальный безопасный fast-path в `init_db` при наличии явного тестового маркера на `engine`, только для повторных вызовов в уже прогретой тестовой схеме)
  - `tests/conftest.py` (корректная инициализация/очистка worker-БД на старте/финише сессии)
  - DDL/миграционные тесты, которым нужна чистая отдельная схема (`tests/test_sprint1_isolation_and_test_safety.py`, `tests/test_phase3b_postgres.py`, `tests/test_phase2a_db_and_registry.py` и любые другие тесты, проверяющие `CREATE/DROP SCHEMA` или миграции - передать `isolated_schema=True`)
  - `tests/test_prison_worker.py` и `tests/test_post_launch_fixes.py` (ускорение `test_prison_worker_night_mode` и `test_prison_tg_notification_only_on_full_circle` через `monkeypatch` пауз)
  - `.github/workflows/deploy.yml` (ускорение `services.postgres` + `dorny/paths-filter@v3` + `pytest -n auto`)
  - `tests/test_ci_workflow.py` (синхронизация проверок контракта `deploy.yml` для обоих контуров)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Изоляция PostgreSQL по воркерам `pytest-xdist` (`tests/_db_helpers.py`)

1. **Per-worker имя БД:**
   - В `get_test_db_url()` проверять переменную окружения `worker = os.environ.get("PYTEST_XDIST_WORKER", "").strip()`.
   - Если `worker` задан (например `gw0`, `gw1`), формировать имя тестовой БД как `{base_db}_{worker}` (например `prisonbot_test_gw0`).
   - При первом обращении в процессе воркера автоматически гарантировать существование этой БД (подключаясь к maintenance БД `postgres`, проверяя `pg_database` и выполняя `CREATE DATABASE "prisonbot_test_gw0"` с перехватом гонки `DuplicateDatabaseError`).
   - Проверить все guard-проверки безопасности в `_db_helpers.py` (имя БД по-прежнему содержит `test`, продакшен-БД заблокирована на 100%).
2. **Безопасность `pg_terminate_backend`:**
   - Так как у каждого воркера теперь своя выделенная БД `prisonbot_test_gwN`, `pg_terminate_backend` в `_drop_schema_with_retry` с фильтром `datname = current_database()` никогда не сможет затронуть соседний воркер.

### 3.2. Быстрая тестовая схема + `TRUNCATE` без cross-loop багов (`tests/_db_helpers.py`, `core/db/engine.py`)

1. **Как избежать `RuntimeError: Task got Future attached to a different loop`:**
   - В `pytest-asyncio` каждый тест запускается в новом `event loop`, поэтому переиспользовать один и тот же живой пул `AsyncEngine` между разными `event loop` **нельзя**.
   - Вместо этого переиспользуется **предварительно инициализированная схема PostgreSQL** внутри БД воркера (например `"s_worker"`):
     - При первом вызове `create_test_pg_engine(isolated_schema=False)` в данном воркере: создается схема `"s_worker"`, выполняется полный `init_db(eng)`, список таблиц схемы кэшируется в процессе воркера (`_WORKER_TABLES_CACHE`), а флаг `_WORKER_SCHEMA_READY = True` фиксирует, что DDL и 8 миграций уже применены.
     - При каждом последующем вызове `create_test_pg_engine(isolated_schema=False)` в этом воркере:
       - создается легкий `AsyncEngine` для текущего `event loop` с небольшим пулом (`pool_size=2, max_overflow=4` вместо `NullPool`, чтобы запросы внутри теста не открывали новый TCP+asyncpg коннект на каждый `SELECT`/`INSERT`);
       - выполняется **один** быстрый запрос `TRUNCATE TABLE "s_worker"."t1", "s_worker"."t2", ... RESTART IDENTITY CASCADE` (если таблицы уже созданы), что занимает `~5-15 мс` вместо `~1.0-1.5 с` на `CREATE SCHEMA + create_all + 8 миграций + DROP SCHEMA`;
       - на объекте `engine` выставляется служебный атрибут `_prisonbot_test_schema_ready = True`.
     - В `core/db/engine.py::init_db(engine)`: если `getattr(engine, "_prisonbot_test_schema_ready", False)` истинно (что возможно исключительно для тестового `engine` из `_db_helpers.py`), немедленно возвращать управление без повторного прогона `create_all` и 8 миграций.
     - В `dispose_test_pg_engine(engine)`: всегда вызывать `await engine.dispose()` (гарантированно закрывая пул текущего `event loop`), а `DROP SCHEMA CASCADE` выполнять **только** если `isolated_schema=True`.
2. **Сохранение честных DDL/миграционных тестов:**
   - В тестах, которые явно проверяют создание/удаление схем, `cleanup_stale_test_schemas`, `BigInt`/FK миграции или DDL (`tests/test_sprint1_isolation_and_test_safety.py`, `tests/test_phase3b_postgres.py`, `tests/test_phase2a_db_and_registry.py` и других при необходимости), явно использовать `create_test_pg_engine(isolated_schema=True)` - для них поведение остается прежним (отдельная временная схема `"t_<hex10>"` + полный `init_db` + `DROP SCHEMA CASCADE`).
3. **Устойчивость к нестандартным таблицам:**
   - Список таблиц для `TRUNCATE` получать динамически из `pg_tables WHERE schemaname = 's_worker'` (один раз после `init_db`), чтобы гарантированно очищать абсолютно все таблицы схемы, включая вспомогательные.

### 3.3. Точечное ускорение 2 медленных тестов с реальными `sleep`

1. В `tests/test_prison_worker.py::test_prison_worker_night_mode` (`32.45s`) и `tests/test_post_launch_fixes.py::test_prison_tg_notification_only_on_full_circle` (`13.22s`):
   - Найти реальные `asyncio.sleep` / задержки внутри тестируемого цикла `PrisonWorker` и подменить их через `monkeypatch` (например, на мгновенный `async def _fast_sleep(_): pass` или минимальный `0.0`), **не удаляя и не упрощая ни одного `assert`**.
   - Убедиться, что оба теста проходят стабильно за `< 1.5s` каждый.

### 3.4. Оптимизация `.github/workflows/deploy.yml` и синхронизация `tests/test_ci_workflow.py`

1. **Ускорение `services.postgres` в CI:**
   - В `services.postgres.options` добавить `--tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,size=512m` (хранение данных тестового PG18 в RAM раннера, без дискового `fsync`).
   - Перед запуском тестов выполнить разовый тюнинг тестового контейнера через `psql`: `ALTER SYSTEM SET synchronous_commit = off; ALTER SYSTEM SET fsync = off; ALTER SYSTEM SET full_page_writes = off; ALTER SYSTEM SET max_connections = 200; SELECT pg_reload_conf();` (или `max_connections` через reload/допустимые runtime-параметры без падения, если параметр требует рестарта - проверить на шаге настройки, для `synchronous_commit = off` рестарт не нужен).
2. **Разделение CI на 2 контура через `dorny/paths-filter@v3`:**
   - Вынести легкую джобу `changes` (или шаг внутри `test`) с `dorny/paths-filter@v3`:
     - фильтр `backend`: `core/**`, `client/**`, `workers/**`, `web/*.py`, `web/routers/**`, `bot/**`, `telegram/**`, `alembic/**`, `main.py`, `requirements.txt`, `pytest.ini`, `.github/workflows/deploy.yml`, `scripts/**`, `tests/**` (кроме чисто фронтовых тестов, либо включить `tests/**` в `backend`, кроме явного списка фронтовых тест-файлов, чтобы ни одна правка бэкенд-теста не прошла мимо полного прогона).
     - фильтр `frontend_only` (когда `backend == false`): изменения только в `web/static/**`, `RELEASE_NOTES.md`, `tests/test_phase2d_frontend_modules.py`, `tests/test_admin_observability.py`, `tests/test_admin_panel.py`, `tests/test_versioning.py`, `tests/test_version_reload_flow.py`, `tests/test_sprint2_2_proxy_pool.py`.
   - При `workflow_dispatch` (ручной запуск) или `backend == true` запускать **Full Backend Path**: `node --check` + `python -m pytest -n auto -q tests/`.
   - При `backend == false` (чисто фронтовые правки, стили админки, `RELEASE_NOTES.md`) запускать **Fast Frontend Path**: `node --check` + профильный `pytest` по фронту, админке, релиз-ноутсам, версионированию и `test_ci_workflow.py` (~30-40 с), после чего штатно выполняется `deploy` job.
   - Убедиться, что при пуше, который не затронул ни один из путей (например `docs/**`), сохраняется текущая логика `paths-ignore`.
3. **Синхронизация `tests/test_ci_workflow.py`:**
   - Обновить проверки в `tests/test_ci_workflow.py`, чтобы они валидировали новый `deploy.yml` (наличие `paths-filter`, Fast Frontend Path, Full Backend Path с `pytest -n auto`, `tmpfs` для тестового Postgres и обязательную зависимость `deploy` от `test`).

---

## 4. ТЕСТИРОВАНИЕ

Обязательные критерии приемки:
1. **Полный параллельный прогон:** `python -m pytest -n auto -q tests/` проходит со статусом **`>= 913 passed, 0 failed, 0 skipped`**.
2. **Проверка стабильности (отсутствие флаков от `TRUNCATE` и `xdist`):** выполнить повторный прогон `python -m pytest -n auto -q tests/` (или отдельный прогон критических модулей БД/изоляции) и зафиксировать точное время до (`718.61s`) и после.
3. **Проверка однопоточного режима:** убедиться, что обычный запуск без `-n` (`python -m pytest tests/test_sprint1_isolation_and_test_safety.py tests/test_phase3b_postgres.py tests/test_ci_workflow.py -v`) тоже работает идеально.
4. **Проверка валидности YAML и JS:** `node --check` и `tests/test_ci_workflow.py` + `tests/test_admin_observability.py` + `tests/test_versioning.py`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Добавить `pytest-xdist` в `requirements.txt` и установить его в локальный venv (если еще не установлен).
- [ ] Реализовать per-worker БД (`PYTEST_XDIST_WORKER`) и быструю worker-схему с `TRUNCATE ... RESTART IDENTITY CASCADE` + `isolated_schema=True` в `tests/_db_helpers.py` (и минимальный безопасный fast-path в `core/db/engine.py::init_db`).
- [ ] Проставить `isolated_schema=True` в DDL/миграционных тестах (`test_sprint1_isolation_and_test_safety.py`, `test_phase3b_postgres.py`, `test_phase2a_db_and_registry.py` и иных при необходимости).
- [ ] Ускорить `test_prison_worker_night_mode` и `test_prison_tg_notification_only_on_full_circle` через `monkeypatch` пауз без ослабления проверок.
- [ ] Обновить `.github/workflows/deploy.yml` (разделение Fast Frontend Path / Full Backend Path через `dorny/paths-filter@v3`, `pytest -n auto`, `tmpfs` + `synchronous_commit=off` для `services.postgres`) и синхронизировать `tests/test_ci_workflow.py`.
- [ ] Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, без запрещенных слов).
- [ ] Запустить контрольные и полные прогоны с замером времени:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_ci_workflow.py tests/test_sprint1_isolation_and_test_safety.py tests/test_phase3b_postgres.py tests/test_prison_worker.py tests/test_post_launch_fixes.py tests/test_admin_observability.py tests/test_versioning.py -v
python -m pytest -n auto -q tests/
```

- [ ] Запустить второй контрольный прогон `python -m pytest -n auto -q tests/` для подтверждения отсутствия флаков при переиспользовании worker-БД.
- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`storage/` и `web/static/app.js` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md` с точным сравнением времени прогона ДО (`718.61s`) и ПОСЛЕ.