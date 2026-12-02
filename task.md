# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 3Д - ПОЛНАЯ ИЗОЛЯЦИЯ МУЛЬТИАККАУНТА (ДЕЛЬТЫ, КАТАЛА, КЭШ, `LiveStateHub`), ФИКС QR И ТЕЛЕФОНА, РЕБРЕНДИНГ В `ОБЩАК БОТ` (`ObwakBot`) И ФИКС КД `kneeEar`

Ты выступаешь в роли Senior Principal Full-Stack & Distributed Systems архитектора (Python / AsyncIO / FastAPI / Telethon / PostgreSQL 18 / Vanilla JavaScript / Pytest).

Боевой тест на двух одновременно работающих аккаунтах (`#1` и `#2`) на PostgreSQL 18.7 подтвердил стабильность параллельного исполнения, но выявил 5 конкретных проблем, которые необходимо полностью устранить до публичного открытия сервиса:
1. **Утечка данных и дельт между аккаунтами:** у нового аккаунта `#2` дельты ресурсов отображаются в огромный минус (считаются относительно утреннего баланса аккаунта `#1`), при первом входе на 1-2 секунды мелькает кэш админской статистики, Катала у `#2` ошибочно берет суточный лимит `#1` из БД, а wakeup-сигналы `LiveStateHub` синхронно дергают `boss_worker` сразу у обоих аккаунтов.
2. **QR-авторизация:** после сканирования QR ничего не происходит (короткий `wait(timeout=0.15)` пропускает `UpdateLoginToken` и не обновляет протухший токен), а кнопка «Открыть ссылку в Telegram» внутри Mini App WebView не работает.
3. **Ввод телефона:** формат без `+7` (например, `9997549818` или `89997549818`) отклоняется вместо умной нормализации.
4. **Ребрендинг и динамическая `app_version` в Telegram:** переименовать видимый интерфейс в **Общак Бот** (`ObwakBot`), включая боковую панель меню, `<title>`, тексты онбординга и метаданные устройства Telethon (`device_model="ObwakBot"`, `system_version="Web"`, динамическая `app_version` из `core/version.py`).
5. **Фикс КД авто-рукопашки `kneeEar`:** в `workers/boss_worker.py` бот повторно пытается ударить `kneeEar` при активном серверном КД (`HTTP 400: Перезарядка kneeear`).

**Жесткие ограничения и правила безопасности:**
- **НЕ трогать инфраструктурные пути и системные имена:** `/opt/prisonbot`, `prisonbot.service`, имя БД `prisonbot` / `prisonbot_test`, Nginx-префикс `/prison/` и структуру GitHub Actions НЕ менять. Ребрендинг касается только видимых пользователю текстов, заголовков, меню и `device_model` в Telethon.
- **Zero Regression для всех 478+ тестов и основного аккаунта `#1`:** миграция `daily_resource_snapshots` на составной ключ `(account_id, day_msk)` обязана сохранить уже существующие строки аккаунта `#1` в PostgreSQL без потери данных.
- **Запрет Emoji в UI:** во всех файлах `web/static/index.html` и `web/static/js/*.js` строго запрещены символы Emoji и пустые `<button></button>` (`tests/test_ui_theme.py` обязан проходить).
- **Секреты не логируются:** номера телефонов (в полном виде), коды подтверждения, 2FA-пароли, `qr_url`, `initData` и токены не должны попадать в логи.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- **НЕ менять** `version.json` вручную.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели, названий БД и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Полная изоляция БД, кэшей и событий по `account_id`:**
   - **`daily_resource_snapshots` и `_last_known_resources` (`core/db/migrations.py`, `core/db/snapshots_repo.py`, `web/routers/*`):**
     - Добавить колонку `account_id INTEGER NOT NULL DEFAULT 1` в `daily_resource_snapshots` (если отсутствует) и перевести `PRIMARY KEY` с `(day_msk)` на `(account_id, day_msk)` в идемпотентной миграции `init_db()` (сохраняя все существующие строки с `account_id = 1`).
     - Заменить глобальный словарь `_last_known_resources` на per-account словарь `_last_known_resources_by_account: Dict[int, dict]`.
     - Прокинуть обязательный (с дефолтом `account_id: int = 1` для обратной совместимости старых вызовов) параметр `account_id` в `get_daily_resource_baseline`, `ensure_daily_resource_baseline`, `compute_daily_resource_deltas` и во все места их вызова (`web/routers/*`, `workers/*`).
     - **Инвариант для нового пользователя:** при первом входе нового аккаунта его текущие ресурсы фиксируются как базовый снимок за `day_msk` именно для его `account_id`, поэтому дельты в первый момент равны `0` (никаких минусов из чужого аккаунта!).
   - **Аудит и изоляция остальных таблиц (`katala_guard_state`, `game_guard_state`, `boss_battle_snapshots`, `monthly_tasks_schedule`, `core/models.py`, `client/api/katala.py`, `core/db/*`):**
     - Провести полный аудит всех таблиц в `core/models.py`, `core/db/*` и `client/api/katala.py` на предмет отсутствующего `WHERE ... account_id = :account_id` или отсутствующей колонки `account_id`.
     - Гарантировать, что `katala_guard_state` фильтрует и сохраняет состояние строго по `account_id` (аккаунт `#2` не видит суточный лимит аккаунта `#1`!).
     - Проверить `boss_battle_snapshots`, `game_guard_state`, `daily_interaction_targets`, `cached_raid_posts` и `monthly_tasks_schedule`: везде, где данные персональны для аккаунта, обеспечить строгую фильтрацию по `account_id` (для общих игровых таблиц вроде `monthly_tasks_schedule` убедиться, что личный `progress_value`/`status` не утекает между аккаунтами - добавить `account_id` в `PRIMARY KEY (account_id, year_month, day_num)` с сохранением записей `#1`!).
   - **Изоляция `LiveStateHub` и wakeup-колбэков (`core/state_hub.py`, `core/scheduler.py`, `core/lifecycle_manager.py`):**
     - Проверить регистрацию wakeup-колбэков (`register_wakeup_callback`, `register_on_first_subscriber`, `BattleWatcher`): событие или запрос для аккаунта `#1` должно будить воркеры **только** аккаунта `#1`, а не всех запущенных аккаунтов одновременно.
   - **Изоляция фронтенд-кэша `localStorage` (`web/static/js/live_sse.js`, `web/static/js/onboarding.js`, `web/static/app.js`):**
     - Привязать ключи кэширования состояния в `localStorage` / `sessionStorage` к текущему `account_id` (например, `obwak_state_cache_acc_<id>`).
     - При получении `GET /api/v1/account/me` (или сразу после успешного онбординга/переподключения): если сохраненный `last_account_id` не совпадает с текущим `account_id` - немедленно очищать старый UI-кэш состояния и не рендерить чужие цифры до прихода свежего ответа `/api/v1/state` текущего аккаунта.

2. **Исправление QR-авторизации и умная нормализация телефона (`core/onboarding.py`, `web/routers/accounts.py`, `web/static/js/onboarding.js`):**
   - **Фоновый QR-вход (`TelegramOnboardingManager`):**
     - Вместо короткого `qr_login.wait(timeout=0.15)` внутри HTTP-запроса `/poll` запускать долгоживущую фоновую `asyncio.Task` сразу при `start_qr_login(account_id)`:
       - задача вызывает `await qr_login.wait(timeout=28)` в цикле;
       - если токен истек (`asyncio.TimeoutError`) и flow еще жив (до общего TTL 300с) -> вызывает `await qr_login.recreate()`, перегенерирует `qr_url` и `qr_svg_data_uri` и обновляет состояние flow;
       - если пользователь отсканировал QR и требуется 2FA (`SessionPasswordNeededError`) -> переводит состояние flow в `awaiting_2fa` (не закрывая клиент);
       - если вход завершен успешно -> автоматически завершает игровой онбординг (`WebViewExtractor` -> `/api/auth/login` -> `/api/player/init` -> сохранение зашифрованных токенов и `session_name` -> `status="active"` -> `lifecycle_manager.start_account`), переводит состояние flow в `completed` и сохраняет итоговый payload.
     - Эндпоинт `POST /api/v1/account/connect/tg/qr/poll` становится мгновенным и неблокирующим: читает актуальное состояние flow (`awaiting_qr` с актуальным `qr_svg_data_uri`/`qr_url` на случай автообновления, `awaiting_2fa`, `completed`, `error`) или принимает `password` при `awaiting_2fa` и завершает вход.
     - В UI (`web/static/js/onboarding.js`):
       - заменить неработающую в WebView кнопку «Открыть ссылку в Telegram» на кнопку **«Скопировать ссылку»** (с копированием в буфер обмена и toast «Ссылка скопирована») + понятную короткую подсказку: «Отсканируйте QR-код на другом устройстве: Telegram -> Настройки -> Устройства -> Подключить устройство. Код обновляется автоматически.»;
       - при получении обновленного `qr_svg_data_uri` из `/poll` плавно обновлять картинку QR в DOM.
   - **Умная нормализация номера телефона (`normalize_phone_number(raw: str) -> str`):**
     - Реализовать единую функцию на бэкенде (`core/onboarding.py`) и дублирующую визуальную подсказку/подготовку на фронтенде (`web/static/js/onboarding.js`):
       - удаляет пробелы, скобки, дефисы, точки и прочий мусор;
       - `10` цифр (например, `9997549818` -> `+79997549818`);
       - `11` цифр, начинающихся с `8` (`89997549818` -> `+79997549818`);
       - `11` цифр, начинающихся с `7` (`79997549818` -> `+79997549818`);
       - явный международный формат с `+` (`+380...`, `+375...`, `+49...`, `+1...`) оставляет как `+<digits>` (валидация длины `10..15` цифр);
       - при некорректной длине (< 10 или > 15 цифр) возвращает понятную ошибку `OnboardingError("Проверьте номер телефона (например: +7 999 123-45-67 или 9991234567)")`.
   - **Динамическая `app_version` и бренд устройства в Telethon (`core/onboarding.py`, `client/webview.py`):**
     - Создать хелпер `get_telethon_client_metadata() -> dict` (например, в `core/version.py` или `client/webview.py`), возвращающий:
       - `device_model`: `"ObwakBot"`
       - `system_version`: `"Web"`
       - `app_version`: актуальная версия из `get_version_info()["version"]` (например, `"3.8.0"`, с fallback `"3.8.0"`).
     - Передавать `**get_telethon_client_metadata()` во все вызовы `TelegramClient(...)` в `core/onboarding.py` и `client/webview.py`.

3. **Ребрендинг видимого интерфейса в `Общак Бот` (`ObwakBot`):**
   - Обновить видимые названия в пользовательском интерфейсе:
     - `web/static/index.html`: `<title>Общак Бот</title>`, название/логотип в боковой панели меню (и мобильной шапке, если есть) -> **Общак Бот** (с подзаголовком/тегом `ObwakBot`, если подходит по стилю);
     - `web/static/js/onboarding.js`: упоминания названия сервиса в текстах экранов входа/очереди -> **Общак Бот** (`ObwakBot`);
     - `bot/handlers.py` / `bot/notifier.py` / `core/onboarding.py`: пользовательские приветствия и сообщения бота -> **Общак Бот** (`ObwakBot`).
   - Проверить, чтобы нигде не добавились Emoji, а все проверки в `tests/test_ui_theme.py` и `tests/test_web_endpoints.py` проходили чисто.
   - Синхронно обновить версии ассетов: `ASSET_VERSION = "20261202_03"` (`web/static/app.js`, `web/static/index.html`, `core/version.py`) и `ASSET_CACHE_NAME = "prisonbot-assets-v61"` (`web/static/sw.js`).

4. **Фикс КД авто-рукопашки `kneeEar` (`workers/boss_worker.py`):**
   - Проанализировать, почему в логе аккаунта `#1` для `kneeEar` бот вывел `Авто-рукопашка: удар kneeEar ГОТОВ (last=2026-12-02T04:24:18.23Z...)`, но игровой сервер ответил `HTTP 400: {"success":false,"message":"Перезарядка kneeear (осталось: 06:59:44)"}` (разница ровно ~8 часов КД при том, что остальные удары были на КД `25175s` / ~7 часов):
     - проверить таблицу/словарь длительностей КД рукопашных ударов и сопоставление регистра ключей (`kneeEar` vs `kneeear` / `lastUsedAt` / `cooldownSeconds` из `/api/boss/weapons`);
     - добавить обработку ответа `HTTP 400` с текстом `Перезарядка ... (осталось: HH:MM:SS)` - парсить оставшееся время и кэшировать локальный КД по `(account_id, weapon_key)`, чтобы бот не долбил этот удар повторно до истечения серверного КД.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/db/migrations.py`, `core/db/snapshots_repo.py`, `core/db/games_repo.py`, `core/models.py` - изоляция `daily_resource_snapshots`, `katala_guard_state`, `monthly_tasks_schedule` и аудит остальных таблиц по `account_id`.
- `client/api/katala.py`, `workers/routine_worker.py`, `web/routers/*` - передача `account_id` в `compute_daily_resource_deltas`, `katala` и смежные вызовы.
- `core/state_hub.py`, `core/scheduler.py`, `core/lifecycle_manager.py` - изоляция wakeup-колбэков и `BattleWatcher` строго по `account_id`.
- `core/version.py`, `client/webview.py`, `core/onboarding.py` - `get_telethon_client_metadata()`, фоновая `asyncio.Task` для QR-входа с автообновлением токена, `normalize_phone_number()`.
- `web/routers/accounts.py` - неблокирующий `/connect/tg/qr/poll` с поддержкой `completed` и обновленного `qr_svg_data_uri`.
- `workers/boss_worker.py` - фикс расчета КД `kneeEar` и кэширование серверного `Перезарядка ... (осталось: HH:MM:SS)`.
- `web/static/index.html`, `web/static/app.js`, `web/static/sw.js`, `web/static/js/onboarding.js`, `web/static/js/live_sse.js`, `bot/handlers.py` - ребрендинг в **Общак Бот** (`ObwakBot`), кнопка «Скопировать ссылку» для QR, подсказка/подготовка телефона, per-account `localStorage` кэш, бамп `ASSET_VERSION = "20261202_03"` и `prisonbot-assets-v61`.
- `tests/test_phase3e_isolation_and_auth_fixes.py` (новый файл тестов) + актуализация версий ассетов в затронутых тестах (`test_ui_theme.py`, `test_asset_cache.py`, `test_improvements_v2.py`, `test_pre_phase2_fixes.py`, `test_web_endpoints.py`).
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Миграция `daily_resource_snapshots` и `monthly_tasks_schedule` на `(account_id, ...)`
1. В `core/db/migrations.py` / `init_db()`:
   - Проверить наличие колонки `account_id` в `daily_resource_snapshots` через `sqlalchemy.inspect`:
     - если отсутствует -> выполнить:
       ```sql
       ALTER TABLE daily_resource_snapshots ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1;
       ALTER TABLE daily_resource_snapshots DROP CONSTRAINT IF EXISTS daily_resource_snapshots_pkey;
       ALTER TABLE daily_resource_snapshots ADD PRIMARY KEY (account_id, day_msk);
       ```
   - Аналогично для `monthly_tasks_schedule`:
     - если колонка `account_id` отсутствует -> добавить `account_id INTEGER NOT NULL DEFAULT 1` и обновить `PRIMARY KEY (account_id, year_month, day_num)`.
   - В `core/db/snapshots_repo.py`:
     - `INSERT INTO daily_resource_snapshots (account_id, day_msk, ...) VALUES (:account_id, :day_msk, ...) ON CONFLICT (account_id, day_msk) DO NOTHING`;
     - все `SELECT`, `UPDATE`, `DELETE` фильтруются по `WHERE account_id = :account_id AND day_msk = :day_msk`.

### 3.2. Фоновый QR-вход (`core/onboarding.py`)
```python
# Концептуальная схема фонового QR-flow:
# start_qr_login(account_id):
#   client = TelegramClient(session_path, api_id, api_hash, **get_telethon_client_metadata())
#   await client.connect()
#   qr_login = await client.qr_login()
#   flow.state = "awaiting_qr"
#   flow.qr_url = qr_login.url
#   flow.qr_svg_data_uri = _make_qr_svg(qr_login.url)
#   flow.bg_task = asyncio.create_task(_run_qr_wait_loop(flow))
#
# _run_qr_wait_loop(flow):
#   while not flow.cancelled and time.monotonic() < flow.expires_at:
#       try:
#           await flow.qr_login.wait(timeout=28.0)
#           # Успешное сканирование без 2FA -> завершаем игровой онбординг
#           flow.result = await _finalize_telethon_onboarding(flow)
#           flow.state = "completed"
#           return
#       except asyncio.TimeoutError:
#           await flow.qr_login.recreate()
#           flow.qr_url = flow.qr_login.url
#           flow.qr_svg_data_uri = _make_qr_svg(flow.qr_login.url)
#       except SessionPasswordNeededError:
#           flow.state = "awaiting_2fa"
#           return
#       except Exception as exc:
#           flow.error = str(exc)
#           flow.state = "error"
#           return
```
- При отмене (`cancel_flow`) или завершении обязательно отменять `bg_task` и вызывать `await client.disconnect()` в `finally`.

### 3.3. Умная нормализация телефона (`normalize_phone_number`)
```python
def normalize_phone_number(raw: str) -> str:
    s = (raw or "").strip()
    has_plus = s.startswith("+")
    digits = re.sub(r"\D+", "", s)
    if not digits:
        raise OnboardingError("Введите номер телефона.")
    if has_plus:
        if not (10 <= len(digits) <= 15):
            raise OnboardingError("Некорректная длина номера телефона (ожидается 10-15 цифр).")
        return f"+{digits}"
    if len(digits) == 10:
        return f"+7{digits}"
    if len(digits) == 11 and digits[0] in ("7", "8"):
        return f"+7{digits[1:]}"
    if 10 <= len(digits) <= 15:
        return f"+{digits}"
    raise OnboardingError("Проверьте номер телефона (например: +7 999 123-45-67 или 9991234567).")
```

### 3.4. Изоляция `LiveStateHub` и фронтенд-кэша
- В `core/state_hub.py` / `core/scheduler.py`: убедиться, что `register_wakeup_callback` / `on_first_subscriber` принимают `account_id` и при событии по `account_id = X` вызывают колбэк строго для `X`, а не для всех зарегистрированных аккаунтов.
- На фронтенде (`web/static/js/live_sse.js` / `web/static/js/onboarding.js`): хранить кэш снимка под ключом с `account_id`; при смене `account_id` сбрасывать DOM-значения и предыдущий кэш перед загрузкой состояния нового профиля.

### 3.5. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Обновлено название интерфейса на Общак Бот, улучшена авторизация по QR-коду и распознаванию номера телефона, исправлена изоляция статистики и суточных дельт между разными профилями, а также уточнен учет перезарядки рукопашных ударов.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase3e_isolation_and_auth_fixes.py` и прогнать полную регрессию на PostgreSQL 18.7:

1. **Изоляция `daily_resource_snapshots` и дельт между аккаунтами:**
   - Сохранить для `account_id=1` утренний снимок (`cigarettes=75000, sugar=112000`), затем впервые вызвать `compute_daily_resource_deltas` для `account_id=2` (`cigarettes=2647, sugar=1692`) -> дельты для `account_id=2` строго равны `0` (никаких `-72296`!), при этом дельты `account_id=1` не нарушены.
   - При последующем изменении у `account_id=2` (`cigarettes=2747`) его дельта становится `+100`, а у `account_id=1` остается своей.
   - Проверить идемпотентную миграцию старой таблицы `daily_resource_snapshots` (без `account_id`) -> данные `#1` сохраняются, `PRIMARY KEY` становится `(account_id, day_msk)`.
2. **Изоляция Каталы (`katala_guard_state`) и `monthly_tasks_schedule`:**
   - Зафиксировать суточный лимит Каталы для `account_id=1` -> для `account_id=2` Катала НЕ считается сыгранной!
   - Сохранить прогресс `monthly_tasks_schedule` для `account_id=1` и `account_id=2` -> данные полностью изолированы.
3. **Изоляция wakeup-колбэков `LiveStateHub`:**
   - Зарегистрировать wakeup-колбэки для `account_id=1` и `account_id=2`; событие для `account_id=1` вызывает колбэк только для `1` и не вызывает для `2`.
4. **Фоновый QR-вход, автообновление QR, нормализация телефона и динамическая `app_version`:**
   - `normalize_phone_number`: `"9997549818"` -> `"+79997549818"`, `"8 (999) 754-98-18"` -> `"+79997549818"`, `"79997549818"` -> `"+79997549818"`, `"+380501234567"` -> `"+380501234567"`, `"123"` -> `OnboardingError`.
   - Фоновый QR-flow с замоканным `TelegramClient`: при `TimeoutError` вызывает `recreate()` и обновляет `qr_url`/`qr_svg_data_uri`; при успешном завершении `wait()` фоновая задача сама переводит flow в `completed` и запускает аккаунт; при `SessionPasswordNeededError` переходит в `awaiting_2fa`.
   - `get_telethon_client_metadata()` возвращает `device_model == "ObwakBot"`, `system_version == "Web"` и динамическую `app_version` из `get_version_info()["version"]`.
5. **Фикс КД `kneeEar` (`workers/boss_worker.py`):**
   - Проверить корректный расчет КД `kneeEar` и кэширование серверного ответа `HTTP 400: {"success":false,"message":"Перезарядка kneeear (осталось: 06:59:44)"}` (повторный цикл не отправляет повторный запрос на `kneeEar` до истечения КД).
6. **Ребрендинг, UI-аудит и полная регрессия:**
   - Проверить наличие `Общак Бот` в `web/static/index.html`, отсутствие Emoji и пустых кнопок (`tests/test_ui_theme.py`), прохождение `tests/test_phase2d_frontend_modules.py` и `node --check` по всем JS-файлам.
   - Полный `python -m pytest -q tests/` на PostgreSQL 18.7 -> `0 failed`, висячих схем `t_*` и таблиц в `public` не осталось.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит и полная изоляция БД, кэшей и `LiveStateHub` по `account_id`**:
  - Мигрировать `daily_resource_snapshots` и `monthly_tasks_schedule` на составной `PRIMARY KEY` с `account_id`, перевести `_last_known_resources` на словарь по `account_id`.
  - Проверить и исправить изоляцию `katala_guard_state` (и всех остальных таблиц в `core/db/*` и `client/api/katala.py`) по `account_id`.
  - Изолировать wakeup-колбэки `LiveStateHub` по `account_id` и привязать `localStorage`-кэш на фронтенде к `account_id`.
- [ ] **Шаг 2. Фикс QR-авторизации, нормализации телефона и динамическая `app_version`**:
  - Перевести `TelegramOnboardingManager` в `core/onboarding.py` на фоновую `asyncio.Task` с автообновлением QR и неблокирующим `/poll`.
  - Реализовать `normalize_phone_number()` и `get_telethon_client_metadata()` (`device_model="ObwakBot"`, `system_version="Web"`, динамическая `app_version` из `core/version.py`) и прокинуть метаданные в `core/onboarding.py` и `client/webview.py`.
  - Заменить в `web/static/js/onboarding.js` неработающую кнопку открытия `tg://` на «Скопировать ссылку» с понятной подсказкой и автообновлением QR-картинки.
- [ ] **Шаг 3. Ребрендинг в `Общак Бот` (`ObwakBot`) и фикс КД `kneeEar`**:
  - Обновить боковую панель меню, `<title>` и пользовательские тексты на **Общак Бот** (`ObwakBot`) без Emoji и без изменения серверных путей.
  - Синхронно обновить `ASSET_VERSION = "20261202_03"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v61` (`sw.js`).
  - Исправить учет КД `kneeEar` и обработку `HTTP 400 Перезарядка ... (осталось: HH:MM:SS)` в `workers/boss_worker.py`.
- [ ] **Шаг 4. Тестирование, `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_phase3e_isolation_and_auth_fixes.py`, обновить ожидания версий ассетов в затронутых тестах и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Прогнать `node --check` по всем JS-файлам, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в отсутствии висячих схем `t_*` и временных файлов в `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести: перечень изолированных таблиц/кэшей, подтверждение работы фонового QR-flow и нормализации телефона, детали фикса `kneeEar`, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение** (без упоминания внутренней архитектуры, БД и админ-панели).

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase3e_isolation_and_auth_fixes.py tests/test_phase3d_onboarding_and_admin_accounts.py tests/test_katala.py tests/test_boss_worker.py tests/test_ui_theme.py tests/test_phase2d_frontend_modules.py
python -m pytest -q tests/
git status --short
```