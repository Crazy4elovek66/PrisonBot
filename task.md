# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСТРАНЕНИЕ ДУБЛИРОВАНИЯ РАЗМЕТКИ И ВЕЧНОЙ ЗАГРУЗКИ ВКЛАДКИ «КОМБО», А ТАКЖЕ ГАРАНТИРОВАННЫЙ РЕЗОЛВ ПРИВАТНОГО ЧАТА «КАПТЕРКА» В TELETHON

Ты выступаешь в роли Senior Principal Full-Stack & Frontend инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Telethon / Vanilla JS / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, `705 passed`, многопользовательский режим):**
- После деплоя вкладка **«Комбо»** начала открываться из бокового меню, но в реальном WebApp выявлены 3 критических дефекта:
  1. **Четырехкратное дублирование блока вкладки «Комбо»:** внутри открытой секции `#sec-combo` один и тот же блок (шапка «Комбо на сегодня (МСК)», фильтры и надпись `Загрузка комбо...`) отрисован 4 раза подряд.
  2. **Вечная `Загрузка комбо...`, пустой таймер `Сброс: --:--:--` и пустой список:** данные от `GET /api/v1/combo/daily` вообще не отрисовываются на экране (при нормальной работе сразу должны появляться таймер до `00:00 МСК` и таблица из 11 боссов x 3 режима комбо, а также подтянутые комбинации из чата).
  3. **Автозаполнение браузера в поле поиска + проверка Telethon-сканера:** в поле `Поиск босса...` браузер подставляет сохраненный логин (`wick`), а также нужно гарантировать, что `telegram/combo_chat_scanner.py` на сервере надежно резолвит приватную супергруппу `COMBO_CHAT_ID = -1002781727919` (через прогрев `get_dialogs()`, если `entity` нет в локальном кэше сессии).

**Жесткие ограничения:**
- Найти и устранить точные первопричины дублирования DOM и зависания загрузки (не маскировать костылями).
- Сохранить многопользовательскую работу, все существующие вкладки, кворум-предохранитель, калькулятор затрат в рублях (`18/5/4/0/3`) и все `705` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис всех измененных JS-файлов через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Устранение 4-кратного дублирования блока «Комбо» (`web/static/index.html`, `web/static/js/combo.js`)
1. Проверить `web/static/index.html` и `web/static/js/combo.js`:
   - Найти точную причину появления 4 одинаковых блоков «Комбо на сегодня (МСК)» + «Загрузка комбо...» (дублирующиеся фрагменты в `index.html`, повторная вставка через `insertAdjacentHTML`/`innerHTML +=` в `combo.js` или неверная структура закрывающих тегов `<section>`).
   - Оставить строго **один** экземпляр секции `#sec-combo` с уникальными `id` всех внутренних элементов (шапка, таймер сброса, кнопка «Обновить», поле поиска, фильтры режимов, контейнер таблицы).
2. На поле поиска босса внутри вкладки «Комбо» добавить `type="search"`, `autocomplete="off"`, `autocorrect="off"`, `spellcheck="false"`, чтобы браузер не подставлял в него сохраненный логин/ник пользователя.

### 1.2. Исправление загрузки, таймера `00:00 МСК` и отрисовки таблицы комбо (`web/static/js/combo.js`, `web/static/index.html`, `web/static/app.js`, `web/routers/combo.py`)
1. Провести полный аудит цепочки `switchSection("combo")` -> `loadComboDaily()` -> `GET /api/v1/combo/daily` -> рендер таблицы:
   - Проверить, подключен ли `<script src="/static/js/combo.js?v=...">` в `web/static/index.html` и нет ли runtime-ошибок при вызове `loadComboDaily()` (например, несовпадение имени функции авторизованного `fetch`, несовпадение `id` контейнера в DOM, неопределенная глобальная переменная).
   - Проверить, что `GET /api/v1/combo/daily` реально смонтирован в `web/routes.py` / `web/app.py`, отвечает `HTTP 200` для авторизованного пользователя и возвращает структуру `{day_msk, seconds_until_reset, items, chat_scan_status, ...}` со всеми `33` слотами (`11` боссов x `3` режима комбо) даже до первого разгаданного комбо.
   - Гарантировать, что при любой сетевой или серверной ошибке вместо вечного `Загрузка комбо...` выводится понятное сообщение об ошибке и кнопка повтора, а таймер обратного отсчета до `00:00 МСК` запускается без утечек (`clearInterval` перед новым `setInterval`).
   - Проверить кнопку **«Обновить»** (`POST /api/v1/combo/refresh`): после ее нажатия показывать статус загрузки на кнопке, выводить тост с результатом сканирования (сколько комбо найдено/обновлено или причину пропуска/кулдауна) и сразу перерисовывать таблицу.

### 1.3. Надежный резолв приватной группы «КАПТЕРКА» (`-1002781727919`, тема `29540`) в Telethon (`telegram/combo_chat_scanner.py`)
1. Проверить логику получения `entity` для `settings.COMBO_CHAT_ID` (`-1002781727919`) в `telegram/combo_chat_scanner.py`:
   - В Telethon вызов `client.get_entity(-1002781727919)` часто падает с `ValueError: Could not find the input entity`, если диалог еще не закэширован в `.session`-файле.
   - Реализовать надежный резолв: сначала пробовать `await client.get_entity(chat_id)`; при `ValueError` / ошибке поиска выполнить прогрев диалогов `dialogs = await client.get_dialogs(limit=300)` и найти нужный диалог по `d.id == chat_id` (или повторить `get_entity(chat_id)`).
2. Проверить чтение сообщений из темы форума `reply_to=settings.COMBO_TOPIC_ID` (`29540`) и возврат диагностического статуса сканирования (`ok`, `no_session`, `entity_not_found`, `flood_wait`, `error`, `scanned_messages`, `parsed_reports`, `updated_combos`) в логах и ответе `POST /api/v1/combo/refresh`, чтобы в проде сразу было видно, сколько сообщений за сегодня прочитано из «КАПТЕРКИ».

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/static/index.html` - удаление дублей `#sec-combo`, проверка подключения `combo.js` и атрибутов `autocomplete="off"` на поиске.
- `web/static/js/combo.js` - идемпотентный рендер без дублирования DOM, исправление запроса `GET /api/v1/combo/daily` и `POST /api/v1/combo/refresh`, запуск таймера до `00:00 МСК`, корректная обработка ошибок.
- `web/static/app.js` / `web/static/sw.js` - при необходимости синхронизация вызова `loadComboDaily()` и кэша `sw.js`.
- `web/routers/combo.py` - проверка роута, ответа `GET /api/v1/combo/daily` и диагностических полей в `POST /api/v1/combo/refresh`.
- `telegram/combo_chat_scanner.py` - fallback-прогрев `get_dialogs()` при резолве приватного `COMBO_CHAT_ID` и детальная диагностика результата сканирования.
- `tests/test_combo_module.py` и `tests/test_combo_chat_scanner.py` - регрессионные тесты на отсутствие дублей `#sec-combo` в `index.html`, загрузку и рендер `combo.js` и fallback-резолв через `get_dialogs()`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
Вкладка «Комбо» (#sec-combo):
  ├── Ровно 1 экземпляр #sec-combo в index.html (никаких дублей id)
  ├── Поле поиска с autocomplete="off" (без подстановки логина браузера)
  ├── switchSection("combo") -> loadComboDaily():
  │     ├── GET /api/v1/combo/daily (с корректными заголовками авторизации)
  │     ├── Запуск единого таймера до 00:00 МСК (seconds_until_reset)
  │     └── Перерисовка контейнера таблицы (33 слота боссов с наградами, шагами, затратами и бейджами)
  └── POST /api/v1/combo/refresh -> scan_combo_chat_today():
        ├── get_entity(-1002781727919) -> при ValueError прогрев get_dialogs(limit=300)
        ├── Чтение темы 29540 строго за сегодня (МСК)
        └── Возврат отчета (scanned_messages, parsed_reports, chat_status) + обновление таблицы
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлено дублирование блоков и загрузка списка во вкладке «Комбо», а также повышена надежность подключения к тематическому чату при обновлении комбинаций.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты:**
   - В `tests/test_combo_module.py`:
     - Проверка, что в `web/static/index.html` ровно **одно** вхождение `id="sec-combo"` и ровно **одно** вхождение основных ID контейнеров вкладки «Комбо», а у поля поиска задан `autocomplete="off"`.
     - Проверка `GET /api/v1/combo/daily` через `TestClient`: возвращает `HTTP 200`, ненулевой `seconds_until_reset`, `day_msk` и `33` слота (`11` боссов x `3` режима) с наградами.
     - Проверка `combo.js` в Node-песочнице (`vm` через временный файл): `loadComboDaily()` и повторный вызов рендера не дублируют шапку/блоки, обновляют таймер и рендерят строки комбо.
   - В `tests/test_combo_chat_scanner.py`:
     - Проверка fallback-резолва: если `client.get_entity(-1002781727919)` бросает `ValueError`, сканер вызывает `client.get_dialogs(...)`, находит чат по ID и успешно парсит сегодняшние сообщения из темы `29540`.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/js/combo.js`
   - `node --check web/static/app.js`
   - `node --check web/static/sw.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика и исправление дублирования DOM и вечной загрузки (`web/static/index.html`, `web/static/js/combo.js`, `web/routers/combo.py`)**:
  - Найти точную причину 4-кратного дублирования блока «Комбо» и вечного состояния `Загрузка комбо...` / `Сброс: --:--:--`.
  - Устранить дубли, добавить `autocomplete="off"` на поле поиска, починить запрос/рендер/таймер в `combo.js` и обработку ошибок.
- [ ] **Шаг 2. Надежный резолв приватного чата в Telethon (`telegram/combo_chat_scanner.py`)**:
  - Добавить fallback через `get_dialogs(limit=300)` при ошибке `get_entity(chat_id)` и вернуть понятный статус сканирования в `POST /api/v1/combo/refresh`.
- [ ] **Шаг 3. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить регрессионные тесты в `tests/test_combo_module.py` и `tests/test_combo_chat_scanner.py`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать точные первопричины 4-кратного дублирования и зависания загрузки, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/js/combo.js
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_combo_module.py tests/test_combo_chat_scanner.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```