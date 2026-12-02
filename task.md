# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 3В - МЕНЕДЖЕР ЖИЗНЕННОГО ЦИКЛА АККАУНТОВ (`ACCOUNTLIFECYCLEMANAGER`), МНОГОПОЛЬЗОВАТЕЛЬСКИЙ ПЛАНИРОВЩИК СО STAGGERING И УДАЛЕНИЕ ВРЕМЕННОГО SQLITE-МОСТА

Ты выступаешь в роли Senior Principal Backend & Systems архитектора (Python / AsyncIO / FastAPI / APScheduler / SQLAlchemy 2.0 / PostgreSQL 18 / HTTPX / Pytest).

После успешного переезда локального окружения, GitHub Actions CI и боевого VPS на **PostgreSQL 18.7** необходимо реализовать ядро многопользовательского исполнения - `AccountLifecycleManager` и общий многопользовательский планировщик, который умеет динамически запускать, ставить на паузу, перезагружать и останавливать полный стек воркеров любого активного аккаунта **на лету без перезапуска процесса**, а также окончательно удалить временный SQLite-мост из рабочего кода.

**Жесткие ограничения и правила безопасности:**
- **Zero Regression для основного аккаунта (`account_id = 1`) и всех 467+ тестов:** при старте `main.py` основной аккаунт суперадмина (`account_id = 1`) должен подниматься точно так же надежно, как раньше, сохраняя полную совместимость с `bot_context`, `web/deps.py`, `LiveStateHub` и `/admin`.
- **Изоляция аккаунтов в рантайме:** каждый активный аккаунт обязан иметь собственный `AuthProvider`, собственный `GameHttpClient` (с поддержкой персонального прокси `Account.proxy_url`), собственные экземпляры воркеров, собственный `TelegramNotifier` и уникальные ID задач в общем `AsyncIOScheduler`. Остановка или сбой одного аккаунта не должны влиять на остальные.
- **Защита от thundering herd (Staggering):** при одновременном запуске нескольких аккаунтов их задачи в планировщике должны стартовать со сдвигом по времени (`stagger_offset_sec`), чтобы не отправлять залпы запросов на игровой сервер в одну секунду.
- **Конфиденциальность прокси и секретов:** `Account.proxy_url` хранится в БД зашифрованным (`core.crypto.encrypt_secret`), расшифровывается только в памяти при создании `GameHttpClient` и никогда не попадает в логи, ошибки или `get_status_snapshot()`.
- **НЕ изменять** файлы фронтенда (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json` вручную и изолированную админ-панель `/admin`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и в рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки без упоминания внутренней архитектуры, названий БД и админ-панели.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Менеджер жизненного цикла аккаунтов (`core/lifecycle_manager.py`):**
   - Реализовать класс `AccountLifecycleManager`:
     - хранит ссылку на общий `AsyncIOScheduler`, `db_engine`, опциональный Telegram `bot` и словарь активных рантаймов;
     - использует per-account `asyncio.Lock` (чтобы параллельные вызовы `start_account` / `stop_account` / `reload_account` для одного `account_id` не конфликтовали);
     - методы управления:
       - `async def start_account(account_id: int, *, stagger_index: int = 0) -> AccountRuntime` - загружает `Account` из PostgreSQL, проверяет статус (`status == "active"`), собирает изолированный стек (`AuthProvider`, `GameHttpClient` с расшифрованным `proxy_url`, `TelegramNotifier` на `owner_tg_id` или `ADMIN_TG_ID` для `account_id == 1`, все 9 воркеров), регистрирует его в `account_runtime_registry`, вешает задачи в общий `AsyncIOScheduler` со сдвигом `stagger_offset_sec` и возвращает `AccountRuntime`;
       - `async def stop_account(account_id: int) -> bool` - снимает все задачи `account_id` из общего планировщика (`unregister_account_jobs`), отписывает wakeup-колбэки в `state_hub`, корректно закрывает `http_client.aclose()` и `auth_provider.aclose()`, удаляет рантайм из `account_runtime_registry`;
       - `async def pause_account(account_id: int) -> bool` - ставит на паузу все задачи конкретного `account_id` в планировщике (не затрагивая другие аккаунты);
       - `async def resume_account(account_id: int) -> bool` - возобновляет задачи конкретного `account_id`;
       - `async def reload_account(account_id: int) -> Optional[AccountRuntime]` - безопасно перезапускает стек аккаунта (например, после смены прокси или токена);
       - `async def start_all_active_accounts() -> List[int]` - выбирает из БД все аккаунты со `status == "active"`, сортирует по `id ASC` и запускает их с последовательным `stagger_index` (ошибка инициализации одного аккаунта логируется и не роняет старт остальных);
       - `async def stop_all_accounts() -> None` - корректно останавливает все запущенные аккаунты при завершении работы сервера;
       - `def get_status_snapshot() -> Dict[str, Any]` - возвращает сводку по запущенным аккаунтам (`running_account_ids`, количество задач на аккаунт, `has_proxy: bool` без раскрытия URL, статус паузы).

2. **Многопользовательский планировщик (`core/scheduler.py`):**
   - Вынести регистрацию задач одного аккаунта из `create_scheduler()` в переиспользуемые функции:
     - `register_account_jobs(scheduler: AsyncIOScheduler, *, account_id: int, controller: SchedulerController, stagger_sec: float = 0.0, ...) -> List[str]` - добавляет все задачи аккаунта с уникальными детерминированными ID (`acc_{account_id}_routine`, `acc_{account_id}_boss`, `acc_{account_id}_prison`, `acc_{account_id}_social`, `acc_{account_id}_fast_friends`, `acc_{account_id}_live_t1`, `acc_{account_id}_live_t2`, `acc_{account_id}_live_t3`, `acc_{account_id}_boss_presets`, `acc_{account_id}_friend_outreach`, `acc_{account_id}_status_guard`, `acc_{account_id}_prune_notifs`, а также мини-игры через `module_registry`) и применяет `next_run_time = now + timedelta(seconds=stagger_sec + job_offset)` для разброса нагрузки;
     - `unregister_account_jobs(scheduler: AsyncIOScheduler, account_id: int) -> int` - безопасно удаляет все задачи, принадлежащие `account_id`, не трогая задачи других аккаунтов и глобальные системные задачи (например, `prune_db_records_global`).
   - Вынести тяжелую задачу обслуживания БД (`prune_old_records` + `compact_database`) на глобальный уровень (1 раз в 24 часа для всей PostgreSQL БД, а не дублировать ее N раз по числу аккаунтов!).
   - Сохранить 100% обратную совместимость сигнатуры `create_scheduler(...)` и методов `SchedulerController` (`pause()`, `resume()`, `is_paused()`, `trigger_now()`), чтобы все существующие тесты (`test_realtime_scheduler.py`, `test_bot_handlers.py` и др.) проходили без изменений.

3. **Поддержка персонального прокси в `client/http_client.py` и `client/auth_provider.py`:**
   - В `GameHttpClient.__init__` и `AuthProvider.__init__` добавить опциональный параметр `proxy_url: Optional[str] = None`.
   - Если `proxy_url` задан (непустая строка) - передавать `proxy=self.proxy_url` в `httpx.AsyncClient(...)`.
   - Исключить попадание `proxy_url` в логи и `__repr__` (маскировать учетные данные при необходимости).
   - В `AuthProvider.__init__` при создании `WebViewExtractor` учитывать персональный `session_path` (если передан из `Account.session_name`).

4. **Интеграция `AccountLifecycleManager` в `main.py` и `core/runtime_registry.py`:**
   - В `core/runtime_registry.py` добавить хранение ссылки на `lifecycle_manager` (или `set_lifecycle_manager` / `get_lifecycle_manager`) и per-account `controller`.
   - В `main.py`:
     - создавать один общий `AsyncIOScheduler` и `AccountLifecycleManager`;
     - запускать `await lifecycle_manager.start_all_active_accounts()` при старте;
     - привязывать рантайм основного аккаунта (`account_id = 1`) к `bot_context` и `web/deps.py` для 100% обратной совместимости;
     - при штатном завершении (`finally` / `shutdown`) вызывать `await lifecycle_manager.stop_all_accounts()` и останавливать планировщик.

5. **Окончательное удаление временного SQLite-моста:**
   - Убрать `aiosqlite` из `requirements.txt` (PostgreSQL 18 уже работает локально, в CI и на VPS).
   - В `core/config.py` установить дефолт `DB_URL: str = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot"`.
   - В `core/db/engine.py`:
     - убрать ветки `sqlite` / `_set_sqlite_pragmas` / `StaticPool` / `WARNING` о legacy SQLite;
     - если передан не-PostgreSQL URL (например, `sqlite://...`) - сразу выбрасывать понятный `ValueError("Only PostgreSQL (postgresql+asyncpg://) is supported")`.
   - В `core/db/migrations.py`, `core/db/maintenance.py`, `core/admin_telemetry.py`, `core/scheduler.py`:
     - убрать мертвый SQLite-код (`_measure_sqlite_files_mb`, `PRAGMA`, `_resolve_sqlite_size_mb`), оставив чистую PostgreSQL-реализацию (`pg_database_size`, `VACUUM (ANALYZE)`, `sqlalchemy.inspect`).
   - В `.github/workflows/deploy.yml`: убрать старую SQLite-ветку бэкапа, оставив чистый `pg_dump`-бэкап с ротацией последних 5 архивов `.sql.gz`.
   - *Примечание:* скрипт `scripts/migrate_sqlite_to_postgres.py` оставить в репозитории как автономную утилиту на стандартном `sqlite3` (и сохранить его тест в `tests/test_phase3b_postgres.py`).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `core/lifecycle_manager.py` - `AccountLifecycleManager` для динамического управления стеком любого количества аккаунтов.
- `tests/test_phase3c_lifecycle_manager.py` - комплексное тестирование многопользовательского жизненного цикла, staggering, изоляции задач, прокси и удаления SQLite-моста.

### Изменяемые файлы
- `core/scheduler.py` - `register_account_jobs`, `unregister_account_jobs`, per-account `stagger_sec`, глобальная задача `prune_db_records_global`, обратная совместимость `create_scheduler`.
- `core/runtime_registry.py` - хранение `controller` на уровне `AccountRuntime` и глобальной ссылки на `lifecycle_manager`.
- `client/http_client.py` и `client/auth_provider.py` - опциональный `proxy_url` и персональный `session_path` без утечки кредов в логи.
- `main.py` - запуск и остановка активных аккаунтов через `AccountLifecycleManager` на общем `AsyncIOScheduler`.
- `requirements.txt` - удаление `aiosqlite`.
- `core/config.py`, `core/db/engine.py`, `core/db/migrations.py`, `core/db/maintenance.py`, `core/admin_telemetry.py`, `core/db/__init__.py`, `core/database.py` - удаление временного SQLite-моста.
- `.github/workflows/deploy.yml` - очистка SQLite-ветки в шаге бэкапа.
- `tests/test_phase3b_postgres.py` (и при необходимости `tests/test_db_optimization.py` / `tests/test_ci_workflow.py`) - актуализация проверок после удаления SQLite-моста.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Расчет `stagger_sec` (разброс стартов)
- Для `stagger_index == 0` (первый/основной аккаунт): `stagger_sec = 0.0` (мгновенный старт как раньше).
- Для последующих аккаунтов (`stagger_index >= 1`): `stagger_sec = float((stagger_index * 7) % 45) + 1.5` (детерминированный базовый шаг + небольшой джиттер при реальном старте, можно переопределять в тестах).
- В `register_account_jobs(...)` каждая интервальная задача аккаунта получает `next_run_time = now_utc + timedelta(seconds=stagger_sec + job_idx * 0.5)` (если `stagger_sec > 0`).

### 3.2. Жизненный цикл аккаунта (`core/lifecycle_manager.py`)
1. `start_account(account_id, stagger_index=0)`:
   - Захватывает `self._get_account_lock(account_id)`.
   - Если аккаунт уже запущен в `self._runtimes` - возвращает существующий `AccountRuntime` (идемпотентность).
   - Читает `Account` из БД; если не найден или `status != "active"` - выбрасывает `ValueError` (или в `start_all_active_accounts` пропускается).
   - Расшифровывает `proxy_url = decrypt_secret(acc.proxy_url)` (если задан).
   - Определяет `notify_chat_id = acc.owner_tg_id or (settings.ADMIN_TG_ID if acc.id == 1 else 0)` и создает `TelegramNotifier(bot=self.tg_bot, admin_id=notify_chat_id)`.
   - Собирает `AuthProvider`, `GameHttpClient`, 9 воркеров (`RoutineWorker`, `BossWorker`, `PrisonWorker`, `SocialWorker`, `PokerWorker`, `FartovyWorker`, `ZarubyWorker`, `FriendOutreachWorker`, `StatusGuardWorker`).
   - Создает `SchedulerController` для `account_id`, регистрирует задачи через `register_account_jobs(...)` в общем `self.scheduler`.
   - Регистрирует `AccountRuntime` в `account_runtime_registry` и сохраняет в `self._runtimes[account_id]`.
2. `stop_account(account_id)`:
   - Захватывает `self._get_account_lock(account_id)`.
   - Вызывает `unregister_account_jobs(self.scheduler, account_id)`.
   - Вызывает `await runtime.http_client.aclose()` и `await runtime.auth_provider.aclose()` (в `try/except`, чтобы ошибка закрытия одного клиента не блокировала очистку).
   - Удаляет `account_id` из `self._runtimes` и `account_runtime_registry`.
3. `pause_account(account_id)` / `resume_account(account_id)`:
   - Перебирает задачи планировщика с префиксом `acc_{account_id}_` (или через `runtime.controller.pause()` / `resume()`), не затрагивая задачи других `account_id`.

### 3.3. Удаление временного SQLite-моста (`core/db/engine.py`)
- `normalize_db_url(db_url)`:
  - поддерживает `postgres://`, `postgresql://`, `postgresql+asyncpg://`;
  - для любого другого драйвера (включая `sqlite`) выбрасывает `ValueError("Only PostgreSQL (postgresql+asyncpg://) is supported")`.
- Проверить все места в `core/`, `web/`, `workers/`, `tests/`, где могла остаться ссылка на `_measure_sqlite_files_mb` или `_resolve_sqlite_size_mb`, и убрать их без нарушения контрактов `/api/v1/admin/telemetry`.

### 3.4. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Улучшена параллельная обработка нескольких аккаунтов с плавным распределением нагрузки, поддержкой динамического запуска и остановки без перезапуска сервиса.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase3c_lifecycle_manager.py` и прогнать всю тестовую базу на PostgreSQL 18.7:

1. **Многопользовательский запуск (`start_all_active_accounts`) и фильтрация по статусам:**
   - В БД создать 4 аккаунта: `id=1` (`active`), `id=2` (`active`), `id=3` (`waitlisted`), `id=4` (`paused`).
   - `start_all_active_accounts()` запускает строго `1` и `2`, не трогает `3` и `4`.
   - У `1` и `2` в `account_runtime_registry` разные экземпляры `GameHttpClient`, `AuthProvider`, воркеров и `TelegramNotifier`.
2. **Динамическое управление на лету и изоляция задач:**
   - `pause_account(2)` ставит на паузу только задачи `acc_2_*`, задачи `acc_1_*` продолжают работать.
   - `resume_account(2)` возобновляет задачи `acc_2_*`.
   - `stop_account(2)` удаляет все `acc_2_*` задачи из общего `AsyncIOScheduler`, закрывает `http_client`/`auth_provider` аккаунта `2` и удаляет его из реестра, при этом `acc_1_*` остаются нетронутыми.
   - `reload_account(1)` корректно пересоздает стек аккаунта `1` без дублирования задач в планировщике.
3. **Проверка Staggering:**
   - Задачи `acc_2_*` получают ненулевой сдвиг `next_run_time` относительно `acc_1_*`.
   - Глобальная задача обслуживания БД (`prune_db_records_global`) регистрируется ровно 1 раз, а не дублируется на каждый аккаунт.
4. **Персональный прокси и конфиденциальность:**
   - Для аккаунта `2` сохранить зашифрованный `proxy_url = encrypt_secret("http://user:secretpass@10.0.0.2:8080")`.
   - После `start_account(2)` убедиться, что `runtime.http_client.proxy_url == "http://user:secretpass@10.0.0.2:8080"`, а в `lifecycle_manager.get_status_snapshot()` возвращается `has_proxy: True` и отсутствует строка `"secretpass"`.
5. **Удаление временного SQLite-моста:**
   - `normalize_db_url("sqlite+aiosqlite:///test.db")` и `get_engine("sqlite+aiosqlite:///:memory:")` выбрасывают `ValueError`.
   - `aiosqlite` отсутствует в `requirements.txt`.
6. **Полный регрессионный прогон:**
   - `node --check web/static/app.js && for f in web/static/js/*.js; do node --check "$f"; done && node --check web/static/sw.js && node --check web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed` на PostgreSQL 18.7, и в `prisonbot_test` не осталось висячих схем `t_*`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Поддержка `proxy_url` и многопользовательского `AsyncIOScheduler`**:
  - Добавить `proxy_url` в `client/http_client.py` и `client/auth_provider.py` (плюс персональный `session_path`).
  - Рефакторить `core/scheduler.py`: выделить `register_account_jobs` (со `stagger_sec` и префиксом `acc_{id}_`), `unregister_account_jobs` и глобальную задачу `prune_db_records_global`, сохранив 100% совместимость `create_scheduler`.
- [ ] **Шаг 2. Реализация `core/lifecycle_manager.py` и интеграция в `main.py`**:
  - Создать `AccountLifecycleManager` (`start_account`, `stop_account`, `pause_account`, `resume_account`, `reload_account`, `start_all_active_accounts`, `stop_all_accounts`, `get_status_snapshot`).
  - Обновить `core/runtime_registry.py` и `main.py` для запуска/остановки активных аккаунтов через `AccountLifecycleManager`.
- [ ] **Шаг 3. Удаление временного SQLite-моста**:
  - Убрать `aiosqlite` из `requirements.txt`, обновить дефолт `DB_URL` в `core/config.py`, убрать SQLite-ветки из `core/db/engine.py`, `core/db/migrations.py`, `core/db/maintenance.py`, `core/admin_telemetry.py`, `core/scheduler.py` и `.github/workflows/deploy.yml` (fail-fast `ValueError` при не-PostgreSQL URL).
- [ ] **Шаг 4. Тестирование, `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_phase3c_lifecycle_manager.py` и актуализировать затронутые тесты (`test_phase3b_postgres.py`, `test_ci_workflow.py` и др.).
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`) нейтральным текстом, не трогая фронтенд (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json` и `/admin`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` (`0 failed` на PostgreSQL 18.7).
  - Удалить `__pycache__` и `.pytest_cache`, убедиться в отсутствии висячих схем `t_*` и временных скриптов в `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести сводку методов `AccountLifecycleManager`, результаты проверки staggering/изоляции/прокси, подтверждение удаления SQLite-моста, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение** (без упоминания внутренней архитектуры и названий БД).

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase3c_lifecycle_manager.py tests/test_phase3b_postgres.py tests/test_phase3a_multiuser_auth_and_slots.py tests/test_realtime_scheduler.py tests/test_bot_handlers.py tests/test_ci_workflow.py
python -m pytest -q tests/
git status --short
```