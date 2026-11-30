# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 1А - УСИЛЕНИЕ БЕЗОПАСНОСТИ, ЗАЩИТА ДОСТУПОВ, ШИФРОВАНИЕ СЕССИОННЫХ ТОКЕНОВ И УКРЕПЛЕНИЕ ПРОКСИ АССЕТОВ (БЕЗ ИЗМЕНЕНИЯ ТАЙМЕРОВ И UI)

Ты выступаешь в роли Senior Principal Security & Backend инженера (Python / AsyncIO / FastAPI / SQLAlchemy / SQLite / Cryptography / Pytest).

Проект готовится к переходу от персонального бота к массовой пользовательской версии. Перед сетевой оптимизацией (Фаза 1Б) и мультитенантностью необходимо выполнить **Фазу 1А**: закрыть все выявленные уязвимости безопасности, доступов и утечек памяти/данных, сохранив **100% текущего функционала, всех игровых таймеров, дизайна «Бетон и Медь» и бесперебойной работы на текущем VPS без принудительного перелогина**.

**Жесткие ограничения и правила безопасности:**
- **НЕ изменять** игровые таймеры, интервалы воркеров, бизнес-логику боев/ходок/рутины/игр и визуальную верстку WebApp (включая `#drawer` / `#sidebar`).
- **НЕ ломать работу в Telegram Mini App iframe** (`https://web.telegram.org`, Telegram iOS/Android/Desktop): в `Content-Security-Policy` для WebApp обязательно разрешить `frame-ancestors 'self' https://web.telegram.org https://*.telegram.org` и НЕ ставить `X-Frame-Options: DENY` на маршруты пользовательского WebApp (строгий `frame-ancestors 'none'` и `X-Frame-Options: DENY` применять только к `/admin`!).
- **Обратная совместимость с текущей БД и `.env` на VPS:** на продакшн-сервере еще не задана переменная `SECRETS_ENCRYPTION_KEY`, а в `sessions` лежат открытые (plaintext) токены. Шифрование должно работать прозрачно (читать старые plaintext-значения, а при сохранении/обновлении записывать зашифрованными с префиксом `enc:v1:`), чтобы пользователь не потерял текущую сессию при обновлении.
- **Вне скоупа текущей задачи (зафиксировано на отдельный последующий этап):** расширенное сканирование ресурсов VPS в админ-панели (раздельный учет потребления `PrisonBot` и соседнего сервиса `autoclip`) в Фазу 1А НЕ входит и реализуется позже.
- **Конфиденциальность `RELEASE_NOTES.md`**: строго нейтральный пользовательский текст с `<!-- bump: patch -->` без упоминания админ-панели, `vps_audit.md`, токенов, шифрования и внутренних деталей безопасности.
- **НЕ редактировать** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- Во всех строках, коде, комментариях и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Защита от бессрочного replay `Telegram initData` (`web/auth.py`, `core/config.py`):**
   - В `validate_telegram_init_data()` добавить обязательную проверку `auth_date`:
     - отклонять `initData` без валидного числового `auth_date`;
     - отклонять просроченные подписи (`now - auth_date > max_age_sec`, где `max_age_sec` по умолчанию берется из `settings.TG_INIT_DATA_MAX_AGE_SEC = 86400` - 24 часа, чтобы не выкидывать пользователя из долго открытого Mini App, но исключить бессрочный replay);
     - отклонять подписи с датой из будущего (`auth_date > now + 60`).
2. **Устранение обхода rate-limiter через подделку `X-Forwarded-For` (`web/auth.py`, `core/config.py`):**
   - Добавить настройку `TRUSTED_PROXIES: str = "127.0.0.1,::1,testclient"`.
   - В `get_client_ip(request)` доверять заголовкам `X-Real-IP` и `X-Forwarded-For` **строго только тогда**, когда реальный адрес сокета `request.client.host` входит в `TRUSTED_PROXIES`.
   - Если запрос пришел напрямую от недоверенного IP - игнорировать `X-Forwarded-For` / `X-Real-IP` и возвращать реальный `request.client.host`.
   - Если запрос пришел от доверенного прокси (Nginx на `127.0.0.1`), брать `X-Real-IP` (если есть) либо самый правый недоверенный IP из `X-Forwarded-For` (а не первый слева, который клиент может подменить).
3. **Запрет передачи секретных токенов в URL Query (`web/auth.py`, `web/static/app.js`):**
   - Полностью убрать прием `query_admin_token` (`?token=`) и `query_init_data` (`?init_data=`) в `verify_admin`, `get_admin_actor`, `verify_live_stream_auth` и `web/admin_routes.py`.
   - Оставить авторизацию только через HTTP-заголовки (`X-Admin-Token`, `X-Telegram-Init-Data`), `HttpOnly` cookie `prisonbot_admin_session` (для `/admin`) и одноразовый короткоживущий `?ticket=` (строго для SSE `/api/v1/live/stream`).
   - В `web/static/app.js` убрать небезопасный fallback `?init_data=...` при подключении `EventSource` - SSE должен подключаться строго через одноразовый тикет из `POST /api/v1/live/ticket` (с безопасным fallback на delta polling при ошибке получения тикета).
   - Исправить очистку `_LIVE_TICKETS` в `web/auth.py`: при превышении лимита удалять только истекшие и самые старые тикеты, не сбрасывая разом все активные тикеты через `.clear()`.
4. **Fail-Closed защита от дефолтного `WEB_ADMIN_TOKEN` и изоляция админской cookie (`core/config.py`, `web/auth.py`, `web/admin_routes.py`):**
   - Добавить отдельную опциональную настройку `ADMIN_COOKIE_SECRET: str = ""` (если пуста - выводить отдельный ключ через `HMAC-SHA256(WEB_ADMIN_TOKEN, "admin-cookie-signing-v1")`, чтобы сам токен не использовался напрямую).
   - Сузить `path` у cookie `prisonbot_admin_session` (с учетом возможного reverse-proxy префикса - безопасно не светить cookie на сторонние сервисы корня, либо оставлять совместимым с `/prison/api/v1/admin` и `/api/v1/admin` без поломки работы за Nginx!).
   - Реализовать проверку `is_insecure_default_admin_token()`: если `settings.DEBUG is False` и `WEB_ADMIN_TOKEN` пустой или равен `"prison_local_admin"` (и не включен явный `ALLOW_INSECURE_DEFAULT_TOKEN=True`), блокировать выдачу админ-сессии и доступ по дефолтному токену с понятным логом ошибки.
5. **Прозрачное шифрование игровых токенов в БД (`core/crypto.py`, `client/auth_provider.py`, `core/models.py`, `requirements.txt`):**
   - Добавить зависимость `cryptography>=43.0.0` в `requirements.txt`.
   - Создать модуль `core/crypto.py` с `encrypt_secret(value)` / `decrypt_secret(value)` на базе `cryptography.fernet.Fernet` (AES-128-CBC + HMAC-SHA256, формат хранения `enc:v1:<fernet_token>`).
   - Ключ шифрования выводить через `SHA-256` -> urlsafe base64 из `settings.SECRETS_ENCRYPTION_KEY` (если в `.env` еще не задан - детерминированный fallback из `WEB_ADMIN_TOKEN` с доменным префиксом `"prisonbot-session-secrets-v1:"` и предупреждением в лог при старте, чтобы текущий VPS работал без ручной правки `.env` прямо сейчас).
   - Интегрировать прозрачное шифрование/расшифровку в `client/auth_provider.py` (и любые другие места записи/чтения `SessionData.access_token`, `refresh_token`, `init_data`):
     - при чтении из БД: если строка начинается с `enc:v1:` -> расшифровать; если это старый открытый plaintext (от прежних версий) -> вернуть как есть (без падения!);
     - при каждой записи/обновлении токена в `SessionData` -> всегда сохранять в зашифрованном виде `enc:v1:...`.
   - Попутно исправить баг в `web/app.py` (строка ~103), где читался несуществующий атрибут `s_row.tg_session_string` на `SessionData` (заменить на безопасный `getattr` или проверку `access_token or refresh_token or init_data`).
6. **Укрепление публичного Asset Proxy и устранение утечки памяти (`core/asset_cache.py`, `web/routes.py`):**
   - **Закрыть утечку памяти в `AssetCacheManager._inflight_locks`:** реализовать ref-counted освобождение блокировок, чтобы после завершения загрузки ассета неиспользуемые `asyncio.Lock` немедленно удалялись из словаря.
   - **Добавить Negative Cache (`403`/`404` с CDN):** кэшировать отсутствующие пути в ограниченном LRU-словаре (TTL `600` сек, макс `2000` ключей), чтобы повторные запросы к битым ассетам не нагружали внешний CDN.
   - **Локальные иконки приоритетнее CDN:** в `proxy_game_asset` и `_fetch_asset_from_cdn` проверять наличие локального файла в `web/static/assets/icons/` (например `assets/icons/PlayerSpriteBack.png`) до обращения к CDN, полностью устранив `403 Forbidden` в логах.
   - **Rate-limit на публичный прокси ассетов:** добавить легкий per-IP sliding-window лимитер (с щедрым порогом для обычной загрузки страниц, например `300` запросов / `60` сек на IP, с очисткой старых ключей и исключением `127.0.0.1` при необходимости тестов, возвращающий `429 Retry-After` при явном флуде).
7. **Security Headers, строгий CORS, фикс SSE GZip для `/logs/stream` и чистка утечки `vps_audit.md` (`web/app.py`, `.gitignore`):**
   - Добавить middleware защитных заголовков:
     - `X-Content-Type-Options: nosniff`
     - `Referrer-Policy: no-referrer`
     - `Permissions-Policy: camera=(), microphone=(), geolocation=()`
     - для `/admin` и `/api/v1/admin/*`: `X-Frame-Options: DENY` и строгий `Content-Security-Policy` с `frame-ancestors 'none'`;
     - для WebApp (`/` и `/prison`): `Content-Security-Policy` с `frame-ancestors 'self' https://web.telegram.org https://*.telegram.org` (совместимый с Telegram WebApp SDK, inline scripts/styles, `data:`, `blob:`, Canvas, Service Worker и текущими внешними источниками иконок/шрифтов - тщательно проверить, чтобы ничего в WebApp не заблокировалось!).
   - Сузить `CORSMiddleware`: заменить `allow_methods=["*"]` и `allow_headers=["*"]` на явные перечни используемых методов (`GET`, `POST`, `PATCH`, `PUT`, `DELETE`, `OPTIONS`, `HEAD`) и заголовков (`Content-Type`, `Authorization`, `X-Admin-Token`, `X-Telegram-Init-Data`, `X-Requested-With`).
   - Исправить `SSEAwareGZipMiddleware` в `web/app.py`: отключать буферизацию GZip не только для `/live/stream`, но и для `/logs/stream` (и любых ответов с `Accept: text/event-stream`).
   - Удалить `vps_audit.md` из рабочего дерева репозитория и добавить `*audit*.md` в `.gitignore`, чтобы серверные аудиты с IP-адресами больше не попадали в Git.

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые и изменяемые файлы
- `requirements.txt` - добавление `cryptography>=43.0.0`.
- `core/crypto.py` (новый) - модуль симметричного шифрования секретов (`Fernet`, `enc:v1:`, прозрачное чтение legacy plaintext, безопасное получение ключа).
- `core/config.py` - новые настройки `SECRETS_ENCRYPTION_KEY`, `ADMIN_COOKIE_SECRET`, `TRUSTED_PROXIES`, `TG_INIT_DATA_MAX_AGE_SEC`, `ALLOW_INSECURE_DEFAULT_TOKEN`.
- `.env.example` - документирование новых переменных окружения (без реальных секретов).
- `client/auth_provider.py` - шифрование при записи и расшифровка при чтении `SessionData` (`access_token`, `refresh_token`, `init_data`).
- `web/auth.py` - проверка `auth_date`, безопасный `get_client_ip()` с `TRUSTED_PROXIES`, удаление `?token=` / `?init_data=` из query, fail-closed проверка дефолтного токена, `ADMIN_COOKIE_SECRET`, безопасная очистка `_LIVE_TICKETS`.
- `web/app.py` - Security Headers middleware, явные `CORS` методы/заголовки, фикс `SSEAwareGZipMiddleware` для `/logs/stream`, фикс `getattr(s_row, ...)` в `lifespan`.
- `web/admin_routes.py` - удаление query-параметра `init_data`/`token` при проверке прав, аккуратная настройка cookie.
- `core/asset_cache.py` - ref-counted очистка `_inflight_locks` (фикс утечки RAM).
- `web/routes.py` - локальный приоритет `web/static/assets/icons/` (фикс `403` на `PlayerSpriteBack.png`), negative-кэш `403/404` с CDN, per-IP rate-limiter на `proxy_game_asset` / `serve_direct_cached_asset`.
- `web/static/app.js`, `web/static/index.html`, `core/version.py`, `web/static/sw.js` - удаление fallback `?init_data=` в SSE `EventSource`, синхронное обновление `ASSET_VERSION` (`20261130_05`) и `sw.js` (`prisonbot-assets-v57`).
- `vps_audit.md` (удаление) и `.gitignore` (добавление `*audit*.md`).
- `RELEASE_NOTES.md` - строго нейтральный патч (`<!-- bump: patch -->`).
- `tests/test_security_phase1a.py` (новый) + точечное обновление устаревших проверок в `tests/test_web_api.py`, `tests/test_admin_panel.py`, `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`, `tests/test_web_endpoints.py`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Шифрование токенов сессии (`core/crypto.py`, `client/auth_provider.py`)
1. В `core/crypto.py` реализовать:
   - `ENC_PREFIX = "enc:v1:"`
   - `_derive_fernet_key(secret_material: str) -> bytes`: `base64.urlsafe_b64encode(hashlib.sha256(secret_material.encode("utf-8")).digest())`.
   - `get_secrets_fernet() -> Fernet`:
     - если `settings.SECRETS_ENCRYPTION_KEY` непустой -> ключ из `f"prisonbot-key-v1:{settings.SECRETS_ENCRYPTION_KEY}"`;
     - иначе -> ключ из `f"prisonbot-fallback-v1:{settings.WEB_ADMIN_TOKEN or 'local'}"` с однократным `logger.warning("SECRETS_ENCRYPTION_KEY не задан - используется производный ключ")`.
   - `encrypt_secret(value: Optional[str]) -> Optional[str]`:
     - для `None` или `""` возвращает исходное значение;
     - если уже начинается с `ENC_PREFIX` - не шифрует повторно (идемпотентность!);
     - иначе возвращает `ENC_PREFIX + get_secrets_fernet().encrypt(value.encode("utf-8")).decode("ascii")`.
   - `decrypt_secret(value: Optional[str]) -> Optional[str]`:
     - для `None` или `""` возвращает исходное значение;
     - если НЕ начинается с `ENC_PREFIX` - возвращает как есть (100% обратная совместимость с текущей БД на VPS!);
     - если начинается с `ENC_PREFIX` - расшифровывает через `Fernet.decrypt`; при `InvalidToken` логирует ошибку и возвращает `None` (запуская штатный рефреш/релогин, без необработанного крэша).
   - `is_encrypted_secret(value: Optional[str]) -> bool`.
2. В `client/auth_provider.py`:
   - при чтении `sess.access_token`, `sess.refresh_token`, `sess.init_data` всегда прогонять через `decrypt_secret(...)`;
   - при сохранении обновленных токенов в `SessionData` всегда сохранять через `encrypt_secret(...)`.
   - проверить `web/admin_routes.py` и `web/routes.py`: если где-то еще напрямую читаются/пишутся поля `SessionData`, перевести их на `encrypt_secret` / `decrypt_secret`.

### 3.2. Усиление аутентификации и IP-определения (`web/auth.py`, `core/config.py`)
1. `validate_telegram_init_data(init_data: str, bot_token: str, admin_id: int, *, max_age_sec: Optional[int] = None, now_ts: Optional[int] = None) -> bool`:
   - После проверки HMAC-SHA256 обязательно проверять `params.get("auth_date")`:
     - парсить `auth_date = int(params["auth_date"])`; при отсутствии или `ValueError` -> `return False`;
     - `effective_now = int(now_ts if now_ts is not None else time.time())`;
     - `effective_max_age = int(max_age_sec if max_age_sec is not None else settings.TG_INIT_DATA_MAX_AGE_SEC)`;
     - если `auth_date > effective_now + 60` -> `return False`;
     - если `effective_max_age > 0 and (effective_now - auth_date) > effective_max_age` -> `return False`.
2. `get_client_ip(request: Optional[Request]) -> str`:
   - Извлечь `peer_ip = str(request.client.host)` (если нет -> `"unknown"`).
   - Разобрать `trusted = {x.strip() for x in (settings.TRUSTED_PROXIES or "").split(",") if x.strip()}`.
   - Если `peer_ip not in trusted`: **вернуть `peer_ip` напрямую**, полностью игнорируя `X-Forwarded-For` и `X-Real-IP`!
   - Если `peer_ip in trusted`:
     - проверить `X-Real-IP` (если непустой и не в `trusted`) -> вернуть его;
     - иначе разобрать `X-Forwarded-For` справа налево и вернуть первый (правый) IP, не входящий в `trusted` (если все в `trusted` - взять самый левый непустой).
3. Удаление токенов из Query-параметров:
   - Убрать `query_admin_token` и `query_init_data` из `verify_admin`, `get_admin_actor`, `is_admin_request`, `require_admin`, `verify_live_stream_auth`.
   - `verify_live_stream_auth` принимает либо одноразовый `?ticket=...`, либо заголовки `X-Admin-Token` / `X-Telegram-Init-Data` (или валидную админ-cookie, если вызвана из админки).
   - В `issue_live_ticket()`: при `len(_LIVE_TICKETS) >= 1000` сначала удалить истекшие, а если все равно `>= 1000` - удалить только 20% самых старых по `exp`, не сбрасывая новые валидные тикеты.
4. Защита от слабого дефолтного `WEB_ADMIN_TOKEN`:
   - В `web/auth.py` добавить `is_admin_token_allowed() -> bool`: если `settings.DEBUG` или `settings.ALLOW_INSECURE_DEFAULT_TOKEN` -> `True`; иначе `token = (settings.WEB_ADMIN_TOKEN or "").strip()` должен быть непустым и `!= "prison_local_admin"`.
   - Проверить все существующие тесты: убедиться, что тестовые фикстуры используют явный токен (например `"test_admin_token"`), а в новом тесте явно проверить отказ при `WEB_ADMIN_TOKEN="prison_local_admin"` и `DEBUG=False`.
5. `ADMIN_COOKIE_SECRET`:
   - `_admin_cookie_secret()` использует `settings.ADMIN_COOKIE_SECRET` (если задан), иначе `hmac.new(b"prisonbot-admin-cookie-v2", token.encode("utf-8"), hashlib.sha256).digest()`.

### 3.3. Защита Asset Cache и Asset Proxy (`core/asset_cache.py`, `web/routes.py`)
1. **Очистка `_inflight_locks` в `core/asset_cache.py`:**
   - Хранить `self._inflight_locks: Dict[str, tuple[asyncio.Lock, int]] = {}` (lock + счетчик активных ожидающих) и контекстный менеджер `@asynccontextmanager async def _acquire_key_lock(self, key: str)`:
     - при входе: получить/создать `(lock, count + 1)`;
     - в `finally`: уменьшить `count`; если `count <= 0`, удалить `key` из `self._inflight_locks`.
   - После завершения загрузки `len(mgr._inflight_locks)` обязан возвращаться к `0`.
2. **Локальные иконки и Negative Cache в `web/routes.py`:**
   - Перед запросом к CDN в `proxy_game_asset` проверять, если `clean_path` начинается с `assets/icons/` (или `icons/`): поискать файл в `web/static/assets/icons/` с проверкой `candidate.resolve().is_relative_to(local_icons_root)` - если найден, отдавать `FileResponse` с `X-Asset-Cache: HIT-LOCAL-ICON` без запроса к CDN (убирает `403` на `PlayerSpriteBack.png`).
   - Ввести `_ASSET_NEGATIVE_CACHE: Dict[str, float]` (TTL `600.0s`, макс `2000` записей с вытеснением старых): при `403`/`404` от CDN запоминать `clean_path` на 10 минут и сразу отдавать безопасный fallback без повторного обращения к CDN.
3. **Per-IP Rate Limiter для публичного прокси ассетов:**
   - Легкий класс `_AssetProxyRateLimiter(max_requests=300, window_sec=60.0, max_tracked_ips=5000)` с автоматической очисткой старых IP.
   - Применять в `proxy_game_asset` и `serve_direct_cached_asset` (используя безопасный `get_client_ip(request)`): при превышении возвращать `429 Too Many Requests` с `Retry-After`.

### 3.4. Security Headers, CORS и SSE GZip (`web/app.py`, `web/static/app.js`)
1. В `SSEAwareGZipMiddleware.__call__`:
   - Пропускать GZip, если путь оканчивается на `/live/stream` ИЛИ `/logs/stream` ИЛИ в заголовках запроса присутствует `accept: text/event-stream`.
2. Добавить `security_headers_middleware` в `web/app.py`:
   - Все ответы:
     - `X-Content-Type-Options: nosniff`
     - `Referrer-Policy: no-referrer`
     - `Permissions-Policy: camera=(), microphone=(), geolocation=()`
   - Для `/admin` и `/api/v1/admin/*`:
     - `X-Frame-Options: DENY`
     - `Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`
   - Для пользовательского WebApp (все остальные HTML-ответы):
     - `Content-Security-Policy`: разрешает `'self'`, `'unsafe-inline'`, `https://telegram.org` (Telegram WebApp JS SDK), `img-src 'self' data: blob: https:`, `connect-src 'self'`, `worker-src 'self'`, `frame-ancestors 'self' https://web.telegram.org https://*.telegram.org` (обязательно сверить в `web/static/index.html` все внешние `<script>` / `<link>` URL, чтобы ни один ресурс не оказался заблокирован!).
3. В `CORSMiddleware`:
   - `allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]`
   - `allow_headers=["Content-Type", "Authorization", "X-Admin-Token", "X-Telegram-Init-Data", "X-Requested-With"]`
4. В `web/static/app.js`:
   - Убрать строку fallback `${API_BASE}/live/stream?init_data=...` в функции построения URL для `EventSource` - если `POST /api/v1/live/ticket` не вернул тикет, возвращать `null` и переключаться на штатный delta polling.
   - Синхронно поднять `ASSET_VERSION = "20261130_05"` (`web/static/app.js`, `web/static/index.html`, `core/version.py`) и `prisonbot-assets-v57` (`web/static/sw.js`).
5. Удалить `vps_audit.md` и добавить `*audit*.md` в `.gitignore`.
6. Обновить `RELEASE_NOTES.md`:
   ```markdown
   <!-- bump: patch -->
   Усилена защита пользовательских сессий, ускорена отдача локальных иконок интерфейса и улучшена стабильность потоковых подключений.
   ```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_security_phase1a.py` и обновить затронутые существующие тесты:

1. **Проверка `auth_date` в `validate_telegram_init_data`:**
   - Свежий `initData` (`auth_date = now - 30`) -> `True`.
   - Просроченный `initData` (`auth_date = now - 90000` при `max_age_sec=86400`) -> `False`.
   - Отсутствующий `auth_date` -> `False`.
   - `auth_date` из будущего (`now + 300`) -> `False`.
2. **Защита от спуфинга `X-Forwarded-For` (`get_client_ip` + `admin_login_rate_limiter`):**
   - Запрос от недоверенного сокета (`198.51.100.7`) с поддельным `X-Forwarded-For: 1.2.3.4` -> возвращает `198.51.100.7` (спуфинг заблокирован, 5 неудачных попыток с разными `X-Forwarded-For` все равно блокируют `198.51.100.7` с `429`).
   - Запрос от доверенного прокси (`127.0.0.1`) с `X-Forwarded-For: 1.1.1.1, 203.0.113.55` -> возвращает правый недоверенный `203.0.113.55` (или `X-Real-IP`).
3. **Запрет секретов в URL Query:**
   - `GET /api/v1/state?token=...` и `GET /api/v1/live/stream?token=...` и `GET /api/v1/live/stream?init_data=...` -> `401 Unauthorized`.
   - `POST /api/v1/live/ticket` (с заголовком `X-Admin-Token`) -> `GET /api/v1/live/stream?ticket=<t>&once=true` -> `200 OK`, повторное использование того же `<t>` -> `401 Unauthorized`.
   - При переполнении `_LIVE_TICKETS` свежие тикеты не стираются полностью.
4. **Fail-Closed дефолтного токена:**
   - При `DEBUG=False`, `ALLOW_INSECURE_DEFAULT_TOKEN=False` и `WEB_ADMIN_TOKEN="prison_local_admin"` вход по дефолтному токену отклоняется.
5. **Шифрование `SessionData` (`core/crypto.py`, `client/auth_provider.py`):**
   - `encrypt_secret` -> префикс `enc:v1:`, повторный вызов идемпотентен, `decrypt_secret` восстанавливает исходный токен.
   - `decrypt_secret("legacy_plain_jwt")` возвращает `"legacy_plain_jwt"` без ошибок (обратная совместимость!).
   - После `AuthProvider.refresh_or_relogin()` в таблице `sessions` в SQLite значения `access_token` и `refresh_token` хранятся зашифрованными (`enc:v1:...`), а `get_valid_token()` возвращает расшифрованный токен.
6. **Защита Asset Cache & Proxy:**
   - После параллельных вызовов `AssetCacheManager.get_or_fetch()` словарь `mgr._inflight_locks` пуст (`len == 0` - утечка устранена).
   - `GET /api/v1/assets/proxy?path=assets/icons/PlayerSpriteBack.png` отдает локальный файл с `X-Asset-Cache: HIT-LOCAL-ICON` без обращения к CDN.
   - Повторный запрос к 404-ассету берется из negative cache (1 вызов CDN вместо 2).
   - Превышение лимита `_AssetProxyRateLimiter` возвращает `429`.
7. **Security Headers, CORS, SSE GZip и чистота репозитория:**
   - Ответ `/` содержит `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` и `Content-Security-Policy` с `frame-ancestors` для `telegram.org` (и без `X-Frame-Options: DENY`).
   - Ответ `/admin` содержит `X-Frame-Options: DENY` и `frame-ancestors 'none'`.
   - `SSEAwareGZipMiddleware` не сжимает `/api/v1/admin/logs/stream`.
   - Файл `vps_audit.md` отсутствует в корне репозитория, `*audit*.md` есть в `.gitignore`.
   - `node --check web/static/app.js`, `node --check web/static/sw.js`, `node --check web/static/admin/admin.js` и полный `python -m pytest -q tests/` - `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Конфигурация, криптография и удаление утечки (`requirements.txt`, `core/config.py`, `core/crypto.py`, `client/auth_provider.py`, `vps_audit.md`, `.gitignore`, `.env.example`)**:
  - Добавить `cryptography>=43.0.0` в `requirements.txt` (и установить в локальный venv, если еще не установлен).
  - Создать `core/crypto.py` с прозрачным шифрованием `enc:v1:` и обратной совместимостью с plaintext.
  - Перевести чтение/запись `SessionData` в `client/auth_provider.py` (и проверить все прочие обращения к `SessionData`) на `encrypt_secret` / `decrypt_secret`.
  - Удалить `vps_audit.md` и обновить `.gitignore` (`*audit*.md`).
- [ ] **Шаг 2. Усиление аутентификации и доступов (`web/auth.py`, `web/admin_routes.py`, `web/static/app.js`)**:
  - Добавить проверку `auth_date` в `validate_telegram_init_data`, безопасный `get_client_ip` с `TRUSTED_PROXIES`, запрет `?token=` / `?init_data=` в query-параметрах, `ADMIN_COOKIE_SECRET`, fail-closed проверку дефолтного `WEB_ADMIN_TOKEN` и аккуратную очистку `_LIVE_TICKETS`.
  - Убрать fallback `?init_data=` для SSE в `web/static/app.js`.
- [ ] **Шаг 3. Укрепление Asset Proxy, кэша и HTTP-безопасности (`core/asset_cache.py`, `web/routes.py`, `web/app.py`)**:
  - Закрыть утечку `_inflight_locks` в `AssetCacheManager`.
  - Добавить локальный приоритет `web/static/assets/icons/`, negative cache на `403/404` и per-IP rate-limiter на прокси ассетов.
  - Добавить Security Headers middleware (с учетом Telegram WebApp iframe!), сузить CORS, исправить `SSEAwareGZipMiddleware` для `/logs/stream` и исправить `getattr` на `SessionData` в `web/app.py`.
- [ ] **Шаг 4. Кэш-бастинг, `RELEASE_NOTES.md` и полное тестирование**:
  - Синхронно обновить `ASSET_VERSION = "20261130_05"` (`app.js`, `index.html`, `core/version.py`), кэш `sw.js` (`prisonbot-assets-v57`) и `RELEASE_NOTES.md` (`<!-- bump: patch -->`, строго нейтральный текст).
  - Написать `tests/test_security_phase1a.py` и обновить затронутые старые тесты (например, `?token=` в `tests/test_web_api.py`).
  - Прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`), удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести сводку по каждому из 7 пунктов безопасности, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_security_phase1a.py tests/test_auth_provider.py tests/test_admin_panel.py tests/test_admin_observability.py tests/test_asset_cache.py tests/test_audit_fixes.py
python -m pytest -q tests/
git status --short
```