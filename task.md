# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОБРАБОТКА 4XX В POST /API/V1/ZARUBY/START И ЗАЩИТА ОТ ОШИБКИ READONLY SQLITE ПРИ ОТМЕНЕ TELETHON KEEPALIVE

Ты выступаешь в роли Senior Principal Backend & Reliability инженера (Python 3.11 / FastAPI / Aiogram 3 / SQLAlchemy 2.0 Async / PostgreSQL 18 / Telethon / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, `686 passed`):**
- В Telegram-алерты пришли две новые ошибки:
  1. **Необработанный `httpx.HTTPStatusError` (`400 Bad Request`) на `POST /api/v1/zaruby/start`:** в `web/routers/games.py` при вызове `z_api.start_zarub(tier=tier)` (`client/api/zaruby.py`) игровой сервер возвращает `HTTP 400`, `resp.raise_for_status()` выбрасывает `HTTPStatusError`, роут не перехватывает его, и FastAPI возвращает `HTTP 500` с двойным алертом (`[НОВАЯ ОШИБКА]` и `[HTTP 500]`).
  2. **Необработанный `sqlite3.OperationalError: attempt to write a readonly database` в `telethon.client.telegrambaseclient`:** при отмене задачи `_keepalive_loop` (`telethon/client/updates.py:552` -> `_save_states_and_entities` -> `telethon/sessions/sqlite.py:231: set_update_state`) Telethon пытается записать состояние обновлений в SQLite-сессию, получает `OperationalError('attempt to write a readonly database')`, и исключение всплывает из отмененного таска как необработанное.

**Жесткие ограничения:**
- Полностью сохранить всю текущую бизнес-логику заруб (старт, выбор тира, награды, воркеры) и авторизации/работы Telethon-сессий.
- Не ломать существующие `686` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные пользовательские формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Аккуратная обработка `4xx` (`HTTPStatusError`) в `POST /api/v1/zaruby/start` (`web/routers/games.py`, `client/api/zaruby.py`)
1. Проверить `post_zaruby_start` в `web/routers/games.py` и `start_zarub` в `client/api/zaruby.py` (а также другие эндпоинты заруб на аналогичный паттерн).
2. При получении `httpx.HTTPStatusError` с кодом ответа `400 <= status_code < 500` от игрового сервера:
   - Перехватывать исключение в роутере `post_zaruby_start` (не допускать всплытия на уровень `HTTP 500` и генерации серверного алерта `Unhandled server exception`).
   - Извлекать читаемое сообщение об ошибке/причине из тела ответа игры (если JSON содержит `message` / `error` / `detail`, либо текст ответа), сохраняя совместимость с текущим форматом ответа роутера (`HTTP 400` или структурированный ответ с `success: False` и понятным текстом причины, без `500`).
   - Логировать бизнес-отказ `4xx` на уровне `WARNING`/`INFO` (не `ERROR` как серверный краш).
   - Настоящие серверные ошибки `5xx` и сетевые сбои продолжать обрабатывать штатно.

### 1.2. Защита от `OperationalError: attempt to write a readonly database` при отмене/закрытии Telethon-клиента (`client/*` / `core/*` / `bot/*`)
1. Найти все места создания, запуска, переподключения, отмены тасков и отключения (`disconnect()` / закрытие сессии) Telethon-клиентов в проекте.
2. Проверить, как обрабатывается `sqlite3.OperationalError` (в частности `readonly database` / `database is locked`) при сохранении состояния (`_save_states_and_entities` / `set_update_state` / закрытии сессии / отмене фоновых задач):
   - Добавить перехват `sqlite3.OperationalError` при штатной остановке/отмене/закрытии клиента, чтобы ошибка записи в readonly/заблокированную SQLite-сессию при завершении или отмене таска не вылетала как необработанное исключение из `_keepalive_loop` / asyncio task и не порождала ложный алерт `[НОВАЯ ОШИБКА] telethon.client.telegrambaseclient`.
   - Логировать такие случаи на уровне `WARNING` (с указанием пути к сессии/аккаунта, если доступно), чтобы администратор видел проблему прав/файла сессии в логах, но процесс и цикл отключения завершались чисто.
   - Убедиться, что при обычной работе и создании/открытии сессий права/путь/порядок закрытия не нарушены.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/routers/games.py` (и при необходимости `client/api/zaruby.py`) - перехват `4xx` `HTTPStatusError` при старте зарубы без генерации `HTTP 500`.
- Модуль управления Telethon-клиентом / сессиями (найти по проекту через поиск `TelegramClient` / `telethon` / `.session`) - защита при отмене/закрытии от `sqlite3.OperationalError` (`readonly database`).
- `tests/` - регрессионные тесты на обработку `400` в `POST /api/v1/zaruby/start` и на перехват `OperationalError` при отмене/закрытии Telethon.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
1. POST /api/v1/zaruby/start:
   └── Игровой сервер вернул 4xx -> HTTPStatusError перехвачен в роутере -> понятный ответ 400 / success=False (без HTTP 500 и алерта сервера)

2. Завершение / отмена задач Telethon:
   └── sqlite3.OperationalError ("readonly database" и аналоги при shutdown/cancel) -> перехвачено и залогировано как WARNING (без необработанного исключения в фоне)
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена обработка отказов игрового сервера при запуске зарубы и защищено штатное завершение фоновых задач сессий при ошибках доступа к файлу сессии.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты:**
   - Вызов `POST /api/v1/zaruby/start`, когда клиент заруб выбрасывает `httpx.HTTPStatusError` со статусом `400` (например, `reward_pending`) -> ответ не `500`, возвращается корректный статус/сообщение об ошибке от сервера.
   - Отмена/закрытие задачи Telethon, когда при сохранении состояния возникает `sqlite3.OperationalError("attempt to write a readonly database")` -> исключение не вылетает необработанным и логируется штатно.
2. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Анализ точек входа**:
  - Изучить `web/routers/games.py`, `client/api/zaruby.py` и все места работы с Telethon-клиентами и SQLite-сессиями.
- [ ] **Шаг 2. Реализация исправлений**:
  - Добавить перехват `4xx` `HTTPStatusError` в `POST /api/v1/zaruby/start` с сохранением остальной логики.
  - Добавить защиту от `sqlite3.OperationalError` при отмене/закрытии Telethon-задач и сессий.
- [ ] **Шаг 3. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Написать тесты, прогнать целевые наборы и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_versioning.py
python -m pytest -q tests/
git status --short
```