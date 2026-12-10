# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ГЛОБАЛЬНЫЙ ТРЕКЕР СЕЗОННЫХ СОБЫТИЙ, ЗАЩИТА ОТ 404/ТЕХРАБОТ (САНКИ) И ПЕРСИСТЕНТНОЕ ХРАНЕНИЕ ЛИМИТА СЛОТОВ В POSTGRESQL

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / APScheduler / Vanilla JS / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, 2 ГБ VPS, `657 passed`):**
- `10.12.2026` после обновления игрового сервера завершилось временное событие **«Санки»**, и эндпоинт `/api/sani/state` начал возвращать `HTTP 404 Not Found`. Кроме того, во время самих техработ `http_client.py` выбрасывал `GameMaintenanceError`.
- В результате вскрылись 3 системные проблемы, которые нужно решить комплексно и на многопользовательском уровне:
  1. **Отсутствие глобального контроля жизненного цикла временных событий:** после окончания «Санок» модули бота и фронтенд продолжают дергать `/api/v1/sled/state` -> `/api/sani/state`, получая `HTTP 404` -> необработанный `HTTP 500` и массовый спам ошибками в Telegram админу. Нужен глобальный модуль отслеживания активности и таймингов сезонных событий (автоотключение по таймеру окончания или `404`, мягкое уведомление админа о старте/окончании или появлении нового события, скрытие/заглушка в UI без ошибок).
  2. **Необработанные `GameMaintenanceError` и `HTTPStatusError (404)` в FastAPI:** во время техработ игрового сервера `GET /api/v1/sled/state` и `web/routers/bosses.py` падают с `HTTP 500` и засыпают Telegram-уведомлениями `[НОВАЯ ОШИБКА]` / `[HTTP 500]`, хотя техработы - это штатное состояние, которое должно отдаваться клиенту чисто (без 500 и без ложных алертов).
  3. **Сброс количества слотов при перезапуске/деплое:** изменение лимита свободных слотов через админку не сохраняется персистентно в PostgreSQL 18 и при каждом обновлении или рестарте откатывается к дефолтному значению `10`, из-за чего новые пользователи могут упираться в лимит.

**Жесткие ограничения:**
- **Многопользовательская эффективность:** проверка жизненного цикла событий должна быть **глобальной** (1 проверка на всю платформу, а не отдельный опрос от каждого аккаунта). При неактивном событии `SledWorker` и `LiveStateHub` обязаны делать **0 сетевых запросов** к `/api/sani/*`.
- **Никакого спама в Telegram при техработах и завершенных событиях:** `GameMaintenanceError` и `404` завершенного события не должны генерировать `HTTP 500` и `[НОВАЯ ОШИБКА]`.
- **Обратная совместимость:** не ломать существующие модули, админ-панель, онбординг и тесты `test_sled.py` (обновить/дополнить их корректно с учетом жизненного цикла события).
- При изменении JS проверить синтаксис через `node --check` и актуальность `ASSET_VERSION` / `sw.js`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: minor -->`) и рекомендованном commit-сообщении использовать строго нейтральные пользовательские формулировки без технических терминов; в админке не использовать эмодзи (`test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Персистентное хранилище глобальных настроек платформы и лимита слотов (`core/models.py`, `core/db/migrations.py`, `core/db/accounts_repo.py`, `web/admin_routes.py`)
1. В `core/models.py` и `core/db/migrations.py` добавить таблицу `platform_settings` (идемпотентная миграция):
   - `key`: `String(64)`, primary key.
   - `value`: `Text`, `nullable=False` (хранит строку или JSON).
   - `updated_at`: `DateTime(timezone=True)`, `nullable=False`.
2. Реализовать универсальные функции чтения/записи (`get_platform_setting`, `set_platform_setting`, `get_max_slots`, `set_max_slots`) с атомарным PostgreSQL `ON CONFLICT (key) DO UPDATE`:
   - При старте приложения (`main.py` / `web/app.py` / `LifecycleManager`) значение `max_slots` читается из `platform_settings` и синхронизируется в рантайм (`settings.MAX_ACCOUNTS` / менеджер слотов).
   - Если запись `max_slots` есть в БД - она **всегда имеет приоритет** над дефолтным `10` из `.env` / `config.py`, переживая любые перезапуски, деплои и аварийные падения.
   - Если записи в БД еще нет - используется дефолт из конфигурации (`settings.MAX_ACCOUNTS`).
3. В админ-панели (`web/admin_routes.py` и `web/static/admin/admin.js`):
   - Найти все точки чтения и изменения лимита слотов (включая `onboarding.py`, `accounts_repo.py`, `admin_routes.py`) и перевести их на единый источник истины (`get_max_slots` / `set_max_slots`).
   - При изменении количества слотов в админке значение атомарно записывается в PostgreSQL `platform_settings` и мгновенно применяется без перезапуска сервиса.
   - Валидировать диапазон (например, от `1` до `1000`, не ниже текущего числа активных аккаунтов или с четким предупреждением).

### 1.2. Глобальный модуль жизненного цикла сезонных событий (`core/event_lifecycle.py`)
1. Создать единый сервис `EventLifecycleService` (`core/event_lifecycle.py`), хранящий состояние событий в `platform_settings` (ключ `seasonal_events_state`, JSON) + быстрый in-memory кэш:
   - Для каждого известного события (базовый реестр включает `sled` - «Санки», эндпоинт `/api/sani/state`) хранятся поля:
     - `event_key`, `title`;
     - `is_active`: `bool`;
     - `ends_at_utc`: `Optional[str]` (ISO-таймстамп окончания из API игры `activeUntil` / `endsAtUtc`, если приходил);
     - `status_reason`: `"active"` | `"ended_by_timer"` | `"endpoint_404"` | `"inactive_flag"` | `"manual_disabled"`;
     - `last_checked_at`: ISO-таймстамп;
     - `manual_override`: `Optional[bool]` (возможность ручного включения/выключения админом).
2. **Автоматическое определение окончания события:**
   - При каждом успешном ответе `/api/sani/state` (если событие активно) извлекать и сохранять `ends_at_utc` (`activeUntil` / `endsAt`).
   - Если текущее время `now_utc >= ends_at_utc` -> автоматически переводить событие в `is_active = False` (`ended_by_timer`) без единого лишнего запроса к серверу игры.
   - Если сервер игры вернул `HTTP 404` / `HTTP 410` или `{"active": false}` -> немедленно переводить событие в `is_active = False` (`endpoint_404` / `inactive_flag`) и сохранять в БД.
   - При переходе состояния `active -> inactive` отправить **однократное** информационное уведомление админу в Telegram: *«Событие "Санки" завершено (причина: ...). Фоновый опрос и раздел автоматически переведены в режим ожидания.»*
3. **Глобальная проверка старта событий и обнаружения новинок (1 раз на платформу):**
   - Зарегистрировать в `core/lifecycle_manager.py` **единую глобальную задачу** `global_event_lifecycle_check` с редким интервалом (например, раз в **2 часа**, 1 запрос на всю платформу через активный аккаунт с приоритетом админа):
     - Проверяет известные события из реестра (если `is_active=False` и нет `manual_override=False` - делает 1 легкий запрос; если событие снова ожило и вернуло `200 OK` с `active=True` -> автоматически включает `is_active=True` и шлет 1 уведомление админу).
     - Анализирует ответ `init_player` / `player/me` на появление новых неизвестных ключей/флагов сезонных событий (например, `event`, `activeEvents`, `seasonalEvent`, новые `eventId`), и при обнаружении неизвестного активного события отправляет однократное уведомление админу в Telegram (с дедупликацией по ключу в `platform_settings`), чтобы админ мог оперативно подключить его вручную.
4. **Чистая работа воркеров, API и UI при неактивном событии:**
   - `workers/sled_worker.py`: перед любым запросом проверяет `event_lifecycle.is_event_active("sled")`. Если `False` - немедленно выходит (`0` сетевых запросов, без ошибок и предупреждений в лог).
   - `core/state_hub.py` / `core/scheduler.py`: не опрашивают `/api/sani/state`, если `sled` неактивен.
   - `client/api/sled.py` и `web/routers/sled.py`:
     - При `is_event_active("sled") == False` эндпоинт `GET /api/v1/sled/state` сразу (без запроса в игру) возвращает `HTTP 200 OK` с чистым JSON:
       `{"active": False, "ended": True, "event_key": "sled", "reason": "...", "message": "Событие «Санки» завершено"}`.
     - Если запрос все же дошел до `/api/sani/state` и получил `HTTP 404` / `410` - `SledAPI` / роутер перехватывает его, вызывает `event_lifecycle.mark_event_ended("sled", "endpoint_404")` и возвращает тот же чистый `HTTP 200 OK` (`active: False, ended: True`) вместо `HTTP 500`!
     - Для POST-действий в `web/routers/sled.py` (гонка, покупка, апгрейд) при неактивном событии возвращать чистый `HTTP 409` / `400` с понятным сообщением *«Событие "Санки" завершено»* (без `500`).
   - Фронтенд (`web/static/js/sled.js`, `web/static/app.js`, `web/static/js/live_sse.js`):
     - Получать список активных событий (в `GET /api/v1/state` -> `seasonal_events` или при ответе `sled/state` с `ended: true`).
     - Если событие `sled` завершено (`active: false`): автоматически скрывать кнопку/вкладку «Санки» в навигации (либо показывать аккуратную заглушку «Событие завершено» при прямом переходе) и полностью останавливать любые фоновые запросы к `/api/v1/sled/state`.
   - Админ-панель (`web/admin_routes.py`, `web/static/admin/admin.js`):
     - Добавить компактный блок/эндпоинты управления сезонными событиями (`GET /admin/events`, `POST /admin/events/{event_key}/state` для ручного включения/выключения/сброса и принудительной проверки).

### 1.3. Глобальная корректная обработка техработ игрового сервера (`GameMaintenanceError`)
1. В `web/app.py` добавить глобальный обработчик исключений `@app.exception_handler(GameMaintenanceError)`:
   - Возвращает `JSONResponse(status_code=503, content={"detail": "Игровые сервера на технических работах", "maintenance": True, "active": False})`.
   - **НЕ** логирует traceback как `ERROR` / `Unhandled server exception` и **НЕ** отправляет `[НОВАЯ ОШИБКА]` / `[HTTP 500]` в Telegram-алерты админа (только `logger.info` или `logger.debug`).
2. В `web/routers/bosses.py` (и проверить другие роутеры в `web/routers/`):
   - При перехвате `GameMaintenanceError` не писать `logger.error("Error fetching boss live data: ...")` (что вызывает спам `[НОВАЯ ОШИБКА]` в Telegram) - обрабатывать штатно через `logger.info` и отдавать аккуратный ответ с флагом `maintenance: True` (или пробрасывать в глобальный `503`-хендлер).

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые и создаваемые файлы
- `core/models.py` - ORM-модель `PlatformSetting` (`platform_settings`).
- `core/db/migrations.py` - идемпотентное создание таблицы `platform_settings`.
- `core/db/accounts_repo.py` (или `core/db/config_repo.py`) - функции `get_platform_setting`, `set_platform_setting`, `get_max_slots`, `set_max_slots` с атомарным PostgreSQL upsert.
- `core/event_lifecycle.py` (новый) - глобальный `EventLifecycleService` (трекинг таймингов, авто-отключение по `ends_at` и `404`, редкая глобальная проверка старта/новых событий, дедуплицированные уведомления админу).
- `core/lifecycle_manager.py` - загрузка `max_slots` и `event_lifecycle` из БД при старте + регистрация глобальной задачи `global_event_lifecycle_check`.
- `web/app.py` - глобальный `@app.exception_handler(GameMaintenanceError)` -> чистый `503` без спама `[HTTP 500]`.
- `web/routers/sled.py`, `client/api/sled.py`, `workers/sled_worker.py`, `core/state_hub.py` - интеграция с `EventLifecycleService`, чистый возврат `200 {"active": False, "ended": True}` при `404`/окончании, 0 запросов при неактивном событии.
- `web/routers/bosses.py`, `web/routers/system.py` - штатная обработка `GameMaintenanceError` без `logger.error` и передача `seasonal_events` в `/api/v1/state`.
- `web/admin_routes.py`, `web/static/admin/admin.js` - персистентное сохранение слотов в PostgreSQL + управление/статус сезонных событий (без эмодзи).
- `web/static/js/sled.js`, `web/static/app.js` - авто-скрытие/заглушка завершенного события «Санки» и остановка лишних запросов.
- `tests/test_events_lifecycle_and_slots.py` - новый файл с регрессионными тестами.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: minor -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Жизненный цикл сезонного события (`core/event_lifecycle.py`)
```text
Активное событие (sled):
  ├── Успешный ответ /api/sani/state -> обновляет ends_at_utc в platform_settings
  ├── Условие окончания:
  │     ├── now_utc >= ends_at_utc -> mark_ended("ended_by_timer")
  │     └── HTTP 404 / 410 или active=false -> mark_ended("endpoint_404" / "inactive_flag")
  └── После перехода active -> inactive:
        ├── Сохраняется в PostgreSQL platform_settings (переживает рестарты)
        ├── 1 уведомление админу в Telegram
        ├── SledWorker + LiveStateHub -> 0 сетевых запросов
        ├── GET /api/v1/sled/state -> HTTP 200 {"active": False, "ended": True} (0 ошибок 500)
        └── UI -> скрывает вкладку «Санки» / показывает заглушку без поллинга

Глобальная проверка (1 раз в 2 часа на всю платформу):
  ├── Проверяет, не стартовало ли событие снова (при 200 + active=True -> авто-включение + TG админу)
  └── Проверяет init_player на неизвестные ключи новых событий -> 1 уведомление админу в TG
```

### 3.2. Персистентный лимит слотов (`platform_settings`)
```text
Админ меняет слоты (например 10 -> 25):
  ├── UPSERT platform_settings (key="max_slots", value="25") в PostgreSQL 18
  ├── Немедленное обновление runtime-лимита (settings.MAX_ACCOUNTS = 25)
  └── После рестарта / деплоя / падения:
        └── Startup читает platform_settings["max_slots"] -> снова 25 (не откатывается к 10!)
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: minor -->
Добавлено автоматическое отслеживание сроков временных событий с корректным отключением после их завершения, устранены лишние ошибки во время технических работ игрового сервера, а настройки лимита слотов теперь надежно сохраняются после перезапусков.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_events_lifecycle_and_slots.py`):**
   - **Персистентность слотов:** `set_max_slots(25)` сохраняет значение в `platform_settings`, имитация «рестарта» (сброс in-memory `settings.MAX_ACCOUNTS = 10` и повторная загрузка из БД) восстанавливает `25`, а не `10`; проверка доступности слотов использует именно `25`.
   - **Завершение события по `404`:** при ответе `404 Not Found` от `/api/sani/state` вызов `GET /api/v1/sled/state` возвращает `HTTP 200 OK` (`active: False, ended: True`), событие помечается неактивным в `platform_settings`, а последующие вызовы `SledWorker` и `GET /api/v1/sled/state` делают **0 сетевых запросов** к игровому серверу.
   - **Завершение события по таймеру `ends_at_utc`:** если `ends_at_utc` в прошлом, событие автоматически считается завершенным без единого HTTP-запроса.
   - **Обработка `GameMaintenanceError`:** `GET /api/v1/sled/state` и `web/routers/bosses.py` при `GameMaintenanceError` не падают с `HTTP 500` (возвращают чистый `503` / штатный ответ `maintenance: True`) и не триггерят `logger.error` / алерты `[НОВАЯ ОШИБКА]`.
   - **Админ-управление событиями:** `GET /admin/events` и ручное переключение статуса события сохраняются в БД.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/app.js`
   - `node --check web/static/js/sled.js`
   - `node --check web/static/admin/admin.js`
   - `node --check web/static/sw.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `test_sled.py` -> все тесты зеленые.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Персистентные настройки платформы и слоты (`core/models.py`, `core/db/migrations.py`, `core/db/accounts_repo.py`, `web/admin_routes.py`, `core/lifecycle_manager.py`)**:
  - Добавить таблицу `platform_settings`, атомарные `get_max_slots` / `set_max_slots` и загрузку при старте сервиса.
  - Перевести изменение и проверку лимита слотов на PostgreSQL, чтобы значение никогда не откатывалось к `10` после рестарта/деплоя.
- [ ] **Шаг 2. Глобальный `EventLifecycleService` (`core/event_lifecycle.py`, `core/lifecycle_manager.py`)**:
  - Реализовать трекинг активности и таймингов (`ends_at_utc`, `404`, `active: false`), сохранение в `platform_settings`, однократные TG-уведомления админу о завершении/старте/новых событиях и единую глобальную задачу проверки раз в 2 часа.
- [ ] **Шаг 3. Защита от `404` и `GameMaintenanceError` (`web/app.py`, `web/routers/sled.py`, `client/api/sled.py`, `workers/sled_worker.py`, `web/routers/bosses.py`, `core/state_hub.py`)**:
  - Добавить глобальный обработчик `GameMaintenanceError` (`503`, без 500 и без спама в Telegram).
  - Перевести `sled` на `EventLifecycleService` (0 запросов после завершения, `200 {"active": False, "ended": True}` на `/api/v1/sled/state`).
  - Скрывать/показывать заглушку для завершенного события «Санки» в `web/static/js/sled.js` и `web/static/app.js`; добавить блок статуса событий в админке.
- [ ] **Шаг 4. Релиз-ноты, тесты и финальный отчет**:
  - Проверить `ASSET_VERSION` / `sw.js`, обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`), не трогая `version.json`.
  - Создать `tests/test_events_lifecycle_and_slots.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты всех проверок и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/js/sled.js
node --check web/static/admin/admin.js
node --check web/static/sw.js
python -m pytest -v tests/test_events_lifecycle_and_slots.py tests/test_sled.py tests/test_admin_panel.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```