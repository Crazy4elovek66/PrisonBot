# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: МОБИЛЬНАЯ АВТОРИЗАЦИЯ ПО НОМЕРУ ТЕЛЕФОНА (REQUESTCONTACT + КОД + 2FA), СОХРАНЕНИЕ ШАГА И СКВОЗНОЙ АВТО-ДОЖИМ TG -> ИГРА

Ты выступаешь в роли Senior Principal Full-Stack & Security инженера (Python 3.11 / FastAPI / Telethon MTProto / Aiogram / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Telegram Mini Apps SDK / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, 2 ГБ VPS, `646 passed`):**
- Сейчас привязка нового пользователя поддерживает 2 способа: вход по **QR-коду** и ручной ввод **`initData`**.
- На телефоне (основная аудитория) пользователь не может отсканировать QR-код с экрана собственного телефона, а ручной поиск и вставка `initData` сложны и приводят к отвалам пользователей в статусе `pending_auth`.
- Требуется реализовать **надежный, бесшовный мобильный вход по номеру телефона** (через встроенный `Telegram.WebApp.requestContact()` в один тап + ручной ввод номера как запасной вариант), с вводом 5-значного кода, поддержкой 2FA, сохранением текущего шага при сворачивании Mini App, автоматическим сквозным подключением игровой сессии (`TG -> Тюряга`) и отображением этапа `pending_auth` в админ-панели.

**Жесткие ограничения и принцип нулевых регрессий:**
- **Полная сохранность существующих методов:** текущие потоки авторизации по **QR-коду** и ручному **`initData`** должны продолжать работать без малейших поломок (все существующие тесты онбординга, слотов и изоляции должны проходить без ослабления проверок).
- **Чистота ресурсов VPS (2 ГБ RAM):** любой незавершенный Telethon-клиент (при вводе номера/кода/2FA или отмене) обязан гарантированно закрываться (`disconnect()`) при отмене, переключении способа входа, ошибке или по TTL (10 минут), чтобы не оставлять висячих соединений и утечек FD/RAM.
- **Строгая приватность и безопасность (Zero Secret Leaks):**
  - **НИКОГДА** не логировать в открытом виде 5-значный код входа, облачный пароль 2FA, `phone_code_hash`, строки сессий и полные номера телефонов (в логах допустим только маскированный номер вида `+7999***4567`).
  - В обработчике контакта бота (`F.contact`) строго проверять `message.contact.user_id == message.from_user.id`, чтобы нельзя было подсунуть чужой контакт.
- **Проверка статики:** при изменении JS/CSS проверить актуальность `ASSET_VERSION` / `sw.js` и синтаксис через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: minor -->`) и рекомендованном commit-сообщении использовать строго нейтральные пользовательские формулировки без технических терминов; в админке не использовать эмодзи (`test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Бэкенд мобильного входа по номеру телефона (`core/onboarding.py`, `web/routers/accounts.py`, `bot/handlers.py`)
1. **Единый state-machine сессии входа по номеру (per `account_id` / `tg_user_id`):**
   - Поддерживаемые состояния: `idle`, `waiting_code`, `waiting_2fa`, `connecting_game`, `completed`, `error`.
   - Защита `asyncio.Lock` на аккаунт от двойных кликов и гонок.
   - Автоматическая очистка протухших незавершенных Telethon-клиентов старше `10 минут` (и мгновенный `disconnect()` при отмене, смене номера или переключении на QR).
2. **Эндпоинты API (под авторизацией пользователя WebApp):**
   - `POST /api/v1/onboarding/phone/start` (`{ "phone": "+7..." }`):
     - Нормализует и валидирует номер (`+` и 10-15 цифр).
     - Если для аккаунта уже был открыт незавершенный клиент (QR или старый номер) - корректно закрывает его.
     - Создает временный Telethon-клиент (`StringSession`), вызывает `send_code_request(phone)`, сохраняет `phone_code_hash`, время истечения (`expires_at`), таймер повторной отправки (`resend_available_at`, например 60 сек) и переводит шаг в `waiting_code`.
   - `POST /api/v1/onboarding/phone/verify` (`{ "code": "12345" }`):
     - Очищает код от пробелов/дефисов, вызывает `client.sign_in(phone=..., code=..., phone_code_hash=...)`.
     - Если Telegram требует облачный пароль (`SessionPasswordNeededError`) - переводит состояние в `waiting_2fa` и возвращает `{"status": "waiting_2fa", "password_hint": ...}` (без закрытия клиента!).
     - Если вход успешен - немедленно запускает **сквозной авто-дожим `TG -> Game`** (п. 1.2).
   - `POST /api/v1/onboarding/phone/2fa` (`{ "password": "..." }`):
     - Вызывает `client.sign_in(password=...)`.
     - При успехе немедленно запускает **сквозной авто-дожим `TG -> Game`** (п. 1.2).
   - `POST /api/v1/onboarding/phone/resend`:
     - Проверяет кулдаун `resend_available_at`, запрашивает повторную отправку кода, обновляет `phone_code_hash`.
   - `POST /api/v1/onboarding/phone/cancel`:
     - Корректно закрывает временный Telethon-клиент и сбрасывает состояние в `idle`.
   - `GET /api/v1/onboarding/status` (расширение существующего статуса онбординга):
     - Возвращает актуальный шаг (`onboarding_step`: `offer` / `choose_method` / `waiting_code` / `waiting_2fa` / `waiting_qr` / `connecting_game` / `completed` / `error`), маскированный номер (`+7999***4567`), `resend_after_sec`, `flood_wait_sec`, `password_hint`, `received_contact_phone` (если номер пришел через `bot/handlers.py`), а также понятное сообщение об ошибке, если шаг завершился сбоем.
3. **Надежная доставка контакта через `Telegram.WebApp.requestContact()` (`bot/handlers.py`):**
   - Добавить обработчик `F.contact` в `bot/handlers.py` (доступный для пользователей, проходящих онбординг, не ограниченный `AdminOnlyFilter`, но строго проверяющий, что `message.contact.user_id == message.from_user.id` и что у `from_user.id` есть аккаунт в статусе онбординга).
   - Сохранять полученный нормализованный номер во временный буфер онбординга по `tg_user_id` (с TTL 5 минут), чтобы WebApp мог подхватить его даже на тех клиентах Telegram, где JS-коллбэк `requestContact` не возвращает `responseUnsafe.contact.phone_number`.
   - После получения контакта отвечать пользователю коротким нейтральным сообщением или удалять лишний шум, чтобы не мешать вводу кода.
4. **Человекочитаемая обработка всех ошибок Telegram MTProto:**
   - `PhoneNumberInvalidError` -> «Неверный формат номера. Укажите номер с кодом страны, например +79991234567.»
   - `PhoneCodeInvalidError` -> «Неверный код. Проверьте 5 цифр из сообщения от Telegram и попробуйте снова.»
   - `PhoneCodeExpiredError` -> «Код устарел. Нажмите "Отправить код повторно".»
   - `PasswordHashInvalidError` -> «Неверный облачный пароль (2FA). Проверьте раскладку и попробуйте снова.»
   - `FloodWaitError` -> вернуть `flood_wait_sec = e.seconds` и текст «Слишком много попыток. Повторите через X сек.».
   - `PhoneNumberBannedError` / `AuthRestartError` / сетевые ошибки -> понятные русскоязычные тексты без сырых стектрейсов.

### 1.2. Сквозной авто-дожим `TG -> Тюряга` без ручного ввода `game_id` (`core/onboarding.py`)
1. Выделить/переиспользовать единую каноническую функцию завершения TG-авторизации (общую для **Phone** и **QR**):
   - Сохраняет зашифрованную `StringSession` в БД.
   - Переводит этап в `connecting_game`.
   - Автоматически открывает WebView «Тюряги» через `telegram/webview.py`, получает `initData`, обменивает на игровые токены, запрашивает `/api/player/me` и `/api/player/init`, автоматически извлекает и сохраняет `game_user_id` и никнейм игрока.
   - При разовом сетевом сбое или таймауте WebView/игрового сервера выполняет до **2 автоматических повторов** (с паузой 2 сек), не сбрасывая уже полученную Telegram-сессию!
   - Если игра все же временно недоступна - сохраняет TG-сессию и дает пользователю кнопку «Повторить подключение к игре» (без повторного ввода номера/кода).
   - При успехе активирует слот, запускает воркеры аккаунта через `LifecycleManager` и переводит статус в `active` (`completed`).

### 1.3. Обновление фронтенда онбординга (`web/static/js/onboarding.js`, `web/static/index.html`, `web/static/styles.css`)
1. **Приоритет мобильного UX в окне авторизации:**
   - **Основной блок (открыт по умолчанию на мобильных):** «Вход по номеру телефона»:
     - Крупная кнопка **«Поделиться номером (1 тап)»** - вызывает `window.Telegram?.WebApp?.requestContact(...)`. Если в ответе пришел `responseUnsafe.contact.phone_number` - сразу шлет `POST /api/v1/onboarding/phone/start`; иначе коротко опрашивает `GET /api/v1/onboarding/status` (до 5 сек) для подхвата номера от `bot/handlers.py` и сразу стартует отправку кода.
     - Ниже - аккуратное поле ручного ввода номера (`+7...`) + кнопка «Получить код» (на случай старого клиента или желания ввести номер вручную).
   - **Вторая вкладка/блок:** «Вход по QR-коду (для ПК / второго устройства)» - полностью сохраняет текущий рабочий QR-флоу.
   - **Свернутый спойлер внизу:** «Для продвинутых (ручной ввод initData)» - полностью сохраняет текущий рабочий `initData`-флоу.
2. **Восстановление шага при сворачивании Mini App:**
   - При открытии/возврате в WebApp (`visibilitychange` / инициализация `onboarding.js`) запрашивается `GET /api/v1/onboarding/status`.
   - Если на сервере активен шаг `waiting_code` или `waiting_2fa` - UI **автоматически открывает сразу нужное поле** (код или 2FA-пароль) с маскированным номером, без сброса на начальный экран.
   - На экране ввода кода: крупное поле `inputmode="numeric" autocomplete="one-time-code" maxlength="6"`, понятная подсказка *«Код придет в чат от Telegram. Введите 5 цифр сюда, не пересылая сообщение»*, кнопка «Подтвердить», кнопка «Отправить код повторно» (с живым обратным отсчетом), и кнопка «Изменить номер».
   - На экране ввода 2FA: поле `type="password"` с переключателем видимости, подсказка от Telegram (`password_hint`, если есть) и пояснение про облачный пароль.
   - Во время перехода `TG -> Тюряга` - живой 3-шаговый индикатор: `1. Вход в Telegram -> 2. Подключение к Тюряге -> 3. Готово!`.
   - При `FloodWait` - живой таймер обратного отсчета до разблокировки кнопки.

### 1.4. Видимость этапов `pending_auth` в админ-панели (`web/admin_routes.py`, `web/static/admin/admin.js`)
1. В `GET /admin/accounts` для каждого аккаунта возвращать поля `onboarding_step` и `onboarding_step_label` (например: `Оферта`, `Выбор способа`, `Ждет код`, `Ждет 2FA`, `Сканирует QR`, `Подключение к игре`, `Ошибка входа в игру`).
2. В `web/static/admin/admin.js` в таблице «Пользователи и слоты» для аккаунтов в статусе `pending_auth` выводить конкретный этап (`Остановлен - Ждет код`, `Остановлен - Оферта` и т.д.) вместо безликого `Остановлен`, без эмодзи.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/onboarding.py` - state-machine входа по номеру телефона (`start_phone_auth`, `verify_phone_code`, `verify_phone_2fa`, `resend_phone_code`, `cancel_phone_auth`, `store_received_contact`, TTL-очистка клиентов, общий авто-дожим `TG -> Game` с 2 повторами, маппинг ошибок и этапов для админки).
- `bot/handlers.py` - безопасный обработчик `F.contact` для сохранения контакта от `requestContact()` (с проверкой `contact.user_id == from_user.id`).
- `web/routers/accounts.py` - эндпоинты `/api/v1/onboarding/phone/{start,verify,2fa,resend,cancel}` и расширение `GET /api/v1/onboarding/status`.
- `web/admin_routes.py` - передача `onboarding_step` и `onboarding_step_label` в `GET /admin/accounts`.
- `web/static/js/onboarding.js`, `web/static/index.html`, `web/static/styles.css` - мобильный UI входа по номеру (`requestContact` + ручной ввод), восстановление шага при сворачивании, 2FA, 3-шаговый прогресс `TG -> Game`, сохранение QR и спойлера `initData`.
- `web/static/admin/admin.js` - отображение этапа `pending_auth` в таблице пользователей.
- `tests/test_phone_onboarding.py` - новый файл с полным набором регрессионных тестов.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: minor -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Поток мобильного входа по номеру (1 тап + восстановление шага)
```text
Пользователь в Mini App (на телефоне)
  ├── Принял оферту -> экран «Вход по номеру телефона»
  ├── Нажал «Поделиться номером (1 тап)» -> Telegram.WebApp.requestContact()
  │     ├── Вариант A: callback получил phone_number -> POST /api/v1/onboarding/phone/start
  │     └── Вариант B: контакт пришел в bot/handlers.py (F.contact, user_id == from_user.id)
  │           -> сохранен в onboarding -> WebApp подхватил через GET /api/v1/onboarding/status -> start
  ├── Бэкенд: Telethon send_code_request(phone) -> state = waiting_code (TTL 10 мин)
  ├── Пользователь свернул Mini App -> прочитал 5 цифр от Telegram -> вернулся в Mini App
  │     └── WebApp вызывает GET /api/v1/onboarding/status -> сразу открыт экран ввода кода
  ├── POST /api/v1/onboarding/phone/verify (code)
  │     ├── Если SessionPasswordNeededError -> state = waiting_2fa -> POST /phone/2fa (password)
  │     └── Если вход успешен -> единый авто-дожим _finalize_tg_and_connect_game():
  │           ├── Сохранение зашифрованной TG-сессии
  │           ├── Открытие WebView «Тюряги» (до 2 ретраев при сетевом сбое)
  │           ├── Получение игровых токенов + /api/player/me + /api/player/init -> авто-извлечение game_user_id
  │           └── Активация слота + старт воркеров через LifecycleManager -> state = completed
  └── При отмене / смене способа / таймауте 10 мин -> гарантированный client.disconnect()
```

### 3.2. Маскирование чувствительных данных в логах
```python
def _mask_phone(phone: str) -> str:
    digits = re.sub(r"\D+", "", str(phone or ""))
    if len(digits) <= 6:
        return "***"
    return f"+{digits[:4]}***{digits[-4:]}"
# В логах запрещено печатать code, password, phone_code_hash и полный phone.
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: minor -->
Упрощена первая привязка аккаунта на телефоне: добавлен быстрый вход по номеру с сохранением шага при сворачивании, автоматическим подключением игрового профиля и понятными подсказками, а в панели управления отображается текущий этап подключения.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_phone_onboarding.py`):**
   - **Полный счастливый путь по номеру (без 2FA):** `phone/start` -> `status` возвращает `waiting_code` и маскированный номер -> `phone/verify` -> авто-дожим `TG -> Game` (автоматически извлекается `game_user_id`) -> аккаунт в статусе `active`, клиент закрыт.
   - **Путь с 2FA:** `phone/verify` ловит `SessionPasswordNeededError` -> статус `waiting_2fa` (клиент не разорван) -> неверный пароль возвращает понятную ошибку и оставляет `waiting_2fa` -> верный пароль через `phone/2fa` завершает вход и запускает авто-дожим `TG -> Game`.
   - **Обработка ошибок Telegram:** `PhoneCodeInvalidError`, `PhoneCodeExpiredError`, `FloodWaitError` (возвращает `flood_wait_sec`), `PhoneNumberInvalidError` - понятные русские сообщения без 500-х ошибок.
   - **Ретрай при сбое подключения к игре:** при разовой сетевой ошибке WebView на первой попытке авто-дожим повторяет попытку и успешно завершает привязку; при полном сбое игры TG-сессия сохраняется и не теряется.
   - **Обработчик `F.contact` и безопасность:** свой контакт (`contact.user_id == from_user.id`) сохраняется, чужой контакт (`contact.user_id != from_user.id`) строго отклоняется; в логах не появляются ни код, ни пароль 2FA, ни полный номер телефона.
   - **Очистка ресурсов:** `phone/cancel`, переключение на QR и протухание по TTL (10 мин) гарантированно вызывают `disconnect()` у Telethon-клиента.
   - **Админка:** `GET /admin/accounts` возвращает корректные `onboarding_step` и `onboarding_step_label` для `pending_auth` аккаунта.
2. **Проверка сохранности старых методов и синтаксиса JS:**
   - Существующие тесты QR и `initData` (`test_phase3a_multiuser_auth_and_slots.py`, `test_phase3d_onboarding_and_admin_accounts.py`, `test_phase3e_isolation_and_auth_fixes.py`, `test_bot_handlers.py`) должны пройти без единой регрессии.
   - `node --check` для `onboarding.js`, `app.js`, `admin/admin.js`, `sw.js`.
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Бэкенд входа по номеру и сквозной авто-дожим (`core/onboarding.py`, `web/routers/accounts.py`, `bot/handlers.py`)**:
  - Реализовать потокобезопасный state-machine входа по номеру (`start`, `verify`, `2fa`, `resend`, `cancel`, TTL-очистка, маскирование в логах).
  - Выделить общий надежный авто-дожим `TG -> Game` (с 2 авто-повторами при сетевых сбоях WebView и сохранением TG-сессии) для Phone и QR.
  - Добавить безопасный обработчик `F.contact` в `bot/handlers.py` для поддержки `Telegram.WebApp.requestContact()`.
  - Проверить полную сохранность QR и ручного `initData`.
- [ ] **Шаг 2. Мобильный UI онбординга (`web/static/js/onboarding.js`, `web/static/index.html`, `web/static/styles.css`)**:
  - Добавить вход по номеру (`requestContact` в 1 тап + ручной ввод), восстановление шага при возврате в Mini App (`waiting_code` / `waiting_2fa`), подсказки, обратный отсчет `resend` / `FloodWait` и 3-шаговый прогресс `TG -> Тюряга`.
  - Сохранить QR-вход (второй вкладкой) и `initData` (под спойлером).
- [ ] **Шаг 3. Отображение этапа `pending_auth` в админке (`web/admin_routes.py`, `web/static/admin/admin.js`)**:
  - Добавить `onboarding_step` / `onboarding_step_label` в `GET /admin/accounts` и аккуратный вывод в таблице пользователей без эмодзи.
- [ ] **Шаг 4. Релиз-ноты, тесты и финальный отчет**:
  - Проверить `ASSET_VERSION` / `sw.js`, обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`), не трогая `version.json`.
  - Создать `tests/test_phone_onboarding.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты всех проверок и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/js/onboarding.js
node --check web/static/app.js
node --check web/static/admin/admin.js
node --check web/static/sw.js
python -m pytest -v tests/test_phone_onboarding.py tests/test_phase3a_multiuser_auth_and_slots.py tests/test_phase3d_onboarding_and_admin_accounts.py tests/test_phase3e_isolation_and_auth_fixes.py tests/test_bot_handlers.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```