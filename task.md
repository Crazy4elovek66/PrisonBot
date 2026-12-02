# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 3Г - ГИБРИДНЫЙ ОНБОРДИНГ НОВЫХ ИГРОКОВ (`initData` И TELEGRAM КОД/QR), ЭКРАНЫ СЛОТОВ И ЛИСТА ОЖИДАНИЯ В MINI APP И УПРАВЛЕНИЕ ПОЛЬЗОВАТЕЛЯМИ В `/admin`

Ты выступаешь в роли Senior Principal Full-Stack & Security архитектора (Python / AsyncIO / FastAPI / Telethon / PostgreSQL 18 / Vanilla JavaScript / HTML / CSS / Pytest).

Это финальный этап **Фазы 3**, завершающий подготовку платформы к открытому запуску для первых реальных пользователей. На предыдущих шагах реализованы: модель `Account` со слотами и листом ожидания (`Фаза 3А`), 100% переход на PostgreSQL 18 (`Фаза 3Б`) и `AccountLifecycleManager` с динамическим запуском/остановкой аккаунтов на лету (`Фаза 3В`).

Необходимо реализовать:
1. **Гибридный онбординг новых игроков** с двумя понятными способами подключения на выбор пользователя:
   - **Через ссылку / `initData` из игры** (без входа в Telegram, с умным разбором URL/строки/токена и честным пояснением, что автопродление работает само, а обновление нужно лишь при редком сбросе сессии игрой);
   - **Через Telegram (номер + код + 2FA или QR-код)** (полный автопилот: бот создает персональную изолированную сессию и сам восстанавливает доступ даже после сброса сессии игрой).
2. **Экраны статуса доступа, листа ожидания и подключения в Mini App** (в единой теме «Бетон и Медь», без единого регресса для `superadmin` и уже активных пользователей).
3. **Защиту изоляции сессий в `AuthProvider`** (запрет fallback на админскую `storage/user_session` для обычных пользователей + rate-limited уведомление игроку в Telegram при истечении игровой сессии).
4. **Вкладку «Пользователи и слоты» в изолированной админ-панели `/admin`** для просмотра очереди, управления слотами, продвижения из листа ожидания и запуска/паузы/блокировки аккаунтов на лету.

**Жесткие ограничения и правила безопасности:**
- **Zero Regression для `superadmin` (`account_id = 1`) и активных пользователей:** при входе `superadmin` или `active`-пользователя интерфейс Mini App открывается 1-в-1 как раньше без навязчивых экранов и без изменения существующей верстки разделов.
- **Строгая изоляция Telethon-сессий:** каждый пользователь, выбравший вход через Telegram, обязан получать строго свою изолированную сессию `storage/sessions/acc_{account_id}` (с правами `chmod 700` на каталог). Обычный пользователь (`account_id != 1`) ни при каких обстоятельствах не должен обращаться к админской сессии `storage/user_session`.
- **Запрет Emoji в UI:** во всех файлах `web/static/index.html` и `web/static/js/*.js` строго запрещены символы Emoji (использовать только `UI_SVG_ICONS` / inline SVG, чтобы проходил строгий статический аудит `tests/test_ui_theme.py`), и запрещены пустые `<button></button>`.
- **Секреты не логируются:** `initData`, `accessToken`, `refreshToken`, коды подтверждения Telegram, 2FA-пароли и строки `qr_url` запрещено писать в логи и `AdminAuditLog`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- **НЕ менять** `version.json` вручную.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральный пользовательский текст (`<!-- bump: minor -->` или `<!-- bump: patch -->`) без упоминания админ-панели, названий БД и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Сервис гибридного онбординга (`core/onboarding.py`):**
   - **Умный парсер игровых данных `extract_game_credentials_from_input(raw_input: str)`:**
     - Принимает в одном поле ввода любой из трех форматов:
       1. Полную ссылку из Telegram WebView с `#tgWebAppData=...` или `?tgWebAppData=...` (корректно выполняет URL-декодирование, включая двойное кодирование, и извлекает чистую строку `initData`);
       2. Чистую строку `initData` (`query_id=...&user=...&auth_date=...&hash=...` или `user=...&auth_date=...&hash=...`);
       3. Прямой `refreshToken` (JWT-строку вида `eyJ...` или JSON-объект `{"refreshToken": "..."}`).
     - Возвращает `{"mode": "init_data", "init_data": "..."}` или `{"mode": "refresh_token", "refresh_token": "..."}`, либо выбрасывает `OnboardingError` с понятным русскоязычным пояснением.
   - **Подключение по `initData` / ссылке (`connect_account_via_game_input`):**
     - Выполняет авторизацию на игровом сервере (`POST /api/auth/login` с `initData` или `POST /api/auth/refresh` с `refreshToken`) и получает `accessToken`, `refreshToken`, `access_exp`.
     - Проверяет валидность сессии через `POST /api/player/init`, извлекает `game_user_id` и `nickname`.
     - Защита от дублей: если другой активный аккаунт (с другим `id`) уже привязан к этому `game_user_id`, возвращает понятную ошибку `OnboardingError("Этот игровой аккаунт уже подключен к другому профилю")`.
     - Шифрует и сохраняет `SessionData` в PostgreSQL, обновляет `Account` (`game_user_id`, `nickname`, `status="active"`), создает `BotConfig` (если отсутствует) и мгновенно запускает/перезагружает рантайм через `lifecycle_manager.start_account(account_id)` (или `reload_account(account_id)` при переподключении).
   - **Подключение через Telegram (`TelegramOnboardingManager` - код и QR):**
     - Управляет временными сессиями входа в памяти с жестким TTL (`300` секунд) и автоочисткой брошенных подключений (чтобы не утекали сокеты и RAM).
     - Изолированный путь сессии: `storage/sessions/acc_{account_id}` (создает каталог `storage/sessions/`).
     - **Ветка «Номер + код (+ 2FA)»:**
       - `start_phone_login(account_id, phone)` -> подключает `TelegramClient`, вызывает `send_code_request(phone)`, возвращает `{"flow_id", "state": "awaiting_code"}`;
       - `verify_phone_code(account_id, flow_id, code, password=None)` -> вызывает `sign_in(phone, code)`. При `SessionPasswordNeededError` возвращает `{"flow_id", "state": "awaiting_2fa"}` (не закрывая клиент); при переданном `password` вызывает `sign_in(password=password)` и завершает онбординг.
     - **Ветка «QR-код»:**
       - `start_qr_login(account_id)` -> подключает `TelegramClient`, вызывает `client.qr_login()`, генерирует компактный SVG data-URI QR-кода (через легкую pure-Python библиотеку `segno>=1.6.0` в `requirements.txt`), возвращает `{"flow_id", "state": "awaiting_qr", "qr_url", "qr_svg_data_uri", "expires_at"}`;
       - `poll_qr_login(account_id, flow_id, password=None)` -> неблокирующе проверяет `qr_login.wait(timeout=0.15)` (или применяет `sign_in(password=password)`, если ранее требовался 2FA). При `SessionPasswordNeededError` возвращает `{"state": "awaiting_2fa"}`; при успехе завершает онбординг.
     - **Завершение Telethon-онбординга:** через подключенный клиент запрашивает `initData` игры (`WebViewExtractor`), выполняет вход в игру, проверяет `/api/player/init`, сохраняет зашифрованные токены + `Account.session_name = f"storage/sessions/acc_{account_id}"` + `Account.status = "active"`, отключает временный клиент онбординга и запускает `lifecycle_manager.start_account(account_id)` / `reload_account(account_id)`.
     - При отсутствии `TG_API_ID` / `TG_API_HASH` в конфиге возвращает аккуратную ошибку `telethon_unavailable` (способ через `initData` при этом работает полностью автономно).

2. **Изоляция `AuthProvider` и уведомление об истечении сессии (`client/auth_provider.py`):**
   - В `AuthProvider`:
     - если `self.account_id != 1` и у аккаунта не задан `session_name` (пользователь подключился через `initData` без Telegram-сессии), при отказе `refreshToken` **строго запретить** fallback на дефолтный `settings.TG_SESSION_PATH` (`storage/user_session`)!
     - вместо этого поднять `AuthError("Игровая сессия истекла - требуется повторное подключение")` и отправить пользователю (`Account.owner_tg_id`) rate-limited уведомление в Telegram (не чаще 1 раза в 6 часов на аккаунт) с понятным текстом и кнопкой открытия Mini App.
     - если `Account.session_name` задан - использовать строго его путь в `WebViewExtractor`.

3. **API-эндпоинты онбординга (`web/routers/accounts.py`):**
   - Расширить `GET /api/v1/account/me`: добавить поля `has_game_session` (`bool`), `has_tg_session` (`bool`), `is_running` (`bool`), `telethon_available` (`bool`), `nickname`.
   - Добавить эндпоинты (доступны авторизованному пользователю со статусом `pending_auth`, `active`, `paused`, и `superadmin`; для `waitlisted` / `suspended` -> `403`):
     - `POST /api/v1/account/connect/init-data` - подключение/переподключение по ссылке/`initData`/`refreshToken`;
     - `POST /api/v1/account/connect/tg/phone/start` - отправка кода Telegram;
     - `POST /api/v1/account/connect/tg/phone/verify` - проверка кода / 2FA-пароля;
     - `POST /api/v1/account/connect/tg/qr/start` - старт QR-входа;
     - `POST /api/v1/account/connect/tg/qr/poll` - опрос статуса QR-входа / передача 2FA;
     - `POST /api/v1/account/connect/cancel` - отмена незавершенного шага входа;
     - `POST /api/v1/account/disconnect` - остановка рантайма (`stop_account`), очистка токенов и перевод аккаунта в `pending_auth`.

4. **Экраны доступа, очереди и подключения в Mini App (`web/static/js/onboarding.js`, `web/static/index.html`, `web/static/theme_concrete_copper.css`, `web/static/app.js`, `web/static/sw.js`):**
   - Создать модуль `web/static/js/onboarding.js` (подключить в `index.html` и добавить в `tests/_frontend_helpers.py:FRONTEND_JS_ORDER`).
   - При старте Mini App (для обычного пользователя, если не используется админ-токен) проверять `GET /api/v1/account/me`:
     - если `is_superadmin === true` или `status === "active"` -> сразу открывается обычный интерфейс (0 задержки и 0 изменений дизайна). Дополнительно в настройках/профиле активного пользователя доступна компактная кнопка «Переподключить игру» для обновления сессии при необходимости;
     - если `registered === false` -> экран «Открытая регистрация» со счетчиком слотов (`Занято X из Y`) и кнопкой «Занять слот» / «Встать в очередь»;
     - если `status === "waitlisted"` -> экран «Все стартовые слоты заняты» с крупной позицией `#N`, счетчиком `active/max`, пояснением об автоматическом уведомлении в Telegram и кнопкой «Проверить статус»;
     - если `status === "pending_auth"` -> экран **«Подключение игрового аккаунта»** с двумя понятными карточками на выбор:
       1. **«Через ссылку из игры (initData)»** - бейдж `Без входа в Telegram`, честная подпись `Автопродление работает само; обновить ссылку нужно только при редком сбросе сессии игрой`, умное поле ввода, сворачиваемая пошаговая памятка в 3 пункта, кнопка «Подключить игру»;
       2. **«Через Telegram (код или QR)»** - бейдж `Полный автопилот`, честная подпись `Не нужно искать ссылку вручную, бот сам восстановит доступ даже после сброса сессии игрой. Личные чаты не читаются, сессию можно отключить в настройках Telegram`, переключатель `По номеру и коду` / `По QR-коду` (отображение QR + кнопка открытия ссылки + поле 2FA при необходимости).
     - если `status === "suspended"` -> нейтральный экран ограничения доступа.
   - Синхронно обновить версии ассетов: `ASSET_VERSION = "20261202_02"` в `web/static/app.js`, `web/static/index.html`, `core/version.py` (если указано), и `ASSET_CACHE_NAME = "prisonbot-assets-v60"` в `web/static/sw.js`.

5. **Управление пользователями и слотами в `/admin` (`web/admin_routes.py`, `web/static/admin/*`):**
   - Добавить эндпоинты под `require_admin` (с записью действий в `AdminAuditLog`):
     - `GET /api/v1/admin/accounts` - сводка слотов + `lifecycle` snapshot + список всех аккаунтов (без секретов/прокси);
     - `POST /api/v1/admin/accounts/{account_id}/action` (`pause` | `resume` | `activate` | `suspend` | `reload` | `stop`) - меняет статус в БД и сразу управляет `lifecycle_manager`;
     - `POST /api/v1/admin/accounts/promote-next` - продвигает самого приоритетного из листа ожидания в `pending_auth` и отправляет ему уведомление в Telegram о свободном слоте;
     - `POST /api/v1/admin/accounts/{account_id}/tier` - смена `tier` (`free` / `paid` / `vip`), `priority_score` и `expires_days`;
     - `POST /api/v1/admin/slots/config` - оперативное изменение `max_active_user_slots` и `registration_mode`.
   - В `web/static/admin/admin.html` и `web/static/admin/admin.js` добавить вкладку «Пользователи и слоты» (KPI слотов, кнопка «Продвинуть из очереди», настройка лимита слотов / режима регистрации, таблица аккаунтов с действиями).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `core/onboarding.py` - парсер `initData`/URL/токена, `connect_account_via_game_input()`, `TelegramOnboardingManager` (phone+code+2FA и QR-вход с `segno` SVG).
- `web/static/js/onboarding.js` - контроллер экранов регистрации, листа ожидания и гибридного подключения в Mini App.
- `tests/test_phase3d_onboarding_and_admin_accounts.py` - полный набор тестов на оба способа онбординга, изоляцию `AuthProvider`, уведомление об истечении сессии, API `/api/v1/account/connect/*`, админское управление аккаунтами/слотами и проверку UI/VM.

### Изменяемые файлы
- `requirements.txt` - добавление `segno>=1.6.0` (установить локально `pip install segno`).
- `client/auth_provider.py` - запрет fallback на админскую сессию для `account_id != 1` без `session_name` + rate-limited уведомление пользователя в Telegram.
- `web/routers/accounts.py` - расширение `GET /api/v1/account/me` + маршруты `/api/v1/account/connect/*` и `/api/v1/account/disconnect`.
- `web/admin_routes.py` - маршруты `/api/v1/admin/accounts`, `/api/v1/admin/accounts/{id}/action`, `/api/v1/admin/accounts/promote-next`, `/api/v1/admin/accounts/{id}/tier`, `/api/v1/admin/slots/config`.
- `web/static/index.html`, `web/static/app.js`, `web/static/theme_concrete_copper.css`, `web/static/sw.js`, `core/version.py` - разметка `#onboarding-gate`, подключение `js/onboarding.js`, стили в теме «Бетон и Медь», бамп `ASSET_VERSION = "20261202_02"` и `prisonbot-assets-v60`.
- `web/static/admin/admin.html`, `web/static/admin/admin.js`, `web/static/admin/admin.css` - вкладка «Пользователи и слоты».
- `tests/_frontend_helpers.py` и `tests/test_phase2d_frontend_modules.py` - учет 11-го модуля `web/static/js/onboarding.js`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: minor -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Парсер `extract_game_credentials_from_input(raw_input: str)`
1. Убрать пробелы/переносы строк по краям.
2. Если строка является JSON-объектом (`raw.startswith("{")`):
   - распарсить и искать `initData` / `init_data` или `refreshToken` / `refresh_token`.
3. Если строка содержит `tgWebAppData=`:
   - извлечь значение параметра `tgWebAppData` (из фрагмента `#...` или query `?....`), выполнить `urllib.parse.unquote` (до 2 раз, пока не появятся `hash=` и `auth_date=` / `user=`).
4. Если строка содержит `hash=` и (`user=` или `query_id=`):
   - вернуть `{"mode": "init_data", "init_data": cleaned}`.
5. Если строка похожа на JWT (3 сегмента через `.`, длина >= 40) и не содержит `=`:
   - вернуть `{"mode": "refresh_token", "refresh_token": cleaned}`.
6. Иначе выбросить `OnboardingError("Не удалось распознать ссылку или данные игры. Вставьте полную ссылку с tgWebAppData или строку initData.")`.

### 3.2. Безопасность и TTL в `TelegramOnboardingManager`
- Максимум 1 активный незавершенный flow на один `account_id`: новый `start_phone_login` / `start_qr_login` автоматически закрывает предыдущий flow этого `account_id`.
- Перед каждым действием выполняется `_cleanup_expired()` - отключает и удаляет все flow старше `300` секунд.
- Путь сессии: `PROJECT_ROOT / "storage" / "sessions" / f"acc_{account_id}"`; перед созданием вызывается `mkdir(parents=True, exist_ok=True)`.
- Генерация QR SVG через `segno`:
  ```python
  import io, base64, segno
  qr = segno.make(qr_url, error="m")
  buf = io.BytesIO()
  qr.save(buf, kind="svg", scale=6, border=2, dark="#1f1a17", light="#f5efe6")
  qr_svg_data_uri = "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
  ```

### 3.3. Изоляция `AuthProvider` для `initData`-пользователей
- В `AuthProvider.get_valid_token()`:
  - при неудаче `refreshToken` читать `Account.session_name` из БД;
  - если `self.account_id != 1` и `not acc.session_name`:
    - НЕ вызывать `self.webview_extractor` с дефолтным `TG_SESSION_PATH`!
    - отправить rate-limited уведомление (кэш `_EXPIRY_NOTIFY_LAST_TS: Dict[int, float]` с окном `21600` сек) на `acc.owner_tg_id` (если задан и доступен Telegram-бот) и выбросить `AuthError("Game session expired: manual reconnect required")`.

### 3.4. Встраивание `#onboarding-gate` в Mini App без поломки существующего UI
- В `web/static/index.html` разместить скрытый по умолчанию (`style="display:none;"`) контейнер `<div id="onboarding-gate" class="onboarding-gate"></div>`.
- В `web/static/js/onboarding.js`:
  - `checkOnboardingGate()` вызывается при старте: если используется `X-Admin-Token` (локальный браузерный вход админа) - сразу возвращает `allowed: true` без показа гейта;
  - для Telegram WebApp вызывает `GET /api/v1/account/me`:
    - при `is_superadmin === true || status === "active"` -> скрывает `#onboarding-gate` и возвращает `allowed: true`;
    - при `registered === false` / `waitlisted` / `pending_auth` / `suspended` -> рендерит соответствующий экран в `#onboarding-gate`, скрывая загрузку основных игровых разделов (чтобы не сыпать `403` в консоль браузера!).
  - после успешного подключения (`POST /api/v1/account/connect/...` вернул `success: true` и `status: "active"`) -> скрывает `#onboarding-gate`, показывает toast «Игровой аккаунт подключен!» и запускает штатную загрузку панели (`refreshState()` + `connectLiveStream()`).

### 3.5. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: minor -->
Добавлено подключение игрового аккаунта прямо в интерфейсе (через ссылку из игры или вход в Telegram по коду и QR-коду), а также экраны статуса слотов и листа ожидания для новых пользователей.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase3d_onboarding_and_admin_accounts.py` и прогнать всю тестовую базу на PostgreSQL 18.7:

1. **Парсер `extract_game_credentials_from_input`:**
   - Полная ссылка `https://oldprison-prod.luckygem.online/#tgWebAppData=user%3D...%26hash%3Dabc&tgWebAppVersion=7.0` -> корректно извлекает `init_data`.
   - Двойное URL-кодирование `tgWebAppData` -> корректно извлекает `init_data`.
   - Чистая строка `query_id=...&user=...&auth_date=1700000000&hash=abc` -> `mode="init_data"`.
   - Прямой JWT `refreshToken` и JSON `{"refreshToken": "..."}` -> `mode="refresh_token"`.
   - Мусорный ввод -> `OnboardingError`.
2. **Подключение через `initData` и мгновенный запуск рантайма:**
   - Пользователь в `pending_auth` отправляет `POST /api/v1/account/connect/init-data` (с замоканным игровым HTTP-клиентом: `/api/auth/login` + `/api/player/init`) -> `200 OK`, токены сохраняются зашифрованными в `SessionData`, `Account` переходит в `status="active"` с `game_user_id` и `nickname`, вызывается `lifecycle_manager.start_account(acc_id)`.
   - Попытка подключить тот же `game_user_id` к другому аккаунту -> `409 Conflict` / ошибка дубля.
   - Пользователь в `waitlisted` при вызове `POST /api/v1/account/connect/init-data` -> `403 Forbidden`.
   - `POST /api/v1/account/disconnect` останавливает рантайм, очищает токены и возвращает `status="pending_auth"`.
3. **Подключение через Telegram (`TelegramOnboardingManager` с моком `TelegramClient`):**
   - Phone + Code -> `awaiting_code` -> `verify_phone_code` -> `active`, `Account.session_name == "storage/sessions/acc_<id>"`, запуск рантайма.
   - Phone + Code + 2FA (`SessionPasswordNeededError`) -> `awaiting_2fa` -> передача `password` -> `active`.
   - QR-вход: `start_qr_login` возвращает `qr_svg_data_uri.startswith("data:image/svg+xml;base64,")`, `poll_qr_login` при завершении переводит аккаунт в `active` и запускает рантайм.
4. **Изоляция `AuthProvider` при истечении `refreshToken`:**
   - Для `account_id=2` без `session_name` при отказе `/api/auth/refresh` НЕ вызывается `WebViewExtractor` с админской сессией, поднимается `AuthError` и отправляется rate-limited уведомление пользователю (повторный сбой в пределах 6ч не спамит).
5. **Админ-управление пользователями и слотами (`/api/v1/admin/accounts*`):**
   - Обычный пользователь на `/api/v1/admin/accounts` -> `403 Forbidden`.
   - Админ получает список аккаунтов + сводку слотов, может поставить аккаунт на паузу / возобновить / заблокировать (с записью в `AdminAuditLog`), изменить `tier`/`priority_score`, обновить `max_active_user_slots` и вызвать `promote-next` (продвигая самого приоритетного кандидата из очереди и отправляя ему уведомление в Telegram).
6. **Фронтенд и полный регрессионный прогон:**
   - `node --check` для `app.js`, всех 11 модулей `web/static/js/*.js` (включая `onboarding.js`), `sw.js` и `web/static/admin/admin.js` -> код `0`.
   - `tests/test_ui_theme.py` (строгий аудит отсутствия Emoji и пустых кнопок) и `tests/test_phase2d_frontend_modules.py` (VM-загрузка всех 12 JS-файлов и прокси `/prison/js/onboarding.js`) -> `0 failed`.
   - Полный `python -m pytest -q tests/` на PostgreSQL 18.7 -> `0 failed`, висячих схем `t_*` и таблиц в `public` не осталось.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Зависимость `segno`, `core/onboarding.py` и изоляция `AuthProvider`**:
  - Добавить `segno>=1.6.0` в `requirements.txt` и установить в текущее окружение.
  - Реализовать `core/onboarding.py` (`extract_game_credentials_from_input`, `connect_account_via_game_input`, `TelegramOnboardingManager` для phone+code+2FA и QR).
  - Обновить `client/auth_provider.py` (запрет fallback на админскую сессию для `account_id != 1` без `session_name`, персональный `session_name`, rate-limited Telegram-уведомление об истечении сессии).
- [ ] **Шаг 2. API онбординга и админ-API управления пользователями/слотами**:
  - Расширить `web/routers/accounts.py` (`GET /api/v1/account/me`, `POST /api/v1/account/connect/*`, `POST /api/v1/account/disconnect`).
  - Добавить админ-эндпоинты управления аккаунтами, очередью и слотами в `web/admin_routes.py` (под `require_admin` с `AdminAuditLog`).
- [ ] **Шаг 3. UI онбординга в Mini App и вкладка «Пользователи и слоты» в `/admin`**:
  - Создать `web/static/js/onboarding.js`, добавить `#onboarding-gate` в `web/static/index.html` и стили в `web/static/theme_concrete_copper.css` (строго без Emoji и без пустых кнопок!).
  - Синхронно обновить `ASSET_VERSION = "20261202_02"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v60` (`sw.js`).
  - Добавить вкладку «Пользователи и слоты» в `web/static/admin/admin.html`, `admin.js`, `admin.css`.
- [ ] **Шаг 4. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Обновить `tests/_frontend_helpers.py` и `tests/test_phase2d_frontend_modules.py` под 11-й модуль `js/onboarding.js`.
  - Написать `tests/test_phase3d_onboarding_and_admin_accounts.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`), не трогая `version.json`.
  - Прогнать `node --check` по всем JS-файлам (включая `onboarding.js` и `admin.js`), целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в отсутствии висячих схем `t_*` и временных файлов в `git status --short` (`git commit` и `git push` НЕ выполнять!).
  - В итоговом отчете привести сводку новых маршрутов, подтверждение работы обоих способов онбординга, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение** (без упоминания внутренней архитектуры, БД и админ-панели).

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase3d_onboarding_and_admin_accounts.py tests/test_phase2d_frontend_modules.py tests/test_ui_theme.py tests/test_admin_panel.py tests/test_phase3a_multiuser_auth_and_slots.py tests/test_phase3c_lifecycle_manager.py
python -m pytest -q tests/
git status --short
```