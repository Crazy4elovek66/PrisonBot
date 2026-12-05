# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ДОРАБОТКА МОДУЛЯ СОБЫТИЯ «САНКИ» (ТУМБЛЕРЫ, ЖЕТОНЫ П/Б/А/ПОНТ, АВТОПОКУПКА САНОК ПО ПРОЧНОСТИ И ОРИГИНАЛЬНЫЕ ИКОНКИ ИЗ ИГРЫ)

Ты выступаешь в роли Senior Principal Full-Stack & Game Reverse-Engineering инженера (Python / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Vanilla JavaScript / Pillow / Chrome DevTools MCP / Pytest).

**Анализ текущего состояния проекта (`ObwakBot`):**
- Платформа работает в многопользовательском режиме на PostgreSQL 18 (`564 passed`), зависимости `requirements.txt` совместимы с Python 3.10 (VPS) и Python 3.11 (CI).
- Базовый 10-й модуль события **«Санки»** (`sled`) уже реализован и функционирует:
  - `client/api/sled.py` - клиент `/api/sani/state`, `/api/sani/config`, `/api/sani/race/{start,boost,result}` и парсер `parse_sled_state` (уже парсит `tokens: {pacan, blatnoy, avtoritet, ponty}`, `details`, `breath`, `sled: {parts, durability, maxDurability, stats}`);
  - `workers/sled_worker.py` - отдельный per-account воркер `acc_{account_id}_sled` с автосливом дыхалки (`>= 10`), динамическим пробуждением и записью `ActionLog`;
  - `web/routers/sled.py` - per-account эндпоинты `GET /api/v1/sled/state`, `POST /api/v1/sled/race`, `PATCH /api/v1/sled/config` с корректным чтением прогретого `StateHub` (`_is_domain_fresh`, `_refresh_cached_breath`);
  - `web/static/js/sled.js` и `web/static/index.html` - UI раздела на `apiFetch` с живым таймером дыхалки и выбором силы толчка (`weak` / `normal` / `strong`).
- **Выявленные недоработки, которые необходимо устранить в этой задаче:**
  1. Настройка включения автослива дыхалки в UI сделана чекбоксом (галочкой) вместо стандартного системного тумблера.
  2. В блоке жетонов отображается общий суммарный счетчик вместо раздельных показателей **П / Б / А / Понт**.
  3. Нет подфункции автоматической покупки самых дорогих доступных санок за шестеренки (`детальки`) при поломке предыдущих с фиксацией прочности («отметкой») и защитой от холостых заездов на обычных санках.
  4. В `web/static/assets/icons/` сейчас используются сгенерированные заглушки (`sled_breath.webp`, `sled_details.webp`, `sled_token.webp`, `sled_icon.webp`) вместо оригинальных иконок из атласов/CDN игры.

**Жесткие ограничения и правила безопасности:**
- **Ничего не придумывать по игровой механике и API:** эндпоинт покупки санок (`/api/sani/shop/sled` или фактический), формат тела запроса/ответа, каталог санок из `/api/sani/config` (ID, цена в шестеренках, минимальный уровень, прочность, статы), правила поломки (`durability == 0` / `outcome == "destroy"`) и оригинальные иконки из атласов извлекать строго из открытого окна Telegram WebApp через Chrome DevTools MCP (`--remote-debugging-port=9222`).
- **Fail-Closed защита платных валют:** подфункция «Покупка санок» тратит **строго** бесплатную ивентовую валюту **«Детальки» (шестеренки)** и КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО покупать санки, тюнинг, ремонт или дыхалку за рубли, мыло, сахар или другие платные ресурсы.
- **Многопользовательская изоляция:** новая настройка `auto_sled_buy_sled`, отметка прочности санок (`sled_tracked_durability` / `sled_tracked_id`), логика `SledWorker`, срез `StateHub`, `ActionLog` и API-эндпоинты обязаны быть строго привязаны к `account_id` (дефолт для всех существующих и новых аккаунтов - `auto_sled_buy_sled = False`).
- **Запрет Emoji и пустых кнопок:** сохранить 100% соответствие `tests/test_ui_theme.py` в `web/static/index.html`, `web/static/app.js` и `web/static/js/*.js`.
- **Сохранность предыдущих фиксов:** НЕ ломать корневой скролл (`overflow-x: clip`), `white-space: normal`, обе темы («Бетон и Медь» и «Морозная»), GPU-снег, маски (`zone=2`/`zone=3`), `StatusGuard`, `requirements.txt`, `test_sled.py` и `test_web_hardening.py`.
- **НЕ менять** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: minor -->`) без упоминания БД, кэша, админ-панели и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Реверс-инжиниринг покупки санок и извлечение оригинальных иконок через Chrome DevTools MCP (`--remote-debugging-port=9222`)
- Подключиться к открытой игре на `http://127.0.0.1:9222`, проинспектировать актуальный JS-бандл и ответы `/api/sani/config`, `/api/sani/state`:
  1. **Каталог санок и контракт покупки:**
     - извлечь из `GET /api/sani/config` точную структуру списка санок (например, `sleds` / `shop.sleds`): `id`, `name`, `price` / `cost` (в `details` - например `400`, `800`, `2000`), `minLevel` / `unlockLevel` (например `1`, `1`, `10`), `durability` (`45`, `60`, `100`), `stats` (`speed`, `reliability`, `handling`), валюта оплаты;
     - извлечь точный маршрут, HTTP-метод, JSON-тело и структуру ответа для покупки санок (например `POST /api/sani/shop/sled` с `{"sledId": ...}` - подтвердить точно по бандлу!);
     - проверить, как именно игра определяет наличие купленных санок vs обычных («холостых»): поля `sled.id` / `sled.sledId`, `sled.durability`, `sled.maxDurability`, а также как обновляется `sled.durability` в ответе `POST /api/sani/race/result` (включая `outcome: "win" | "lose" | "crash" | "destroy"`).
  2. **Извлечение оригинальных иконок события из атласов / CDN игры:**
     - найти в загруженных ресурсах и текстурных атласах игры (`.atlas` / `.json` + `.png` / `.webp` спрайтшиты события «Санки») оригинальные спрайты и вырезать/конвертировать их через Pillow в качественные `.webp` с прозрачностью в `web/static/assets/icons/`:
       - дыхалка (`sled_breath.webp` - оригинальный бегущий персонаж со скриншота дыхалки);
       - шестеренки / детальки (`sled_details.webp` - оригинальная шестеренка);
       - 4 иконки статов санок (`sled_stat_speed.webp` - спидометр, `sled_stat_reliability.webp` - гаечный ключ, `sled_stat_handling.webp` - руль, `sled_stat_durability.webp` - сердце);
       - 4 иконки жетонов (`П`, `Б`, `А`, `Понт`) - вытащить оригинальные из атласа события «Санки» (или, если в игре используются те же иконки жетонов/общака, использовать реальные игровые ассеты `sled_token_pacan.webp`, `sled_token_blatnoy.webp`, `sled_token_avtoritet.webp`, `sled_token_ponty.webp`);
       - иконка события «Санки» для навигации и заголовка (`sled_icon.webp` - оригинальная графика события из игры).

### 1.2. UI: системный тумблер вместо чекбокса и раздельные жетоны `П / Б / А / Понт`
- **Замена чекбокса на стандартный тумблер (`web/static/index.html`, `web/static/js/sled.js`, CSS обеих тем):**
  - В разделе «Санки» перевести настройку **«Автослив дыхалки (от 10)»** (`auto_sled_enabled`) с `<input type="checkbox">` (обычной галочки) на стандартный фирменный тумблер проекта (такой же `.toggle-switch` / `.switch`, как в «Ходках», «Боссах», «Покере», «Фартовом» и «Зарубах`).
  - Внутри блока автослива добавить подфункцию **«Покупка санок»** (`auto_sled_buy_sled`) таким же стандартным тумблером (с краткой подписью: «Автоматически покупать самые дорогие доступные санки за шестеренки после поломки предыдущих»).
- **Раздельные показатели жетонов (`П`, `Б`, `А`, `Понт`):**
  - Полностью убрать отображение суммарного показателя «общее количество жетонов».
  - Вместо него вывести 4 компактных показателя с оригинальными иконками:
    - **П:** `tokens.pacan`
    - **Б:** `tokens.blatnoy`
    - **А:** `tokens.avtoritet`
    - **Понт:** `tokens.ponty`
  - Гарантировать мгновенное обновление всех 4 счетчиков после каждого ручного и автоматического заезда (через ответ `POST /api/v1/sled/race` и live-поток SSE `StateHub`).
- **Оригинальные иконки на всех показателях:**
  - Прикрепить извлеченные оригинальные `.webp` иконки к: дыхалке, шестеренкам (деталькам), 4 видам жетонов (`П`, `Б`, `А`, `Понт`), 4 статам санок (Скорость, Надежность, Управляемость, Прочность) и заголовку/кнопке раздела «Санки».

### 1.3. Новая подфункция «Покупка санок» (`auto_sled_buy_sled`) и отслеживание прочности («отметка»)
- **Модель и миграция (`core/models.py`, `core/db/migrations.py`, `core/db/engine.py`):**
  - Добавить в `BotConfig` per-account поля:
    - `auto_sled_buy_sled: Mapped[bool]` (default `False`);
    - `sled_tracked_id: Mapped[Optional[int]]` (default `None`) - ID купленных/активных санок для «отметки»;
    - `sled_tracked_durability: Mapped[int]` (default `0`) - зафиксированный остаток прочности санок («отметка»), обновляемый сразу после покупки и после каждого заезда.
  - Добавить идемпотентную миграцию в `core/db/migrations.py` и зарегистрировать ее в `core/db/engine.py` (совместимую с PostgreSQL 18).
- **Алгоритм покупки самых дорогих доступных санок (`client/api/sled.py`):**
  - Добавить в `SledAPI`:
    - `buy_sled(sled_id: int)` - покупка санок строго по подтвержденному маршруту из бандла (только за `details` / шестеренки);
    - `select_best_affordable_sled(config_payload, level, details)` - чистая детерминированная функция выбора санок:
      1. берет только санки с валютой `details` (шестеренки), строго отсекая любые платные валюты;
      2. фильтрует по доступности уровня события (`minLevel <= level`);
      3. фильтрует по наличию шестеренок (`cost <= details`);
      4. выбирает санки с **максимальной ценой (`cost`)** (при равенстве цены - с максимальной прочностью/суммой статов).
- **Исключение «холостых катаний» в `workers/sled_worker.py` (и фиксация «отметки» прочности):**
  - В `SledWorker._run_cycle_locked` при `config.auto_sled_buy_sled == True`:
    1. **Синхронизация «отметки» при входе в цикл:** сверить фактическое `sled.durability` и `sled.maxDurability` из `GET /api/sani/state` с `config.sled_tracked_durability` и обновить «отметку» в БД.
    2. **Обязательная проверка ПЕРЕД КАЖДЫМ заездом (до `POST /api/sani/race/start`):**
       - определить, сломаны ли/отсутствуют ли нормальные санки: `current_durability <= 0` ИЛИ `max_durability <= 0` ИЛИ `tracked_durability <= 0`;
       - если санки сломаны/отсутствуют:
         - вызвать `select_best_affordable_sled(sani_config, level, details)`;
         - если найдены доступные санки по шестеренкам -> немедленно вызвать `SledAPI.buy_sled(best_sled.id)`, зафиксировать новую «отметку» (`sled_tracked_id = best_sled.id`, `sled_tracked_durability = new_durability`) в `BotConfig`, записать `ActionLog(action_type="sled_buy")`, обновить `details` и `sled` в `StateHub` и только после этого переходить к `race/start`;
         - если запрос покупки вернул ошибку -> **немедленно прервать цикл заездов** (Fail-Closed: 0 холостых катаний при сбое покупки!);
         - если шестеренок не хватает даже на самые дешевые открытые санки (например `< 400`) -> зафиксировать в состоянии/логе причину (`insufficient_details_for_sled`) и не допускать холостых заездов, если цель - копить, либо проверить: если у игрока нет купленных санок и шестеренок меньше минимума (`< min_cost`), он не сможет накопить шестеренки без заездов, поэтому:
           - если `details >= min_unlocked_sled_cost`: покупка **обязательна** до старта заезда (0 холостых катаний);
           - если `details < min_unlocked_sled_cost`: выполнить 1 заезд для фарма шестеренок и сразу после получения награды снова проверить `details >= min_unlocked_sled_cost` перед следующим заездом (как только шестеренок стало достаточно - мгновенная покупка до следующего старта!).
    3. **Обновление «отметки» ПОСЛЕ КАЖДОГО заезда (из ответа `POST /api/sani/race/result`):**
       - извлечь новое `sled.durability` / `sled.maxDurability` и `details` из ответа `race/result` (если `outcome == "destroy"` или `durability <= 0`, немедленно обнулить «отметку» `sled_tracked_durability = 0`);
       - сохранить обновленную «отметку» в `BotConfig` и опубликовать обновленные `sled`, `details`, `tokens: {pacan, blatnoy, avtoritet, ponty}` и `breath` в `StateHub`;
       - если прочность закончилась (`<= 0`) и в цикле еще остались заезды (`breath >= 10`) -> на следующей итерации до `race/start` (или сразу же после поломки) бот гарантированно купит новые самые дорогие доступные санки и обновит «отметку».
- **API и конфиг (`web/routers/sled.py`, `web/routers/system.py`):**
  - Добавить поддержку `auto_sled_buy_sled` в `PATCH /api/v1/sled/config`, `PATCH /api/v1/config` и выдачу `GET /api/v1/sled/state` (вместе с `sled_tracked_durability`, `sled_tracked_id`, раздельными `tokens`, а также справочником доступных санок для отображения в UI).

### 1.4. Синхронный бамп версий ассетов
- Синхронно обновить:
  - `ASSET_VERSION = "20261205_01"` в `web/static/app.js`, `web/static/index.html` и `core/version.py`;
  - `ASSET_CACHE_NAME = "prisonbot-assets-v78"` в `web/static/sw.js`.
- Обновить тесты версий ассетов, не трогая `version.json`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые и добавляемые файлы
- `client/api/sled.py` - добавление `buy_sled(sled_id)` и `select_best_affordable_sled(...)`, уточнение парсинга прочности/каталога санок и `tokens: {pacan, blatnoy, avtoritet, ponty}`.
- `core/models.py`, `core/db/migrations.py`, `core/db/engine.py` - per-account поля `auto_sled_buy_sled`, `sled_tracked_id`, `sled_tracked_durability` в `BotConfig` и идемпотентная миграция для PostgreSQL 18.
- `workers/sled_worker.py` - автопокупка самых дорогих доступных санок за шестеренки до заезда и после поломки, ведение и обновление «отметки» прочности, защита от холостых катаний, запись `ActionLog(action_type="sled_buy")`.
- `web/routers/sled.py`, `web/routers/system.py`, `core/admin_telemetry.py` - поддержка `auto_sled_buy_sled`, выдача `tracked_durability` и раздельных жетонов `П / Б / А / Понт`, учет `sled_buy` в телеметрии.
- `web/static/assets/icons/sled_*.webp` - оригинальные вырезанные из игры иконки (дыхалка, шестеренки, 4 стата, 4 жетона, иконка раздела).
- `web/static/index.html`, `web/static/js/sled.js`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`, `web/static/theme_winter.css` - стандартные системные тумблеры для «Автослив дыхалки» и «Покупка санок», блок раздельных жетонов `П / Б / А / Понт` (без общего итога), привязка оригинальных игровых иконок.
- `web/static/app.js`, `web/static/sw.js`, `core/version.py` - синхронный бамп до `ASSET_VERSION = "20261205_01"` и `prisonbot-assets-v78`.
- `tests/test_sled.py` + тесты версий ассетов и `tests/test_ui_theme.py`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: minor -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Цикл автопокупки санок и «отметки» прочности в `SledWorker`
```text
Перед каждым заездом (account_id = N, breath >= 10):
  ├── Если auto_sled_buy_sled == True И (sled.durability <= 0 ИЛИ sled.max_durability <= 0 ИЛИ tracked_durability <= 0):
  │     ├── best = select_best_affordable_sled(config, level, details)  # строго валюта details (шестеренки)
  │     ├── Если best найден:
  │     │     ├── SledAPI.buy_sled(best.id)
  │     │     ├── При ошибке покупки -> СТОП цикла (Fail-Closed, 0 холостых катаний)
  │     │     ├── Обновить «отметку» в BotConfig: sled_tracked_id = best.id, sled_tracked_durability = new_durability
  │     │     ├── Записать ActionLog(account_id=N, action_type="sled_buy")
  │     │     └── Обновить StateHub[N]["sled"] (details, sled, stats)
  │     └── Если best is None (details < min_unlocked_cost):
  │           └── Продолжить заезд для фарма шестеренок, после заезда сразу перепроверить покупку
  ├── Выполнить заезд: race/start -> race/boost(push_power) -> race/result
  ├── Обновить «отметку» прочности из race/result (если outcome == "destroy" или durability <= 0 -> 0)
  └── Обновить StateHub[N]["sled"]: breath + timer, details, tokens {pacan, blatnoy, avtoritet, ponty}, sled.durability
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: minor -->
Обновлен раздел события «Санки»: добавлена автоматическая покупка лучших доступных санок за шестеренки после поломки, отображение жетонов по категориям (П, Б, А, Понт), системные тумблеры и оригинальные игровые иконки.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые и обновленные тесты в `tests/test_sled.py`:**
   - **Выбор санок `select_best_affordable_sled`:**
     - при `level=2, details=900` выбирает санки за `800` (не за `400` и не за `2000`, который закрыт до 10 ур.);
     - при `level=14, details=2500` выбирает санки за `2000` (самые дорогие доступные);
     - при `level=14, details=350` возвращает `None`;
     - санки с платной валютой (рубли/мыло/сахар) всегда игнорируются.
   - **Цикл `SledWorker` без «холостых катаний» и с «отметкой» прочности:**
     - при `auto_sled_buy_sled=True`, `durability=0`, `details=2100`, `breath=20`: перед 1-м заездом покупает санки за `2000`, ставит «отметку» `sled_tracked_durability=100`, затем едет 1-й заезд; если в 1-м заезде санки ломаются (`outcome="destroy"`, `durability=0`), а `details` хватает на `800` -> обнуляет «отметку», покупает санки за `800`, обновляет «отметку» `sled_tracked_durability=60` и только потом едет 2-й заезд (0 холостых катаний!);
     - при ошибке `buy_sled` цикл прерывается без вызова `race/start`;
     - при `auto_sled_buy_sled=False` метод `buy_sled` не вызывается (`0` вызовов).
   - **Многопользовательская изоляция:** аккаунт `#1` (`auto_sled_buy_sled=True`) и аккаунт `#2` (`auto_sled_buy_sled=False`) полностью изолированы в БД (`BotConfig`), «отметках» прочности, `SledWorker` и HTTP API `/api/v1/sled/*`.
   - **Фронтенд и Node.js VM smoke-тест:**
     - в `web/static/index.html` для `auto_sled_enabled` и `auto_sled_buy_sled` используются стандартные системные тумблеры;
     - в `web/static/js/sled.js` отображаются раздельные жетоны `П`, `Б`, `А`, `Понт` (без общего счетчика) и переключение `auto_sled_buy_sled` работает через `apiFetch("/sled/config", ...)` без `ReferenceError`.
   - **Оригинальные иконки и `test_ui_theme.py`:** все новые `.webp` иконки события «Санки» существуют, валидны (читаются Pillow), имеют ненулевой размер, а в клиентском UI по-прежнему `0` Emoji и `0` пустых кнопок.
2. **Проверка JS и полный регрессионный прогон на PostgreSQL 18.7:**
   - `node --check` для `web/static/app.js`, всех `web/static/js/*.js`, `web/static/sw.js` и `web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Реверс-инжиниринг покупки санок и извлечение оригинальных иконок через Chrome DevTools MCP (`127.0.0.1:9222`)**:
  - Снять из открытой игры точный контракт покупки санок (`/api/sani/shop/sled` и структура каталога санок в `/api/sani/config`), а также механику поломки/прочности.
  - Извлечь из текстурных атласов / CDN игры оригинальные иконки события (дыхалка, шестеренки, 4 стата, 4 жетона, иконка раздела) и сохранить в `web/static/assets/icons/` в формате `.webp`.
- [ ] **Шаг 2. Бэкенд: БД, `SledAPI`, `SledWorker` и роуты (Multi-User)**:
  - Добавить `auto_sled_buy_sled`, `sled_tracked_id`, `sled_tracked_durability` в `core/models.py` и идемпотентную миграцию в `core/db/migrations.py` + `core/db/engine.py`.
  - Реализовать `buy_sled` и `select_best_affordable_sled` в `client/api/sled.py`.
  - Доработать `workers/sled_worker.py` (автопокупка самых дорогих доступных санок за шестеренки при поломке, фиксация и обновление «отметки» прочности, исключение холостых катаний, Fail-Closed при ошибке покупки) и `web/routers/sled.py` / `web/routers/system.py`.
- [ ] **Шаг 3. Фронтенд UI (обе темы) и синхронный бамп ассетов**:
  - Перевести «Автослив дыхалки» на системный тумблер и добавить подфункцию «Покупка санок» таким же тумблером.
  - Заменить общий счетчик жетонов на 4 раздельных показателя **П / Б / А / Понт** с автообновлением после каждого заезда.
  - Подключить оригинальные игровые `.webp` иконки ко всем показателям (без Emoji).
  - Синхронно обновить `ASSET_VERSION = "20261205_01"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v78` (`sw.js`), обновить тесты версий и `RELEASE_NOTES.md` (`<!-- bump: minor -->`), не трогая `version.json`.
- [ ] **Шаг 4. Тесты и финальная верификация**:
  - Обновить `tests/test_sled.py` (выбор санок, цикл с поломкой и обновлением «отметки», Fail-Closed, многопользовательская изоляция, Node.js VM-тест UI) и прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете указать: 1) снятый через MCP DevTools контракт покупки санок и список санок из `/api/sani/config`, 2) список извлеченных оригинальных иконок из игры, 3) подтверждение работы «отметки» прочности и отсутствия холостых катаний, 4) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_sled.py tests/test_ui_theme.py tests/test_asset_cache.py tests/test_phase2d_frontend_modules.py tests/test_web_endpoints.py tests/test_web_hardening.py
python -m pytest -q tests/
git status --short
```