# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УМНАЯ СИСТЕМА АВТОМАТИЧЕСКОГО ВЕРСИОНИРОВАНИЯ (SEMVER + GIT/DEPLOY), ПОЛНАЯ ПОДДЕРЖКА РЕЖИМА БОССОВ «В ОДНОГО» (`odin`) И ТОЧНЫЙ ПОРЕЖИМНЫЙ РАЗБОР НАГРАД/СЕТОК КОМПЛЕКТОВ ДЛЯ ВСЕХ 58 БОССОВ + ДЕПЛОЙ НА VPS

Ты выступаешь в роли Senior Principal Full-Stack, DevOps & Reverse-Engineering инженера (Python / AsyncIO / FastAPI / SQLite / Vanilla JS / CSS / Git / GitHub Actions / Chrome DevTools MCP / Linux systemd). Проект `PrisonBot` уже имеет рабочие независимые real-time воркеры, доменный `StateHub`, CI/CD пайплайн (`.github/workflows/deploy.yml`), локальные каталоги (`storage/bosses_catalog.json`, `storage/tattoo_clothing_cache.json`) и иконку `web/static/assets/icons/icon_Solo.png`[cite: 61, 62]. Твоя задача - реализовать 3 ключевых улучшения, опираясь **исключительно на реальные данные из живого игрового клиента «Тюряги»** (открыт в Telegram WebApp с `--remote-debugging-port=9222`, подключайся через MCP Chrome DevTools), `parsed_js/bundle.js` и референсного слепка `reference_archive/pro_prison_bot/` (ничего не придумывать от себя!):
1) **Умная динамическая система маркировки версий (SemVer + Git/CI/Deploy)**: заменить зашитый текст `Автономный клиент v3.0` в шапке бокового меню на живой, автоматически обновляемый блок версии (`vMAJOR.MINOR.PATCH` + метаданные сборки и история изменений), который сам повышает крупную, среднюю или мелкую цифру в зависимости от масштаба изменений при коммите/деплое;
2) **Полноценный режим боя «В одного» (`odin`) для всех поддерживающих его боссов**: добавить режим в UI (карточки боссов, меню выбора, активный бой, очередь автофарма), в Web API и в `BossWorker` (учет соло-механики - урон от друзей и собригадников не приходит, босс убивается в соло), со всеми точными наградами, иконкой `icon_Solo.png` и условиями допуска;
3) **Точный порежимный разбор наград и разбивка комплектов/наколок/шмота/хат для всех 58 боссов**: устранить баг, при котором на боссе (например, у **Шайбы** с комплектом «Совет») в `Пацанском` и `Блатном` режимах отображается общее число вещей всего комплекта (`3` вещи в обоих режимах), тогда как в реальной игре комплект разбит по режимам (`Пацанский`: `0/1`, `Блатной`: `0/1` + `Хата Шанс`, `Авторитетный`: `0/34` наколок + `Хата Шанс`, `В одного`: `0/1` шмот + `0/1` доп. предмет)[cite: 60].

При выполнении задачи **строго запрещено ломать** существующие воркеры, fail-closed предохранители траты рублей/мыла (Катала, Покер, Фартовый, Колесо, Зарубы), точечный Ночной режим, `ServerHealthMonitor`, доменную синхронизацию `StateHub` или Примерочную. Все изменения покрыть автотестами (включая `node` runtime-тесты JS), обновить cache-busting и **обязательно задеплоить и верифицировать на VPS (`178.17.60.16`, `prisonbot.service`)** без какого-либо влияния на соседние Docker-контейнеры (`autoclip_service`, `crayfish_omni_hub`).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Умная система автоматического версионирования (`vMAJOR.MINOR.PATCH`)**:
   - Убрать захардкоженную строку `Автономный клиент v3.0` из бокового меню (`web/static/index.html`).
   - Спроектировать и внедрить надежную систему семантического версионирования (SemVer), стартующую от текущей базы `3.0.0` (после внедрения этого апдейта версия должна стать `v3.1.0`):
     - **MAJOR (`X.0.0`)** - крупные архитектурные переходы, смена поколения клиента или несовместимые изменения (`breaking` / `major` / `feat!:`);
     - **MINOR (`X.Y.0`)** - новые модули, игровые режимы, воркеры, разделы интерфейса, новые эндпоинты (`feat:` / `minor` / добавление новых модулей в `workers/` или `client/api/`);
     - **PATCH (`X.Y.Z`)** - багфиксы, правки парсеров, мелкие UI-доработки, рефакторинг, оптимизация (`fix:`, `perf:`, `style:`, `refactor:`, `chore:`, `patch`).
   - **Динамическое обновление при каждом деплое/коммите**:
     - единый машиночитаемый файл состояния версии `version.json` в корне проекта (хранит `version`, `major`, `minor`, `patch`, `commit_sha`, `commit_subject`, `deployed_at`, `build_number`, `history` последних 15 релизов с типом изменения и кратким описанием);
     - скрипт `scripts/bump_version.py`, умеющий:
       1) автоматически определять уровень bump (`major` / `minor` / `patch`) по истории Git-коммитов с момента последнего релиза (Conventional Commits + эвристика по измененным файлам/диффу, если префикс не указан), либо принимать явный флаг `--bump major|minor|patch --note "..."`;
       2) синхронно обновлять `version.json`, записывать актуальный `commit_sha` и UTC-время сборки;
       3) безопасно работать в CI/CD (`.github/workflows/deploy.yml`) и при локальном деплое на VPS (если есть новые коммиты с момента `last_commit_sha` - автоматически инкрементировать нужный разряд, обновлять метаданные и публиковать на VPS).
   - **Динамический UI-блок версии**:
     - в шапке бокового меню (`web/static/index.html`) заменить статическую надпись на аккуратный динамический бейдж-плашку (например: `Автономный клиент · v3.1.0` + индикатор сборки `#sha`), который подгружается из `GET /api/v1/version` (и из `GET /api/v1/state`);
     - при клике на блок версии открывается компактная модалка/поповер **«О версии и обновлениях»**: текущая версия SemVer, хеш коммита, дата/время последнего деплоя, краткая памятка по схеме `MAJOR.MINOR.PATCH` и лента последних обновлений (Changelog) из `version.json`.

2. **Полная поддержка режима «В одного» (`odin`) для всех боссов**:
   - Через MCP Chrome DevTools (`--remote-debugging-port=9222`), `parsed_js/bundle.js` и `reference_archive/pro_prison_bot/` проверить точный серверный контракт режима `odin` для **всех 58 боссов**:
     - какие именно боссы поддерживают режим `odin` (подтвердить полный список по живому API / `bundle.js`, не угадывать);
     - точный множитель HP (проверить `baseHp * 1` vs индивидуальные значения из живого API), стоимость ключей, лимиты, требования разблокировки именно для режима `odin`;
     - точный формат запроса старта боя (`POST /api/boss/start-attack` с `"mode": "odin"` или иным подтвержденным ключом/полем из живого клиента `9222`) и формат возвращаемого поля режима в `GET /api/boss/check-session` / `GET /api/boss/bootstrap`.
   - **Отображение в UI (без emoji, с оригинальной иконкой `web/static/assets/icons/icon_Solo.png`)**:
     - добавить кнопку/вкладку режима **«В одного»** рядом с `Пацанский`, `Блатной`, `Авторитетный` (и `Воровской`, если поддерживается) во всех местах выбора режима босса: карточки боссов, модалка меню боссов, настройка очереди автофарма, ручной призыв;
     - при выборе режима «В одного» пересчитывать HP и показывать **строго награды за режим «В одного»** (валюты, части комплектов, наколки, шмот, хаты) и явную пометку: `Соло-бой: урон от друзей и бригады не засчитывается`;
     - в карточке активного боя, если активен режим `odin`, отображать иконку `icon_Solo.png`, бейдж `В одного (Соло)` и не вводить пользователя в заблуждение блоком ожидания урона от друзей.
   - **Логика `BossWorker` для режима `odin`**:
     - поддержать `odin` в очереди автопризыва (`boss_queue`, `target_boss_mode`) и в `evaluate_bosses_availability`;
     - при активном бое в режиме `odin` корректно бить босса в соло (рукопашными ударами и настроенным оружием), не тратить лишние запросы на сбор/ожидание урона друзей и корректно забирать награду (`claim`) с детальным уведомлением, указывающим режим `В одного`.

3. **Исправление порежимных наград и разбивки комплектов/сетов/шмота/наколок для всех 58 боссов**:
   - Решить проблему, зафиксированную на примере **Шайбы**[cite: 60]:
     - в живой игре у Шайбы комплект разбит по режимам:
       - **Пацанский**: `(0/1)` вещь комплекта (именно та 1 конкретная вещь, которая падает в Пацанском, а НЕ все `3` вещи комплекта);
       - **Блатной**: `(0/1)` вещь комплекта (именно та 1 конкретная вещь, которая падает в Блатном) + `Хата (Шанс)`;
       - **Авторитетный**: `(0/34)` наколок + `Хата (Шанс)`;
       - **В одного**: `(0/1)` вещь комплекта (3-я вещь комплекта, которая падает ТОЛЬКО в режиме «В одного») + `(0/1)` доп. предмет/наколка[cite: 60].
   - **Универсальное решение для ВСЕХ 58 боссов** (строго по реальным данным из `9222` + `bundle.js` + `reference_archive/pro_prison_bot`):
     - выяснить точную структуру хранения дропа по режимам на сервере игры (эндпоинты `/api/boss/...`, таблицы дропа в `bundle.js` или справочники в `reference_archive/pro_prison_bot/`);
     - для **каждого** босса и **каждого** его режима (`pacansky`, `blotnoy`, `avtoritetny`, `vorovskoy`, `odin`) привязать **конкретные ID предметов/вещей комплекта/наколок/хат**, которые реально выпадают именно в этом режиме;
     - считать прогресс сбора **строго в рамках выбранного режима** (`modeOwnedCount / modeTotalCount`): например, у Шайбы `Пацанский -> (0/1)`, `Блатной -> (0/1)`, `В одного -> (0/1)`, а при наведении/раскрытии показывать название конкретной вещи этого режима, статус «Получено / Не получено» и (как справочную подпись) общий прогресс всего комплекта (`Всего в комплекте «Совет»: X/3`);
     - корректно разделять `Хата (Шанс)` по режимам (показывать хату только в тех режимах, где она действительно падает в игре, с пометкой `Шанс` / `Получена`);
     - корректно отображать базовую награду валютами (ключ, авторитет, папиросы, шмот) для каждого режима без дублей и перепутанных цифр.

---

## 2. КОНФИГУРАЦИЯ

### Источники истины и инструменты реверс-инжиниринга
- **Живое приложение «Тюряга» (Telegram WebApp)**: запущено с `--remote-debugging-port=9222` - подключайся через MCP Chrome DevTools для перехвата живых read-only ответов по боссам (включая Шайбу и все категории: Беспредельщики, Надзиратели, Рецидивисты), проверки порежимного дропа, контракта режима `odin` и оригинальных иконок режимов. **Строго read-only: не трать ключи, рубли, мыло или оружие!**
- **Дампы клиента игры и каталоги**: `parsed_js/bundle.js`, `parsed_js/cdn.js`, `storage/bosses_catalog.json`, `storage/tattoo_clothing_cache.json`, `docs/boss_and_render_contracts.md`[cite: 61, 62].
- **Референс-бот**: `reference_archive/pro_prison_bot/` (`API_CONTRACTS.md`, `screenshots/04_bosses.png`, `ui_dom/04_bosses.json`, `parsed_js/`, `api_snapshots/`)[cite: 61, 62].
- **CI/CD и VPS**: `.github/workflows/deploy.yml`, `tests/test_ci_workflow.py`, VPS `178.17.60.16` (`/opt/prisonbot`, `prisonbot.service`, `127.0.0.1:8085`, `https://zvezdoed.space/prison/`)[cite: 61, 62].
- **Соседние Docker-контейнеры (НЕ ТРОГАТЬ)**: `autoclip_service` (`8080`) и `crayfish_omni_hub` (`8081`).
- **Секреты (НЕ КОММИТИТЬ И НЕ УТЕКАТЬ)**: не трогать и не включать в git/деплой `.env`, `.env_server`, `new_admin_token.txt`[cite: 61].

### Файлы проекта под создание и доработку
- Новые файлы версионирования: `version.json`, `core/version.py`, `scripts/bump_version.py`, `tests/test_versioning.py`.
- CI/CD: `.github/workflows/deploy.yml`, `tests/test_ci_workflow.py`.
- Боссы, каталоги и воркеры: `client/api/boss.py`, `core/catalog_cache.py`, `core/drop_parser.py`, `storage/bosses_catalog.json`, `workers/boss_worker.py`, `core/state_hub.py`.
- Веб API и интерфейс: `web/routes.py`, `web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/sw.js`.
- Тесты: `tests/test_versioning.py`, `tests/test_boss_worker.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py`, `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`, `tests/test_ci_workflow.py`[cite: 61, 62].

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Живой реверс-инжиниринг режима `odin` и порежимного дропа всех 58 боссов (Шаг 1)
- Подключиться к Telegram WebApp через MCP Chrome DevTools (`--remote-debugging-port=9222`) и параллельно проанализировать `parsed_js/bundle.js` + `reference_archive/pro_prison_bot/parsed_js/`:
  1. Найти точный эндпоинт/модуль игры, который отдает структуру режимов боя для боссов (в частности, открыть в WebApp карточку **Шайбы** и еще 3-5 боссов из разных категорий - Беспредельщики, Надзиратели, Рецидивисты - в read-only режиме, без нажатия «Атаковать», и перехватить сетевой ответ / состояние стора в `window`).
  2. Зафиксировать для всех 58 боссов:
     - точный перечень доступных режимов (`battleModes`: `pacansky`, `blotnoy`, `avtoritetny`, `vorovskoy`, `odin`);
     - точный контракт запуска режима «В одного» (`mode: "odin"` или иной параметр из `bundle.js`), множитель HP, требования ключей и лимиты;
     - точную структуру привязки наград к каждому режиму: какие конкретно `clothingIds` (вещи комплектов), `tattooIds` (наколки), `cameraId` (хаты, + флаг шанса) и валюты привязаны к каждому из режимов (`pacansky`, `blotnoy`, `avtoritetny`, `vorovskoy`, `odin`).
  3. Проверить оригинальные иконки режимов боя (короны `Пацанский`/`Блатной`/`Авторитетный` и череп `В одного` - `web/static/assets/icons/icon_Solo.png` уже есть в репозитории[cite: 62], при необходимости докачать оригинальные иконки корон/наград комплекта/тату/хаты в `web/static/assets/icons/` и не использовать Unicode-emoji).
  4. Обновить `docs/boss_and_render_contracts.md` подтвержденными фактами по порежимному дропу и режиму `odin`.

### 3.2. Умная система версионирования (`version.json`, `core/version.py`, `scripts/bump_version.py`, `.github/workflows/deploy.yml`)
- **Схема `version.json` (Single Source of Truth в корне репозитория)**:
  ```json
  {
    "version": "3.1.0",
    "major": 3,
    "minor": 1,
    "patch": 0,
    "build_number": 1,
    "git_sha": "abcdef1",
    "git_branch": "main",
    "deployed_at": "2026-11-29T00:00:00Z",
    "last_bump_type": "minor",
    "summary": "Умное версионирование, режим боссов «В одного» (odin) и точный порежимный дроп комплектов",
    "history": [
      {
        "version": "3.1.0",
        "type": "minor",
        "git_sha": "abcdef1",
        "date": "2026-11-29T00:00:00Z",
        "summary": "Умное версионирование, режим боссов «В одного» (odin) и точный порежимный дроп комплектов"
      }
    ]
  }
  ```
- **Классификатор масштаба изменений (`core/version.py` + `scripts/bump_version.py`)**:
  - Чистая тестируемая функция `classify_bump_level(commit_messages: list[str], changed_files: list[str]) -> str`:
    1. **`major`**: в заголовке или теле коммита есть `BREAKING CHANGE`, `!:`, `[major]`, `major:`.
    2. **`minor`**: есть префикс `feat:` / `feature:` / `[minor]` ИЛИ среди измененных файлов добавлены новые функциональные модули (`workers/*.py`, `client/api/*.py`, новые вкладки/крупные фичи при отсутствии явного `fix:`/`chore:`).
    3. **`patch`**: `fix:`, `perf:`, `refactor:`, `style:`, `docs:`, `test:`, `chore:`, `[patch]` или любые точечные правки существующих файлов.
    4. Если коммитов с момента `version.json["git_sha"]` нет (повторный редеплой того же коммита) - версию `X.Y.Z` **не накручивать впустую**, а обновлять только `deployed_at` (идемпотентность!).
  - Функция `compute_next_version(current: dict, bump_level: str) -> tuple[int, int, int]`:
    - `major` -> `(major + 1, 0, 0)`
    - `minor` -> `(major, minor + 1, 0)`
    - `patch` -> `(major, minor, patch + 1)`
    - `none` -> `(major, minor, patch)`
  - CLI `scripts/bump_version.py`:
    - режим `--auto`: читает `git log <last_sha>..HEAD`, классифицирует масштаб, обновляет `version.json` (сохраняя до 20 последних записей в `history`), опционально с `--sync-assets` синхронизирует `ASSET_VERSION` в `index.html`/`app.js` и версию кэша в `sw.js`;
    - режим `--bump major|minor|patch --summary "..."`: ручной/агентский bump с человекочитаемым описанием для истории версий;
    - режим `--stamp-deploy`: проставляет актуальный `git_sha` и `deployed_at` на сервере при деплое без поломки SemVer.
- **Интеграция с `.github/workflows/deploy.yml` и Web API**:
  - В `.github/workflows/deploy.yml` добавить шаг актуализации метаданных деплоя (`python scripts/bump_version.py --auto --no-commit-bump` или обновление `deployed_at`/`git_sha` в артефакте деплоя на VPS, не ломая существующие шаги тестов и деплоя и не вызывая бесконечных циклов триггера workflow).
  - В `core/version.py` реализовать `get_version_info() -> dict` с кэшированием по `mtime` файла `version.json` (fallback на `3.0.0`, если файл временно отсутствует - fail-safe).
  - В `web/routes.py`:
    - добавить эндпоинт `GET /api/v1/version` (с `Cache-Control: no-store`);
    - добавить поле `app_version` (объект `{version, git_sha, deployed_at, last_bump_type, summary}`) в `GET /api/v1/state`.

### 3.3. Полноценный режим «В одного» (`odin`) и точный порежимный дроп (`client/api/boss.py`, `core/catalog_cache.py`, `workers/boss_worker.py`, `web/routes.py`)
- **Точная структура каталога боссов (`storage/bosses_catalog.json` + `client/api/boss.py`)**:
  - Для каждого босса (1..58) и каждого его доступного режима (`pacansky`, `blotnoy`, `avtoritetny`, `vorovskoy`, `odin`) формировать/хранить точную структуру `modeRewards[mode]` (или `lootByMode[mode]`):
    ```json
    {
      "hp": 500000,
      "isSolo": true,
      "currencies": [
        {"currency": "keys", "label": "Ключ", "amount": 1},
        {"currency": "authority", "label": "Авторитет", "amount": 200},
        {"currency": "cigarettes", "label": "Папиросы", "amount": 5000}
      ],
      "items": [
        {
          "kind": "clothing_set_part",
          "setId": 12,
          "setName": "Комплект «Совет»",
          "modeItemIds": [103],
          "modeOwnedCount": 0,
          "modeTotalCount": 1,
          "setOwnedCount": 0,
          "setTotalCount": 3,
          "itemsDetail": [{"id": 103, "name": "...", "owned": false, "previewUrl": "..."}]
        },
        {
          "kind": "tattoo_pool",
          "modeItemIds": [501],
          "modeOwnedCount": 0,
          "modeTotalCount": 1,
          "itemsDetail": [{"id": 501, "name": "...", "owned": false, "previewUrl": "..."}]
        }
      ],
      "camera": {
        "id": 5,
        "name": "Хата «Шайба»",
        "isChance": true,
        "owned": false
      }
    }
    ```
  - **Ключевое правило расчета прогресса комплекта/наколок**:
    - в каждом режиме `modeOwnedCount` и `modeTotalCount` вычисляются **СТРОГО по пересечению инвентаря игрока (`ownedClothingIds` / `ownedTattooIds`) с `modeItemIds` именно этого режима**!
    - таким образом, у **Шайбы**:
      - `pacansky` покажет `0/1` (1-я вещь комплекта «Совет»);
      - `blotnoy` покажет `0/1` (2-я вещь комплекта «Совет») + `Хата (Шанс)`;
      - `avtoritetny` покажет `0/34` наколок + `Хата (Шанс)`;
      - `odin` покажет `0/1` (3-я вещь комплекта «Совет», эксклюзив режима «В одного») + `0/1` доп. наколка/вещь[cite: 60].
    - Если игрок уже выбил 1-ю вещь в Пацанском, то в Пацанском станет `1/1` (зелёная галочка «Собрано в этом режиме»), а в Блатном и «В одного» честно останется `0/1`!
    - Обеспечить обратную совместимость полей (`ownedCount`, `totalCount` в старых контрактах тестов/UI должны отражать точные `modeOwnedCount` / `modeTotalCount`, а `setOwnedCount` / `setTotalCount` передаваться дополнительными полями для подсказки).
- **Поддержка режима `odin` в `BossWorker` и `web/routes.py`**:
  - В `client/api/boss.py` (`evaluate_bosses_availability`, `start_attack`, маппинг режимов `BOSS_MODE_LABELS`):
    - валидировать `"odin"` как полноправный режим боя наряду с `"pacansky"`, `"blotnoy"`, `"avtoritetny"`, `"vorovskoy"`;
    - в `evaluate_bosses_availability` рассчитывать `modesAccess["odin"]` (с учетом реальных ограничений из `bundle.js`/`9222`: доступность босса, наличие режима у данного босса, ключи, лимит в день).
  - В `workers/boss_worker.py`:
    - разрешить автопризыв и автобой для боссов из очереди, которым задан режим `"odin"`;
    - в цикле активного боя проверять `is_solo_mode = (active_mode == "odin")`:
      - при `is_solo_mode == True` **не** запрашивать и не ждать урон друзей (в соло-режиме он не приходит), сразу выполнять доступные рукопашные удары и настроенную стратегию оружия;
      - в уведомлениях о призыве и победе указывать режим `В одного (Соло)`.
  - В `web/routes.py`:
    - разрешить `"odin"` в ручном призыве `POST /api/v1/actions/boss/start` (или актуальный роут старта боя) и в сохранении конфигурации очереди боссов (`PATCH /api/v1/config`);
    - в `GET /api/v1/catalogs` и `GET /api/v1/live/boss` отдавать `odin` в списке режимов босса, `modeRewards` с точными порежимными счетчиками и флаг `isSolo` для активного боя.

### 3.4. Обновление UI и Cache-Busting (`web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/sw.js`)
- **Динамический блок версии в шапке бокового меню**:
  - Заменить хардкод `Автономный клиент v3.0` на `<button id="app-version-badge" class="sidebar-version-pill" ...>` с динамической подстановкой `Автономный клиент · v<X.Y.Z>` (и мини-меткой коммита в тултипе).
  - Реализовать модалку/карточку истории версий `#version-changelog-modal` (открывается кликом по `#app-version-badge`): текущая версия, тип последнего обновления (`MAJOR` / `MINOR` / `PATCH`), хеш коммита, дата деплоя и список последних релизов.
- **Режим «В одного» и точные порежимные награды в разделе «Боссы»**:
  - На карточке каждого босса (в списке боссов, меню выбора и очереди автофарма), у которого в `battleModes` присутствует `odin`, рендерить кнопку режима **`В одного`** с оригинальной иконкой `/static/assets/icons/icon_Solo.png` (без emoji).
  - При клике на любую кнопку режима (`Пацанский`, `Блатной`, `Авторитетный`, `В одного`) мгновенно обновлять:
    - HP босса;
    - плашку валютных наград;
    - список предметов/комплектов/наколок/хат **строго для выбранного режима** с точным счетчиком `(modeOwnedCount/modeTotalCount)` (например, `(0/1)` для вещи комплекта, `(0/34)` для наколок, `Шанс` для хаты) и всплывающей/раскрываемой детализацией конкретных вещей режима + общим прогрессом комплекта (`Всего в комплекте: X/Y`);
    - в режиме `В одного` показывать компактную подсказку `Соло: без урона друзей и бригады`.
  - В карточке активного боя, если идет бой в режиме `odin`, показывать иконку `icon_Solo.png`, бейдж `В одного` и скрывать/деактивировать бессмысленный для соло блок сбора урона друзей.
- **Синхронное обновление версий статики**:
  - Поднять `ASSET_VERSION` в `web/static/index.html` и `web/static/app.js` на следующую версию выше текущей и синхронно поднять имя кэша в `web/static/sw.js` (и обновить соответствующие тесты версий).

### 3.5. Уборка и обязательный деплой на VPS
- Удалить любые временные скрипты агента в корне локального репозитория (`diag_*.py`, `deploy_*.py`, `verify_*.py`, `fix_*.py` - не трогая `vps.py`, `vps_audit.md` и не трогая `.env_server`).
- Выполнить bump версии через `python scripts/bump_version.py --bump minor --summary "..."` (фиксируя `v3.1.0` с актуальным `git_sha` и `deployed_at`).
- Загрузить все новые и измененные файлы (включая `version.json`, `core/version.py`, `scripts/bump_version.py`, обновленный `storage/bosses_catalog.json`, `client/api/boss.py`, `workers/boss_worker.py`, `web/routes.py`, статику) на VPS (`178.17.60.16`, `/opt/prisonbot`) и перезапустить `systemctl restart prisonbot.service`.
- Выполнить живую read-only верификацию на VPS (**строго без траты ключей, рублей, мыла и оружия!**):
  1. `systemctl is-active prisonbot.service` -> `active`, `127.0.0.1:8085` и `https://zvezdoed.space/prison/` -> HTTP `200`.
  2. `GET /api/v1/version` и `GET /api/v1/state` -> возвращают динамическую версию `3.1.0`, `git_sha`, `deployed_at`, непустую `history`.
  3. **Главный живой чек по боссам**: `GET /api/v1/catalogs` на живом VPS для **Шайбы** (`id=5`) и еще 2-3 боссов:
     - присутствует режим `odin` (`В одного`) с корректным HP, доступом и наградами;
     - у Шайбы комплект «Совет» **разделен по режимам**: `pacansky` -> `modeTotalCount == 1` (1-я вещь), `blotnoy` -> `modeTotalCount == 1` (2-я вещь) + `Хата (Шанс)`, `avtoritetny` -> `34` наколки + `Хата (Шанс)`, `odin` -> `modeTotalCount == 1` (3-я вещь комплекта) + `1` доп. предмет (сверить 1-в-1 с тем, что показал живой клиент в `9222`!).
  4. Проверить `journalctl -u prisonbot.service -n 100 --no-pager` на отсутствие `Traceback`.
  5. Подтвердить неизменность `StartedAt` и статуса `running` у соседних Docker-контейнеров `autoclip_service` и `crayfish_omni_hub` (0 рестартов).

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_versioning.py` и дополнить `tests/test_boss_worker.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py`, `tests/test_ci_workflow.py`, `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`:

1. **Умное версионирование (`tests/test_versioning.py`, `tests/test_ci_workflow.py`)**:
   - Тесты `classify_bump_level`: `feat!:` / `BREAKING CHANGE` -> `major`; `feat:` / новый файл в `workers/` -> `minor`; `fix:` / `style:` / мелкая правка -> `patch`.
   - Тесты `compute_next_version`: `3.0.0` + `patch` -> `3.0.1`; `3.0.4` + `minor` -> `3.1.0`; `3.1.4` + `major` -> `4.0.0`.
   - Тест идемпотентности: повторный запуск `--auto` на том же `git_sha` не увеличивает `X.Y.Z`.
   - Тест `GET /api/v1/version` и наличия `app_version` в `GET /api/v1/state`.
   - Тест валидности обновленного `.github/workflows/deploy.yml`.
2. **Режим «В одного» (`odin`) и порежимные награды (`tests/test_boss_worker.py`, `tests/test_web_api.py`)**:
   - Тест на **Шайбе (`id=5`)**: проверка наличия режима `odin`, проверка, что `pacansky`, `blotnoy` и `odin` возвращают **разные** конкретные вещи комплекта с `modeTotalCount == 1` (а не `3` в каждом режиме!), проверка начисления `modeOwnedCount` при владении только 1-й вещью (`pacansky: 1/1`, `blotnoy: 0/1`, `odin: 0/1`, при `setOwnedCount: 1, setTotalCount: 3`).
   - Тест инварианта по **всем 58 боссам** в `storage/bosses_catalog.json`: ни у одного босса в двух разных режимах с раздельным дропом не дублируется целиком общий `totalCount` комплекта поверх порежимных ID; для каждого босса с `odin` в `battleModes` присутствуют валидные `modesAccess["odin"]` и `modeRewards["odin"]`.
   - Тест `BossWorker` с режимом `odin`: автопризыв с `mode="odin"`, пропуск шага сбора/ожидания урона друзей в соло-режиме, успешное нанесение ударов и `claim` награды с указанием режима `В одного`.
3. **Фронтенд и Zero-Regression (`tests/test_web_endpoints.py` + `node` runtime-тест)**:
   - Проверка отсутствия хардкода `Автономный клиент v3.0` в `web/static/index.html` и наличия `#app-version-badge` + `#version-changelog-modal`.
   - Runtime-тест JS через `node`:
     - рендер динамического бейджа версии и модалки Changelog из mock-ответа `/api/v1/version`;
     - переключение режимов карточки босса Шайба (`pacansky` -> `blotnoy` -> `avtoritetny` -> `odin`) корректно меняет отображаемые награды (`0/1`, `0/1 + Хата`, `0/34 + Хата`, `0/1 + 0/1`) и отображает иконку `icon_Solo.png` без emoji.
   - Полный прогон `node --check web/static/app.js`, `node --check web/static/sw.js` и всего `python -m pytest -q tests/` (ни один из существующих тестов не должен упасть!).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Baseline VPS + живой реверс-инжиниринг через `--remote-debugging-port=9222`, `bundle.js` и `reference_archive/pro_prison_bot/`**:
  - Снять baseline `StartedAt` контейнеров `autoclip_service` и `crayfish_omni_hub` на VPS.
  - Через MCP Chrome DevTools (`9222`), `parsed_js/bundle.js` и `reference_archive/pro_prison_bot/` снять **точные реальные контракты** режима `odin` («В одного») и точную порежимную карту дропа (конкретные `clothingIds`, `tattooIds`, `cameraId` + шанс, валюты) для **всех 58 боссов** (с обязательной сверкой по **Шайбе**).
  - Проверить наличие оригинальных иконок режимов (`icon_Solo.png` и иконок наград), при необходимости выгрузить недостающие оригиналы из живого клиента в `web/static/assets/icons/`.
- [ ] **Шаг 2. Реализация умной системы версионирования (`version.json`, `core/version.py`, `scripts/bump_version.py`, `.github/workflows/deploy.yml`)**:
  - Реализовать классификатор SemVer (`major` / `minor` / `patch`), идемпотентный CLI `scripts/bump_version.py`, чтение `version.json` в `core/version.py`, интеграцию в `.github/workflows/deploy.yml` и эндпоинт `GET /api/v1/version` + поле `app_version` в `GET /api/v1/state`.
- [ ] **Шаг 3. Обновление каталога боссов, порежимного расчета дропа и режима `odin` в бэкенде (`storage/bosses_catalog.json`, `client/api/boss.py`, `core/catalog_cache.py`, `workers/boss_worker.py`, `web/routes.py`)**:
  - Обновить `storage/bosses_catalog.json` и логику обогащения в `client/api/boss.py` / `web/routes.py` реальными порежимными наградами всех 58 боссов (исправив дублирование `3` вещей у Шайбы и аналогичных боссов) и полноценным режимом `odin`.
  - Поддержать режим `odin` в `BossWorker` (очередь автопризыва, соло-атака без ожидания урона друзей, уведомления с указанием режима `В одного`) и ручном старте боя в `web/routes.py`.
- [ ] **Шаг 4. Обновление фронтенда и Cache-Busting (`web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/sw.js`)**:
  - Заменить хардкод `Автономный клиент v3.0` на динамический бейдж версии `#app-version-badge` с модалкой истории обновлений `#version-changelog-modal`.
  - Добавить кнопку режима `В одного` (`icon_Solo.png`) во все экраны выбора/автофарма/активного боя боссов и переключить рендер наград карточек боссов на точные порежимные счетчики `(modeOwnedCount/modeTotalCount)` с детализацией конкретных вещей режима и общего прогресса комплекта.
  - Синхронно поднять `ASSET_VERSION` (`index.html`, `app.js`) и версию кэша SW (`sw.js`).
- [ ] **Шаг 5. Автотесты (Zero Regression), обновление документации и уборка**:
  - Создать `tests/test_versioning.py` и обновить `tests/test_boss_worker.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py`, `tests/test_ci_workflow.py`, `tests/test_asset_cache.py`, `tests/test_improvements_v2.py` (включая `node` runtime-тест JS).
  - Обновить `docs/boss_and_render_contracts.md` подтвержденными контрактами `odin` и порежимного дропа.
  - Прогнать `node --check web/static/app.js`, `node --check web/static/sw.js` и весь `python -m pytest -q tests/` (0 падений).
  - Удалить любые временные скрипты агента в корне локального репозитория (не трогая `vps.py`, `vps_audit.md` и не трогая `.env_server`).
- [ ] **Шаг 6. ОБЯЗАТЕЛЬНЫЙ ДЕПЛОЙ НА VPS И ЖИВАЯ ВЕРИФИКАЦИЯ**:
  - Выполнить bump версии `v3.1.0` через `scripts/bump_version.py`, выгрузить все измененные и новые файлы на VPS (`178.17.60.16`, `/opt/prisonbot`), перезапустить `prisonbot.service`.
  - Выполнить живую read-only проверку на VPS:
    - `systemctl is-active prisonbot.service` -> `active`, `127.0.0.1:8085` и `https://zvezdoed.space/prison/` -> HTTP `200`;
    - `GET /api/v1/version` и `GET /api/v1/state` отдают динамическую `3.1.0` с `git_sha` и историей;
    - `GET /api/v1/catalogs` на живом аккаунте подтверждает наличие режима `odin` и точное разделение комплекта «Совет» у **Шайбы** (`Пацанский: 0/1`, `Блатной: 0/1 + Хата`, `Авторитетный: 0/34 + Хата`, `В одного: 0/1 + 0/1`);
    - `journalctl -u prisonbot.service -n 100 --no-pager` без `Traceback`, `0` потраченных ключей/рублей/мыла/оружия и `0` рестартов у `autoclip_service` и `crayfish_omni_hub`.
  - В итоговом отчете обязательно указать: (а) как работает умное версионирование и какая версия задеплоена на VPS, (б) какие точные контракты `odin` и порежимного дропа извлечены из `9222`/`bundle.js` (с примером по Шайбе и статистикой по всем 58 боссам), (в) результаты всех тестов и живой проверки на VPS.
  - Очистить локальные кэши `.pytest_cache` и `__pycache__`.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_versioning.py tests/test_ci_workflow.py tests/test_boss_worker.py tests/test_web_api.py tests/test_web_endpoints.py
python -m pytest -q tests/
```