# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЗАКРЫТИЕ УТЕЧКИ TG-ТОКЕНА В ЛОГАХ, ОЧИСТКА ШУМА В СЛЕПКЕ 24Ч, ФИКС ДАТЫ КАТАЛЫ И ИСКЛЮЧЕНИЕ ИГРОКОВ С ЛИМИТОМ 5000 ДРУЗЕЙ

Ты выступаешь в роли Senior Principal Backend & Security инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / APScheduler / Pytest).

**Контекст текущего состояния (`ObwakBot`, `v3.23.0`, PostgreSQL 18.7, `642 passed`):**
- Первый боевой «Умный слепок 24ч» на проде (`obwakbot-snapshot-2026-12-09_20-15.md`) подтвердил корректную работу `PSS` RAM (`postgresql@18-main.service` = `174.45 МБ`, Swap упал до `358 МБ`) и отсутствие спама на паузе, но сразу вскрыл 4 конкретные проблемы, которые нужно оперативно закрыть:
  1. **Критично (Безопасность):** в логах `httpx` и в слепке `.md` просочился незамаскированный Telegram Bot Token внутри URL `https://api.telegram.org/bot<id>:<token>/sendMessage`.
  2. **Шум в разделе 13 и дубли в разделе 12 слепка 24ч:** за 12 минут аптайма раздел 13 набрал 996 из 1500 строк за счет ~350 стартовых строк `apscheduler.scheduler: Adding job tentatively / Added job` и повторяющихся каждые 8-30 секунд строк `Активен бой с боссом! Оставшееся HP` / `Цикл проверки боссов завершен` / `Пропуск босса #...`. В «Черном ящике» каждая 400/403/404 ошибка дублируется двумя инцидентами подряд (`httpx` + `client.http_client`).
  3. **Пропуск бесплатной Каталы (`unparseable_last_free_play_time`):** в `20:04:20` зафиксировано `client.api.katala: Катала пропущена (fail-closed): reason=unparseable_last_free_play_time, seconds_left=None`, из-за чего на части аккаунтов Катала блокируется как `paid_blocked`.
  4. **Зацикливание `FriendOutreachWorker` на игроках с лимитом 5000 друзей:** аккаунт `#13` каждые 5 минут повторно отправляет заявки тем же 5 игрокам (`6088314486`, `680079395`, `6983575621`, `192335795`, `548916711`) и получает `HTTP 400: У этого игрока уже максимальное количество друзей (5000).` (15 холостых отказов за 12 минут).

**Жесткие ограничения:**
- **Fail-Closed для Каталы сохраняется:** исправление парсинга даты ни в коем случае не должно разрешать платные игры за рубли.
- **Многопользовательская изоляция:** история/исключения в `FriendOutreachWorker` и работа Каталы должны корректно учитывать `account_id` (при этом лимит 5000 друзей у целевого игрока - глобальное свойство цели, либо корректно фиксируется в истории аутрича без бесконечных повторов).
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать строго нейтральные пользовательские формулировки без технических терминов (`test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Безусловная маскировка Telegram Bot Token в логах и слепках (`core/admin_logs.py`)
1. В `sanitize_log_message(...)` добавить регулярное выражение для маскировки любых Telegram Bot API токенов в URL и тексте:
   - Паттерн вида `bot\d+:[A-Za-z0-9_-]{20,}` (включая `https://api.telegram.org/bot123456789:AA.../sendMessage`) обязан заменяться на `bot<REDACTED_TG_TOKEN>`.
   - Дополнительно проверить, что маскировка `settings.TG_BOT_TOKEN` работает независимо от регистра/пробелов и применяется до записи в `AdminLogBufferHandler`, `SanitizedRotatingFileHandler` (`storage/logs/runtime.log`) и при генерации слепка `core/admin_snapshot.py`.
2. Убедиться, что при выгрузке слепка `.md` в нем ни в одном разделе (включая разделы 9, 12, 13) не может оказаться токен вида `bot\d+:[A-Za-z0-9_-]+`.

### 1.2. Очистка шума в разделе 13 и дедупликация инцидентов в разделе 12 (`core/admin_snapshot.py`)
1. **Раздел 13 («Хронология значимых событий за 24ч»):**
   - Отфильтровать оставшийся многострочный фоновый шум, чтобы в лимит `1500` строк свободно помещались реальные полные сутки:
     - стартовый спам APScheduler: `apscheduler.scheduler: Adding job tentatively` и `apscheduler.scheduler: Added job "..." to job store`;
     - повторяющиеся рутинные тики `workers.boss_worker`:
       - `Активен бой с боссом! Оставшееся HP:`
       - `=== [Аккаунт ...] Цикл проверки боссов завершен ===`
       - `=== [Аккаунт ...] Запуск цикла проверки боссов`
       - `Пропуск босса #...`
       - `Планировщик на паузе. Пропуск боссов.` (оставить только при смене состояния или в счетчиках, не спамить каждую минуту)
       - `Авто-рукопашка: удар ... на КД`
     - `core.scheduler: Следующий цикл PrisonWorker назначен через` (если это пустой интервал ожидания).
   - **Обязательно сохранять** в хронологии все по-настоящему важные события: старт/рестарт сервиса, `WARNING`/`ERROR`/`CRITICAL`, `4xx`/`5xx`/`429`, авто-призыв/победу/поражение/сбор наград боссов, удары по боссу, ходки и сбор чекпоинтов, сбор туалетной бумаги, Каталу/Покер/Фартовый/Зарубы/Санки, синхронизацию каталога, обновления токенов, срабатывания гвардов и действия админа.
2. **Раздел 12 («Черный ящик ошибок и предупреждений за 24ч»):**
   - Убрать дублирование одного и того же HTTP-сбоя на два инцидента подряд (`httpx: HTTP Request: ... "HTTP/2 400 Bad Request"` + следующая через 0-2 сек строка `client.http_client: API 400 на ...: {...}`).
   - В таблице уникальных сбоев и в списке контекстных вырезок объединять пару `httpx` + `client.http_client` по тому же пути эндпоинта (в окне 2 секунд) в **один** инцидент, оставляя более информативную запись `client.http_client` (с телом ответа JSON) как основную.

### 1.3. Исправление парсинга даты Каталы (`client/api/katala.py`)
1. Проверить `_parse_iso_utc_safe` и `is_free_game_available` в `client/api/katala.py`:
   - Найти все форматы, которые может отдавать игровой сервер в `lastFreePlayTime` / `lastGameTime` / `nextFreeGameAt` (например: Unix timestamp в секундах или миллисекундах `int`/`float`/числовая строка, дата без `T` с пробелом `"2026-12-09 12:00:00"`, произвольная точность дробных секунд `.1`..`.9`, `0001-01-01T00:00:00Z` / `.NET DateTime.MinValue`, пустое значение `0` / `"0"`).
   - Расширить `_parse_iso_utc_safe`:
     - корректно парсить Unix timestamp (секунды и миллисекунды > `10_000_000_000`);
     - поддерживать разделитель пробел и любую длину дробных секунд (1-9 цифр, дополняя/обрезая до 6 для совместимости);
     - если сервер вернул `.NET` нулевую дату (`year <= 1970`, например `0001-01-01T00:00:00Z`), считать это признаком «еще не играл» (при `paid_cost == 0` и валидном состоянии - бесплатная игра доступна).
   - Если значение действительно невалидно и сработал fail-closed `unparseable_last_free_play_time`, логировать в `INFO`/`WARNING` само сырое значение (`raw_last_free_play_time=...`, обрезанное до 64 символов) для мгновенной диагностики.

### 1.4. Исключение игроков с лимитом 5000 друзей в `FriendOutreachWorker` (`workers/friend_outreach_worker.py`, `core/db/social_repo.py`)
1. Провести аудит обработки ответа `POST /api/friendship/send-request` в `workers/friend_outreach_worker.py` и `core/db/social_repo.py`:
   - Найти причину, почему при ответе сервера `HTTP 400` с текстом `У этого игрока уже максимальное количество друзей (5000)` (или аналогом про лимит 5000 друзей) кандидат не попадает в `excluded_ids` и снова выбирается каждые 5 минут.
   - При получении такого отказа:
     - записывать цель в историю/исключения (например, в `friend_outreach_history` со статусом `skipped_max_friends` или временным кулдауном на 7-14 дней, который учитывается в `excluded_ids` при выборке кандидатов в `_load_candidates_and_friends`);
     - не считать этот отказ критической ошибкой/сбоем аутрича и сразу переходить к следующему кандидату в очереди, не зацикливаясь на одних и тех же игроках.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/admin_logs.py` - регулярка маскировки Telegram Bot Token (`bot\d+:[A-Za-z0-9_-]{20,}`) в `sanitize_log_message`.
- `core/admin_snapshot.py` - фильтрация шума в разделе 13 и схлопывание пар `httpx` + `client.http_client` в разделе 12.
- `client/api/katala.py` - устойчивый парсинг дат/timestamps/`.NET MinValue` в `_parse_iso_utc_safe` и `is_free_game_available` + диагностика сырого значения при fail-closed.
- `workers/friend_outreach_worker.py`, `core/db/social_repo.py` - фиксация и исключение игроков с лимитом 5000 друзей из повторных попыток аутрича.
- `tests/test_snapshot_security_and_worker_fixes.py` - новый файл с регрессионными тестами.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Маскировка Telegram-токена (`core/admin_logs.py`)
```python
_TG_BOT_TOKEN_RE = re.compile(r"(\bbot)\d+:[A-Za-z0-9_-]{20,}", re.IGNORECASE)
# Применение в sanitize_log_message:
s = _TG_BOT_TOKEN_RE.sub(r"\1<REDACTED_TG_TOKEN>", s)
```

### 3.2. Дедупликация «Черного ящика» (`core/admin_snapshot.py`)
```text
Если в потоке логов идет:
  t0: [INFO/ERROR] httpx: HTTP Request: POST .../api/friendship/send-request?... "HTTP/2 400 Bad Request"
  t1 (t1 - t0 <= 2.0s): [WARNING] client.http_client: API 400 на /api/friendship/send-request?...: {"success":false,...}
=> В таблицу и вырезки раздела 12 попадает 1 объединенный инцидент (client.http_client с JSON-ответом),
   а не 2 дублирующихся инцидента.
```

### 3.3. Обработка лимита 5000 друзей (`workers/friend_outreach_worker.py`)
```text
send_friend_request(target_uid) -> HTTP 400 ("максимальное количество друзей (5000)")
  ├── Сохраняем в friend_outreach_history (status="skipped_max_friends" / cooldown >= 7 дней)
  ├── _load_candidates_and_friends включает этого target_uid в excluded_ids
  └── В следующем цикле через 5 мин бот берет новых кандидатов вместо повтора тех же 5 ID
```

### 3.4. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Усилена защита приватных данных в диагностических отчетах, очищена лента событий от повторов, исправлена проверка таймера бесплатной игры у Каталы и исключены повторные заявки игрокам с заполненным списком друзей.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_snapshot_security_and_worker_fixes.py`):**
   - **Маскировка Telegram-токена:** `sanitize_log_message` гарантированно вырезает `https://api.telegram.org/bot123456789:AAFakeTokenValue1234567890abcdef/sendMessage` -> `https://api.telegram.org/bot<REDACTED_TG_TOKEN>/sendMessage`, и в итоговом `.md` слепке нет ни одного совпадения с `bot\d+:[A-Za-z0-9_-]{20,}`.
   - **Чистота раздела 13 и дедупликация раздела 12:**
     - `Adding job tentatively`, `Added job`, `Активен бой с боссом! Оставшееся HP`, `Пропуск босса #...`, `Цикл проверки боссов завершен` не попадают в раздел 13;
     - важные события (победа над боссом, сбор бумаги, рефреш токена, ошибки) остаются в разделе 13;
     - смежная пара `httpx 400` + `client.http_client API 400` схлопывается в 1 инцидент в разделе 12.
   - **Парсинг дат Каталы:** `_parse_iso_utc_safe` и `is_free_game_available` корректно обрабатывают Unix timestamps (sec и ms), `.NET` `0001-01-01T00:00:00Z`, даты с пробелом и 1-9 цифрами миллисекунд, сохраняя Fail-Closed для платных игр (`paid_cost > 0`) и недавних игр (`< 24ч`).
   - **Лимит 5000 друзей в `FriendOutreachWorker`:** после получения `HTTP 400` с текстом про `5000` друзей игрок фиксируется в истории и исключается из следующего запуска цикла аутрича.
2. **Обязательные прогоны на PostgreSQL 18.7:**
   - Целевые тесты (`test_snapshot_security_and_worker_fixes.py`, `test_smart_snapshot_24h.py`, `test_katala.py`, `test_friend_outreach_worker.py`, `test_versioning.py`).
   - Полный прогон `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Безопасность логов (`core/admin_logs.py`)**:
  - Добавить маскировку Telegram Bot Token (`_TG_BOT_TOKEN_RE`) в `sanitize_log_message`.
- [ ] **Шаг 2. Чистота слепка 24ч (`core/admin_snapshot.py`)**:
  - Убрать стартовый спам APScheduler и повторяющиеся тики `BossWorker` из раздела 13.
  - Схлопывать смежные пары `httpx` + `client.http_client` в разделе 12 в один инцидент.
- [ ] **Шаг 3. Фикс Каталы и аутрича (`client/api/katala.py`, `workers/friend_outreach_worker.py`, `core/db/social_repo.py`)**:
  - Расширить `_parse_iso_utc_safe` и `is_free_game_available` (Unix timestamps, `.NET MinValue`, нестандартные ISO) с сохранением Fail-Closed и логированием сырого значения при отказе.
  - Исключать игроков с ответом про лимит `5000` друзей из повторных попыток аутрича.
- [ ] **Шаг 4. Релиз-ноты, тесты и финальный отчет**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Создать `tests/test_snapshot_security_and_worker_fixes.py`, прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_snapshot_security_and_worker_fixes.py tests/test_smart_snapshot_24h.py tests/test_katala.py tests/test_friend_outreach_worker.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```