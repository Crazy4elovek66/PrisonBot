# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЕДИНАЯ ИЕРАРХИЯ БЛОКИРОВОК КНОПОК И ОБЩАЯ ПЛАШКА АКТИВНОГО БОЯ В МОДУЛЕ «КОМБО»

Ты выступаешь в роли Senior Principal Full-Stack & UI/UX инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / CSS / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `736 passed`, многопользовательский режим, релиз сразу в прод `<!-- bump: patch -->`):**
- Автоматическая проверка ключей и ресурсов во вкладке **«Комбо»** работает стабильно, но выявлен рассинхрон приоритетов между бэкендом (`client/api/combo.py`) и фронтендом (`web/static/js/combo.js`) при наличии активного боя:
  - На бэкенде `compute_combo_execution_check()` ставит `blocking_reason = "battle_already_active"` и `blocking_message` про активный бой (например, с боссом «Пресс»), но параллельно выставляет `has_enough_resources = False` и `has_enough_keys = False`.
  - На фронтенде `renderComboDailyList()` выбирает текст кнопки не по `blocking_reason`, а по отдельной цепочке `if (!hasEnoughResources) ... else if (!hasEnoughKeys) ...`. В итоге возникает мешанина:
    - На Буряте и Хирурге кнопка пишет **`Не хватает ресурсов`**, а красная строка под ней - про активный бой с боссом «Пресс».
    - На Шайбе и Циклопе кнопка пишет **`Не хватает ключей`** (`Ключи: нужно X (есть 0)`), полностью игнорируя активный бой.
- Требуется привести логику блокировок к **единой строгой иерархии причин** (единый источник истины `blocking_reason`), вынести уведомление об активном бое / незабранной награде в **одну компактную плашку вверху раздела «Комбо»** и убрать противоречивые красные простыни под каждой карточкой.

**Жесткие ограничения:**
- **Единый источник истины:** текст кнопки, состояние `disabled` и короткая пояснительная подпись под кнопкой на фронтенде должны определяться **строго по `execution_check.blocking_reason`** с бэкенда - никаких расхождений между надписью на кнопке и пояснением под ней.
- **Обе темы (`default` и `winter`):** новая верхняя плашка активного боя / незабранной награды должна использовать CSS-переменные проекта и корректно выглядеть в обеих темах на десктопе и мобильном WebApp.
- **Многопользовательская изоляция:** состояние активного боя, награды, ключей и ресурсов строго per-account (`account_id`), без утечек между пользователями.
- Сохранить все существующие механики (автозапуск боя, встроенная модалка подтверждения, авто-повтор при `context_unavailable`, информационные тосты, бета-среда) и все `736` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис всех измененных JS-файлов через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Строгая иерархия приоритетов в `compute_combo_execution_check()` (`client/api/combo.py`)
Привести `compute_combo_execution_check()` к четкой, недвусмысленной иерархии `blocking_reason` (при этом сохранив все существующие булевы и числовые поля `context_ready`, `has_enough_resources`, `has_enough_keys`, `keys_required`, `keys_owned`, `missing_resources` для обратной совместимости):

1. **Приоритет 1 - `context_unavailable`** (`context_ready is False`):
   - `can_execute = False`, `blocking_reason = "context_unavailable"`, `blocking_message = "Проверка ключей и ресурсов..."`.
2. **Приоритет 2 - `pending_reward`** (у пользователя есть незабранная награда за завершенный бой):
   - Блокируются **все** карточки комбо: `can_execute = False`, `blocking_reason = "pending_reward"`, `blocking_message = "Сначала заберите награду за прошлый бой"`.
3. **Приоритет 3 - `battle_already_active`** (идет активный бой с **другим** боссом или с этим же боссом, но в **другом** `combo_mode`):
   - Блокируются **все** несовпадающие карточки комбо (независимо от того, хватает на них ключей или ресурсов):
     - `can_execute = False`
     - `blocking_reason = "battle_already_active"`
     - `blocking_message = f"Сейчас идет бой с боссом «{active_boss_name}»"`
   - **Исключение - совпадающий активный бой (`is_same_active_battle = True`):**
     - Если идет активный бой с **тем же** `boss_id` и **тем же** `combo_mode`, `battle_already_active` НЕ выставляется, `has_enough_keys = True` (ключи на добивку не нужны).
     - Если хватает ресурсов -> `can_execute = True`, `blocking_reason = None`, `is_same_active_battle = True`.
     - Если не хватает ресурсов -> `can_execute = False`, `blocking_reason = "insufficient_resources"`, `blocking_message` со списком недостающих ресурсов.
4. **Приоритет 4 (когда активного боя нет) - `daily_limit_reached`**:
   - Если достигнут суточный лимит побед над боссом (`daily_wins >= daily_limit` при `daily_limit > 0`):
     - `can_execute = False`, `blocking_reason = "daily_limit_reached"`, `blocking_message = f"Суточный лимит побед ({daily_wins}/{daily_limit})"`.
5. **Приоритет 5 (когда активного боя нет) - `insufficient_keys`**:
   - Если `has_enough_keys is False`:
     - `can_execute = False`, `blocking_reason = "insufficient_keys"`, `blocking_message = f"Ключи: нужно {keys_required} (есть {keys_owned})"` (если одновременно не хватает и ресурсов - кратко указать это в `blocking_message`, например: `Ключи: нужно 1 (есть 0); не хватает ресурсов`).
6. **Приоритет 6 (когда активного боя нет и ключей хватает) - `insufficient_resources`**:
   - Если `has_enough_resources is False`:
     - `can_execute = False`, `blocking_reason = "insufficient_resources"`, `blocking_message` с точным списком недостающего оружия/рублей.
7. **Приоритет 7 - готово к запуску**:
   - `can_execute = True`, `blocking_reason = None`, `blocking_message = None`.

### 1.2. Единая верхняя плашка активного боя и чистый рендер кнопок (`web/static/index.html`, `web/static/js/combo.js`, `web/static/styles.css`, `web/static/theme_winter.css`)
1. **Одна общая информационная плашка вверху вкладки `#sec-combo`** (сразу под панелью фильтров, над списком карточек):
   - Скрыта по умолчанию, когда активного боя и незабранной награды нет.
   - Когда `user_context.active_battle` содержит незабранную награду (`has_pending_reward === true`):
     - Показывает аккуратную плашку: **`Есть незабранная награда за прошлый бой - заберите ее во вкладке «Боссы», чтобы запускать комбо.`**
   - Когда идет активный бой (`user_context.active_battle` активен):
     - Показывает аккуратную плашку: **`Сейчас идет бой с боссом «[Имя]»`** (и, если у боя включен режим комбо, добавляет `(комбо: [Режим])`) + короткое пояснение **`Запуск других комбо заблокирован до завершения текущего боя.`**.
   - Плашка адаптирована под обе темы (`default` и `winter`) через CSS-переменные.
2. **Строгое соответствие кнопки и подписи по `blocking_reason` в `renderComboDailyList()` (`web/static/js/combo.js`):**
   - `blocking_reason === "context_unavailable"` -> кнопка `disabled`: **`Нет данных`**, нейтральная подпись: `Проверка ключей и ресурсов...` (с авто-повтором).
   - `blocking_reason === "pending_reward"` -> кнопка `disabled`: **`Заберите награду`**, без дублирующей красной простыни под каждой карточкой (подробность в верхней плашке).
   - `blocking_reason === "battle_already_active"` -> кнопка `disabled`: **`Идет другой бой`**, без дублирующей красной простыни под каждой карточкой (подробность в верхней плашке).
   - `blocking_reason === "daily_limit_reached"` -> кнопка `disabled`: **`Лимит побед`**, компактная подпись: `Лимит на сегодня: X/Y`.
   - `blocking_reason === "insufficient_keys"` -> кнопка `disabled`: **`Не хватает ключей`**, компактная подпись: `blocking_message` (`Ключи: нужно X (есть Y)`).
   - `blocking_reason === "insufficient_resources"` -> кнопка `disabled`: **`Не хватает ресурсов`**, компактная подпись: `blocking_message` (конкретно каких ресурсов не хватает).
   - `blocking_reason === null` и `is_same_active_battle === true` -> кнопка активна: **`Добить комбо`**.
   - `blocking_reason === null` и `is_same_active_battle !== true` -> кнопка активна: **`Выполнить комбо`**.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `client/api/combo.py` - единая иерархия приоритетов в `compute_combo_execution_check()`, явные поля `can_execute` и `is_same_active_battle`.
- `web/static/index.html` - контейнер верхней плашки активного боя `#combo-active-battle-banner` внутри `#sec-combo` (скрыт по умолчанию).
- `web/static/js/combo.js` - рендер верхней плашки активного боя / незабранной награды и строгий switch/маппинг кнопки и подписи по `execution_check.blocking_reason`.
- `web/static/styles.css` (и при необходимости `web/static/theme_winter.css`) - стили `.combo-active-battle-banner` под обе темы (`default` и `winter`).
- `tests/test_combo_module.py` - тесты всей матрицы приоритетов на бэкенде и рендера кнопок + верхней плашки на фронтенде.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
Иерархия blocking_reason (Единый источник истины: Backend -> Frontend):
  1. context_unavailable   -> [Нет данных]         | "Проверка ключей и ресурсов..." (нейтрально + авто-повтор)
  2. pending_reward        -> [Заберите награду]   | (общая плашка сверху, без красного спама на карточках)
  3. battle_already_active -> [Идет другой бой]    | (общая плашка сверху: "Сейчас идет бой с боссом «Пресс»")
     └── исключение: тот же boss_id + combo_mode -> [Добить комбо] (если хватает ресурсов) / [Не хватает ресурсов]
  4. daily_limit_reached   -> [Лимит побед]        | "Суточный лимит побед (7/7)"
  5. insufficient_keys     -> [Не хватает ключей]  | "Ключи: нужно X (есть Y)"
  6. insufficient_resources-> [Не хватает ресурсов]| "Нужно: Яд 2 (есть 0)..."
  7. None (все доступно)   -> [Выполнить комбо]    | активная кнопка
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Упорядочена логика блокировки кнопок во вкладке «Комбо» при активном бое и добавлена общая информационная плашка текущего боя вверху раздела.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Бэкенд-тесты иерархии приоритетов (`tests/test_combo_module.py`):**
   - Активный бой с боссом «Пресс» + на Шайбу нет ключей + на Хирурга нет ресурсов и ключей:
     - на **обоих** (Шайба и Хирург) возвращается строго `blocking_reason == "battle_already_active"`, `can_execute == False`.
   - Активный бой с **тем же** боссом и **тем же** `combo_mode`:
     - при наличии ресурсов -> `blocking_reason is None`, `can_execute == True`, `is_same_active_battle == True`, `has_enough_keys == True`;
     - при нехватке ресурсов -> `blocking_reason == "insufficient_resources"`, `can_execute == False`.
   - Незабранная награда (`has_pending_reward == True`) -> `blocking_reason == "pending_reward"`, `can_execute == False` на всех карточках.
   - Когда боя нет:
     - лимит побед -> `daily_limit_reached`;
     - нет ключей -> `insufficient_keys`;
     - ключи есть, нет ресурсов -> `insufficient_resources`;
     - все есть -> `blocking_reason is None`, `can_execute == True`.
2. **Фронтенд-тесты в Node-песочнице (`tests/test_combo_module.py`):**
   - При активном бое с «Пресс» верхняя плашка `#combo-active-battle-banner` видима и содержит `Пресс`; на всех чужих карточках (даже если `has_enough_resources === false` и `has_enough_keys === false`) кнопка имеет `disabled` и текст **`Идет другой бой`** без противоречивых подписей `Не хватает ресурсов` / `Не хватает ключей`.
   - На совпадающей карточке активного боя кнопка активна с текстом **`Добить комбо`**.
   - Когда боя нет - плашка скрыта, карточки отображают `Не хватает ключей`, `Не хватает ресурсов`, `Лимит побед` или `Выполнить комбо` строго по `blocking_reason`.
3. **Проверка синтаксиса JS:**
   - `node --check web/static/js/combo.js`
4. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Унифицировать иерархию приоритетов на бэкенде (`client/api/combo.py`)**:
  - Упорядочить `compute_combo_execution_check()` строго по приоритетам: `context_unavailable` -> `pending_reward` -> `battle_already_active` (с исключением для `is_same_active_battle`) -> `daily_limit_reached` -> `insufficient_keys` -> `insufficient_resources` -> `None`.
  - Добавить/проверить поля `can_execute` и `is_same_active_battle`.
- [ ] **Шаг 2. Общая плашка активного боя и единый рендер кнопок (`web/static/index.html`, `web/static/js/combo.js`, `web/static/styles.css`, `web/static/theme_winter.css`)**:
  - Добавить `#combo-active-battle-banner` в `#sec-combo` со стилями для обеих тем (`default` и `winter`).
  - Перевести выбор текста кнопки, `disabled` и подписи в `renderComboDailyList()` строго на `execution_check.blocking_reason`, убрав противоречия и лишний красный текст под карточками при активном бое / незабранной награде.
- [ ] **Шаг 3. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить/обновить тесты в `tests/test_combo_module.py`.
  - Прогнать `node --check web/static/js/combo.js`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/js/combo.js
python -m pytest -v tests/test_combo_module.py tests/test_combo_chat_scanner.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```