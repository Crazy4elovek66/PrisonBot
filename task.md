# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЭТАП 1 - ИЗОЛИРОВАННАЯ АДМИН-ПАНЕЛЬ `/prison/admin/`, COOKIE-АВТОРИЗАЦИЯ, MODULE REGISTRY, ПАНЕЛЬ ПРЕДОХРАНИТЕЛЕЙ И ПЕРЕНОС STATUSGUARD

Ты выступаешь в роли Senior Principal Backend & Full-Stack архитектора (Python / AsyncIO / FastAPI / SQLAlchemy / SQLite / APScheduler / Vanilla JS / HTML5 / CSS3).

Твоя задача - реализовать **Этап 1** полноценной изолированной админ-панели управления (`Control Plane`) для `PrisonBot`, доступной по отдельному маршруту `/admin` (за Nginx reverse proxy - `/prison/admin/`). Админка должна жить отдельно от пользовательского Telegram WebApp (`/prison`), не зависеть от клиентского `app.js`, пользовательского `sw.js` и общего SSE-кэша `LiveStateHub`, иметь собственную cookie-авторизацию, единый реестр модулей (`ModuleRegistry`), панель предохранителей (`Circuit Breakers`), журнал аудита (`AdminAuditLog`), а также полностью перенесенный и исправленный модуль `StatusGuard`[cite: 13, 14, 15, 16, 18].

**Жесткие ограничения и правила безопасности:**
- **НЕ трогать** боковое меню (`#drawer` / `#sidebar`) и его иконки в пользовательском `web/static/index.html`.
- **0 Unicode Emoji** в новом и обновленном Web UI (`web/static/admin/*`, `web/static/index.html`, `web/static/app.js`) - использовать строго векторные inline SVG-иконки в стиле темы «Бетон и Медь».
- **НЕ редактировать** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SFTP-деплой на VPS.
- При редактировании крупных файлов (`web/routes.py`, `web/static/app.js`, `web/static/index.html`) **запрещено** переписывать файлы через усеченный diff/preview - обязательно проверять целостность файлов и прогонять `node --check`.
- Все существующие тесты (`pytest -q tests/`) должны оставаться зелеными (с аккуратным обновлением проверки расположения карточки `StatusGuard` в `tests/test_status_guard_worker.py`).
- Во всех строках, коде, UI и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Изолированная точка входа `/admin` (совместимая с `/prison/admin/` за Nginx):**
   - Админка открывается по маршруту `GET /admin` и `GET /admin/` (за Nginx с префиксом `/prison` - по `/prison/admin/`) и отдает собственную легкую SPA-страницу `web/static/admin/index.html` с заголовком `Cache-Control: no-store`.
   - Фронтенд админки (`web/static/admin/index.html`, `admin.css`, `admin.js`) обязан автоматически определять базовый URL-префикс (корректно работать как локально на `http://127.0.0.1:8000/admin`, так и на VPS за Nginx на `/prison/admin/` - все запросы к `/api/v1/admin/*` и ассетам `/static/admin/*` строятся относительно вычисленного префикса).
   - В `web/static/sw.js` маршруты `/admin`, `/prison/admin`, `/static/admin/` и `/api/v1/admin/` должны быть строго исключены из кэширования и перехвата Service Worker.

2. **Отдельная cookie-авторизация администратора (задел под будущий вход пользователей по ключу «Тюряги»):**
   - Реализовать экран входа на `/admin`: пользователь вводит свой админ-ключ (`WEB_ADMIN_TOKEN`), фронтенд отправляет `POST /api/v1/admin/auth/login`, а бэкенд выдает подписанную `HttpOnly; SameSite=Strict` cookie `prisonbot_admin_session` (с флагом `Secure`, если запрос пришел по HTTPS / `X-Forwarded-Proto: https`) сроком на 7 дней.
   - Секретный ключ `WEB_ADMIN_TOKEN` **не хранится** в `localStorage` / `sessionStorage` браузера.
   - Добавить защиту от перебора (rate limit в памяти): не более `5` неудачных попыток входа с одного IP за `300` секунд -> HTTP `429 Too Many Requests` с заголовком `Retry-After`.
   - Добавить `POST /api/v1/admin/auth/logout` (сброс cookie) и `GET /api/v1/admin/auth/me` (проверка текущей админ-сессии).
   - Сохранить обратную совместимость `is_admin_request` / `require_admin` в `web/auth.py`: помимо новой `HttpOnly` cookie по-прежнему поддерживаются заголовок `X-Admin-Token` (для скриптов/тестов) и `X-Telegram-Init-Data` для `ADMIN_TG_ID > 0` (для входа админа из Telegram)[cite: 18]. Любой не-админ всегда получает `403 Forbidden`.

3. **Единый реестр модулей (`ModuleRegistry`) и трехуровневый рубильник:**
   - **Master Kill-Switch:** глобальный рубильник всей системы (`BotConfig.is_paused`) в шапке админки с обязательным модальным подтверждением. При постановке на паузу останавливаются все воркеры; при снятии паузы мягко пробуждаются активные модули.
   - **Реестр всех 9 фоновых модулей (`core/module_registry.py`):**
     - `routine` (`RoutineWorker`)
     - `boss` (`BossWorker`)
     - `prison` (`PrisonWorker`)
     - `social` (`SocialWorker`)
     - `friend_outreach` (`FriendOutreachWorker`)
     - `poker` (`PokerWorker`)
     - `fartovy` (`FartovyWorker`)
     - `zaruby` (`ZarubyWorker`)
     - `status_guard` (`StatusGuardWorker`)[cite: 15, 18]
   - **Независимое отключение/включение каждого модуля (Admin Kill-Switch):** добавить колонку `BotConfig.admin_disabled_modules` (JSON-список ключей отключенных админом модулей, по умолчанию `[]`), чтобы админ мог одним кликом заглушить или включить **любой** модуль (включая составные `routine` и `social`) без потери пользовательских под-настроек в `BotConfig`. Если ключ модуля есть в `admin_disabled_modules`, его плановый цикл пропускается со статусом `disabled_by_admin`.
   - **Телеметрия и ручки управления каждого модуля:** паспорт модуля отдает `key`, `name`, `category`, `description`, `admin_enabled`, `config_enabled`, `state` (`running` | `idle` | `paused` | `sleeping` | `cooldown` | `maintenance` | `error` | `disabled_by_admin` | `disabled`), `last_run_at`, `next_run_at` (из `APScheduler`), `last_duration_ms`, `last_result`, `last_error`, `runs_24h`, `errors_24h`, `interval_minutes`, `interval_configurable`. Доступны действия: `toggle`, `run_now` (внеочередной запуск), `update_interval`.

4. **Панель предохранителей (`Circuit Breakers`):**
   - Единый раздел в админке со статусами всех защитных механизмов бота:
     - `server_health` (техработы игрового сервера `server_health_monitor`, число ошибок подряд, причина);
     - `katala_guard` (`KatalaGuardState` - срабатывание защиты рублей в Катале);
     - `game_guards` (`GameGuardState` для `poker`, `fartovy`, `wheel`);
     - `boss_buy_blocklist` (`BotConfig.boss_buy_blocklist` - боссы в суточном блок-листе докупки ключей);
     - `status_guard_cooldown` (активный куллдаун `StatusGuardWorker` после ошибки);
     - `friend_outreach_guard` (активные 429 / суточный лимит рассылки друзей)[cite: 14, 15, 16].
   - Возможность ручного сброса любого сработавшего предохранителя (с модальным подтверждением и записью в `AdminAuditLog`).

5. **Журнал аудита (`AdminAuditLog`):**
   - Новая таблица `admin_audit_logs` в SQLite, куда автоматически записывается каждое действие администратора (`login`, `logout`, `master_switch`, `module_toggle`, `module_run`, `module_interval`, `guard_reset`, `status_guard_update`, `status_guard_sync`, `status_guard_apply`) с полями `actor`, `action`, `target`, `before_json`, `after_json`, `ip_address`, `created_at`.
   - Вывод последних 50 записей аудита в отдельной вкладке/секции админки.

6. **Перенос и полная починка модуля `StatusGuard`:**
   - Перенести маршруты `/api/v1/admin/status-guard*` из `web/routes.py` в новый `web/admin_routes.py` (сохранив прежние пути и формат ответов для 100% обратной совместимости с тестами)[cite: 13, 18].
   - Полностью перенести интерфейс управления мыслью персонажа в админку `/admin` и **убрать** скрытую карточку `#admin-status-guard-card` (и связанную с ней проблемную SSE-логику `is_admin`) из пользовательских «Настроек» (`web/static/index.html`, `web/static/app.js`)[cite: 18].
   - Исправить все выявленные баги `StatusGuard`:
     1. **Подхват интервала из БД при старте (`main.py`, `core/scheduler.py`)**: при запуске сервиса задача `status_guard_worker_{acc_id}` должна использовать сохраненный `cfg.status_guard_interval_minutes` из SQLite, а не захардкоженные `10` минут[cite: 15, 18].
     2. **Мгновенный запуск при включении/смене текста (`web/admin_routes.py`)**: в `PATCH /api/v1/admin/status-guard` при включении `enabled=True` (или изменении `text` при включенном модуле) немедленно дергать `ctrl.trigger_status_guard_now()`[cite: 18].
     3. **Учет ночного режима сна (`workers/status_guard_worker.py`)**: в `run_cycle(force=False)` проверять `is_night_mode_active(cfg)` и пропускать тик с `{"status": "skipped", "reason": "night_mode"}`[cite: 14].
     4. **Корректный жизненный цикл (`core/scheduler.py`, `main.py`)**: добавить `self._immediate_status_guard_task` в `SchedulerController.shutdown()` и вызов `await status_guard_worker.run_cycle()` в режиме `main.py --once`[cite: 15, 18].

---

## 2. КОНФИГУРАЦИЯ

### Новые файлы
- `core/module_registry.py` - единый реестр модулей `ModuleRegistry`, учет runtime-телеметрии и проверка `admin_disabled_modules`.
- `web/admin_routes.py` - изолированный FastAPI-роутер админки (`/api/v1/admin/auth/*`, `/api/v1/admin/overview`, `/api/v1/admin/master-switch`, `/api/v1/admin/modules/*`, `/api/v1/admin/guards/*`, `/api/v1/admin/audit`, `/api/v1/admin/status-guard*`).
- `web/static/admin/index.html` - отдельная SPA-страница пульта управления (экран входа + десктопный/адаптивный дашборд).
- `web/static/admin/admin.css` - стили админки в индустриальной палитре «Бетон и Медь».
- `web/static/admin/admin.js` - логика входа по cookie, отрисовка `ModuleRegistry`, предохранителей, `StatusGuard`, журнала аудита и fail-safe баннера потери связи.
- `tests/test_admin_panel.py` - комплексные тесты cookie-авторизации, brute-force лимита, `ModuleRegistry`, `Circuit Breakers`, `AdminAuditLog` и фиксов `StatusGuard`.

### Изменяемые файлы
- `core/models.py` - добавить `BotConfig.admin_disabled_modules` и модель `AdminAuditLog`[cite: 16].
- `core/database.py` - безопасная `ALTER TABLE` миграция колонки `admin_disabled_modules` в `bot_configs`, создание таблицы `admin_audit_logs`, хелперы `log_admin_action(...)` и `is_module_admin_enabled(...)`.
- `core/scheduler.py` - интеграция с `ModuleRegistry`, подхват `status_guard_interval_minutes` при создании планировщика, отмена `self._immediate_status_guard_task` в `shutdown()`, метод динамической смены интервала модулей[cite: 15].
- `workers/status_guard_worker.py` - проверка `is_night_mode_active(cfg)` в `run_cycle()`[cite: 14].
- `main.py` - чтение `status_guard_interval_minutes` из БД перед/после создания планировщика, регистрация `ModuleRegistry` в `bot_context`, запуск `status_guard_worker.run_cycle()` в `--once`[cite: 18].
- `web/auth.py` - генерация и верификация подписанной `HttpOnly` cookie `prisonbot_admin_session`, извлечение `actor` (`get_admin_actor`), rate-limiter попыток логина, обновление `is_admin_request` / `require_admin`[cite: 18].
- `web/app.py` - подключение `admin_auth_router`, `admin_router` и маршрутов `GET /admin`, `GET /admin/`.
- `web/routes.py` - убрать дублирующиеся маршруты `/admin/status-guard*` (переезжают в `web/admin_routes.py`)[cite: 18].
- `web/static/index.html`, `web/static/app.js`, `web/static/sw.js` - удалить скрытую карточку `#admin-status-guard-card` из клиентских настроек, исключить `/admin` и `/api/v1/admin` из `sw.js`, синхронно поднять `ASSET_VERSION` и кэш SW[cite: 18].
- `tests/test_status_guard_worker.py` - обновить проверку расположения `#admin-status-guard-card` на `web/static/admin/index.html`[cite: 13].
- `RELEASE_NOTES.md` - добавить описание релиза с меткой `<!-- bump: minor -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Cookie-авторизация и защита входа (`web/auth.py`, `web/admin_routes.py`)
1. **Формат и подпись cookie `prisonbot_admin_session`:**
   - Payload: JSON `{"role": "admin", "iat": <unix_int>, "exp": <unix_int>, "nonce": "<16_hex>"}` (TTL по умолчанию `7 * 86400` сек).
   - Подпись: `HMAC-SHA256(key=f"prisonbot-admin-cookie:{settings.WEB_ADMIN_TOKEN}".encode(), msg=b64_payload.encode())`.
   - Проверка `verify_admin_session_cookie(cookie_val)`: проверяет наличие непустого `settings.WEB_ADMIN_TOKEN`, сверяет подпись через `hmac.compare_digest`, проверяет `role == "admin"` и `exp > time.time()`.
   - При установке cookie в `POST /api/v1/admin/auth/login`:
     - `httponly=True`, `samesite="strict"`, `path="/"`, `max_age=7 * 86400`;
     - `secure = (request.url.scheme == "https") or (request.headers.get("x-forwarded-proto", "").lower() == "https")`.
2. **Анти-брутфорс входа:**
   - Класс `_AdminLoginRateLimiter`: хранит скользящее окно неудачных попыток по ключу IP (`X-Forwarded-For` первый адрес или `request.client.host`).
   - Лимит: `5` неудачных попыток за `300` сек -> HTTP `429` с `Retry-After`. При успешном входе счетчик для IP сбрасывается.
3. **Унификация `is_admin_request` и `require_admin` (`web/auth.py`):**
   - Принимает `request: Request` (для чтения `request.cookies.get("prisonbot_admin_session")`) наряду с заголовками `X-Admin-Token`, `X-Telegram-Init-Data` и query `token` / `init_data`[cite: 18].
   - Порядок проверки:
     1. Валидная cookie `prisonbot_admin_session` -> `admin` (`actor="cookie_admin"`);
     2. Валидный `WEB_ADMIN_TOKEN` в заголовке/query -> `admin` (`actor="token_admin"`);
     3. Валидный `X-Telegram-Init-Data` при `settings.ADMIN_TG_ID > 0` -> `admin` (`actor=f"tg_admin:{ADMIN_TG_ID}"`)[cite: 18].
   - Иначе `require_admin` возвращает `403 Forbidden` (или `401 Unauthorized` на `/api/v1/admin/auth/me`).

### 3.2. Модели БД и миграции (`core/models.py`, `core/database.py`)
1. В `BotConfig` добавить колонку:
   ```python
   admin_disabled_modules = Column(JSON, default=list, nullable=False)
   ```
   Добавить безопасную проверку и `ALTER TABLE bot_configs ADD COLUMN admin_disabled_modules TEXT DEFAULT '[]' NOT NULL` в `init_db()` в `core/database.py`.
2. Добавить таблицу `AdminAuditLog`:
   ```python
   class AdminAuditLog(Base):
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
   ```
3. Добавить в `core/database.py` хелперы:
   - `async def log_admin_action(engine, account_id, actor, action, target=None, before=None, after=None, ip_address=None) -> AdminAuditLog`
   - `def is_module_admin_enabled(cfg, module_key: str) -> bool` (возвращает `False`, если `module_key` входит в `cfg.admin_disabled_modules`).

### 3.3. Единый `ModuleRegistry` (`core/module_registry.py` и `core/scheduler.py`)
1. Создать класс `ModuleRegistry`, который регистрирует все 9 модулей с метаданными (`key`, `name`, `category`, `description`, `job_id_tpl`, `config_fields`, `interval_configurable`, `default_interval_minutes`, `action_log_prefixes`).
2. **Единая обертка запуска джоб (`wrap_job`):**
   - В `create_scheduler()` плановые запуски каждого из 9 воркеров оборачиваются через `ModuleRegistry.run_managed(module_key, fn)`:
     - перед запуском читает `cfg = await get_or_create_config(...)`: если `not is_module_admin_enabled(cfg, module_key)` -> пропускает запуск и фиксирует статус `disabled_by_admin`;
     - замеряет `started_at`, `duration_ms`, выставляет `is_running=True`, по завершении обновляет `last_run_at`, `last_duration_ms`, `last_result`, `last_error` (при исключении - пишет текст ошибки и не роняет планировщик).
3. **Сбор паспорта всех модулей (`get_modules_snapshot(account_id)`):**
   - Для каждого модуля объединяет:
     - флаг админского рубильника (`admin_enabled = is_module_admin_enabled(cfg, key)`);
     - пользовательское включение (`config_enabled` по соответствующим флагам `BotConfig`);
     - вычисленный статус `state` (приоритет: `maintenance` -> `disabled_by_admin` -> `paused` -> `sleeping` -> `running` -> `cooldown` -> `disabled` -> `error` -> `idle`);
     - `next_run_at` из `scheduler.get_job(job_id).next_run_time` (и/или `controller.worker_status`);
     - `runs_24h` и `errors_24h` из быстрой агрегации `ActionLog` за последние 24 часа;
     - текущий `interval_minutes` из триггера джобы `APScheduler` (или БД для `status_guard`).
4. **Действия управления в `web/admin_routes.py`:**
   - `GET /api/v1/admin/overview` - сводка системы (`is_paused`, `night_mode_active`, `maintenance`, `app_version`, счетчики модулей, список модулей, сводка предохранителей).
   - `POST /api/v1/admin/master-switch` (`{"paused": bool}`) - переключает `BotConfig.is_paused`, синхронизирует `bot_context`, логирует в `AdminAuditLog`, при `paused=False` мягко пробуждает активные воркеры.
   - `POST /api/v1/admin/modules/{key}/toggle` (`{"enabled": bool}`) - добавляет/удаляет `key` в `BotConfig.admin_disabled_modules` (для `status_guard` синхронно обновляет `status_guard_enabled` при включении/выключении, если нужно, либо четко разделяет админ-рубильник и внутренний тумблер), пишет `AdminAuditLog`.
   - `POST /api/v1/admin/modules/{key}/run` - запускает внеочередной цикл модуля в фоне через `asyncio.create_task` (с проверкой, что модуль не занят), пишет `AdminAuditLog`.
   - `PATCH /api/v1/admin/modules/{key}/interval` (`{"intervalMinutes": int}`, `1..1440`) - перенастраивает триггер `APScheduler` на лету (для `status_guard` также сохраняет в `BotConfig.status_guard_interval_minutes`), пишет `AdminAuditLog`.

### 3.4. Панель предохранителей (`GET /api/v1/admin/guards`, `POST /api/v1/admin/guards/{guard_key}/reset`)
1. `GET /api/v1/admin/guards` возвращает нормализованный массив предохранителей `guards: [...]`, где у каждого объекта есть `key`, `title`, `status` (`ok` | `tripped` | `cooldown`), `reason`, `details`, `can_reset`:
   - `server_health` - состояние `server_health_monitor`;
   - `katala_guard` - запись `KatalaGuardState` (`rubles_guard_tripped`, `guard_reason`, `last_free_day_msk`);
   - `game_guard_poker`, `game_guard_fartovy`, `game_guard_wheel` - записи `GameGuardState`;
   - `boss_buy_blocklist` - список заблокированных сегодня боссов в `BotConfig.boss_buy_blocklist`;
   - `status_guard_cooldown` - остаток куллдауна `status_guard_worker._cooldown_until`;
   - `friend_outreach_guard` - куллдаун/лимит на `friend_outreach_worker` (если активен)[cite: 14, 16].
2. `POST /api/v1/admin/guards/{guard_key}/reset` сбрасывает соответствующий предохранитель (в БД и/или в памяти воркера/монитора) и фиксирует действие в `AdminAuditLog`.

### 3.5. Перенос и исправление `StatusGuard`
1. `workers/status_guard_worker.py`:
   - В `run_cycle(self, force: bool = False)` добавить проверку `is_night_mode_active(cfg)` сразу после проверки `is_paused`:
     ```python
     if not force and is_night_mode_active(cfg):
         return {"status": "skipped", "reason": "night_mode"}
     ```
2. `core/scheduler.py` и `main.py`:
   - В `create_scheduler(...)` добавить параметр `status_guard_interval_minutes: int = 10` (clamped `1..1440`) и использовать его при регистрации `status_guard_worker_{acc_id}`[cite: 15].
   - В `main.py` перед вызовом `create_scheduler(...)` загрузить `cfg = await get_or_create_config(account.id, get_engine())` и передать `status_guard_interval_minutes=cfg.status_guard_interval_minutes`[cite: 18].
   - В `SchedulerController.shutdown()` добавить `self._immediate_status_guard_task` в список отменяемых задач[cite: 15].
   - В `main.py` в ветке `if once_mode:` добавить `await status_guard_worker.run_cycle()`[cite: 18].
3. `web/admin_routes.py`:
   - В `PATCH /api/v1/admin/status-guard` при `updates.get("status_guard_enabled") is True` или изменении `status_guard_text` при активном модуле вызывать `ctrl.trigger_status_guard_now()`[cite: 18].
   - Записывать в `AdminAuditLog` изменения в `PATCH /admin/status-guard`, `POST /admin/status-guard/sync` и `POST /admin/status-guard/apply`.

### 3.6. Изолированный фронтенд админки (`web/static/admin/*`)
1. **Динамический базовый префикс (поддержка `/admin` и `/prison/admin/`):**
   ```javascript
   function getAdminBasePrefix() {
     const path = window.location.pathname || "/";
     const idx = path.lastIndexOf("/admin");
     if (idx <= 0) return "";
     return path.slice(0, idx);
   }
   ```
   - Все API-вызовы идут через `adminFetch(endpoint, opts)` на `${BASE_PREFIX}/api/v1/admin${endpoint}` с `credentials: "same-origin"` (чтобы браузер автоматически слал `HttpOnly` cookie).
   - Подключение `admin.css` и `admin.js` в `web/static/admin/index.html` сделать корректным для обоих путей (например, через относительные пути или подстановку базового префикса сервером при отдаче `GET /admin` - проверить оба сценария: `/admin` без слэша, `/admin/`, `/prison/admin`, `/prison/admin/`!).
2. **Структура интерфейса (`web/static/admin/index.html`, `admin.css`, `admin.js`):**
   - **Экран входа (`#admin-login-view`)**: минималистичная карточка по центру, поле ввода пароля/токена, кнопка «Войти», блок ошибок (включая сообщение про 429 rate-limit). Показывается, если `GET /api/v1/admin/auth/me` вернул `401`/`403`.
   - **Панель управления (`#admin-app-view`)**:
     - Верхний бар: логотип/название `PrisonBot Control Plane`, версия сборки, статус связи (при обрыве - красный fail-safe баннер «Нет связи с сервером» с блокировкой рубильников), глобальный **Master Kill-Switch** (открывает модальное окно подтверждения), кнопка «Обновить», кнопка «Выйти».
     - Навигация по 4 вкладкам: **«Модули»**, **«Предохранители»**, **«Мысль персонажа»**, **«Журнал аудита»**.
     - **Вкладка «Модули»**: адаптивная сетка (2-3 колонки на десктопе, 1 на мобильном) карточек всех 9 воркеров с цветовым бейджем состояния, временем последнего и следующего запуска, длительностью, счетчиком `24ч (успешно / ошибки)`, последней ошибкой, админ-тумблером вкл/выкл, настройкой интервала (где поддерживается) и кнопкой «Запустить».
     - **Вкладка «Предохранители»**: карточки всех Circuit Breakers с понятным статусом, причиной срабатывания и кнопкой «Сбросить» (с подтверждением).
     - **Вкладка «Мысль персонажа»**: перенесенный и полностью рабочий блок `#admin-status-guard-card` (тумблер, «Считать из игры», поле ввода со счетчиком `0 / 55`, интервал, дата последнего восстановления, «Сохранить настройки», «Применить сейчас»).
     - **Вкладка «Журнал аудита»**: компактная таблица последних действий админа (время МСК, кто, действие, цель, детали изменений).
   - Строго **0 Unicode Emoji** - только чистые векторные SVG-иконки.
3. **Очистка пользовательского WebApp и Cache-Busting:**
   - Удалить `#admin-status-guard-card` из `web/static/index.html` и функции `loadAdminStatusGuard` / `initAdminStatusGuardControls` / `sgCard` из `web/static/app.js`[cite: 18].
   - В `web/static/sw.js` явно пропускать запросы, чей `pathname` содержит `/admin` или `/static/admin/` или `/api/v1/admin/`.
   - Синхронно поднять `ASSET_VERSION` в `web/static/index.html` и `web/static/app.js`, обновить имя кэша в `web/static/sw.js` и проверки версий в тестах.
   - Обновить `RELEASE_NOTES.md`:
     ```markdown
     <!-- bump: minor -->
     Добавлена отдельная админ-панель управления с входом по защищенной сессии, пультом включения и запуска всех модулей, панелью предохранителей, журналом аудита и обновленным контролем мысли персонажа.
     ```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_admin_panel.py` и обновить `tests/test_status_guard_worker.py`:

1. **Авторизация и безопасность (`tests/test_admin_panel.py`):**
   - `GET /admin` и `GET /admin/` возвращают `200 OK` с `text/html` и `Cache-Control: no-store`.
   - `POST /api/v1/admin/auth/login` с верным `WEB_ADMIN_TOKEN` возвращает `200`, устанавливает `HttpOnly; SameSite=Strict` cookie `prisonbot_admin_session`, после чего `GET /api/v1/admin/auth/me` и `GET /api/v1/admin/overview` работают **только по cookie** (без `X-Admin-Token`).
   - `POST /api/v1/admin/auth/logout` очищает cookie, последующий `GET /api/v1/admin/overview` возвращает `403`.
   - Анти-брутфорс: 5 неверных попыток входа с одного IP -> 6-я попытка возвращает `429 Too Many Requests`.
   - Не-админский пользователь (валидный Telegram `initData` с чужим `user_id` или `ADMIN_TG_ID=0`) получает `403 Forbidden` на всех маршрутах `/api/v1/admin/*`.
2. **`ModuleRegistry`, Master Switch, предохранители и аудит (`tests/test_admin_panel.py`):**
   - `GET /api/v1/admin/overview` возвращает все 9 модулей с корректными полями паспорта.
   - `POST /api/v1/admin/modules/routine/toggle` (`enabled=False`) добавляет `"routine"` в `BotConfig.admin_disabled_modules`, после чего `ModuleRegistry.run_managed("routine", ...)` пропускает выполнение воркера со статусом `disabled_by_admin` (не стирая пользовательские флаги `auto_business` и др.).
   - `POST /api/v1/admin/master-switch` переключает `is_paused` и пишет запись в `AdminAuditLog`.
   - `GET /api/v1/admin/guards` отражает сработавший `KatalaGuardState` / `boss_buy_blocklist` / `status_guard_cooldown`, а `POST /api/v1/admin/guards/{key}/reset` сбрасывает их и логирует в `AdminAuditLog`.
   - `GET /api/v1/admin/audit` возвращает историю выполненных админ-действий.
3. **Фиксы `StatusGuard` (`tests/test_status_guard_worker.py`, `tests/test_admin_panel.py`):**
   - Ночной режим сна (`sleep_mode_enabled=True` в активный ночной час МСК) -> `StatusGuardWorker.run_cycle()` возвращает `{"status": "skipped", "reason": "night_mode"}`.
   - `create_scheduler(..., status_guard_interval_minutes=25)` регистрирует задачу с интервалом `25` минут (не `10`).
   - `PATCH /api/v1/admin/status-guard` с `enabled=True` вызывает `trigger_status_guard_now()`.
   - `SchedulerController.shutdown()` отменяет `_immediate_status_guard_task`.
   - `#admin-status-guard-card` присутствует в `web/static/admin/index.html` и удален из пользовательского `web/static/index.html`.
4. **Проверка синтаксиса, отсутствия эмодзи и регрессий:**
   - `node --check web/static/admin/admin.js`, `node --check web/static/app.js`, `node --check web/static/sw.js`.
   - 0 Unicode Emoji в `web/static/admin/index.html`, `web/static/admin/admin.js`, `web/static/index.html`, `web/static/app.js`.
   - `#drawer` / `#sidebar` не изменен.
   - Полный `python -m pytest -q tests/` - `0` падений.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Бэкенд-модели, аудит и cookie-авторизация (`core/models.py`, `core/database.py`, `web/auth.py`)**:
  - Добавить `BotConfig.admin_disabled_modules` (с безопасной `ALTER TABLE` миграцией в `init_db()`), модель `AdminAuditLog`, хелперы `log_admin_action` и `is_module_admin_enabled`.
  - Реализовать в `web/auth.py` подписанную `HttpOnly` cookie `prisonbot_admin_session`, rate-limiter логина, `get_admin_actor` и обновить `is_admin_request` / `require_admin`.
- [ ] **Шаг 2. `ModuleRegistry`, фиксы `StatusGuard` и планировщик (`core/module_registry.py`, `workers/status_guard_worker.py`, `core/scheduler.py`, `main.py`)**:
  - Реализовать `ModuleRegistry` для всех 9 воркеров с оберткой `run_managed`, сбором статусов/таймеров из `APScheduler` и 24ч метрик из `ActionLog`.
  - Починить `StatusGuard`: учет ночного сна, восстановление `status_guard_interval_minutes` при старте, отмена `_immediate_status_guard_task` в `shutdown()`, запуск в `main.py --once`.
- [ ] **Шаг 3. Изолированный роутер админки (`web/admin_routes.py`, `web/app.py`, `web/routes.py`)**:
  - Создать `web/admin_routes.py` со всеми эндпоинтами `/api/v1/admin/auth/*`, `/overview`, `/master-switch`, `/modules/*`, `/guards/*`, `/audit` и перенесенными `/status-guard*` (с триггером немедленной проверки при включении и записью в `AdminAuditLog`).
  - Подключить роутеры и HTML-выдачу `GET /admin`, `GET /admin/` в `web/app.py`, убрать дубли `/admin/status-guard*` из `web/routes.py`.
- [ ] **Шаг 4. Фронтенд `/admin`, очистка пользовательского WebApp и `sw.js` (`web/static/admin/*`, `web/static/index.html`, `web/static/app.js`, `web/static/sw.js`, `RELEASE_NOTES.md`)**:
  - Сверстать `web/static/admin/index.html`, `admin.css`, `admin.js` (0 Emoji, поддержка `/admin` и `/prison/admin/`, экран входа, Master Switch с подтверждением, сетка модулей, предохранители, `StatusGuard`, журнал аудита, fail-safe баннер потери связи).
  - Удалить скрытую карточку `#admin-status-guard-card` из пользовательских настроек `web/static/index.html` и `web/static/app.js` (не трогая `#drawer`).
  - Исключить `/admin` и `/api/v1/admin` из `web/static/sw.js`, синхронно поднять `ASSET_VERSION` и кэш SW, обновить `RELEASE_NOTES.md` с `<!-- bump: minor -->`.
- [ ] **Шаг 5. Тестирование, проверка целостности и чистая подготовка к `git push`**:
  - Написать `tests/test_admin_panel.py` и обновить `tests/test_status_guard_worker.py` (и проверки версий статики, если требуется).
  - Проверить целостность `web/static/app.js`, `web/static/admin/admin.js`, 0 Emoji в Web UI, нетронутость `#drawer`, прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`).
  - Очистить временные файлы и кэши (`.pytest_cache`, `__pycache__`), проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете указать URL-адреса доступа (локально и за Nginx `/prison/admin/`), перечень новых эндпоинтов, результаты тестов и рекомендованное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/admin/admin.js
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_admin_panel.py tests/test_status_guard_worker.py tests/test_web_api.py tests/test_web_endpoints.py tests/test_ui_theme.py
python -m pytest -q tests/
git status --short
```