# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЧИСТОЕ ФОРМАТИРОВАНИЕ ОШИБОК ПРЕДОХРАНИТЕЛЕЙ В `/admin` И ЭКСПОРТ ПОЛНОГО ДИАГНОСТИЧЕСКОГО СЛЕПКА ПАНЕЛИ В ОДИН КЛИК (`.md`)

Ты выступаешь в роли Senior Principal Full-Stack & Observability инженера (Python / AsyncIO / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Vanilla JavaScript / Pytest).

В админ-панели `/admin` платформы **Общак Бот** (`ObwakBot`) необходимо решить две задачи для максимальной наглядности и ускорения диагностики:
1. **Чистое и понятное форматирование ошибок предохранителей (включая `boss_buy_blocklist`):** сейчас в карточке «Блок-лист докупки ключей» отображается сырой текст исключения `httpx` вместе со ссылкой на `developer.mozilla.org` (например, `Client error '400 Bad Request' for url '...' For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/400`), а режим босса пишется транслитом (`avtoritetny`). Нужно извлекать реальный текст ошибки из JSON-ответа игры, переводить режимы на русский и очищать даже уже сохраненные старые записи.
2. **Кнопка быстрого экспорта полного диагностического слепка панели (`.md`) в один клик:** прямо в верхней шапке `/admin` (доступна с любой вкладки без переходов) должна появиться кнопка **«Скачать слепок (.md)»**, которая одной командой формирует и скачивает единый структурированный Markdown-файл со всей актуальной диагностикой (ресурсы VPS, процесс, аккаунты, база игроков, модули, предохранители, статистика действий, последние ошибки, действия пользователей, мысль персонажа и полные логи до `1000` строк) со строгой очисткой всех секретов.

**Жесткие ограничения и правила безопасности:**
- **Строгий запрет утечки секретов в `.md` слепке:** в экспортируемом файле **категорически запрещено** выводить JWT/Bearer-токены, Telegram `session_string`, номера телефонов, `ADMIN_TOKEN`, `BOT_TOKEN`, пароли/строки подключения БД и `cmdline` процессов. Весь итоговый Markdown обязан дополнительно проходить через регулярный санитайзер секретов перед отдачей.
- **Авторизация:** маршрут экспорта строго защищен `require_admin`.
- **Изоляция основного клиентского Mini App:** НЕ менять `web/static/index.html`, `web/static/app.js`, `web/static/js/*`, `web/static/sw.js`, `ASSET_VERSION` и `version.json`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные формулировки (`<!-- bump: patch -->`) без упоминания админ-панели, названий БД и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Чистое форматирование причин срабатывания предохранителей (`workers/boss/summon.py`, `web/admin_routes.py`, `web/static/admin/admin.js`):**
   - Добавить утилиту `format_http_error_short(exc: BaseException) -> str` и `sanitize_guard_reason(raw_reason: str) -> str`:
     - если `exc` является `httpx.HTTPStatusError`, извлечь `status_code` и попробовать прочитать `response.json()` (`message` / `error` / `detail` / `title`), либо короткий фрагмент `response.text` (до `140` символов без HTML-тегов), вернув компактную строку вида `HTTP 400: Недостаточно ключей` (или `HTTP 400: Запрос отклонен сервером игры`, если тело пустое);
     - для любых уже сохраненных в БД/кэше строк `sanitize_guard_reason(raw_reason)` обязана удалять технический хвост `For more information check: https://developer.mozilla.org/...`, сокращать громоздкое `Client error '400 Bad Request' for url 'https://.../api/boss/start-attack'` до `HTTP 400 (/api/boss/start-attack): Запрос отклонен сервером` и обрезать чрезмерно длинные строки до аккуратных `180` символов.
   - Переводить коды режимов боссов в человекочитаемый русский формат:
     - `pacansky` -> `Пацанский`
     - `blotnoy` -> `Блатной`
     - `avtoritetny` -> `Авторитетный`
   - Применить `format_http_error_short(...)` при записи причины в `boss_buy_blocklist` в `workers/boss/summon.py` и `sanitize_guard_reason(...)` при отдаче всех карточек предохранителей в `web/admin_routes.py` (`/api/v1/admin/guards`).
   - В `web/static/admin/admin.js` отображать каждую запись в карточке `boss_buy_blocklist` в одну чистую строку: `Акк #1: Лютый (Авторитетный) - HTTP 400: ...` (без ссылок на Mozilla и без лишнего визуального шума).

2. **Генератор полного диагностического слепка панели в формате Markdown (`core/admin_snapshot.py`, `web/admin_routes.py`):**
   - Создать модуль `core/admin_snapshot.py` с функцией `build_admin_diagnostic_snapshot_md(engine, log_limit: int = 1000, user_actions_limit: int = 50, errors_limit: int = 40) -> str`, которая собирает единый, структурированный и удобный для быстрого анализа `.md`-отчет со следующими разделами:
     1. **Шапка слепка:** версия приложения (`core/version.py`), дата/время формирования (МСК и UTC), аптайм процесса, статус игрового сервера (`ServerHealthMonitor`).
     2. **Система и Сервис (VPS, Общак Бот и другие проекты):** сводка `host` (ОС, CPU, Load Avg, RAM, Swap, Диск, аптайм), `obwakbot` (PID, RSS/VMS/%, потоки, FD, размер БД PostgreSQL, кэш ассетов, сессии, активные задачи планировщика, SSE-клиенты) и таблица `other_services` (без `cmdline` и секретов).
     3. **Общая база игроков и аккаунты платформы:** KPI общей базы `tracked_candidates` (`total`, `enriched`, `with_authority`, `added_24h`) и таблица всех аккаунтов (`id`, `label`, `game_user_id`, статус `active/paused`, наличие валидной авторизации/токена как булев флаг `OK/NO`, статус ключевых модулей).
     4. **Состояние модулей планировщика:** таблица всех модулей из `ModuleRegistry` (статус, интервал, последний и следующий запуск, `успехи / ошибки` за 24ч).
     5. **Предохранители (Guards / Circuit Breakers):** таблица всех 8 предохранителей со статусом `OK` / `TRIPPED` и очищенными человекочитаемыми причинами (включая детальный список `boss_buy_blocklist`).
     6. **Статистика действий (24ч) и последние ошибки:** таблица «Сводка по модулям», таблица «Топ действий по типам (все)», плюс отдельный блок **«Последние ошибки (ActionLog)»** (до `40` последних записей со статусом `error`/`failed`: время МСК, `account_id`, `action_type`, очищенная причина `details`).
     7. **Мысль персонажа (`StatusGuard`):** сводка (`customized_accounts`, `enabled_accounts`, `total_accounts`, статус).
     8. **Последние действия пользователей:** до `50` последних событий из `notifications` в формате `Имя: Событие ЧЧ:ММ ДД.ММ.ГГГГ`.
     9. **Системные логи:** последние `log_limit` строк (по умолчанию `1000`, диапазон `100..1000`) из `AdminLogBufferHandler` в блоке ```` ```text ... ``` ````.
   - Прогонять весь сформированный Markdown через централизованную функцию санитизации `redact_snapshot_secrets(text: str) -> str` (маскирование `Bearer <...>`, `token=...`, `refresh_token`, `session_string`, паролей в DSN `postgresql+asyncpg://user:pass@`, `ADMIN_TOKEN`, `BOT_TOKEN`).
   - Добавить в `web/admin_routes.py` эндпоинт:
     - `GET /api/v1/admin/export/snapshot?log_limit=1000` (защищен `require_admin`, `log_limit` по умолчанию `1000`, `ge=100, le=1000`);
     - возвращает `Response(content=md_text, media_type="text/markdown; charset=utf-8")` с заголовком `Content-Disposition: attachment; filename="obwakbot-snapshot-YYYY-MM-DD_HH-MM.md"` (время МСК);
     - фиксирует факт скачивания в `AdminAuditLog` (`action="export_snapshot"`).

3. **Кнопка «Скачать слепок (.md)» в верхней шапке `/admin` (`web/static/admin/index.html`, `web/static/admin/admin.js`, `web/static/admin/admin.css`):**
   - Разместить компактную акцентную кнопку **«Слепок (.md)»** (с понятной подсказкой `title="Скачать полный диагностический слепок панели и логи (1000 строк) в формате .md"`) прямо в верхней шапке админ-панели рядом с кнопкой обновления/выхода, чтобы слепок можно было скачать в один клик с любого экрана.
   - При нажатии: кнопка временно переходит в состояние `Сбор слепка...` (`disabled`), запрашивает `GET /api/v1/admin/export/snapshot?log_limit=1000` с авторизацией, инициирует скачивание `.md`-файла (имя берется из `Content-Disposition` или генерируется по текущему времени) и показывает краткое уведомление об успехе/ошибке.

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `core/admin_snapshot.py` - генератор полного диагностического `.md`-слепка панели, санитайзер секретов и функции чистого форматирования HTTP/guard ошибок (`format_http_error_short`, `sanitize_guard_reason`).
- `tests/test_admin_snapshot_and_guard_formatting.py` - целевые тесты на очистку ошибок `httpx`/`400 Bad Request` и перевод режимов боссов, на генерацию `.md`-слепка со всеми 9 секциями и полными логами, на защиту `require_admin` и на гарантированное отсутствие утечек секретов в слепке.

### Изменяемые файлы
- `workers/boss/summon.py` - запись очищенной причины через `format_http_error_short(exc)` при попадании босса в `boss_buy_blocklist`.
- `web/admin_routes.py` - очистка причин и перевод режимов в `GET /api/v1/admin/guards` + новый маршрут `GET /api/v1/admin/export/snapshot`.
- `web/static/admin/index.html`, `web/static/admin/admin.js`, `web/static/admin/admin.css` - кнопка «Слепок (.md)» в шапке админки + чистое отображение карточек предохранителей.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Очистка ошибок предохранителей (`core/admin_snapshot.py`)
```python
BOSS_MODE_RU = {
    "pacansky": "Пацанский",
    "blotnoy": "Блатной",
    "avtoritetny": "Авторитетный",
}

def format_http_error_short(exc: BaseException) -> str:
    # Если httpx.HTTPStatusError:
    # 1) code = exc.response.status_code
    # 2) пробуем распарсить JSON -> message / error / detail
    # 3) если нет JSON -> короткий текст без HTML и без ссылок developer.mozilla.org
    # 4) возвращаем "HTTP 400: <msg>" (<= 180 символов)
    ...

def sanitize_guard_reason(raw_reason: Optional[str]) -> str:
    # Отрезает "For more information check: [https://developer.mozilla.org/](https://developer.mozilla.org/)..."
    # Преобразует "Client error '400 Bad Request' for url 'https://.../api/boss/start-attack'"
    # в "HTTP 400 (/api/boss/start-attack): Запрос отклонен сервером игры"
    ...
```

### 3.2. Защита от утечек секретов в `.md` слепке (`redact_snapshot_secrets`)
- Перед возвратом `.md`-отчета обязательно прогонять весь текст через набор регулярных выражений:
  - `Authorization:\s*Bearer\s+\S+` -> `Authorization: Bearer <REDACTED>`
  - `Bearer\s+[A-Za-z0-9\-_\.=]{16,}` -> `Bearer <REDACTED>`
  - `([?&](?:token|access_token|refresh_token|secret|key|auth)=)[^&\s"'`]+` -> `\1<REDACTED>`
  - `(postgresql(?:\+\w+)?://[^:\s]+:)[^@\s]+(@)` -> `\1<REDACTED>\2`
  - любые явные значения `settings.ADMIN_TOKEN`, `settings.BOT_TOKEN` (если непустые) -> `<REDACTED>`.
- Ни одна секция слепка не должна читать поля `encrypted_token`, `encrypted_session`, `phone` или `cmdline`.

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Улучшена читаемость диагностических сообщений и добавлена выгрузка сводного отчета состояния системы.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_admin_snapshot_and_guard_formatting.py` и прогнать полную регрессию на PostgreSQL 18.7:

1. **Чистое форматирование ошибок `httpx` и старых записей `boss_buy_blocklist`:**
   - Передать `httpx.HTTPStatusError` с JSON `{"message": "Недостаточно ключей для призыва"}` -> `format_http_error_short` возвращает `HTTP 400: Недостаточно ключей для призыва` (без URL и без `developer.mozilla.org`).
   - Передать старую сырую строку `Client error '400 Bad Request' for url 'https://oldprison-prod.luckygem.online/api/boss/start-attack' For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/400` -> `sanitize_guard_reason` убирает Mozilla-ссылку и возвращает компактный читаемый текст; `GET /api/v1/admin/guards` отдает `mode_label == "Авторитетный"` и очищенную `reason`.
2. **Экспорт полного диагностического слепка `GET /api/v1/admin/export/snapshot`:**
   - Запрос без админ-токена -> `403 Forbidden`.
   - Запрос с админ-токеном -> `200 OK`, `content-type` содержит `text/markdown`, `content-disposition` содержит `attachment; filename="obwakbot-snapshot-` и `.md`.
   - Тело `.md` содержит все ключевые разделы: версию, секции сервера/процесса, общую базу игроков, аккаунты, модули, предохранители, статистику/ошибки, действия пользователей, мысль персонажа и блок системных логов.
3. **Zero Secret Leaks в `.md` слепке:**
   - Записать в лог-буфер строку с `Bearer eyJhbGciOiJIUzI1NiJ9.SECRET_PAYLOAD.SIG` и `token=my_secret_123` -> в итоговом `.md` файле эти строки заменены на `<REDACTED>`, а `ADMIN_TOKEN` и `DATABASE_URL` пароль нигде не встречаются.
4. **Проверка UI и полный регрессионный прогон на PostgreSQL 18.7:**
   - В `web/static/admin/index.html` присутствует кнопка скачивания слепка `.md`, в `web/static/admin/admin.js` подключен обработчик; `node --check web/static/admin/admin.js` -> код `0`.
   - Полный `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Создать `core/admin_snapshot.py`**:
  - Реализовать `format_http_error_short`, `sanitize_guard_reason`, `redact_snapshot_secrets` и `build_admin_diagnostic_snapshot_md` со всеми 9 диагностическими секциями.
- [ ] **Шаг 2. Интегрировать чистое форматирование ошибок и эндпоинт экспорта**:
  - Обновить запись причины в `workers/boss/summon.py` (`format_http_error_short`).
  - Обновить `GET /api/v1/admin/guards` (очистка `reason` + русские названия режимов `mode_label`) и добавить `GET /api/v1/admin/export/snapshot` в `web/admin_routes.py`.
- [ ] **Шаг 3. Обновить интерфейс `/admin` (`web/static/admin/*`)**:
  - Добавить кнопку «Слепок (.md)» в верхнюю шапку `web/static/admin/index.html` и обработчик скачивания в `web/static/admin/admin.js`.
  - Обновить рендер карточки `boss_buy_blocklist` в `web/static/admin/admin.js` для отображения очищенных строк с русскими режимами.
  - Проверить, что клиентский Mini App (`web/static/index.html`, `app.js`, `js/*`, `sw.js`) и `version.json` НЕ затронуты.
- [ ] **Шаг 4. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_admin_snapshot_and_guard_formatting.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте БД и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести: пример очищенной строки в `boss_buy_blocklist`, структуру `.md`-слепка, подтверждение отсутствия утечек секретов, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/admin/admin.js
python -m pytest -v tests/test_admin_snapshot_and_guard_formatting.py tests/test_boss_auto_buy_keys_fix.py tests/test_admin_panel.py tests/test_admin_improvements_v3.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```