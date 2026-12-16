# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 3 - КРИПТОГРАФИЯ, НАДЕЖНОСТЬ TELETHON, СЛУЖЕБНЫЙ СКАНЕР, КВОТЫ ОЧЕРЕДИ И ВЕБ-БЕЗОПАСНОСТЬ

Ты выступаешь в роли Senior Python Backend Engineer, Application Security Engineer и Telegram/MTProto Specialist. Твоя задача - выполнить Спринт 3 технической стабилизации проекта «Общак Бот» (`PrisonBot`): перевести шифрование секретов на независимый ключ с мягкой ротацией (`P0-4`, `A7`), изолировать глобальные сканеры строго на технический аккаунт `#30` (`obwak_bot`), устранить гонки, утечки, отсутствие прокси и проблемы `FloodWait` в Telethon (`P0-1`, `P1-2`, `B5`), закрыть гонки квот и очереди `waitlist` (`B1`), а также закрыть DOM XSS, rate-limiting, утечки ПДн в логи и контроль демо-SSE (`P1-6`, `P0-2`, `B12`, `S2`).

**ВАЖНЫЕ ОГРАНИЧЕНИЯ СПРИНТА:**
- **БЕЗ ПОТЕРИ ТЕКУЩИХ СЕССИЙ НА ПРОДЕ:** все 32 активных аккаунта в продакшене должны продолжить работу без принудительного перевхода. Для перехода на независимый `SECRETS_ENCRYPTION_KEY` обязательна поддержка мягкого чтения предыдущих/legacy-ключей и отдельный безопасный скрипт перешифровки с проверкой счетчиков.
- **БЕЗ БИЛЛИНГА:** платежи, тарифы и подписки в этом спринте не добавляются.
- **СЛУЖЕБНЫЙ СКАНЕР СТРОГО `#30`:** для глобальных сканеров (КАПТЕРКА, каналы рейдов) использовать только назначенный служебный аккаунт (`SERVICE_SCANNER_ACCOUNT_ID=30`), с полным запретом fallback на чужие клиентские сессии.
- **ЧИСТОТА РЕПОЗИТОРИЯ И ТЕСТОВ:** не изменять отслеживаемые файлы в `storage/`, не ломать существующие тесты, все новые тесты обязаны работать офлайн без внешней сети.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### Проблемы, устраняемые в Спринте 3
1. **Небезопасный fallback-ключ шифрования и ротация секретов (`P0-4`, `A7`):**
   - В `core/crypto.py` при пустом `SECRETS_ENCRYPTION_KEY` ключ Fernet вычисляется детерминированно как `SHA256(WEB_ADMIN_TOKEN)`. Смена админ-токена делает все зашифрованные токены, `StringSession` и `proxy_url` в БД нечитаемыми, а компрометация `WEB_ADMIN_TOKEN` раскрывает все сессии.
   - В `web/auth.py` секрет подписи админских cookie также использует слабый fallback.
   - Нет версионированного keyring для бесшовной ротации ключей без даунтайма.
2. **Использование чужих сессий для общих сканеров и двойной цикл коннектов (`A7`, слепок `v3.33.3`):**
   - В `telegram/combo_chat_scanner.py` резервный поиск клиента выбирает активные пользовательские сессии (в продакшене КАПТЕРКУ сканировал клиентский `#7 Адидас 22`), что нарушает границы доверия и подвергает чужие Telegram-аккаунты риску ограничений.
   - Каждые 4 минуты сканер КАПТЕРКИ делает двойной цикл `Connect -> Disconnect -> Connect -> Disconnect` в течение одной секунды (~720 лишних MTProto-подключений в сутки).
   - Текст на экране онбординга (`web/static/js/onboarding.js`) обещает шифрование данных сессии, хотя файловые `.session` SQLite на диске не шифруются прикладно.
3. **Гонки, утечки, `FloodWait` и отсутствие прокси в Telethon (`P0-1`, `P1-2`, `B5`):**
   - В `telegram/webview.py` нет per-session `asyncio.Lock`, подключение `connect()` выполняется до `try`, нет обработки `FloodWaitError`, `AuthKeyDuplicatedError` и `SessionRevokedError`.
   - `core/onboarding.py` и `telegram/raid_channel_scanner.py` допускают прямой `disconnect()` мимо реестра и ранние выходы до очистки; при использовании `StringSession` с пустым путем клиенты могут не регистрироваться в `_ACTIVE_CLIENTS_BY_PATH`.
   - В `telegram/combo_chat_scanner.py` срок `FloodWait` обрезается до 600 секунд, а флаг `force` обходит проверку.
   - `create_telegram_client` в `telegram/session_manager.py` не передает `acc.proxy_url` в `TelegramClient`, из-за чего весь MTProto-трафик идет с одного IP сервера.
   - При слете сессии в логах и ответах выдается сырое CLI-сообщение `Запустите 'python main.py --init-session' для первичного входа`.
4. **Переполнение слотов, сломанный TTL для `waitlist` и дубли `game_user_id` (`B1`):**
   - `_compute_slots_in_session` не учитывает `pending_auth` без сессии; `waitlist_only` выдает `pending_auth`; при финализации нет повторной проверки квоты -> при лимите `1` активируются `2` аккаунта.
   - Очистка просроченных заявок считает TTL от `created_at` вместо `waitlist_notified_at`, из-за чего долго ожидавший пользователь рискует потерять заявку сразу после приглашения.
   - Цикл продвижения очереди способен раздать несколько приглашений на одно свободное место; отсутствует атомарная защита от дублей `game_user_id` среди активных аккаунтов.
5. **Веб-безопасность: DOM XSS, rate-limit, логи и демо-SSE (`P1-6`, `P0-2`, `B12`, `S2`):**
   - 16 мест `innerHTML` без `escapeHtml` в `fitting_room.js`, `wardrobe.js` и `onboarding.js`.
   - Нет rate-limiting на чувствительных пользовательских эндпоинтах `/api/v1/*` (регистрация, онбординг, демо-доступ, ручные POST-действия).
   - Санитизация логов (`sanitize_log_message`) покрывает не все каналы вывода (`main.py`, `accounts_repo.py`, `http_client.py`, `admin_snapshot.py` могут логировать телефоны/чувствительные поля); `web/routers/profile.py` местами отдает пользователю сырой текст исключений.
   - Открытый SSE-поток в `web/routers/system.py` не перепроверяет срок/отзыв `DemoGrant`.
   - В `web/admin_routes.py` флаг `Secure` у админской cookie и проверка `Origin` требуют усиления в продакшене (`DEBUG=False`).

### Ожидаемый бизнес-результат
- Независимая криптография с возможностью безопасной ротации ключей без потери ни одного из 32 текущих пользователей.
- Глобальные сканеры работают строго от технического аккаунта `#30` (`obwak_bot`) с одним чистым коннектом за цикл.
- Стабильный Telethon-слой с per-session локами, проксированием, честным `FloodWait` и понятным статусом `needs_reauth`.
- Строгое соблюдение лимитов слотов и честная работа `waitlist` без случайной потери заявок.
- Закрытые векторы DOM XSS, анти-абуз на `/api/v1/*` и чистые санитизированные логи во всех каналах.

---

## 2. КОНФИГУРАЦИЯ

### Затрагиваемые файлы и модули
- **Криптография и конфиг:** `core/crypto.py`, `core/config.py`, `.env.example`, `main.py`, `scripts/rotate_secrets_key.py` (новый).
- **Telethon и сканеры:** `telegram/session_manager.py`, `telegram/webview.py`, `telegram/combo_chat_scanner.py`, `telegram/raid_channel_scanner.py`, `core/onboarding.py`, `client/auth_provider.py`.
- **Слоты и `waitlist`:** `core/db/accounts_repo.py`, `core/onboarding.py`, `core/models.py`.
- **Веб-безопасность, SSE и логи:** `web/auth.py`, `web/app.py`, `web/admin_routes.py`, `web/routers/profile.py`, `web/routers/system.py`, `core/admin_logs.py`, `core/admin_snapshot.py`, `client/http_client.py`.
- **Фронтенд:** `web/static/js/fitting_room.js`, `web/static/js/wardrobe.js`, `web/static/js/onboarding.js`.
- **Релизные заметки:** `RELEASE_NOTES.md` (метка `<!-- bump: patch -->`).

### Новые параметры конфигурации (`core/config.py`, `.env.example`)
- `SECRETS_ENCRYPTION_KEY: str = ""` - основной независимый ключ шифрования секретов (при `DEBUG=False` обязателен и не может совпадать с `WEB_ADMIN_TOKEN`).
- `SECRETS_ENCRYPTION_PREVIOUS_KEYS: str = ""` - список предыдущих ключей через запятую (только для чтения при бесшовной ротации).
- `SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK: bool = False` - явный временный флаг read-only совместимости на период одноразовой перешифровки продакшена со старого `SHA256(WEB_ADMIN_TOKEN)` на `SECRETS_ENCRYPTION_KEY` (в `.env.example` по умолчанию `false`).
- `WEB_COOKIE_SECRET: str = ""` - отдельный секрет для подписи админских cookie (в `DEBUG=False` независим от дефолтных констант и от `SECRETS_ENCRYPTION_KEY`).
- `SERVICE_SCANNER_ACCOUNT_ID: int = 30` - явный ID технического аккаунта (`#30 obwak_bot`) для глобальных сканеров (КАПТЕРКА, каналы рейдов); при `<= 0` или недоступности аккаунта глобальный сканер не подставляет чужие аккаунты.
- `API_RATE_LIMIT_ENABLED: bool = True` и базовые пороги rate-limiter'а для чувствительных маршрутов `/api/v1/*`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Независимое шифрование секретов и бесшовная ротация (`P0-4`, `A7`)
1. **Keyring и fail-fast (`core/crypto.py:L22-34, L52-66`, `main.py`):**
   - Реализовать `MultiFernet`/keyring на основе `SECRETS_ENCRYPTION_KEY` (первый ключ - единственный для записи, с явным `key_id`/префиксом формата или совместимым `enc:v1:`/`enc:v2:`) и `SECRETS_ENCRYPTION_PREVIOUS_KEYS` (дополнительные ключи для чтения).
   - При `DEBUG=False`: запретить запуск без заданного `SECRETS_ENCRYPTION_KEY` (или если он равен `WEB_ADMIN_TOKEN` / дефолту `"prison_local_admin"`). При `DEBUG=True` допускается временный dev-ключ в памяти/локальном режиме.
   - Если `SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK=True`, разрешать **только чтение** записей, зашифрованных старым деривированным ключом `SHA256(WEB_ADMIN_TOKEN)` (с логированием `WARNING` один раз), а все новые записи всегда шифровать основным `SECRETS_ENCRYPTION_KEY`.
   - Запретить запись открытого plaintext; чтение legacy plaintext оставить строго управляемым (или переводить в шифрованный вид при перешифровке).
2. **Скрипт безопасной перешифровки (`scripts/rotate_secrets_key.py`):**
   - Создать CLI-скрипт (поддерживает `--dry-run`, `--from-legacy-admin-token`), который читает все зашифрованные поля в БД (`SessionData`, `Account.proxy_url`, зашифрованные Telegram `StringSession` и др.), перешифровывает их активным `SECRETS_ENCRYPTION_KEY`, проверяет 100% успешную обратную расшифровку до `commit` и выводит сводку (`checked`, `rotated`, `already_current`, `failed`).
3. **Независимый секрет админских cookie (`web/auth.py:L159-165`):**
   - Использовать `WEB_COOKIE_SECRET` (в `DEBUG=False` запретить небезопасные дефолты `"local"` / `"prison_local_admin"` и привязку к `SECRETS_ENCRYPTION_KEY`).

### 3.2. Служебный сканер `#30`, хранение сессий и устранение двойного коннекта (`A7`, `v3.33.3`)
1. **Привязка глобальных сканеров строго к `SERVICE_SCANNER_ACCOUNT_ID` (`telegram/combo_chat_scanner.py:L530-552, L715-735`, `telegram/raid_channel_scanner.py`):**
   - Удалить резервный перебор пользовательских сессий для глобального сканирования КАПТЕРКИ и каналов рейдов.
   - Выбирать клиент строго для `settings.SERVICE_SCANNER_ACCOUNT_ID` (по умолчанию `30`). Если аккаунт `#30` отсутствует, не активен или его Telegram-сессия не авторизована - завершать тик с четким `WARNING` (например, `service_scanner_account_unavailable account_id=30`) без попыток использовать сессии других пользователей.
2. **Устранение двойного цикла `Connect/Disconnect` в `telegram/combo_chat_scanner.py`:**
   - Найти причину, по которой в одном тике сканирования КАПТЕРКИ происходят два последовательных подключения и отключения MTProto (`Connecting -> Complete -> Disconnecting -> Connecting -> Complete -> Disconnecting` за 1 секунду).
   - Объединить проверку авторизации и чтение сообщений в рамках **одного** открытого MTProto-соединения за тик.
3. **Хранение сессий и честный текст онбординга (`telegram/session_manager.py:L207-235`, `core/onboarding.py:L344-349`, `web/static/js/onboarding.js:L274-282`):**
   - Обеспечить приоритетное использование зашифрованной `StringSession` в БД (зашифрованной через `core/crypto.py`) при наличии, а для любых локальных `.session`-файлов выставлять строгие права доступа на POSIX (`chmod 0o600` на файл, `0o700` на каталог `storage/sessions`, игнорируя неподдерживаемые операции на Windows).
   - Привести текст на экране онбординга в `web/static/js/onboarding.js:L274-282` в точное соответствие с фактическим хранением сессий и токенов.

### 3.3. Надежность Telethon / MTProto и проксирование (`P0-1`, `P1-2`, `B5`)
1. **Единый контекст-менеджер, per-session `asyncio.Lock` и учет `StringSession` (`telegram/session_manager.py:L20-66, L207-235`):**
   - Ввести стабильный ключ регистрации и блокировки сессии: для файловой сессии - нормализованный путь, для `StringSession` - детерминированный ключ на базе `account_id` + короткого хеша сессии (исключить пустой ключ и потерю регистрации клиентов `StringSession`).
   - Реализовать per-session `asyncio.Lock` и единый async context manager `managed_telegram_client(...)`, который:
     - захватывает лок сессии;
     - создает клиент (с прокси);
     - выполняет `await client.connect()` **внутри** `try`;
     - в `finally` гарантированно вызывает `safe_disconnect_client(...)` и снимает клиент из реестра активных соединений (даже при исключении или `CancelledError`).
   - Перевести `telegram/webview.py:L51-85`, `core/onboarding.py:L587-599, L764-788` (заменить прямые `disconnect()`) и `telegram/raid_channel_scanner.py:L82-109` (закрыть ранние выходы без очистки) на `managed_telegram_client(...)` / `safe_disconnect_client`.
2. **Проксирование `TelegramClient` (`telegram/session_manager.py:L210-230`, `core/onboarding.py:L225, L411`):**
   - Добавить чистый парсер `parse_telethon_proxy(proxy_url: Optional[str])` с поддержкой `socks5://`, `socks4://`, `http://` (включая `user:pass@host:port`) и передавать результат в `TelegramClient(..., proxy=...)`.
   - При некорректном формате `proxy_url` логировать `WARNING` (без вывода пароля прокси!) и обрабатывать предсказуемо без падения.
3. **Честный `FloodWaitError` и обработка слета сессий (`telegram/webview.py`, `telegram/combo_chat_scanner.py:L646-651, L882-885`, `client/auth_provider.py`):**
   - Убрать урезание `FloodWaitError.seconds` до `600` секунд в `combo_chat_scanner.py` и запретить обход активного `FloodWait`-карантина флагом `force`.
   - В `telegram/webview.py` явно ловить:
     - `FloodWaitError`: выставлять account/session-level карантин на полный `e.seconds` (с запасом `+1..3с`) и не повторять вызовы до его окончания;
     - `AuthKeyDuplicatedError`, `SessionRevokedError`, `UnauthorizedError` / неавторизованную сессию: останавливать повторные попытки этой сессии, помечать статус авторизации аккаунта как `needs_reauth`, и формировать понятное пользовательское сообщение для перевхода в Mini App вместо сырого `Запустите 'python main.py --init-session' для первичного входа`.

### 3.4. Квоты слотов, `waitlist` и уникальность `game_user_id` (`B1`)
1. **Честный подсчет мест и брони (`core/db/accounts_repo.py:L297-326, L607-660, L742-764, L971-978, L1066-1077`):**
   - В `_compute_slots_in_session` учитывать занятыми как активные аккаунты, так и действующие (непросроченные) брони `pending_auth` (даже если сессия еще не записана).
   - В режиме `waitlist_only` при регистрации строго ставить пользователя в `waitlisted`, не выдавая `pending_auth`.
   - В очистке просроченных `pending_auth` (`accounts_repo.py:L971-978`) отсчитывать срок действия приглашения/брони от `COALESCE(waitlist_notified_at, offer_accepted_at, created_at)` (с приоритетом `waitlist_notified_at` для продвинутых из очереди), чтобы давно ожидавший пользователь не терял место сразу после приглашения.
   - В цикле продвижения очереди (`accounts_repo.py:L1066-1077`) вычислять точное число свободных мест с учетом уже выданных активных броней и выдавать не больше `free_slots` приглашений (не раздавать несколько приглашений на одно место).
2. **Атомарная проверка слотов и дублей `game_user_id` при активации (`core/onboarding.py:L315-364`):**
   - В `_finalize_account_connection` под транзакционной блокировкой (например, `pg_advisory_xact_lock` для слотов/квоты и проверка активных записей) повторно проверять, что активация не превышает установленный лимит слотов (если аккаунт не занимает уже учтенную бронь - не допускать `2 из 1`).
   - Атомарно проверять отсутствие другого активного аккаунта с тем же непустым `game_user_id` внутри той же транзакции перед переводом в `active`.

### 3.5. Веб-безопасность: DOM XSS, rate-limiting, санитизация логов и демо-SSE (`P1-6`, `P0-2`, `B12`, `S2`)
1. **Закрытие 16 точек DOM XSS (`web/static/js/fitting_room.js:L1638-2013`, `web/static/js/wardrobe.js:L190-470`, `web/static/js/onboarding.js:L84, L974`):**
   - Подключить/использовать `escapeHtml()` (единый безопасный хелпер) для всех динамических строковых интерполяций (`itm.zone`, `itm.description`, имена, ошибки и др.) перед подстановкой в `innerHTML`, либо заменить на `textContent`.
2. **Rate-limiting на чувствительные маршруты `/api/v1/*` (`web/auth.py`, `web/app.py`):**
   - Реализовать легкий in-process sliding-window / token-bucket rate limiter с автоматической очисткой просроченных бакетов по TTL (без утечек памяти) и применить его к:
     - регистрации и онбордингу (`/api/v1/account/register`, `/api/v1/onboarding/*`, `/api/v1/account/connect/*`);
     - выдаче/проверке демо-доступа;
     - ручным мутирующим `POST`-действиям `/api/v1/*` (разумный лимит, не мешающий нормальному игроку, например 30-60 req/min на пользователя, но отсекающий флуд/перебор).
   - Возвращать `HTTP 429` с заголовком `Retry-After` и понятным JSON-ответом.
3. **Единая санитизация логов и скрытие стектрейсов (`main.py:L45-70`, `core/admin_logs.py:L30-50, L283-298`, `core/admin_snapshot.py:L270-284`, `core/db/accounts_repo.py:L1001-1007`, `client/http_client.py:L442-456`, `web/routers/profile.py:L1265-1269, L1712-1737`):**
   - Подключить фильтр на базе `sanitize_log_message` ко всем корневым обработчикам логов (`StreamHandler` / консольный вывод, файловый лог, буфер админ-логов и диагностический слепок).
   - Расширить `sanitize_log_message`: маскировать номера телефонов (`+7...` / `79...` / международные форматы в контексте `phone=`), пароли прокси `://user:pass@`, `StringSession`, `initData`, `Bearer`/JWT и cookie.
   - В `web/routers/profile.py:L1265-1269, L1712-1737` заменить возврат сырых `str(exc)` на безопасный пользовательский текст и краткий `error_id` (полный трейс писать только в серверный лог).
4. **Контроль `DemoGrant` в активном SSE и защита админ-cookie (`web/routers/system.py:L1301-1365`, `web/admin_routes.py:L424-441`):**
   - В SSE-генераторе для демо-сессии периодически (например, каждые 15-30 секунд или на каждом heartbeat/событии) проверять, что `DemoGrant` еще действителен и не отозван; при истечении/отзыве отправлять событие закрытия и завершать поток.
   - В `web/admin_routes.py:L424-441` устанавливать `secure=True` при `not settings.DEBUG` или при HTTPS/`X-Forwarded-Proto: https`, и проверять совпадение `Origin`/`Referer` на изменяющих (`POST`/`PUT`/`DELETE`) запросах админки по cookie.

---

## 4. ТЕСТИРОВАНИЕ

Создать регрессионный файл `tests/test_sprint3_security_telethon_and_slots.py`, покрывающий все исправления спринта:

1. **Тест `P0-4` / `A7` (криптография и ротация):**
   - При `DEBUG=False` и пустом `SECRETS_ENCRYPTION_KEY` (или равном `WEB_ADMIN_TOKEN`) валидация/инициализация завершается с ошибкой (fail-fast).
   - Запись, зашифрованная старым ключом (`SECRETS_ENCRYPTION_PREVIOUS_KEYS` или `SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK=True`), успешно расшифровывается, а новые записи шифруются только основным `SECRETS_ENCRYPTION_KEY`.
   - Смена `WEB_ADMIN_TOKEN` при заданном `SECRETS_ENCRYPTION_KEY` не ломает расшифровку токенов.
   - Проверка `scripts/rotate_secrets_key.py` на тестовой БД (`dry-run` и реальная перешифровка с проверкой счетчиков).
2. **Тест `A7` (служебный сканер `#30` и один коннект за цикл):**
   - При наличии активных аккаунтов `#7` и `#30` сканер КАПТЕРКИ и рейдов выбирает **только** `#30`.
   - Если `#30` недоступен/отсутствует, сканер **не** подставляет `#7` (возвращает статус пропуска/диагностики).
   - За один тик `combo_chat_scanner` вызывает `connect()` ровно **1 раз** (не 2).
3. **Тест `P0-1` / `P1-2` / `B5` (Telethon локи, очистка, прокси и `FloodWait`):**
   - Два параллельных вызова `fetch_fresh_init_data` для одной сессии сериализуются через per-session `asyncio.Lock`.
   - При ошибке во время `connect()` или внутри тела контекста клиент гарантированно отключается и удаляется из реестра (счетчик активных клиентов возвращается к `0`, включая `StringSession` с пустым путем).
   - `parse_telethon_proxy` корректно разбирает `socks5://user:pass@host:1080` и `http://host:8080`, и `create_telegram_client` передает `proxy` в `TelegramClient`.
   - `FloodWaitError(1800)` ставит карантин на полные `1800с` (не обрезает до `600с`) и не обходится флагом `force=True`.
   - `AuthKeyDuplicatedError` / `SessionRevokedError` переводят статус в `needs_reauth` и не содержат в сообщении `python main.py --init-session`.
4. **Тест `B1` (слоты, `waitlist` и дубли `game_user_id` на PostgreSQL):**
   - При квоте `1` две заявки не могут обе активироваться (`2 из 1` невозможно).
   - В режиме `waitlist_only` регистрация ставит строго в `waitlisted`.
   - Приглашенный из очереди старый аккаунт (с давним `created_at`, но свежим `waitlist_notified_at`) **не** удаляется очисткой раньше срока.
   - Цикл приглашений при 1 свободном месте выдает ровно 1 приглашение.
   - Попытка активировать второй аккаунт с тем же активным `game_user_id` отклоняется.
5. **Тест `P1-6` / `P0-2` / `B12` / `S2` (XSS, rate-limit, санитизация логов, демо-SSE):**
   - Проверка `escapeHtml` в `fitting_room.js`, `wardrobe.js`, `onboarding.js` (синтаксис `node --check` + unit-проверка экранирования `<script>`/`<img>`).
   - Превышение лимита запросов на `/api/v1/*` возвращает `HTTP 429` + `Retry-After`.
   - `sanitize_log_message` и корневой `logging.Filter` маскируют телефон, пароль прокси, JWT и `initData` во всех каналах вывода; `profile.py` не возвращает сырой текст исключений.
   - Отозванный/истекший `DemoGrant` приводит к закрытию открытого SSE-потока.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] Прочитать все затронутые файлы из раздела 2 и зафиксировать существующие контракты и тесты (`test_security_phase1a.py`, `test_phase3a_multiuser_auth_and_slots.py`, `test_phase3e_isolation_and_auth_fixes.py`, `test_combo_chat_scanner.py`, `test_onboarding*.py`).
- [ ] Реализовать keyring, fail-fast при `DEBUG=False`, независимый `WEB_COOKIE_SECRET` и скрипт `scripts/rotate_secrets_key.py` (`P0-4`, `A7`).
- [ ] Привязать глобальные сканеры строго к `SERVICE_SCANNER_ACCOUNT_ID=30` без fallback на клиентские аккаунты, убрать двойной `Connect/Disconnect` в `combo_chat_scanner.py` и привести права/текст хранения сессий в соответствие (`A7`, `v3.33.3`).
- [ ] Реализовать `managed_telegram_client`, per-session `asyncio.Lock`, корректную регистрацию `StringSession`, проксирование `TelegramClient`, полный `FloodWait`-карантин и `needs_reauth` без CLI-сообщений (`P0-1`, `P1-2`, `B5`).
- [ ] Исправить учет броней `pending_auth`, режим `waitlist_only`, расчет TTL от `waitlist_notified_at`, ограничение числа приглашений и атомарную проверку слотов/`game_user_id` при финализации (`B1`).
- [ ] Закрыть 16 точек DOM XSS (`escapeHtml`), добавить TTL rate-limiter на `/api/v1/*`, единый `logging.Filter` санитизации, скрытие стектрейсов в `profile.py`, проверку `DemoGrant` в SSE и усиление `Secure`/`Origin` в админке (`P1-6`, `P0-2`, `B12`, `S2`).
- [ ] Написать `tests/test_sprint3_security_telethon_and_slots.py` и обновить `RELEASE_NOTES.md` с меткой `<!-- bump: patch -->` (нейтральный стиль без эмодзи).
- [ ] Прогнать проверку синтаксиса Python/JS, целевые тесты, полный прогон `pytest`, проверить `git status -s` и очистить `.pytest_cache` / `__pycache__`.

### Команды проверки
```bash
python -B -m compileall -q main.py bot client core telegram web workers scripts
node --check web/static/js/fitting_room.js web/static/js/wardrobe.js web/static/js/onboarding.js
python -m pytest -q tests/test_sprint3_security_telethon_and_slots.py tests/test_security_phase1a.py tests/test_phase3a_multiuser_auth_and_slots.py tests/test_phase3e_isolation_and_auth_fixes.py tests/test_stability_block2.py tests/test_sprint1_isolation_and_test_safety.py tests/test_sprint2_money_lifecycle_and_prod_fixes.py
python -m pytest -q tests/
git status -s
```