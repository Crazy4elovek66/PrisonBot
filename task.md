# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ HTTP 500 ПРИ QR-АВТОРИЗАЦИИ TELEGRAM (`LoginTokenSuccess`), ГОНКИ ЗАКРЫТИЯ HTTP-КЛИЕНТА И ШУМА ПО ВРЕМЕННЫМ `HTTP 502`

Ты выступаешь в роли Senior Principal Backend инженера (Python 3.10/3.11 / FastAPI / Telethon / httpx / SQLAlchemy 2.0 / PostgreSQL 18 / Pytest).

**Контекст текущего состояния (`ObwakBot`, `v3.21.0`, `620 passed`):**
- В Telegram-мониторинге продакшена зафиксированы три проблемы:
  1. **Критический баг (`HTTP 500` на `POST /api/v1/account/connect/tg/qr/start`):**
     ```text
     File "/opt/prisonbot/web/routers/accounts.py", line 346, in post_account_connect_tg_qr_start
       res = await telegram_onboarding_manager.start_qr_login(...)
     File "/opt/prisonbot/core/onboarding.py", line 694, in start_qr_login
       qr_svg = self.make_qr_svg_data_uri(qr_login.url)
     File ".../telethon/tl/custom/qrlogin.py", line 57, in url
       return 'tg://login?token=...'
     AttributeError: 'LoginTokenSuccess' object has no attribute 'token'
     ```
     Если Telethon-сессия аккаунта уже авторизована или Telegram мгновенно вернул `LoginTokenSuccess` вместо `LoginToken`, обращение к `qr_login.url` роняет эндпоинт с `AttributeError` и `HTTP 500`, блокируя пользователю завершение подключения.
  2. **Гонка закрытия `httpx.AsyncClient` (`Cannot send a request, as the client has been closed.`):**
     В один момент времени (`00:09:44-45 МСК`) сразу пять запросов (`workers.routine_worker`, `workers.social_worker` и `web.routers.profile` для коллекций, талантов и месячных делюг) упали с `RuntimeError: Cannot send a request, as the client has been closed.` - типичная гонка при рестарте/переподключении аккаунта или закрытии старого `httpx.AsyncClient`, когда активные воркеры и веб-роутер еще держат ссылку на закрытый клиент.
  3. **Ложные `ERROR`-алерты при кратковременных `HTTP 502` от игрового сервера:**
     В `workers.social_worker` при получении разового `HTTP 502 / Server Error (HTML)` от сервера игры при запросе заявок в друзья логируется `ERROR`, что вызывает ложный алерт в Telegram-мониторинг, хотя это временный сбой на стороне игры.

**Жесткие ограничения и правила безопасности:**
- **Никаких поломок авторизации и многопользовательской изоляции:** исправления в `core/onboarding.py`, `client/http_client.py` и воркерах должны строго соблюдать изоляцию по `account_id` и не затрагивать сессии других пользователей.
- **Фронтенд без необходимости не трогать:** если все три проблемы полностью закрываются на бэкенде и текущий фронтенд корректно обрабатывает ответ `already_authorized` / `authorized` от `POST /api/v1/account/connect/tg/qr/start`, клиентские файлы не изменять и `ASSET_VERSION` / `ASSET_CACHE_NAME` не бампать. Если же потребуется правка JS, выполнить синхронный бамп версий ассетов и `sw.js`. Файл `version.json` НЕ менять!
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания Telethon, httpx, БД, кэша, воркеров, роутеров и внутренней архитектуры (`test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Безопасная обработка `LoginTokenSuccess` и уже авторизованной сессии в `start_qr_login`
1. Провести аудит `core/onboarding.py` (`TelegramOnboardingManager.start_qr_login` и сопутствующих методов) и `web/routers/accounts.py` (`post_account_connect_tg_qr_start`), а также проверить, как фронтенд обрабатывает ответ этого эндпоинта.
2. В `start_qr_login`:
   - До вызова `client.qr_login()` проверять `await client.is_user_authorized()`.
   - После вызова `qr_login = await client.qr_login()` безопасно проверять тип ответа (`isinstance(getattr(qr_login, "_resp", None), LoginTokenSuccess)` или `hasattr(getattr(qr_login, "_resp", None), "token")`), не допуская необработанного `AttributeError` при обращении к `qr_login.url`.
   - Если сессия уже авторизована или Telegram сразу вернул `LoginTokenSuccess`:
     - корректно завершить Telegram-часть онбординга (сохранить строку/файл сессии, обновить статус подключения в БД, при необходимости перевести аккаунт в готовое состояние по штатному пути завершения QR-логина);
     - вернуть валидный `200 OK` JSON-ответ с понятным статусом (например, `status: "authorized"` / `already_authorized: True`, `qr_svg: None`, в полном соответствии с контрактом `web/routers/accounts.py` и фронтенда), без `HTTP 500` и без `AttributeError`.
   - Если `qr_login.url` все же недоступен по иной причине (например, `LoginTokenMigrateTo` или сетевой сбой) - обработать миграцию DC / вернуть корректную контролируемую ошибку `4xx`/`503` с понятным сообщением пользователю, без сырого `AttributeError`.

### 1.2. Устранение гонки `Cannot send a request, as the client has been closed.`
1. Провести аудит `client/http_client.py` и мест жизненного цикла аккаунтов (`core/account_manager.py` / `core/runtime.py` / `web/routers/profile.py` / `workers/routine_worker.py` / `workers/social_worker.py`), где создается, используется и закрывается `httpx.AsyncClient`.
2. Реализовать надежную защиту от обращений к закрытому `httpx.AsyncClient`:
   - Ввести явный флаг состояния остановки/закрытия клиента (например, `_closing` / `_closed_intentionally`).
   - Если `httpx.AsyncClient` оказался закрыт (`self._client is None or self._client.is_closed`), а клиент НЕ находится в состоянии преднамеренного shutdown (например, рантайм активен, но клиент был сброшен при реконнекте/обновлении сессии) - безопасно (под `asyncio.Lock`) пересоздать `httpx.AsyncClient` перед отправкой запроса и повторить попытку.
   - Если клиент находится в процессе преднамеренного закрытия/рестарта аккаунта - не слать `ERROR`-алерты в Telegram-мониторинг: бросать контролируемое исключение остановки (или возвращать `None`/кэш), которое в `web/routers/profile.py`, `workers/routine_worker.py` и `workers/social_worker.py` обрабатывается тихо (`logger.info` / `logger.warning`, без `logger.error`).
   - При перезапуске аккаунта (`restart_account`) корректно останавливать/дожидаться завершения активных задач или атомарно подменять клиент, чтобы фоновые воркеры и веб-запросы не бились в закрытый сокет.

### 1.3. Понижение уровня лога для временных `HTTP 502 / 503 / 504` от игрового сервера
1. Проверить обработку ошибок игрового сервера в `workers/social_worker.py` (получение заявок в друзья, проверка месячных делюг и др.) и в `client/http_client.py` / `workers/routine_worker.py`.
2. Для временных сбоев upstream-сервера игры (`HTTP 502`, `503`, `504`, ответы вида `Server Error (HTML)` / `Bad Gateway` / `Service Unavailable`, сетевые `httpx.TimeoutException` / `ConnectError`):
   - логировать такие разовые сбои на уровне `WARNING` (а не `ERROR`), чтобы не создавать ложный шум в Telegram-алертах;
   - сохранить обновление `ServerHealth` / предохранителей (если используется) и оставить уровень `ERROR` для настоящих программных ошибок и неожиданных исключений.

---

## 2. КОНФИГУРАЦИЯ

### Проверяемые и изменяемые файлы
- `core/onboarding.py`, `web/routers/accounts.py` - фикс `LoginTokenSuccess` / уже авторизованной сессии в `start_qr_login`.
- `client/http_client.py` (и при необходимости менеджер рантайма аккаунтов) - защита от `Cannot send a request, as the client has been closed.`, безопасное пересоздание активного клиента и тихая обработка при штатной остановке/рестарте.
- `web/routers/profile.py`, `workers/routine_worker.py`, `workers/social_worker.py` - тихая обработка закрытия клиента при рестарте и понижение уровня лога до `WARNING` для временных `HTTP 502/503/504` от сервера игры.
- `tests/` - регрессионные тесты по всем трем сценариям.
- `RELEASE_NOTES.md` - нейтральная пользовательская заметка (`<!-- bump: patch -->`).
- Фронтенд-файлы и `ASSET_VERSION` / `sw.js` - только если при аудите выяснится необходимость правки JS; если бэкенд-only - не трогать. `version.json` НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Защищенный поток `start_qr_login`
```text
POST /api/v1/account/connect/tg/qr/start
  ├── Проверка: await client.is_user_authorized()?
  │     └── Да -> сразу завершить TG-авторизацию (сохранить сессию, обновить БД) -> 200 OK (status="authorized")
  ├── Вызов: qr_login = await client.qr_login()
  ├── Проверка: isinstance(qr_login._resp, LoginTokenSuccess) или нет .token?
  │     └── LoginTokenSuccess -> завершить TG-авторизацию -> 200 OK (status="authorized")
  └── Обычный LoginToken -> сгенерировать SVG по qr_login.url -> 200 OK (qr_svg=...)
```

### 3.2. Жизненный цикл `httpx.AsyncClient` и классификация ошибок upstream
```text
HTTP-запрос в игру (HttpClient):
  ├── Если client.is_closed и НЕ shutdown -> пересоздать AsyncClient под Lock -> выполнить запрос
  ├── Если client.is_closed и идет shutdown/restart -> тихий выход (WARNING/INFO, кэш в profile.py, 0 ERROR-алертов)
  └── Если игра вернула HTTP 502 / 503 / 504 / HTML Server Error -> WARNING в social_worker/routine_worker (0 ERROR-алертов)
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Повышена стабильность подключения аккаунтов по QR-коду и устойчивость работы бота при перезапуске сессий и кратковременных сбоях игрового сервера.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (бэкенд):**
   - **QR-логин при уже авторизованной сессии:** `client.is_user_authorized()` возвращает `True` -> `start_qr_login` НЕ падает с `AttributeError`, завершает авторизацию и возвращает корректный успешный ответ (`200 OK`).
   - **QR-логин при мгновенном `LoginTokenSuccess`:** `client.qr_login()` возвращает объект, у которого `_resp` является `LoginTokenSuccess` (и обращение к `.url` бросает `AttributeError: 'LoginTokenSuccess' object has no attribute 'token'`) -> `start_qr_login` корректно обрабатывает `LoginTokenSuccess`, завершает авторизацию и возвращает `200 OK` без `HTTP 500`.
   - **Защита от закрытого `httpx.AsyncClient`:**
     - при закрытом внутреннем `AsyncClient` и активном клиенте запрос автоматически пересоздает `AsyncClient` и выполняется успешно;
     - при штатном закрытии/остановке клиента вызовы из `routine_worker`, `social_worker` и `web/routers/profile` не логируют `ERROR` (проверить через `caplog` отсутствие записей уровня `ERROR`).
   - **Временный `HTTP 502` в `social_worker`:** при ответе игры `HTTP 502 / Server Error (HTML)` на запросе заявок в друзья `social_worker` не падает и логирует событие на уровне `WARNING`, а не `ERROR` (проверить через `caplog`).
2. **Полный прогон и проверки целостности на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.
   - Если JS-файлы менялись - дополнительно `node --check` для всех JS и проверка синхронности версий ассетов.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит трех проблем в кодовой базе**:
  - Изучить `core/onboarding.py` (район строки 694), `web/routers/accounts.py` (район строки 346) и фронтенд-обработчик QR-старта.
  - Изучить `client/http_client.py`, жизненный цикл закрытия/рестарта аккаунта, `web/routers/profile.py`, `workers/routine_worker.py` и `workers/social_worker.py`.
- [ ] **Шаг 2. Реализация исправлений**:
  - Починить обработку уже авторизованной сессии и `LoginTokenSuccess` в `start_qr_login` (и при необходимости в `web/routers/accounts.py`).
  - Реализовать безопасную защиту от `Cannot send a request, as the client has been closed.` в `client/http_client.py` и корректную тихую обработку при остановке/рестарте в `profile.py`, `routine_worker.py`, `social_worker.py`.
  - Понизить уровень лога временных `HTTP 502/503/504` от игрового сервера в `workers/social_worker.py` (и смежных местах при необходимости) до `WARNING`.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
- [ ] **Шаг 3. Регрессионные тесты и финальная верификация**:
  - Добавить тесты по всем сценариям из раздела `4`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете кратко описать: 1) как починили `LoginTokenSuccess` в QR-авторизации, 2) как устранили гонку закрытия `httpx.AsyncClient`, 3) как приглушили ложные `ERROR` по `HTTP 502`, 4) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_onboarding*.py tests/test_social_worker.py tests/test_routine_worker.py tests/test_web_endpoints.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```