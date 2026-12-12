# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ПОДСЧЕТА ИМЕЮЩИХСЯ И ТРЕБУЕМЫХ КЛЮЧЕЙ ДЛЯ БОССОВ В МОДУЛЕ «КОМБО»

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `743 passed`, многопользовательский режим, релиз сразу в прод `<!-- bump: patch -->`):**
- Персональный расчет затрат (`Базовые затраты` и `Твои затраты`) и парсинг инвентаря оружия во вкладке **«Комбо»** работают корректно (на втором аккаунте `obwak_bot` экономия `-56 руб.` и остатки оружия считаются верно).
- Однако на втором аккаунте (`obwak_bot` / `@wick_mode`) обнаружен критический баг в подсчете **ключей для атаки босса**:
  - В игре у аккаунта есть **`5` ключей для босса «Хирург»** (в окне атаки Хирурга на режиме боя «Пацанский» отображается `(3/3)`, кнопка `АТАКОВАТЬ` активна, тултип показывает `Ключи для босса Хирург - Количество: 5`).
  - При этом в WebApp во вкладке **«Комбо»** на обеих карточках (`Хирург - Блатной` и `Хирург - Пацанский`) кнопка заблокирована как **`Не хватает ключей`** с подписью **`Ключи: нужно 1 (есть 0)`**.
- На скриншоте видны сразу два расхождения с реальной игрой:
  1. **Потеряны реальные ключи пользователя (`есть 0` вместо `5`):** `_build_combo_user_context()` (`web/routers/combo.py`) и/или `compute_combo_execution_check()` (`client/api/combo.py`) не извлекают реальное количество ключей из ответа `BossAPI` / `LiveStateHub` / профиля (вероятные причины: несовпадение имен полей в результате `BossAPI.evaluate_bosses_availability()`, несоответствие `boss_id` int vs str, либо ключи хранятся по `key_id` / `required_key_id` / `boss_keys` / `keys` в другом узле ответа игры).
  2. **Неверная потребность в ключах (`нужно 1` вместо реальной стоимости запуска боя + режима комбо):** в игре для атаки Хирурга в базовом режиме боя «Пацанский» требуется **`3` ключа** (для комбо-режимов «Пацанский» и «Блатной» дополнительные ключи не требуются, а для «Авторитетного» требуются дополнительные ключи комбо). Необходимо сверить реальные требования ключей по всем `11` комбо-боссам с `BossAPI` и `storage/bosses_catalog.json`.

**Жесткие ограничения:**
- **Ничего не угадывать по структуре данных:** проверить реальные поля возвращаемых структур в `client/api/boss.py` (`get_all_bosses()`, `evaluate_bosses_availability()`, `get_bootstrap()`), `web/routers/bosses.py`, `web/routers/combo.py`, `client/api/combo.py` и `storage/bosses_catalog.json`. При необходимости проверить живой ответ игрового API через приложение «Тюряга» (`--remote-debugging-port=9222` / MCP DevTools).
- **Единый источник логики ключей:** вкладка **«Комбо»** должна считать имеющиеся и требуемые ключи ровно по тому же достоверному источнику, по которому вкладка **«Боссы»** (`web/routers/bosses.py` / `client/api/boss.py`) определяет доступность атаки босса.
- **Проверка всех `11` комбо-боссов** (`Шайба`, `Бурят`, `Бандяк`, `Хирург`, `Пресс`, `Циклоп`, `Бес`, `Паленый`, `Борзов`, `Дюбель`, `Жульбаны`) и всех 3 режимов комбо (`pacansky`, `blatnoy`, `avtoritetny`).
- **Многопользовательская изоляция:** кэши ключей и `user_context` строго per-account (`account_id`), никаких пересечений между аккаунтами.
- Сохранить все существующие модули (включая персональный расчет затрат, иерархию блокировок, бета-среду) и все `743` теста.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Если затрагиваются JS-файлы - проверить синтаксис через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки (без технического жаргона и без длинного тире).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Диагностика первопричины `есть 0` и `нужно 1` (`web/routers/combo.py`, `client/api/combo.py`, `client/api/boss.py`, `storage/bosses_catalog.json`)
1. Проверить пошагово, что именно возвращает `BossAPI.evaluate_bosses_availability()` и что попадает в `ctx["bosses"]` в `_build_combo_user_context()` (`web/routers/combo.py`):
   - Какие точные ключи словаря возвращает `evaluate_bosses_availability()` для каждого босса (например, `keys`, `keys_have`, `keys_owned`, `owned_keys`, `keys_need`, `keys_required`, `key_boss_id`, `modes`, `can_attack` и т.д.).
   - Где именно в игровом API (`/api/boss/list`, `/api/boss/bootstrap`, `/api/player/me`) лежат ключи пользователя (например, для Хирурга: `5` ключей) и в каком формате (словарь `bossKeys` / `keys` / поле внутри объекта босса).
   - Проверить типы ключей (`int` vs `str`) при записи в `ctx["bosses"]` и при чтении в `compute_combo_execution_check()`.
   - Проверить, как `BossAPI` / `web/routers/bosses.py` корректно отображает количество ключей для Хирурга во вкладке «Боссы» - и почему в «Комбо» это число потерялось и превратилось в `0`.
2. Проверить расчет требуемых ключей (`keys_required`) для каждого из `11` комбо-боссов и всех 3 режимов комбо:
   - Сколько ключей нужно для старта боя в базовом режиме боя (в котором `execute_combo_sequence()` реально запускает бой - как правило `pacansky` battle mode, например у Хирурга это `3` ключа).
   - Сколько дополнительных ключей требует сам выбранный `combo_mode` (`pacansky` / `blatnoy` / `avtoritetny`) - например, у Хирурга для `Авторитетного` комбо требуется дополнительный ключ/ключи, а для `Пацанского` и `Блатного` комбо - `0` дополнительных ключей.
   - Убедиться, что суммарное требование `keys_required` (и раздельный учет, если для боя и для авторитетного комбо требуются ключи разных типов или одного типа) точно совпадает с реальными правилами игры и с `execute_combo_sequence()`.

### 1.2. Исправление извлечения ключей и проверки доступности (`web/routers/combo.py`, `client/api/combo.py`)
1. В `_build_combo_user_context()` (`web/routers/combo.py`):
   - Извлекать реальные `owned_keys`, `required_keys` (для базового режима боя, в котором стартует комбо), требования ключей по режимам комбо, `daily_wins` и `daily_limit` строго из реальных полей `BossAPI.evaluate_bosses_availability()` + `/api/boss/bootstrap` + `/api/boss/list` (без потери полей при чтении из кэша `boss_catalog_full:{account_id}` или `LiveStateHub["boss"]`).
   - Нормализовать ключи словаря `ctx["bosses"]` (поддерживать доступ как по `int(boss_id)`, так и по `str(boss_id)` в `compute_combo_execution_check()`).
   - Если в `LiveStateHub["boss"]` или кэше отсутствуют реальные остатки ключей боссов - дозапрашивать актуальный список боссов через `rt.boss_api.get_all_bosses()` + `evaluate_bosses_availability(...)`.
2. В `compute_combo_execution_check()` (`client/api/combo.py`):
   - Использовать реальное `keys_owned` и точное `keys_required` (из живых данных игры с корректным fallback на реальную структуру `storage/bosses_catalog.json`, а не захардкоженную `1`).
   - Проверить сценарий из бага: у пользователя `5` ключей для Хирурга, для запуска боя «Хирург» в режиме боя «Пацанский» нужно `3` ключа:
     - `Хирург - Пацанский` (комбо: 0 доп. ключей) -> `keys_required = 3`, `keys_owned = 5`, `has_enough_keys = True` (кнопка **`Выполнить комбо`** активна, если хватает оружия и рублей!).
     - `Хирург - Блатной` (комбо: 0 доп. ключей) -> `keys_required = 3`, `keys_owned = 5`, `has_enough_keys = True` (кнопка **`Выполнить комбо`** активна!).
     - `Хирург - Авторитетный` (если комбо требует доп. ключи, например `42` ключа) -> `has_enough_keys = False`, кнопка **`Не хватает ключей`** с точным текстом `Ключи: нужно X (есть Y)`.
3. Проверить `execute_combo_sequence()` (`client/api/combo.py`):
   - Убедиться, что при нажатии `Выполнить комбо` на `Хирург - Блатной` (или любом другом комбо-боссе) автостарт боя запускает именно минимально необходимый режим боя (`pacansky`) + выбранный `combo_mode` (`blatnoy`), полностью согласованный с проверкой ключей.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/routers/combo.py` - исправление извлечения `owned_keys`, `required_keys`, `combo_keys_required` и лимитов в `_build_combo_user_context()` из реального вывода `BossAPI.evaluate_bosses_availability()` и кэша боссов.
- `client/api/combo.py` - исправление расчета `keys_required`, `keys_owned` и `has_enough_keys` в `compute_combo_execution_check()` (включая корректный fallback на `storage/bosses_catalog.json` и поддержку `int`/`str` ключей).
- `tests/test_combo_module.py` - строгие регрессионные тесты с реальным выходом `BossAPI.evaluate_bosses_availability()` на примере Хирурга (5 ключей, нужно 3 для Пацанского/Блатного комбо и доп. ключи для Авторитетного) и остальных комбо-боссов.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
Цепочка проверки ключей в модуле «Комбо»:
  BossAPI.get_all_bosses() + BossAPI.get_bootstrap()
    └── BossAPI.evaluate_bosses_availability(...)
          └── _build_combo_user_context(account_id):
                └── ctx["bosses"][boss_id] = {
                      "owned_keys": <реальное кол-во ключей игрока, напр. 5>,
                      "required_keys": <реальные ключи для старта боя, напр. 3>,
                      "combo_extra_keys": { "pacansky": 0, "blatnoy": 0, "avtoritetny": ... },
                      "daily_wins": ...,
                      "daily_limit": ...
                    }
                      └── compute_combo_execution_check(item, ctx):
                            ├── Хирург (Пацанский / Блатной): нужно 3, есть 5 -> has_enough_keys = True
                            └── Хирург (Авторитетный): нужно 3 + доп. ключи комбо -> строгая проверка
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлен подсчет имеющихся и требуемых ключей для атаки боссов во вкладке «Комбо».
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Строгий контрактный регрессионный тест (`tests/test_combo_module.py`):**
   - Воспроизвести реальный ответ `BossAPI.get_all_bosses()` + реальный вызов **`BossAPI.evaluate_bosses_availability()`** (НЕ замоканный искусственный словарь!) для Хирурга (у аккаунта `5` ключей, для базового боя нужно `3`, для авторитетного комбо - доп. ключи) и еще минимум 2 комбо-боссов (например, Шайба с `0` ключей и Пресс с достаточным числом ключей).
   - Прогнать через `_build_combo_user_context()` и `compute_combo_execution_check()`:
     - Хирург Пацанский -> `keys_owned == 5`, `keys_required == 3`, `has_enough_keys == True`, `blocking_reason is None` (при наличии ресурсов).
     - Хирург Блатной -> `keys_owned == 5`, `keys_required == 3`, `has_enough_keys == True`, `blocking_reason is None`.
     - Хирург Авторитетный -> `has_enough_keys == False` (если 5 ключей не покрывают требование авторитетного комбо), `blocking_reason == "insufficient_keys"`.
     - Шайба (0 ключей) -> `keys_owned == 0`, `has_enough_keys == False`, `blocking_reason == "insufficient_keys"`.
   - Проверить работу с `boss_catalog_full:{account_id}` и `LiveStateHub["boss"]` (при повторных запросах и переключении вкладок `keys_owned == 5` не сбрасывается в `0`).
   - Проверить многопользовательскую изоляцию: `account_1` (`0` ключей на Хирурга) и `account_2` (`5` ключей на Хирурга) получают строго свои значения.
2. **Общие проверки и полный прогон на PostgreSQL 18.7:**
   - При изменении JS - `node --check web/static/js/combo.js`.
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика первопричины (`web/routers/combo.py`, `client/api/combo.py`, `client/api/boss.py`, `storage/bosses_catalog.json`)**:
  - Точно установить, почему у Хирурга с `5` ключами в игре в модуле «Комбо» выводилось `Ключи: нужно 1 (есть 0)`.
- [ ] **Шаг 2. Исправление извлечения и расчета ключей (`web/routers/combo.py`, `client/api/combo.py`)**:
  - Выровнять парсинг ключей с реальным форматом `BossAPI.evaluate_bosses_availability()` и реальными требованиями из `storage/bosses_catalog.json` для всех `11` комбо-боссов и всех 3 режимов комбо.
  - Исключить потерю ключей при чтении из `LiveStateHub["boss"]` и per-account кэшей.
- [ ] **Шаг 3. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить контрактный регрессионный тест через реальный `BossAPI.evaluate_bosses_availability()` в `tests/test_combo_module.py`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать: точную найденную первопричину `нужно 1 (есть 0)` для Хирурга, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_combo_module.py tests/test_combo_chat_scanner.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```