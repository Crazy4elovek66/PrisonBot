# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСТРАНЕНИЕ ПЛАВАЮЩЕГО СБРОСА ПРОВЕРКИ КЛЮЧЕЙ И РЕСУРСОВ ВО ВКЛАДКЕ «КОМБО»

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `725 passed`, многопользовательский режим):**
- В разделе **«Комбо»** (`client/api/combo.py`, `web/routers/combo.py`, `web/static/js/combo.js`) реализована проверка наличия ресурсов (`яд`, `самопал`, `финка`, `рубли`) и ключей для атаки босса (`has_enough_resources`, `has_enough_keys`), которая должна блокировать кнопку `Выполнить комбо` с пояснением причины (`Не хватает ресурсов` / `Не хватает ключей`).
- В продакшне обнаружен критический плавающий дефект:
  - Сначала карточки отображаются корректно - у боссов без ключей кнопки заблокированы с подписью о нехватке ключей.
  - После переключения нескольких вкладок в WebApp, выполнения действия в другом разделе (например, принятия заявки в кореша) и возврата во вкладку **«Комбо»**, **все боссы (например, Шайба Авторитетный и Шайба Блатной) внезапно становятся доступными с активной кнопкой `Выполнить комбо`**, хотя ключей и ресурсов у аккаунта не прибавлялось.

**Жесткие ограничения:**
- Найти и устранить **точную первопричину** плавающего сброса проверок (на бэкенде в `_build_combo_user_context()` / `compute_combo_execution_check()` / кэше, а также на фронтенде в `combo.js` / `app.js` / `live_sse.js`), а не маскировать симптом.
- **Никакого ложного fail-open:** при протухании TTL-кэша, частичном ответе `LiveStateHub` или временной недоступности динамических данных боссов/инвентаря система **НЕ имеет права** молча подставлять `has_enough_keys = True` и `has_enough_resources = True` и разблокировать кнопки.
- **Многопользовательская изоляция и производительность VPS (1 vCPU / 2 ГБ RAM):**
  - Кэши контекста и защита от дублирующих запросов (per-account TTL + singleflight/lock) строго изолированы по `account_id`.
  - Не создавать лишней нагрузки на игровой API при частых переключениях вкладок: переиспользовать `LiveStateHub` и per-account кэш, а при холодном промахе загружать данные параллельно.
- Не ломать существующие модули (боссы, друзья, SSE, встроенная модалка подтверждения комбо) и все `725` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис всех измененных JS-файлов через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Глубокая диагностика первопричины плавающего сброса проверок (`web/routers/combo.py`, `client/api/combo.py`, `core/state_hub.py`, `web/static/js/combo.js`)
1. Проверить всю цепочку от переключения на вкладку `combo` до рендера кнопок:
   - Откуда именно `_build_combo_user_context()` в `web/routers/combo.py` берет `bosses` (ключи, требуемые ключи, лимиты), `rubles`, `weapons` (`poison`, `gunshot`, `knife`) и `active_battle`.
   - Что происходит, когда истекает TTL кэша `boss_catalog_full:{account_id}` (`45` сек) или когда `LiveStateHub` отдает неполный снимок (например, после действий в другом разделе / без прогретых `bosses` или `weapons`).
   - Что делает `compute_combo_execution_check()` в `client/api/combo.py`, когда `boss_id` отсутствует в `user_context["bosses"]`, когда `keys_required == 0` или `None`, либо когда `weapons` / `rubles` равны `None` / `{}`: проверить наличие ветки fail-open, которая в этих случаях возвращает `has_enough_keys = True` / `has_enough_resources = True`.
   - Проверить сопоставление ключей по `boss_id` и `required_key_boss_id` (если для атаки босса нужны ключи другого босса или ключи самого босса) и корректный учет стоимости ключей для старта боя + выбранного режима комбо.
   - Проверить на фронтенде (`web/static/js/combo.js`, `web/static/app.js`, `web/static/js/live_sse.js`), не затирает ли повторный `loadComboDaily()` или входящее SSE-событие сохраненный `execution_check` / `user_context` неполным объектом.

### 1.2. Надежная, детерминированная проверка ключей и ресурсов на бэкенде (`web/routers/combo.py`, `client/api/combo.py`)
1. **Гарантированное заполнение `user_context` в `_build_combo_user_context(account_id)`:**
   - Собирать контекст текущего пользователя из надежных источников:
     1. Свежий per-account кэш (с TTL `45-60` сек) + `LiveStateHub`.
     2. Если в кэше/хабе отсутствуют данные по боссам (`bosses`), оружию (`weapons`) или рублям (`rubles`) - **выполнять быстрый параллельный fallback-запрос** к игровому API (`asyncio.gather` за недостающими частями: `get_boss_list`, `get_weapons`, `get_bootstrap`, `get_me` / кэш профиля) с сохранением результата в per-account кэш и last-known-good снимок для этого `account_id`.
     3. При временной сетевой ошибке fallback-запроса - использовать последний валидный per-account снимок (`last_good_user_context`, не старше разумного окна, например `10` мин), а если и его нет - явно возвращать `context_ready: False` (НЕ подставляя ложные `True`).
   - Использовать per-account `asyncio.Lock` (или singleflight) при холодном обновлении контекста, чтобы параллельные запросы одного пользователя не дублировали обращения к игровому API.
2. **Исключить fail-open в `compute_combo_execution_check()` (`client/api/combo.py`):**
   - Для всех `11` боссов с комбо (`Шайба`, `Бурят`, `Бандяк`, `Хирург`, `Пресс`, `Циклоп`, `Бес`, `Паленый`, `Борзов`, `Дюбель`, `Жульбаны`) требуемое количество ключей `keys_required` должно определяться строго по данным босса из игры с **обязательным fallback на статический каталог `storage/bosses_catalog.json`**, чтобы `keys_required` никогда не обнулялся при промахе кэша.
   - Если `context_ready == False` (данные пользователя по ключам или ресурсам реально не удалось получить) - явно возвращать `context_ready: False`, `has_enough_resources: False` / `has_enough_keys: False` (или отдельный статус `blocking_reason: "context_unavailable"` с текстом `Не удалось проверить ключи и ресурсы - нажмите «Обновить»`), **не** разблокируя кнопки как «доступно».
   - Если `context_ready == True`:
     - **Ресурсы (`has_enough_resources`):** строгая проверка `rubles >= required_rubles` (с учетом сбросов КД рукопашки по `3` руб. и текущего КД рукопашки, если он известен) и `weapons[w] >= required[w]` для `poison`, `gunshot`, `knife`.
     - **Ключи (`has_enough_keys`):** если уже идет активный бой с тем же `boss_id` и тем же `combo_mode` -> `has_enough_keys = True`; иначе строгая проверка `keys_owned >= keys_required` (где `keys_owned` - реальное количество нужных ключей у пользователя, `0` если ключ отсутствует).
   - Инвалидировать per-account кэш `combo_user_context:{account_id}` при `start_battle`, `claim_reward`, `buy_key`, `execute_combo_sequence`, чтобы после реальной траты ключей/оружия/рублей состояние кнопок сразу обновлялось.

### 1.3. Надежный рендер и синхронизация состояния кнопок на фронтенде (`web/static/js/combo.js`)
1. В `web/static/js/combo.js` строго опираться на `item.execution_check` (и `user_context.context_ready`):
   - `has_enough_resources === false` -> кнопка `disabled`, текст `Не хватает ресурсов` + конкретная подсказка (включая ключи, если их тоже не хватает).
   - `has_enough_resources === true && has_enough_keys === false` -> кнопка `disabled`, текст `Не хватает ключей` + подсказка `Ключи: нужно X (есть Y)`.
   - `blocking_reason === "context_unavailable"` (или `execution_check` отсутствует) -> кнопка `disabled`, текст `Нет данных` / `Обновите список` с подсказкой (никакой ложной активной кнопки `Выполнить комбо`).
2. Проверить поведение при повторном заходе во вкладку `combo` (после переключения на «Друзья», «Боссы», «Главная» и обратно):
   - Не допускать race condition между двумя параллельными вызовами `loadComboDaily()` (использовать монотонный счетчик запроса `requestId` и отбрасывать устаревший ответ).
   - Убедиться, что действия в других вкладках (принятие заявки в друзья, обновление профиля по SSE) не сбрасывают кэш/состояние вкладки комбо в некорректное значение.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/routers/combo.py` - надежный сбор `_build_combo_user_context()` с per-account TTL-кэшем, параллельным fallback-запросом недостающих данных (`bosses`, `weapons`, `rubles`, `active_battle`), last-known-good снимком, флагом `context_ready` и инвалидацией при трате ключей/ресурсов.
- `client/api/combo.py` - устранение любых fail-open веток в `compute_combo_execution_check()`, fallback `keys_required` из `storage/bosses_catalog.json`, строгий учет `context_ready`, `has_enough_keys` и `has_enough_resources`.
- `web/routers/bosses.py` - синхронная инвалидация per-account кэша контекста комбо при `start_attack`, `claim_reward`, `buy_key`.
- `web/static/js/combo.js` - защита от race condition при переключении вкладок (`requestId`), обработка `context_unavailable`, строгий рендер состояния кнопок без ложного разблокирования.
- `tests/test_combo_module.py` - регрессионные тесты на протухший/пустой кэш, переключение вкладок, отсутствие fail-open, проверку ключей и ресурсов и многопользовательскую изоляцию.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
GET /api/v1/combo/daily (account_id):
  └── _build_combo_user_context(account_id):
        ├── 1. Проверка свежего per-account кэша (TTL 45-60с)
        ├── 2. Если кэш пуст/протух или неполный (нет bosses / weapons / rubles):
        │       └── Под per-account lock параллельный дозапрос недостающих данных (asyncio.gather)
        ├── 3. При успешном сборе -> сохранить в кэш + last_good_user_context[account_id], context_ready=True
        └── 4. При временном сбое API -> взять last_good_user_context (если свежий), иначе context_ready=False

compute_combo_execution_check(item, user_context):
  ├── Если context_ready == False -> blocking_reason="context_unavailable" (БЕЗ ложного fail-open!)
  ├── Если уже активный бой с этим boss_id и этим combo_mode -> has_enough_keys=True
  ├── Иначе -> keys_required (из игры или fallback из bosses_catalog.json) vs keys_owned (default 0)
  └── Строгая проверка weapons + rubles -> has_enough_resources
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Устранен плавающий сброс проверки ключей и ресурсов во вкладке «Комбо» при переключении разделов и обновлении кэша аккаунта.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_combo_module.py`):**
   - **Сценарий протухшего/пустого кэша (воспроизведение бага):**
     - Очистить кэш боссов/хаба для `account_1` (имитация истечения TTL после переключения вкладок).
     - Вызвать `GET /api/v1/combo/daily` для `account_1`, у которого `0` ключей на Шайбу -> `_build_combo_user_context` догружает данные через fallback, и для Шайбы Авторитетный / Блатной возвращается `has_enough_keys == False`, `blocking_reason == "insufficient_keys"` (кнопка НЕ разблокируется).
   - **Защита от fail-open при недоступности контекста:**
     - Если игровой API временно упал и `last_good_user_context` отсутствует -> возвращается `context_ready == False`, `blocking_reason == "context_unavailable"`, `has_enough_keys == False`, `has_enough_resources == False`.
     - Если `user_context["bosses"]` не содержит конкретного `boss_id` при `context_ready == True` -> `keys_required` берется из `bosses_catalog.json` (`> 0`), `keys_owned == 0` -> `has_enough_keys == False`.
   - **Матрица ресурсов и ключей + многопользовательская изоляция:**
     - `account_1` без ключей и `account_2` с ключами на одного и того же босса получают строго свои независимые `execution_check`.
     - После `buy_key` / `start_attack` кэш контекста комбо инвалидируется только для затронутого `account_id`.
   - **Фронтенд-тест (`combo.js` в Node-песочнице через временный `.js`-файл):**
     - При `blocking_reason === "context_unavailable"` кнопка `disabled` (не активна).
     - Повторный вызов `loadComboDaily()` при переключении вкладок корректно сохраняет блокировки `Не хватает ключей` и `Не хватает ресурсов`.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/js/combo.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика первопричины (`web/routers/combo.py`, `client/api/combo.py`, `web/static/js/combo.js`)**:
  - Точно установить, почему после переключения вкладок / истечения кэша `has_enough_keys` стал возвращать `True` для боссов без ключей.
- [ ] **Шаг 2. Надежный сбор `user_context` и строгий `compute_combo_execution_check` (`web/routers/combo.py`, `client/api/combo.py`, `web/routers/bosses.py`)**:
  - Добавить параллельный fallback-дозапрос недостающих данных под per-account lock, `last_good_user_context`, `context_ready`, fallback `keys_required` из `bosses_catalog.json` и инвалидацию кэша при трате/покупке ключей.
  - Убрать все fail-open ветки, которые разблокируют кнопки при отсутствии данных.
- [ ] **Шаг 3. Синхронизация и защита от race condition на фронтенде (`web/static/js/combo.js`)**:
  - Добавить `requestId` в `loadComboDaily()`, обработать `context_unavailable` как `disabled` и проверить повторный рендер при переключении вкладок.
- [ ] **Шаг 4. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить регрессионные тесты в `tests/test_combo_module.py`.
  - Прогнать `node --check web/static/js/combo.js`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать точную найденную первопричину плавающего сброса проверки ключей, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/js/combo.js
python -m pytest -v tests/test_combo_module.py tests/test_combo_chat_scanner.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```