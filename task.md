# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ АВТОМАТИЧЕСКОЙ ПРОВЕРКИ КЛЮЧЕЙ И РЕСУРСОВ В МОДУЛЕ «КОМБО» (УСТРАНЕНИЕ «НЕТ ДАННЫХ» НА ПРОДЕ)

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `733 passed`, многопользовательский режим, релиз сразу в прод `<!-- bump: patch -->`):**
- После последнего патча защиты от fail-open на обоих продакшн-аккаунтах (`@Crazy4elovek` и `@wick_mode`) все карточки во вкладке **«Комбо»** стабильно отображаются в состоянии:
  - кнопка `disabled` с текстом **`Нет данных`**;
  - красная подпись **`Не удалось проверить ключи и ресурсы - нажмите «Обновить»`**.
- Нажатие на кнопку `Обновить` не исправляет проблему, так как она предназначена для принудительного сканирования чата комбо (и имеет глобальный кулдаун 60 сек), а не для загрузки ресурсов/ключей пользователя.
- Пользовательский принцип проекта: **контроль наличия ключей и ресурсов должен работать полностью автоматически** - без ручных кнопок обновления и без просьб «нажмите «Обновить»».

**Вероятная первопричина (обязательно проверить и подтвердить в коде):**
- В `_build_combo_user_context()` (`web/routers/combo.py`) при холодном промахе кэша вызываются методы или парсятся поля `PlayerAPI` / `BossAPI` / `LiveStateHub`, которые не совпадают с реальными сигнатурами или реальной структурой JSON-ответов игры (например, несуществующий метод `get_player` вместо реального метода `PlayerAPI`, попытка взять ключи всех боссов из `get_bootstrap()` вместо списка боссов `/api/boss/list`, неверный парсинг `get_weapons()` или ложная проверка `if not weapons:` при нулевом количестве оружия). Из-за тихого `except Exception` контекст всегда помечается `context_ready = False`, и каждая карточка падает в `blocking_reason = "context_unavailable"`.

**Жесткие ограничения:**
- **Проверить реальные контракты в коде (ничего не угадывать):** сверить точные имена методов и реальные JSON-структуры возвращаемых данных в `client/api/player.py`, `client/api/boss.py`, `core/state_hub.py` и `web/routers/bosses.py`.
- **Никаких просьб нажать «Обновить»:** полностью убрать текст `нажмите «Обновить»` из бэкенда (`client/api/combo.py`) и фронтенда (`web/static/js/combo.js`). Проверка ключей и ресурсов должна проходить автоматически при открытии вкладки и при обновлении данных аккаунта.
- **Строгие контрактные тесты:** в `tests/test_combo_module.py` проверять `_build_combo_user_context()` с использованием **реальных** классов `PlayerAPI` и `BossAPI` (или `AsyncMock(spec=PlayerAPI)` / `AsyncMock(spec=BossAPI)`) и реальных форматов ответов игры, чтобы ни один `AttributeError` или неверный ключ JSON больше не проходил тесты.
- **Многопользовательская изоляция и производительность VPS (1 vCPU / 2 ГБ RAM):**
  - Максимально переиспользовать уже прогретые per-account кэши (`LiveStateHub`, `boss_catalog_full:{account_id}`, кэш профиля), а при холодном промахе загружать недостающие части параллельно через `asyncio.gather` под per-account `asyncio.Lock`.
  - Нулевые остатки (`0` рублей, `0` яда/самопалов/финок, `0` ключей) - это **валидные данные** (`context_ready = True`), а не отсутствие данных!
- Не ломать существующие модули (бета-среда, боссы, встроенная модалка подтверждения комбо, информационные тосты) и все `733` теста.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис всех измененных JS-файлов через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Точная диагностика и исправление `_build_combo_user_context()` (`web/routers/combo.py`, `client/api/combo.py`)
1. Проверить в `web/routers/combo.py` каждую ветку `_build_combo_user_context(account_id)`:
   - Как реально называется метод получения профиля/рублей в `client/api/player.py` и по какому пути в JSON лежат `rubles`.
   - Как реально называется метод получения инвентаря оружия в `client/api/boss.py` и в какой структуре возвращаются количества `poison`, `gunshot`, `knife` (и КД рукопашки).
   - Как реально получаются **ключи и дневные победы по всем боссам** (проверить `web/routers/bosses.py` и `client/api/boss.py`: `/api/boss/list?categoryId=1..4` или общий кэш `boss_catalog_full:{account_id}` / `get_all_bosses`), чтобы в `ctx["bosses"]` гарантированно попадали все `11` боссов с комбо (`boss_id`, `owned_keys`, `required_keys`, `required_combo_keys`, `daily_wins`, `daily_limit`).
   - Как реально получается `active_battle` из `/api/boss/bootstrap`.
   - Залогировать причину сбоя на уровне `WARNING` (с `account_id` и типом исключения, без `ERROR`-спама в Telegram), если какой-то из подзапросов действительно не удался, вместо слепого проглатывания исключения.
2. Исправить критерий `context_ready`:
   - `rubles` валиден, если `isinstance(rubles, (int, float))` (включая `0`!).
   - `weapons` валиден, если это `dict` с числовыми значениями для `poison`, `gunshot`, `knife` (включая `0` для всех трех!).
   - `bosses` валиден, если словарь боссов загружен (получен список боссов из кэша `boss_catalog_full:{account_id}`, `LiveStateHub` или живого `BossAPI`).
   - Если `rubles`, `weapons` и `bosses` успешно получены -> `context_ready = True`, сохраняем в `_COMBO_CTX_CACHE[account_id]` (TTL `45` сек) и `_LAST_GOOD_USER_CONTEXT[account_id]` (TTL `10` мин).
   - Если при одном запросе временно не ответил игровой API, а в `_LAST_GOOD_USER_CONTEXT[account_id]` есть недавний валидный снимок - использовать его, чтобы интерфейс не моргал в «Нет данных».
3. **Синхронизация с существующими кэшами аккаунта:**
   - Переиспользовать готовый кэш `boss_catalog_full:{account_id}` (из `web/routers/bosses.py`) и срез профиля из `LiveStateHub`, чтобы при переходе между вкладками данные были готовы мгновенно и без лишних запросов к игре.
   - При вызове `POST /api/v1/combo/refresh` (если пользователь все же нажал обновить комбо) дополнительно инвалидировать `_COMBO_CTX_CACHE[account_id]`, чтобы параллельно подтянулись и свежие ключи/ресурсы.

### 1.2. Автоматическое обновление состояния без просьб нажать «Обновить» (`client/api/combo.py`, `web/static/js/combo.js`)
1. В `client/api/combo.py`:
   - Полностью убрать фразу `нажмите «Обновить»` из `blocking_message` для `context_unavailable`. Заменить на нейтральное автоматическое состояние, например: `Проверяем наличие ключей и ресурсов...` (или `Временно нет связи с игрой - повторная проверка выполнится автоматически`).
2. В `web/static/js/combo.js`:
   - Убрать текст `нажмите «Обновить»` из UI карточек.
   - Если `GET /api/v1/combo/daily` вернул `context_ready === false` (например, сервер только стартовал или кратковременный таймаут игрового API):
     - Показывать спокойный нейтральный статус `Проверка ключей и ресурсов...` (вместо красной ошибки с просьбой нажать «Обновить»);
     - Запускать **автоматический тихий повторный запрос** (`setTimeout`, например через `3` секунды, максимум `2` попытки с очисткой таймера при уходе со вкладки `combo`), чтобы карточки сами перерисовались с реальными статусами (`Выполнить комбо` / `Не хватает ключей` / `Не хватает ресурсов`) без единого клика пользователя.
   - При каждом возврате на вкладку `combo` и после выполнения комбо (`POST /api/v1/combo/execute`) автоматически запрашивать актуальный `GET /api/v1/combo/daily`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/routers/combo.py` - исправление `_build_combo_user_context()` на реальные методы `PlayerAPI` / `BossAPI` и переиспользование `boss_catalog_full:{account_id}` / `LiveStateHub`, корректная сборка `rubles`, `weapons`, `bosses`, `active_battle`, валидация нулевых остатков, диагностический `WARNING` при сбое подзапроса.
- `client/api/combo.py` - проверка `compute_combo_execution_check()` на корректную обработку нулевых остатков (`0` рублей/оружия/ключей) и замена текста `нажмите «Обновить»` на автоматический статус.
- `web/static/js/combo.js` - удаление текста с просьбой нажать «Обновить», автоматический тихий retry при временном `context_ready === false` (до 2 попыток с очисткой таймера при смене вкладки).
- `tests/test_combo_module.py` - строгие контрактные тесты `_build_combo_user_context()` с реальными `PlayerAPI` / `BossAPI` (или `spec=...`) и реальными JSON-ответами игры, проверка нулевых остатков и отсутствия «нажмите «Обновить»».
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
GET /api/v1/combo/daily (account_id):
  └── _build_combo_user_context(account_id):
        ├── 1. Свежий _COMBO_CTX_CACHE[account_id] (TTL 45с) -> вернуть сразу
        ├── 2. Собрать доступные части из LiveStateHub + boss_catalog_full:{account_id}
        ├── 3. Для недостающих частей под per-account lock выполнить параллельный asyncio.gather
        │       строго по РЕАЛЬНЫМ методам PlayerAPI / BossAPI:
        │       - rubles (число >= 0)
        │       - weapons: {poison, gunshot, knife} (числа >= 0)
        │       - bosses: {boss_id: {owned_keys, required_keys, ...}} (включая все 11 комбо-боссов)
        │       - active_battle (dict или None)
        ├── 4. Если все 3 части получены -> context_ready=True, сохранить в кэш и last-known-good
        └── 5. Если временный сбой игры -> fallback на last-known-good (10 мин), иначе context_ready=False

Фронтенд (combo.js):
  ├── context_ready === true:
  │     ├── Не хватает ресурсов -> [Не хватает ресурсов] (disabled) + точный список
  │     ├── Не хватает ключей   -> [Не хватает ключей] (disabled) + "Ключи: нужно X (есть Y)"
  │     └── Все хватает         -> [Выполнить комбо] (active)
  └── context_ready === false (редкий временный сбой):
        └── Нейтральный статус "Проверка ключей и ресурсов..." + авто-повтор через 3с (без "нажмите Обновить")
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена автоматическая проверка наличия ключей и ресурсов во вкладке «Комбо» без необходимости ручного обновления.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Строгие контрактные тесты `_build_combo_user_context` (`tests/test_combo_module.py`):**
   - Тест с реальными экземплярами `PlayerAPI` и `BossAPI` (или `AsyncMock(spec=PlayerAPI)` и `AsyncMock(spec=BossAPI)`) на **пустом** кэше и **пустом** `LiveStateHub`:
     - проверяет, что вызываются только реально существующие методы `PlayerAPI` и `BossAPI`;
     - проверяет реальный парсинг `rubles`, `weapons` (`poison`, `gunshot`, `knife`), `bosses` (включая Шайбу с `0` ключей и Бурята с достаточным числом ключей) и `active_battle`;
     - подтверждает `context_ready == True`, для Шайбы -> `has_enough_keys == False` (`blocking_reason == "insufficient_keys"`), для Бурята -> `has_enough_keys == True`.
   - Тест с нулевыми остатками (`rubles = 0`, `poison = 0`, `gunshot = 0`, `knife = 0`, `owned_keys = 0`):
     - подтверждает `context_ready == True` (НЕ `context_unavailable`!), `has_enough_resources == False`, `has_enough_keys == False`.
   - Тест отсутствия фразы `нажмите «Обновить»` в `client/api/combo.py` и `web/static/js/combo.js`.
   - Тест фронтенда в Node-песочнице (`combo.js`): при временном `context_ready === false` отображается нейтральный статус проверки и планируется автоматический повторный запрос.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/js/combo.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика первопричины «Нет данных» (`web/routers/combo.py`, `client/api/player.py`, `client/api/boss.py`, `web/routers/bosses.py`)**:
  - Найти точную причину, почему `_build_combo_user_context()` на проде возвращал `context_ready = False` на обоих аккаунтах.
- [ ] **Шаг 2. Исправление `_build_combo_user_context()` и `compute_combo_execution_check()` (`web/routers/combo.py`, `client/api/combo.py`)**:
  - Перевести fallback-запросы строго на реальные методы `PlayerAPI` и `BossAPI` + переиспользование `boss_catalog_full:{account_id}` и `LiveStateHub`.
  - Гарантировать корректную обработку нулевых остатков (`0` = валидные данные, `context_ready = True`).
  - Убрать фразу `нажмите «Обновить»`.
- [ ] **Шаг 3. Автоматическое обновление на фронтенде (`web/static/js/combo.js`)**:
  - Убрать текст с просьбой нажать «Обновить» и добавить тихий автоматический retry при временном `context_ready === false`.
- [ ] **Шаг 4. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить строгие контрактные тесты с реальными `PlayerAPI`/`BossAPI` в `tests/test_combo_module.py`.
  - Прогнать `node --check web/static/js/combo.js`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать точную найденную первопричину «Нет данных» на проде, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/js/combo.js
python -m pytest -v tests/test_combo_module.py tests/test_combo_chat_scanner.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```