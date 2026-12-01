# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 2А - ДЕКОМПОЗИЦИЯ `core/database.py` НА ДОМЕННЫЕ МОДУЛИ `core/db/` И ВНЕДРЕНИЕ МУЛЬТИАККАУНТНОГО РЕЕСТРА `AccountRuntimeRegistry`

Ты выступаешь в роли Senior Principal Backend архитектора (Python / AsyncIO / SQLAlchemy / FastAPI / Pytest).

Это первый этап **Фазы 2** (архитектурная нормализация и подготовка к многопользовательскому режиму на 100-1000 аккаунтов). Необходимо разбить монолитный файл `core/database.py` (2238 строк, 52 функции) на чистые тематические модули внутри пакета `core/db/` и ввести многопользовательский реестр рантаймов `core/runtime_registry.py` (`AccountRuntime` + `AccountRuntimeRegistry`), сохранив **100% обратной совместимости** со всеми существующими импортами, `bot_context`, игровыми таймерами и всеми `442` автотестами.

**Жесткие ограничения и правила безопасности:**
- **Строго структурный рефакторинг (Zero Behavior Change):** НЕ изменять бизнес-логику SQL-запросов, схемы таблиц, миграции, игровые таймеры воркеров, API-контракты и существующие значения по умолчанию.
- **100% обратная совместимость импортов:** все существующие импорты вида `from core.database import ...` (включая используемые в тестах внутренние функции `_measure_sqlite_files_mb`, `_migrate_tracked_candidates`, `_last_known_resources`, `_engine`, `_session_factory`) и `from bot.handlers import bot_context, BotContext` обязаны продолжать работать без единой правки в существующих модулях и тестах.
- **НЕ изменять** файлы фронтенда (`web/static/*`), **НЕ поднимать** `ASSET_VERSION` и `sw.js`, **НЕ трогать** `version.json` вручную и изолированную админ-панель `/admin`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели и внутренних архитектурных терминов.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Декомпозиция `core/database.py` в пакет `core/db/`:**
   - Разделить 2238 строк `core/database.py` на 7 логических модулей по зонам ответственности:
     - `core/db/engine.py` - подключение БД, `normalize_db_url`, PRAGMA SQLite, `get_engine`, `get_session_factory`, `get_session`, `init_db`;
     - `core/db/migrations.py` - все идемпотентные миграции таблиц (`_migrate_bot_configs`, `normalize_energy_target_flags`, `_migrate_notifications`, `_migrate_tracked_candidates`, `_migrate_sent_friend_requests`, `_migrate_boss_presets`);
     - `core/db/config_repo.py` - `get_or_create_config`, `normalize_boss_mode`, `normalize_boss_targets`, `is_worker_active`, `is_module_admin_enabled`, `is_night_mode_active`, `log_admin_action`;
     - `core/db/snapshots_repo.py` - `save_player_snapshot`, суточные базовые линии и дельты ресурсов (`get_daily_resource_baseline`, `ensure_daily_resource_baseline`, `compute_daily_resource_deltas`), валидация и очистка уведомлений (`validate_notification_payload`, `prune_old_notifications`);
     - `core/db/maintenance.py` - измерение и сжатие SQLite (`_measure_sqlite_files_mb`, `compact_database`, `prune_old_records`);
     - `core/db/games_repo.py` - месячные делюги (`upsert_monthly_tasks`, `get_monthly_tasks`) и предохранители мини-игр (`get_katala_guard_state`, `mark_katala_free_played_today`, `trip_katala_rubles_guard`, `reset_katala_rubles_guard`, `get_game_guard_state`, `trip_game_guard`, `reset_game_guard`);
     - `core/db/social_repo.py` - рассылка заявок в друзья, аналитика источников корешей и трекинг кандидатов (`normalize_outreach_source`, `normalize_outreach_criteria`, `count_outreach_sent_last_24h`, `get_outreach_excluded_ids`, `record_outreach_history`, `record_incoming_friend_request`, `mark_friends_removed_in_outreach`, `reconcile_friend_requests_with_friends`, `get_friends_source_analytics`, `upsert_tracked_candidate`, `get_candidates_needing_profile_enrichment`, `get_obshak_coverage_stats`).
   - Превратить `core/database.py` в компактный фасад (< 150 строк), реэкспортирующий все публичные и используемые приватные символы из `core/db/*` с корректным `__all__`.
   - Убедиться, что все внутренние кэши (например `_last_known_resources`) строго индексируются по `account_id` и не смешивают данные разных пользователей.

2. **Внедрение многопользовательского реестра `AccountRuntimeRegistry` (`core/runtime_registry.py`):**
   - Создать класс `AccountRuntime`, инкапсулирующий все зависимости одного игрового аккаунта (`account_id`, `db_engine`, `auth_provider`, `http_client`, `notifier`, `scheduler`, `scheduler_controller`, `state_hub`, API-клиенты `player_api`, `boss_api`, `prison_api`, `social_api`, `poker_api`, `fartovy_api`, `wheel_api`, `zaruby_api`, все 9 воркеров, `module_registry`, `server_health`, методы `is_paused()`, `pause()`, `resume()`, `aclose()`).
   - Создать потокобезопасный `AccountRuntimeRegistry` с глобальным экземпляром `runtime_registry` и методами `register()`, `get()`, `get_or_create()`, `unregister()`, `list_account_ids()`, `all_runtimes()`, `set_default_account_id()`, `reset()`.
   - Связать существующий `BotContext` / `bot_context` (`bot/handlers.py`) с `AccountRuntime` и `runtime_registry`:
     - `BotContext` наследуется от `AccountRuntime` (сохраняя `account_id: int = 1` и все прежние свойства `player_api`, `boss_api`, `prison_api`, `social_api` с fallback на воркеров);
     - `bot_context` регистрируется в `runtime_registry` как рантайм для `account_id = 1` (тот же самый объект в памяти!), поэтому любая запись `bot_context.boss_api = ...` в `main.py`, `web/app.py` или тестах мгновенно видна через `runtime_registry.get(1)` и наоборот.
   - Зарегистрировать активный аккаунт в `runtime_registry` при запуске в `main.py` и `web/app.py` (и корректно вызывать очистку/закрытие при остановке).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `core/db/__init__.py` - агрегирующий экспорт всех символов пакета `core/db/`.
- `core/db/engine.py` - фабрика движка/сессий SQLAlchemy, PRAGMA SQLite и `init_db()`.
- `core/db/migrations.py` - миграции существующих SQLite-таблиц и нормализация флагов.
- `core/db/config_repo.py` - операции над `BotConfig`, режимы/очереди боссов, статус воркеров, ночной режим и `log_admin_action()`.
- `core/db/snapshots_repo.py` - снимки игрока, суточные дельты ресурсов, валидация и чистка уведомлений.
- `core/db/maintenance.py` - измерение размера SQLite, `compact_database()`, `prune_old_records()`.
- `core/db/games_repo.py` - месячные задания и предохранители Каталы/мини-игр.
- `core/db/social_repo.py` - история исходящих/входящих заявок в друзья, аналитика источников и кэш кандидатов общака.
- `core/runtime_registry.py` - `AccountRuntime`, `AccountRuntimeRegistry`, `runtime_registry`, хелпер `get_account_runtime(account_id: int = 1)`.
- `tests/test_phase2a_db_and_registry.py` - тесты на декомпозицию `core/db/`, обратную совместимость `core/database.py` и многопользовательскую изоляцию `AccountRuntimeRegistry`.

### Изменяемые файлы
- `core/database.py` - компактный фасад реэкспорта поверх `core/db/`.
- `bot/handlers.py` - перевод `BotContext` на наследование от `AccountRuntime` и регистрация `bot_context` в `runtime_registry`.
- `main.py` - регистрация рантайма аккаунта в `runtime_registry` при старте и аккуратный `aclose()` при остановке.
- `web/app.py` - регистрация standalone-рантайма в `runtime_registry` при запуске дашборда.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Архитектура пакета `core/db/` и синхронизация фасада `core/database.py`
1. **Защита от циклических импортов:**
   - Граф зависимостей внутри `core/db/` строго ациклический:
     - `engine.py` -> импортирует `migrations.py` (внутри `init_db` или на верхнем уровне) и `core.models`, `core.config`;
     - `migrations.py` -> импортирует только стандартную библиотеку и `sqlalchemy`;
     - `config_repo.py`, `snapshots_repo.py`, `maintenance.py`, `games_repo.py`, `social_repo.py` -> импортируют `get_session`, `get_engine` из `core.db.engine` и модели из `core.models`.
2. **Точное сохранение всех констант, типов и сигнатур:**
   - Проверить через `ast` или интроспекцию перед переносом полный список всех 52 функций и всех констант из текущего `core/database.py` (`PROJECT_ROOT`, `_engine`, `_session_factory`, `_VALID_BOSS_MODES`, `_BOSS_MODE_ALIASES`, `TRACKED_SNAPSHOT_FIELDS`, `_DAILY_RESOURCE_KEYS`, `_REQUIRED_DAILY_RESOURCE_KEYS`, `_OPTIONAL_DAILY_EXTRA_KEYS`, `_last_known_resources`, `DEFAULT_OUTREACH_SOURCES`, `OUTREACH_SOURCE_LABELS`, `_OUTREACH_SOURCE_ALIAS_MAP`, `_DROP_NOTIFICATION_CATEGORIES`).
   - Убедиться, что если какой-либо тест делает `monkeypatch.setattr(core.database, ...)` или сбрасывает `_engine`/`_session_factory` или читает `_last_known_resources`:
     - `_last_known_resources` - один и тот же разделяемый `dict` объект в `core.db.snapshots_repo` и `core.database`;
     - в `core/db/engine.py` предусмотреть чистую работу `get_engine()` и `get_session_factory()`, а в `core/database.py` реэкспортировать все символы (и для изменяемых `_engine`/`_session_factory` при необходимости добавить `reset_engine_cache()` в `core/db/engine.py`).
3. **Учет `PROJECT_ROOT` при переносе в подпапку `core/db/`:**
   - Внимание! В `core/database.py` путь `PROJECT_ROOT` вычислялся как `Path(__file__).resolve().parent.parent`.
   - При переносе в `core/db/engine.py` глубина файла увеличится на 1 уровень, поэтому в `core/db/engine.py` обязательно использовать `Path(__file__).resolve().parent.parent.parent` (корень репозитория `PrisonBot`), иначе `normalize_db_url()` и `_measure_sqlite_files_mb()` начнут искать `storage/prison_bot.db` внутри `core/storage/`! Обязательно покрыть это отдельным assert в тесте!
4. **Чистая проверка изоляции по `account_id` в `core/db/*`:**
   - Проверить все репозитории в `core/db/` на отсутствие скрытых глобальных состояний без ключа `account_id` (`_last_known_resources` уже keyed by `account_id`, проверить все запросы `SELECT`/`UPDATE`/`DELETE` на явную фильтрацию по `account_id`).

### 3.2. Многопользовательский реестр `core/runtime_registry.py`
1. **`class AccountRuntime`:**
   ```python
   class AccountRuntime:
       """Изолированный контейнер рантайм-зависимостей одного игрового аккаунта."""
       def __init__(
           self,
           account_id: int = 1,
           db_engine: Optional[Any] = None,
           scheduler: Optional[Any] = None,
           routine_worker: Optional[Any] = None,
           boss_worker: Optional[Any] = None,
           prison_worker: Optional[Any] = None,
           social_worker: Optional[Any] = None,
           state_hub: Optional[Any] = None,
       ) -> None: ...
   ```
   - Хранит поля: `account_id`, `db_engine`, `auth_provider`, `http_client`, `notifier`, `scheduler`, `scheduler_controller`, `state_hub`, `_player_api`, `_boss_api`, `_prison_api`, `_social_api`, `poker_api`, `fartovy_api`, `wheel_api`, `zaruby_api`, `routine_worker`, `boss_worker`, `prison_worker`, `social_worker`, `friend_outreach_worker`, `poker_worker`, `fartovy_worker`, `zaruby_worker`, `status_guard_worker`, `module_registry`, `server_health`, `_is_paused`, `_is_running_manual`.
   - Сохраняет свойства `player_api`, `boss_api`, `prison_api`, `social_api` с fallback на соответствующего воркера (`getattr(self.routine_worker, "api", None)` и т.д.), а также методы `is_paused()`, `pause()`, `resume()`.
   - Метод `async def aclose(self) -> None`: мягко закрывает `http_client.aclose()` и `auth_provider.aclose()` (с перехватом исключений, не падая если `None`).
2. **`class AccountRuntimeRegistry`:**
   - Хранит `self._runtimes: Dict[int, AccountRuntime] = {}` и `self._default_account_id: int = 1`.
   - Методы:
     - `register(self, account_id: int, runtime: AccountRuntime, *, make_default: bool = False) -> AccountRuntime`
     - `get(self, account_id: Optional[int] = None, *, fallback_default: bool = True) -> Optional[AccountRuntime]`
     - `get_or_create(self, account_id: int = 1) -> AccountRuntime`
     - `unregister(self, account_id: int) -> Optional[AccountRuntime]`
     - `list_account_ids(self) -> List[int]`
     - `all_runtimes(self) -> List[AccountRuntime]`
     - `set_default_account_id(self, account_id: int) -> None`
     - `reset(self, keep_default: bool = False) -> None`
   - Глобальный экземпляр `runtime_registry = AccountRuntimeRegistry()`.
   - Удобная функция-хелпер `get_account_runtime(account_id: Optional[int] = None, *, fallback_default: bool = True) -> AccountRuntime`: возвращает рантайм указанного `account_id` из `runtime_registry` (или создает/возвращает default, гарантируя непустой объект для совместимости).
3. **Интеграция с `bot/handlers.py`, `main.py`, `web/app.py`:**
   - В `bot/handlers.py`:
     - `class BotContext(AccountRuntime):` наследует все методы и свойства `AccountRuntime` с `account_id: int = 1` и `state_hub = global_state_hub`.
     - `bot_context = BotContext(account_id=1)`
     - `runtime_registry.register(1, bot_context, make_default=True)`
   - В `main.py`:
     - после создания воркеров и заполнения `bot_context` выполнить `bot_context.account_id = acc_id`, `bot_context.http_client = http_client`, `runtime_registry.register(acc_id, bot_context, make_default=True)`.
   - В `web/app.py`:
     - в `lifespan` при авто-инициализации standalone-контекста регистрировать `runtime_registry.register(acc_id, bot_context, make_default=True)`.

### 3.3. Обновление `RELEASE_NOTES.md`
- Файлы фронтенда и `ASSET_VERSION` не трогать (чистый бэкенд-релиз).
- Обновить `RELEASE_NOTES.md`:
  ```markdown
  <!-- bump: patch -->
  Проведена модульная оптимизация слоя хранения данных и внутренней структуры управления игровыми сессиями без изменения игровых механик и таймеров.
  ```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase2a_db_and_registry.py` и прогнать весь тестовый набор:

1. **Проверка корректности `PROJECT_ROOT` и `normalize_db_url` после переноса в `core/db/engine.py`:**
   - `PROJECT_ROOT` указывает строго на корень репозитория (в нем существуют `main.py` и `core/database.py`, а не `core/`).
   - `normalize_db_url("sqlite+aiosqlite:///./storage/prison_bot.db")` резолвит путь в `<repo_root>/storage/prison_bot.db`.
2. **Проверка 100% обратной совместимости фасада `core/database.py` и прямых импортов `core/db/*`:**
   - Все 52 функции и ключевые константы импортируются как из `core.database`, так и из соответствующих модулей `core.db.*` и являются идентичными объектами (`is`).
   - `core.database._last_known_resources is core.db.snapshots_repo._last_known_resources`.
   - Цикл `init_db` -> `get_or_create_config` -> `save_player_snapshot` -> `ensure_daily_resource_baseline` -> `compute_daily_resource_deltas` -> `upsert_monthly_tasks` -> `trip_game_guard` -> `record_outreach_history` -> `prune_old_records` -> `compact_database` работает полностью на временной БД `tmp_path` для двух независимых аккаунтов (`account_id=1` и `account_id=2`) без пересечения данных.
3. **Проверка многопользовательского `AccountRuntimeRegistry` и совместимости с `bot_context`:**
   - `runtime_registry.get(1) is bot_context` (любые изменения атрибутов на `bot_context` сразу видны через `runtime_registry.get(1)`).
   - Регистрация второго независимого аккаунта `rt2 = AccountRuntime(account_id=2)` -> `runtime_registry.get(2) is rt2`, `rt2.player_api` полностью изолирован от `bot_context.player_api`, `list_account_ids()` содержит `[1, 2]`.
   - `get(999, fallback_default=False)` возвращает `None`, а `get(999, fallback_default=True)` возвращает дефолтный рантайм.
   - `await rt2.aclose()` корректно вызывает `aclose()` на `http_client` и `auth_provider` и не падает, если они `None`.
   - После тестов реестр приводится в исходное состояние (`unregister(2)`), не влияя на остальные тесты!
4. **Проверка объема фасада и полный регрессионный прогон:**
   - Размер `core/database.py` < 200 строк (фасад, без дублирования логики).
   - `node --check web/static/app.js && node --check web/static/sw.js && node --check web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed` (все 442+ тестов зеленые).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Создание пакета `core/db/` и перенос логики из `core/database.py`**:
  - Инвентаризировать все функции и константы `core/database.py` (52 функции + константы), чтобы ни один символ не был утерян.
  - Создать `core/db/engine.py` (с корректным `PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent`), `core/db/migrations.py`, `core/db/config_repo.py`, `core/db/snapshots_repo.py`, `core/db/maintenance.py`, `core/db/games_repo.py`, `core/db/social_repo.py` и `core/db/__init__.py`.
  - Превратить `core/database.py` в чистый реэкспортирующий фасад.
- [ ] **Шаг 2. Создание `core/runtime_registry.py` и интеграция с `BotContext`**:
  - Реализовать `AccountRuntime`, `AccountRuntimeRegistry`, `runtime_registry` и `get_account_runtime()`.
  - Наследовать `BotContext` в `bot/handlers.py` от `AccountRuntime` и зарегистрировать `bot_context` в `runtime_registry` под `account_id=1`.
  - Подключить регистрацию в `main.py` и `web/app.py`.
- [ ] **Шаг 3. Тестирование и `RELEASE_NOTES.md`**:
  - Написать `tests/test_phase2a_db_and_registry.py` (проверка `PROJECT_ROOT`, реэкспортов, изоляции `account_id=1` vs `account_id=2` в БД и в `AccountRuntimeRegistry`, совместимости `bot_context`).
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая фронтенд, `ASSET_VERSION`, `sw.js` и `version.json`.
- [ ] **Шаг 4. Верификация и очистка**:
  - Прогнать целевые тесты, `node --check` и полный `python -m pytest -q tests/` (`0 failed`).
  - Удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести таблицу новых модулей `core/db/` с числом строк (до/после), подтверждение работы `AccountRuntimeRegistry`, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase2a_db_and_registry.py tests/test_db_optimization.py tests/test_bot_handlers.py tests/test_admin_panel.py tests/test_security_phase1a.py
python -m pytest -q tests/
git status --short
```