# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ПРОВЕРКИ РЕЖИМА КОМБО В АКТИВНОМ БОЕ И ТОЧНОГО ПАРСИНГА ОРУЖИЯ И КД РУКОПАШКИ В МОДУЛЕ «КОМБО»

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `738 passed`, многопользовательский режим, релиз сразу в прод `<!-- bump: patch -->`):**
- Блокировка чужих боссов при активном бое (и верхняя плашка активного боя) во вкладке **«Комбо»** работают корректно, но на карточках **текущего активного босса** (на примере «Пресс») выявлены 2 критических бага:
  1. **Не учитывается (или неверно парсится) активный режим комбо текущего боя:** когда идет бой с боссом «Пресс», все 3 режима комбо Пресса (`Пацанский`, `Блатной`, `Авторитетный`) проходят как совпадающий бой вместо того, чтобы блокировать несовпадающие режимы. Если бой с Прессом запущен в `Пацанский` режиме комбо, пробить `Блатной` или `Авторитетный` невозможно - они обязаны быть заблокированы. Аналогично, если бой с Прессом запущен **без режима комбо**, должны блокироваться все 3 карточки комбо Пресса.
  2. **Сломан парсинг инвентаря оружия и КД рукопашки:** на всех карточках Пресса пишется `Не хватает ресурсов` -> `Нужно: Яд 2 (есть 0), Самопал 4 (есть 0), Финка 4 (есть 0)`, хотя в реальной игре у аккаунта в бою есть `Яд x56`, `Самопал x122`, `Финка x25` и реальные состояния/КД рукопашных ударов (`В ухо`, `В грудь`, `В глаз`, `В пах`).

**Жесткие ограничения:**
- **Ничего не угадывать по структуре JSON игры:** проверить реальные форматы ответов `/api/boss/bootstrap`, `/api/boss/weapons` и `LiveStateHub["boss"]` по коду `client/api/boss.py`, `core/state_hub.py`, `docs/boss_and_render_contracts.md` и `reference_archive/pro_prison_bot/`.
- **Строгие тесты на реальных JSON-пейлоадах игры:** все тесты парсинга `active_battle.combo_mode`, инвентаря оружия (`poison`, `gunshot`, `knife`) и КД рукопашки должны воспроизводить **настоящие** структуры ответов игрового API (а не упрощенные искусственные словари).
- **Единая иерархия блокировок:** сохранить четкое соответствие `blocking_reason` -> текст кнопки и подпись в `web/static/js/combo.js`.
- **Многопользовательская изоляция:** кэши, инвентарь, КД и состояние активного боя строго per-account (`account_id`).
- Сохранить все существующие модули и все `738` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис всех измененных JS-файлов через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Точное определение и проверка режима комбо в активном бое (`web/routers/combo.py`, `client/api/combo.py`, `core/state_hub.py`, `web/static/js/combo.js`)
1. **Диагностика и исправление извлечения `combo_mode` из активного боя (`_build_combo_user_context()` в `web/routers/combo.py` и `core/state_hub.py`):**
   - Проверить реальную структуру ответа `/api/boss/bootstrap` (и среза `LiveStateHub["boss"]`): где именно игровой сервер хранит режим комбо активного боя (например, `battle.comboMode`, `battle.combo.mode`, `activeBattle.comboMode`, `combo.mode`, `comboMode`) и флаг завершенности комбо (`combo.completed`, `combo.isCompleted`, `combo.revealed`, `combo.total`).
   - Гарантировать, что `user_context["active_battle"]` всегда содержит нормализованные поля:
     - `boss_id: int`
     - `boss_name: str`
     - `mode: str | None` (режим боя: `pacansky` / `blatnoy` / `avtoritetny`)
     - `combo_mode: str | None` (нормализованный режим комбо активного боя: `pacansky` / `blatnoy` / `avtoritetny` или `None`, если бой запущен без комбо!)
     - `combo_completed: bool` (если комбо в этом бое уже полностью пробито)
     - `combo_revealed_count: int` (сколько шагов уже раскрыто)
2. **Строгая проверка совпадения режима комбо в `compute_combo_execution_check()` (`client/api/combo.py`):**
   - Карточка считается **совпадающей с активным боем (`is_same_active_battle = True`)** **ТОЛЬКО** если одновременно выполняются оба условия:
     1. `int(active_boss_id) == int(boss_id)`
     2. `active_combo_mode is not None` **И** `normalize_combo_mode(active_combo_mode) == normalize_combo_mode(card_combo_mode)`
   - **Если бой идет с этим же боссом, но `active_combo_mode` равен `None` (бой запущен без комбо):**
     - Все 3 карточки комбо этого босса блокируются: `can_execute = False`, `blocking_reason = "battle_already_active"` (или `"combo_mode_mismatch"`), `blocking_message = f"Бой с боссом «{active_boss_name}» запущен без режима комбо"`.
   - **Если бой идет с этим же боссом, но в ДРУГОМ режиме комбо (например, активен `pacansky`, а карточка `blatnoy` или `avtoritetny`):**
     - Несовпадающие карточки блокируются: `can_execute = False`, `blocking_reason = "battle_already_active"`, `blocking_message = f"В текущем бое выбран режим комбо «{active_combo_mode_ru}»"`.
   - **Если бой идет с этим же боссом и этим же режимом комбо, но комбо уже полностью завершено (`combo_completed == True`):**
     - Карточка блокируется: `can_execute = False`, `blocking_reason = "combo_already_completed"`, `blocking_message = "Комбо в текущем бое уже выполнено"`.
3. **Отображение на фронтенде (`web/static/js/combo.js`):**
   - В верхней плашке `#combo-active-battle-banner` четко указывать текущий режим комбо активного боя (например: `Сейчас идет бой с боссом «Пресс» (комбо: Пацанский)` или `(без режима комбо)`).
   - Для несовпадающих режимов того же босса кнопка `disabled` с текстом **`Идет другой бой`** (или **`Другой режим комбо`**, если тот же босс), а для уже выполненного комбо - `disabled` с текстом **`Комбо выполнено`**.
   - Для единственной совпадающей и незавершенной карточки (при достаточных ресурсах) - активная кнопка **`Добить комбо`**.

### 1.2. Исправление парсинга инвентаря оружия и КД рукопашных ударов (`web/routers/combo.py`, `client/api/combo.py`, `client/api/boss.py`)
1. **Диагностика причины нулей (`есть 0`) для Яда, Самопала и Финки:**
   - Проверить реальную структуру ответа `BossAPI.get_weapons()` (`/api/boss/weapons`) и `/api/boss/bootstrap` в `client/api/boss.py`, `core/state_hub.py` и `docs/boss_and_render_contracts.md`.
   - Найти точные ключи и формат, в котором игра возвращает:
     - количество спец-оружия (`poison`, `gunshot`, `knife` - проверить алиасы/ключи вроде `weapons`, `counts`, `items`, `inventory`, `gun`, `shot`, `shilo`, `finka`, `count`, `amount`, `quantity`, `available`, а также словарь vs список объектов);
     - состояние и перезарядку 4 рукопашных ударов (`punchChest`, `kickBalls`, `pokeEyes`, `kneeEar` - проверить `cooldown`, `cooldownSec`, `cooldownLeft`, `cooldownUntil`, `availableAt`, `nextAvailableAt`, `isReady`).
2. **Единый надежный экстрактор `_extract_weapons_inventory()` и `_extract_melee_cooldowns()` (`client/api/combo.py` / `web/routers/combo.py`):**
   - Научить экстрактор безошибочно разбирать **все** реальные форматы, приходящие из `/api/boss/weapons`, `/api/boss/bootstrap` и `LiveStateHub["boss"]`:
     - извлекать реальные количества `poison`, `gunshot`, `knife` (например, `56`, `122`, `25` вместо `0`, `0`, `0`);
     - извлекать реальные статусы КД для всех 4 рукопашных ударов (`punchChest`, `kickBalls`, `pokeEyes`, `kneeEar`): доступен сейчас (`cd == 0`) или на перезарядке (`cd > 0`).
   - **Точный расчет затрат и проверки ресурсов с учетом активного боя и КД рукопашки:**
     - Для **нового боя** (или с начала серии): первый удар каждого из 4 типов рукопашки, если он сейчас не на КД (`cd == 0`), бесплатный; каждый повторный удар того же типа в серии (или первый, если этот тип прямо сейчас на КД `cd > 0`) требует `1` сброса КД за `3` руб.
     - Для **совпадающего активного боя (`is_same_active_battle = True`)**: при проверке достаточности ресурсов (`missing_resources`, `required`) учитывать **только оставшиеся нераскрытые шаги** `sequence[combo_revealed_count:]` (чтобы не требовать оружие и рубли за шаги, которые игрок уже пробил!).
   - Проверить, чтобы `LiveStateHub["boss"]` не перекрывал реальные `counts` оружия пустым словарем `{}` при сборке `_build_combo_user_context()` - если в срезе `LiveStateHub` нет реальных остатков оружия, обязательно дозапрашивать `rt.boss_api.get_weapons()`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `client/api/combo.py` - исправление `_extract_weapons_inventory()`, добавление `_extract_melee_cooldowns()`, строгая проверка `active_combo_mode` и `combo_completed` в `compute_combo_execution_check()`, учет оставшихся шагов `sequence[revealed:]` при `is_same_active_battle`.
- `web/routers/combo.py` - корректное извлечение `combo_mode`, `combo_completed`, `combo_revealed_count`, `weapons` и `melee_cooldowns` в `_build_combo_user_context()` (с гарантированным вызовом `get_weapons()` при отсутствии реальных остатков в `LiveStateHub`).
- `web/static/js/combo.js` - отображение режима комбо (или «без режима комбо») в верхней плашке `#combo-active-battle-banner`, обработка `combo_already_completed` (`Комбо выполнено`) и несовпадающего режима комбо.
- `tests/test_combo_module.py` - регрессионные тесты на реальных JSON-структурах `/api/boss/weapons` и `/api/boss/bootstrap`, тесты блокировки других режимов комбо на том же боссе и боя без комбо.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
1. Совпадение активного боя (compute_combo_execution_check):
   Активный бой с боссом «Пресс»:
     ├── combo_mode == None (бой без комбо) ->
     │     └── Все 3 карточки Пресса: DISABLED ("Другой режим комбо" / "Идет другой бой")
     ├── combo_mode == "pacansky" ->
     │     ├── Пресс [Авторитетный]: DISABLED (несовпадающий режим комбо)
     │     ├── Пресс [Блатной]:      DISABLED (несовпадающий режим комбо)
     │     └── Пресс [Пацанский]:
     │           ├── combo_completed == True -> DISABLED ("Комбо выполнено")
     │           └── combo_completed == False -> проверка ресурсов по оставшимся шагам sequence[revealed:]
     │                 ├── Хватает -> ACTIVE ("Добить комбо")
     │                 └── Не хватает -> DISABLED ("Не хватает ресурсов")

2. Парсинг оружия и КД рукопашки:
   _build_combo_user_context(account_id):
     ├── Проверка реального формата ответа BossAPI.get_weapons() + /api/boss/bootstrap
     ├── Извлечение weapons = {poison: 56, gunshot: 122, knife: 25} (не затирать пустым dict из LiveStateHub!)
     └── Извлечение melee_cooldowns = {punchChest: sec, kickBalls: sec, pokeEyes: sec, kneeEar: sec}
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена проверка активного режима комбо в текущем бое и исправлен подсчет доступного оружия и перезарядки рукопашных ударов во вкладке «Комбо».
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Регрессионные тесты режима комбо активного боя (`tests/test_combo_module.py`):**
   - Бой с Прессом запущен в `pacansky`:
     - карточка `Пресс - Пацанский` (не завершено, ресурсов хватает) -> `is_same_active_battle == True`, `can_execute == True`, `blocking_reason is None`;
     - карточки `Пресс - Блатной` и `Пресс - Авторитетный` -> `is_same_active_battle == False`, `can_execute == False`, `blocking_reason == "battle_already_active"` (заблокированы!).
   - Бой с Прессом запущен **без комбо** (`combo_mode = None`):
     - все 3 карточки Пресса (`Пацанский`, `Блатной`, `Авторитетный`) -> `is_same_active_battle == False`, `can_execute == False`, `blocking_reason == "battle_already_active"`.
   - Бой с Прессом в `pacansky`, но комбо уже завершено (`combo_completed = True`) -> `can_execute == False`, `blocking_reason == "combo_already_completed"`.
2. **Регрессионные тесты парсинга оружия и КД рукопашки (`tests/test_combo_module.py`):**
   - Проверка `_extract_weapons_inventory()` и `_build_combo_user_context()` на **реальной** структуре ответа `BossAPI.get_weapons()` (например, с `poison=56, gunshot=122, knife=25`) и при наличии среза `LiveStateHub["boss"]` без `counts`: в `user_context["weapons"]` должны быть именно `{poison: 56, gunshot: 122, knife: 25}`, а не нули.
   - Проверка `_extract_melee_cooldowns()`: если рукопашный удар сейчас на КД (`cd > 0`), расчет `melee_resets` учитывает дополнительный сброс КД за `3` руб.; если `cd == 0`, первый удар бесплатный.
   - Проверка `is_same_active_battle = True` с `combo_revealed_count > 0`: требуемое оружие и рубли считаются только по оставшимся шагам.
3. **Фронтенд и общие проверки:**
   - `node --check web/static/js/combo.js`
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - Полный прогон `python -m pytest -q tests/` на PostgreSQL 18.7 -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика реальных форматов `BossAPI.get_weapons()` и `/api/boss/bootstrap` (`client/api/boss.py`, `core/state_hub.py`, `web/routers/combo.py`, `client/api/combo.py`)**:
  - Установить точную причину, почему `weapons` возвращал нули (`0, 0, 0`) и почему все 3 режима Пресса проходили как `is_same_active_battle`.
- [ ] **Шаг 2. Исправление парсинга `active_battle` (`combo_mode`, `combo_completed`), `weapons` и `melee_cooldowns` (`web/routers/combo.py`, `client/api/combo.py`)**:
  - Гарантировать строгое совпадение `boss_id` + `combo_mode` (и блокировку всех несовпадающих режимов / боя без комбо / уже выполненного комбо).
  - Исправить извлечение реальных остатков `poison`, `gunshot`, `knife` и КД 4 рукопашных ударов из ответа игры, не позволяя пустому кэшу из `LiveStateHub` затирать реальный инвентарь.
  - Учесть оставшиеся шаги при добивке текущего боя.
- [ ] **Шаг 3. Обновление фронтенда (`web/static/js/combo.js`)**:
  - Выводить режим комбо (или «без режима комбо») в `#combo-active-battle-banner`, поддержать статусы несовпадающего режима комбо и `combo_already_completed` (`Комбо выполнено`).
- [ ] **Шаг 4. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить регрессионные тесты в `tests/test_combo_module.py`.
  - Прогнать `node --check web/static/js/combo.js`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать: точную причину нулевого оружия и пропуска проверки `combo_mode`, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/js/combo.js
python -m pytest -v tests/test_combo_module.py tests/test_combo_chat_scanner.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```