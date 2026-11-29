# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФИКС СБРОСА ВЫБРАННОЙ ЗОНЫ/МАСТЕРА, ПОЧИНКА РЕНДЕРА РУКИ В КОМПЛЕКТЕ «РАЗРУШИТЕЛЬ», АВТОСИНХРОНИЗАЦИЯ СЧЕТЧИКА КОРЕШЕЙ И ПОЛНОЕ ОТОБРАЖЕНИЕ НАГРАД БОССОВ (КОМПЛЕКТЫ, НАКОЛКИ, ХАТЫ)

Ты выступаешь в роли Senior Principal Full-Stack & Reverse-Engineering инженера (Python / AsyncIO / FastAPI / SQLite / Vanilla JS / Canvas / Chrome DevTools MCP). Твоя задача - провести точную диагностику и устранить 4 выявленных бага в проекте `PrisonBot`, опираясь **строго на реальные данные из живого игрового клиента «Тюряги»** (открыт в Telegram WebApp с `--remote-debugging-port=9222`, подключайся через MCP Chrome DevTools), дампы `parsed_js/bundle.js`, референсный слепок `reference_archive/pro_prison_bot/` и (при необходимости read-only анализа реальных ответов `claim`) логи/БД на VPS (`178.17.60.16`):
1) **Сброс выбранной зоны/мастера на Бутырку**: при выборе новой зоны (или мастера) сначала появляется уведомление о фиксации выбора, но при следующем обновлении/запросе выбор сбрасывается обратно на первую зону (`Бутырка`);
2) **Пропадающая часть руки в Примерочной на комплекте «Разрушитель» (Крест, Блатной режим)**: в предпросмотре лута «Разрушитель» на персонаже обрезается/исчезает кисть/часть левой руки[cite: 54, 55];
3) **Устаревший счетчик друзей во вкладке «Кореша»**: после одобрения входящей заявки в друзья в верхнем блоке вкладки «Кореша» продолжает висеть старое количество друзей без автосинхронизации с игрой;
4) **Отсутствие частей комплектов, наколок и хат в уведомлениях о победах над боссами (Web + Telegram)**: при первых победах над боссами (например, Хирург в Пацанском - в игре собран комплект «Опасный» `3/3`, а также Бурят, Дядя Миша, Шайба) в уведомлениях приходят только валюты/ресурсы и `Заныканный шмот`, но полностью отсутствуют выпавшие вещи комплекта, наколки и хаты[cite: 56, 57].

При выполнении задачи **ничего не придумывать от себя** - проверять каждый контракт через `--remote-debugging-port=9222`, `parsed_js/bundle.js` и `reference_archive/pro_prison_bot/`. **Строго запрещено ломать** существующие воркеры, доменный `StateHub`, режим боссов `odin`, автономное версионирование CI/CD (`.github/workflows/deploy.yml`, `version.json` вручную НЕ править!), fail-closed предохранители траты рублей/мыла, Ночной режим или `ServerHealthMonitor`. Выкатка обновлений на прод выполняется пользователем через `git push` (GitHub Actions), поэтому сам агент `git push` НЕ делает, а оставляет идеально чистое рабочее дерево со всеми пройденными автотестами.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Надежная фиксация выбранной зоны и мастера (без отката на Бутырку)**:
   - Полностью устранить баг, из-за которого выбранная пользователем тюрьма (зона) или мастер после обновления страницы или фонового опроса состояния сбрасываются обратно на Бутырку (первую зону).
   - Выбранная зона/мастер (как цель для автопрохождения `PrisonWorker`, так и активная отображаемая карточка в разделе «Ходки и мастера») обязаны:
     - надежно сохраняться в SQLite (`BotConfig`: `prison_target_id`, `master_target_id`, `prison_prefer_night`) через `PATCH /api/v1/config`;
     - корректно возвращаться из `GET /api/v1/state` и `GET /api/v1/live/prisons`;
     - не перезатираться гонкой с фоновыми запросами `pollState` / `handleDomainRevisionsSync` / `loadPrisons` (защита от устаревших ответов, запущенных до `PATCH`, и отсутствие сброса на `prisons[0]` при перерисовке DOM);
     - синхронно использоваться в `workers/prison_worker.py` (бот должен ходить строго в выбранную зону/мастера).

2. **Исправление рендера комплекта «Разрушитель» (Крест, Блатной) и аналогичных вещей в Примерочной**:
   - На предпросмотре лута «Комплект "Разрушитель"» (`+600 Самопал, +2000 Яд`, Крест, Блатной режим) в Примерочной у персонажа пропадает часть левой руки / кисти (справа на экране, поверх наруча на предплечье)[cite: 54, 55].
   - Через MCP Chrome DevTools (`--remote-debugging-port=9222`), `parsed_js/bundle.js` и `reference_archive/pro_prison_bot/` установить точную причину исчезновения части руки:
     - проверить состав всех 4 предметов комплекта «Разрушитель» (`clothingIds`, их `zoneId`, спрайты, Z-order, правила `BrushAnim` / Zone 6 и `hideHand` / `clothingAboveBeard` / `clothingBelowBeard` / смещения кисти `f.X[r]`);
     - сравнить с тем, как этот же комплект отрисовывается в оригинальной игре и в `@pro_prison_bot`.
   - Починить рендер в Примерочной **системно** (для «Разрушителя» и всех комплектов с аналогичной структурой слоев рук/наручей/рукавов), не сломав при этом вид со спины (`PlayerSpriteBack`), лицевые анимации (`EyesAnim`), наколку на кисти (`Zone 14`) и рендер хат.

3. **Мгновенная автосинхронизация вкладки «Кореша» после каждого одобрения заявки в друзья**:
   - После **каждого** принятия заявки в друзья (как вручную по кнопке `[Принять]` / `[Принять все]` в UI, так и автоматически через `SocialWorker`):
     - бэкенд немедленно инвалидирует кэши доменов `social` и `player` в `StateHub` (`notify_mutation("social_changed")`) и принудительно запрашивает актуальное количество друзей и список заявок с игрового сервера;
     - POST-эндпоинты принятия заявок в `web/routes.py` возвращают свежее синхронизированное `friendsCount` (и `requestsCount`) в теле ответа;
     - фронтенд (`web/static/app.js`) мгновенно обновляет счетчик друзей в верхнем блоке вкладки «Кореша» (и на Главной, если там отображается) без ручной перезагрузки страницы;
     - при срабатывании автоприема в `SocialWorker` (в фоне) изменение `domain_revisions.social` автоматически подтягивает новое число друзей в открытой вкладке «Кореша».

4. **Окончательная починка блока наград за победы над боссами (Web + Telegram)**:
   - Сейчас при победах над боссами (Хирург, Бурят, Дядя Миша, Шайба, Махно) в обоих каналах уведомлений отображаются только ресурсы (`Сахар`, `Папиросы`, `Шпроты`, `Авторитет`, `Ключи`, `Рубли`) и `Заныканный шмот` (`Пропеллер`, `Лезвие`, `Шуруп`), но **полностью пропадают** выпавшие части комплектов одежды (например, 3/3 комплекта «Опасный» с Хирурга), наколки и хаты[cite: 56, 57].
   - Выяснить на 100% реальный контракт выдачи этих наград через `9222`, `parsed_js/bundle.js`, `reference_archive/pro_prison_bot/` и (read-only) реальные логи/БД VPS по сегодняшним победам.
   - Сделать парсинг и доставку наград **непробиваемыми**:
     - точно разбирать все поля, возвращаемые `POST /api/boss/claim` (`core/drop_parser.py`);
     - внедрить **страховочный Pre/Post-Claim Inventory Diff** (сравнение списков `ownedClothing`, `ownedTattoos`, `ownedCameras` игрока до и сразу после `claim_reward`), чтобы даже если игровой сервер не вкладывает часть наград (или их названия) напрямую в JSON ответа `claim`, бот гарантированно определял каждую новую выпавшую вещь комплекта, наколку и хату и объединял их с ответом `claim` без дубликатов;
     - резолвить точные русские названия вещей, названия комплектов и актуальный прогресс сбора (`например: Комплект «Опасный» - Куртка (1/3)`, `Наколка из комплекта «...»: ...`, `Хата «...»`) из `storage/tattoo_clothing_cache.json` и `storage/bosses_catalog.json`;
     - корректно и красиво отображать **все** типы полученных наград (валюты, заныканный шмот, части комплектов одежды, наколки, хаты) одновременно в **Telegram-уведомлениях** (`workers/boss_worker.py`) и в **Web-центре уведомлений** (`web/routes.py`, `web/static/app.js`) с оригинальными игровыми иконками (`complect.webp`, `room_reward.webp`, `stash.webp` и др.).

---

## 2. КОНФИГУРАЦИЯ

### Источники истины и инструменты диагностики
- **Живое приложение «Тюряга» (Telegram WebApp)**: открыто с `--remote-debugging-port=9222` (MCP Chrome DevTools) - использовать строго в **read-only** режиме (никаких трат ресурсов/ключей/рублей/мыла!).
- **Дампы клиента игры и каталоги**: `parsed_js/bundle.js`, `storage/bosses_catalog.json`, `storage/tattoo_clothing_cache.json`, `docs/boss_and_render_contracts.md`, `scratch/bot_renderer.js`[cite: 58, 59].
- **Референсный бот**: `reference_archive/pro_prison_bot/` (`api_snapshots/__next__api_game_boss_claim.txt`, `parsed_js/`, `API_CONTRACTS.md`)[cite: 58, 59].
- **Read-only аудит VPS (по необходимости для просмотра реальных `ActionLog`/`DropEvent` сегодняшних побед)**: `178.17.60.16` (`/opt/prisonbot/storage/prison_bot.db`, `journalctl -u prisonbot.service`), **НЕ перезапускать Docker-контейнеры `autoclip_service` и `crayfish_omni_hub` и НЕ выкладывать код вручную по SFTP (деплой идет через `git push` -> GitHub Actions)**.

### Файлы проекта под аудит и доработку
- Парсер дропа и ядро: `core/drop_parser.py`, `core/state_hub.py`, `core/database.py`, `core/models.py`[cite: 58, 59].
- API-клиенты: `client/api/boss.py`, `client/api/player.py`, `client/api/prison.py`, `client/api/social.py`[cite: 58, 59].
- Воркеры: `workers/prison_worker.py`, `workers/social_worker.py`, `workers/boss_worker.py`[cite: 58, 59].
- Веб API и интерфейс: `web/routes.py`, `web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/sw.js`[cite: 58, 59].
- Автотесты: `tests/test_drop_parser.py`, `tests/test_boss_worker.py`, `tests/test_prison_worker.py`, `tests/test_social_worker.py`, `tests/test_wardrobe_api.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py`, `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`[cite: 58, 59].

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Исправление сброса выбранной зоны и мастера (`workers/prison_worker.py`, `web/routes.py`, `web/static/app.js`)
- Провести сквозную трассировку выбора зоны и мастера от клика пользователя до БД и обратно:
  1. Проверить в `web/static/app.js`, какие именно поля отправляются при выборе зоны/мастера (`prison_target_id`, `master_target_id`, `prison_prefer_night`, `auto_prison`, `auto_masters`) в `PATCH /api/v1/config`, и как локальные переменные UI (`selectedPrisonId`, `currentPrisonId`, `<select>` элементов выбора тюрьмы и мастера) синхронизируются с ответом `GET /api/v1/state` и `GET /api/v1/live/prisons`.
  2. Найти и устранить **все** точки, где выбор сбрасывается на `1` (Бутырка):
     - несовпадение имен полей между `PATCH /api/v1/config` и ответом `GET /api/v1/state` / `BotConfig`;
     - перерисовка списка тюрем (`renderPrisons` / `loadPrisons`), где при каждом обновлении или `handleDomainRevisionsSync` значение `<select>` / активной карточки затирается на `prisons[0].id` (`1` = Бутырка) вместо сохранения `config.prison_target_id`;
     - гонка запросов (race condition): старый `fetchState()` / `loadPrisons()`, стартовавший до `PATCH /api/v1/config`, возвращается позже и затирает свежий выбор в `appState` и DOM - внедрить монотонную метку `configSaveSeq` / защиту in-flight сохранения, а после успешного `PATCH` сразу применять подтвержденный конфиг из ответа сервера в `appState` и `DOM`;
     - проверить аналогично выбор **мастера** (`master_target_id`), чтобы он не сбрасывался на первого мастера при обновлениях.
  3. Проверить в `web/routes.py` (`PATCH /api/v1/config`) и `core/database.py`, что `prison_target_id` и `master_target_id` корректно валидируются, коммитятся в БД, попадают в ответ `PATCH` и не сбрасываются при повторных частичных `PATCH`-запросах других настроек.

### 3.2. Исправление рендера комплекта «Разрушитель» (Крест, Блатной) в Примерочной (`web/static/app.js`, `client/api/player.py`, `storage/tattoo_clothing_cache.json`)
- Выполнить точный реверс-инжиниринг через `--remote-debugging-port=9222`, `parsed_js/bundle.js` и `reference_archive/pro_prison_bot/parsed_js/` (и `scratch/bot_renderer.js`):
  1. Извлечь точные 4 предмета комплекта «Разрушитель» (босс `Крест`, режим `Блатной`)[cite: 55] и проверить их метаданные (`id`, `zoneId`, `imageUrl`, `backImageUrl`, `slot`, `layer`, `brush` / `hand` правила).
  2. Выяснить, почему в Примерочной на персонаже (`image_c7631f.jpg`) отсутствует кисть/часть левой руки поверх наруча[cite: 54]:
     - проверить, перекрывается ли `BrushAnim` (Zone 6 / кисть руки) слоем куртки/наруча (`clothingAboveBeard`), или наоборот `BrushAnim` вообще не рисуется / смещена / скрыта из-за `zoneId` предмета, или предмет из «Разрушителя» сам является наручем/рукавом в зоне 6/8 с нестандартным Z-order или сдвигом `f.X[r]`, или отсутствует дочерний/парный слой руки из `bundle.js` (`PlayerDressController` / `ClothingRenderer`);
     - сверить порядок отрисовки всех зон одежды (`1..8+`) и `BrushAnim` с оригинальным `bundle.js` и `@pro_prison_bot` (`bot_renderer.js`).
  3. Внести точное исправление в движок рендера Примерочной (`web/static/app.js` и при необходимости в метаданные/нормализацию в `client/api/player.py`), чтобы комплект «Разрушитель» и все аналогичные комплекты с наручами/рукавами/перчатками отрисовывались 1-в-1 как в игре - с целой рукой, без обрывов и без регрессий на остальных комплектах и на виде со спины.

### 3.3. Автосинхронизация счетчика и данных во вкладке «Кореша» (`workers/social_worker.py`, `web/routes.py`, `core/state_hub.py`, `web/static/app.js`)
- Проверить все места одобрения заявок в друзья:
  1. **Ручное принятие в `web/routes.py`** (одиночный accept `POST /api/v1/actions/social/accept...` и массовый accept, если есть):
     - сразу после успешного ответа игрового API вызывать `await state_hub.notify_mutation("social_changed", ...)` и принудительно обновлять актуальный счетчик друзей и список заявок с игрового сервера (`force=True`, обходя кэш `social` и `player`);
     - возвращать обновленные `friendsCount` (или `friends_count`) и `pendingRequestsCount` прямо в JSON-ответе эндпоинта.
  2. **Автоматическое принятие в `workers/social_worker.py`**:
     - подключить `await state_hub.notify_mutation("social_changed", ...)` (если еще не подключен) сразу после каждого принятого или отклоненного кандидата, с принудительным освежением `social`/`player` в `StateHub` (чтобы `domain_revisions.social` и `friendsCount` обновлялись сразу).
  3. **Фронтенд (`web/static/app.js`)**:
     - после нажатия `[Принять]` (и массового принятия) на вкладке «Кореша» сразу обновлять число друзей в верхнем блоке «Кореша» из ответа сервера + вызывать фоновый refresh состояния друзей/заявок;
     - в `handleDomainRevisionsSync` при изменении `domain_revisions.social` автоматически обновлять верхний счетчик и список вкладки «Кореша», если она открыта.

### 3.4. Полное и гарантированное отображение всех наград за победу над боссами (`core/drop_parser.py`, `workers/boss_worker.py`, `web/routes.py`, `web/static/app.js`)
- **Этап диагностики (строго по реальным данным!)**:
  1. Проверить в `parsed_js/bundle.js` (метод обработки `POST /api/boss/claim`) и в `reference_archive/pro_prison_bot/` (`parsed_js/`, `api_snapshots/__next__api_game_boss_claim.txt`) точную структуру JSON, которую возвращает сервер игры при сборе награды с босса (поля для вещей комплекта, наколок, хат/камер, заныканного шмота, валют, баулов).
  2. Сделать read-only запрос к `ActionLog` / `DropEvent` на VPS (`178.17.60.16`, `/opt/prisonbot/storage/prison_bot.db`) за сегодняшнее число по победам над Хирургом (`08:09`, `08:34`), Бурятом (`07:58`), Дядей Мишей (`08:01`) и Шайбой (`07:55`)[cite: 56, 57], чтобы увидеть сырой ответ игрового сервера и убедиться, почему в `DropEvent` попали только валюты и `Заныканный шмот`.
- **Универсальный парсер + Pre/Post-Claim Diff**:
  1. Обновить `core/drop_parser.py`:
     - поддержать все реальные ключи ответа `POST /api/boss/claim` (включая вложенные `data`/`reward`/`rewards`, массивы и одиночные ID для `clothing`/`clothingId`/`clothingIds`/`droppedClothing`/`setItem`, `tattoo`/`tattooId`/`tattooIds`/`droppedTattoos`, `camera`/`cameraId`/`roomId`/`roomCameraId`/`droppedCamera`, `stashGear`, `bauls`, `collections`);
     - для каждого найденного `clothingId`, `tattooId`, `cameraId` автоматически резолвить человекочитаемые метаданные через `storage/tattoo_clothing_cache.json` и `storage/bosses_catalog.json`:
       - название вещи + название комплекта (`setName`) + категорию (`clothing_set` / `tattoo_set` / `camera`);
       - иконку/превью (оригинальные иконки `complect.webp`, `room_reward.webp`, `stash.webp` и др.).
  2. Реализовать **Pre/Post-Claim Inventory Diff** (как в `workers/boss_worker.py`, так и в ручном `POST /api/v1/actions/boss/claim` в `web/routes.py`):
     - до вызова `claim_reward()` сохранить легкий снимок владения игрока (`owned_clothing_ids`, `owned_tattoo_ids`, `owned_camera_ids`) из `StateHub` (или при отсутствии - из быстрого запроса);
     - сразу после успешного `claim_reward()` принудительно обновить данные владения/профиля игрока (`notify_mutation("boss_claimed")` + свежий срез `owned_clothing_ids`, `owned_tattoo_ids`, `owned_camera_ids`);
     - вычислить дельту `new_clothing = after_clothing - before_clothing`, `new_tattoos = after_tattoos - before_tattoos`, `new_cameras = after_cameras - before_cameras`;
     - объединить дельту с результатом `parse_boss_claim_rewards(...)` с дедупликацией по `(kind, id)` - таким образом **ни одна** выпавшая вещь комплекта, наколка или хата физически не сможет потеряться, даже если `claim` возвращает только ID или не возвращает предмет в явном виде!
  3. **Форматирование уведомлений (Telegram + Web)**:
     - **Telegram (`workers/boss_worker.py`)**: вывести все категории четко и читаемо:
       - `Награды:` валюты и ресурсы;
       - `Шмот комплекта:` например `Комплект «Опасный» - <название вещи> (1/3)` (или список всех выпавших частей комплекта);
       - `Наколки:` `Комплект «...» - <название наколки>`;
       - `Хата:` `Хата «<название>»`;
       - `Заныканный шмот:` `<название>`;
       - длительность боя.
     - **Web-уведомления (`web/routes.py`, `web/static/app.js`, `web/static/styles.css`)**:
       - сохранять структурированные `items` в `DropEvent` с явным `kind` (`clothing_set`, `tattoo_set`, `camera`, `stash_gear`, `item`) и полями `name`, `setName`, `progressText`;
       - в карточке уведомления в `#sec-notifications` рендерить отдельные выразительные плашки (без Unicode-emoji, с оригинальными иконками `complect.webp`, `room_reward.webp`, `stash.webp`):
         - для части комплекта: иконка `complect.webp` + `Комплект «Опасный»: <вещь> (3/3)`;
         - для наколки: иконка `kolsik.webp` / `complect.webp` + `Наколка («...»): <название>`;
         - для хаты: иконка `room_reward.webp` + `Хата: «<название>»`;
         - для заныканного шмота: иконка `stash.webp` + `Заныканный шмот: <название>`.

### 3.5. Cache-Busting и подготовка к деплою через GitHub Actions
- Проверить текущие `ASSET_VERSION` (`index.html`, `app.js`) и имя кэша Service Worker (`sw.js`) и синхронно поднять на следующую версию выше текущей (обновив соответствующие проверки версий в тестах).
- **НЕ редактировать** `version.json` вручную (поскольку `.github/workflows/deploy.yml` автоматически повышает версию через `scripts/bump_version.py --ci-release` и Git-теги при `git push`!).
- **НЕ запускать** `git commit` и `git push` самостоятельно, и **НЕ деплоить** вручную по SFTP поверх CI - оставить чистое рабочее дерево, готовое к коммиту и пушу пользователем (удалить любые временные диагностические скрипты и кэши `.pytest_cache` / `__pycache__`).

---

## 4. ТЕСТИРОВАНИЕ

Дополнить `tests/test_prison_worker.py`, `tests/test_wardrobe_api.py`, `tests/test_social_worker.py`, `tests/test_drop_parser.py`, `tests/test_boss_worker.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py`, `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`:

1. **Выбор зоны и мастера (`tests/test_prison_worker.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py`)**:
   - Сохранение `prison_target_id=5` (В.Централ) и `master_target_id=3` через `PATCH /api/v1/config` -> повторные запросы `GET /api/v1/state` и `GET /api/v1/live/prisons` стабильно возвращают `5` и `3` (не сбрасывают на `1` Бутырку).
   - Runtime-тест JS через `node`: выбор новой зоны в UI + приход фонового ответа `state`/`prisons` (в т.ч. устаревшего) НЕ откатывает выбранную зону обратно на Бутырку (`1`).
2. **Рендер комплекта «Разрушитель» (`tests/test_wardrobe_api.py`, `tests/test_web_endpoints.py`)**:
   - Проверка корректного разбора слоев комплекта «Разрушитель» (Крест, Блатной) и `node` runtime-тест рендера слоев Примерочной: подтвердить, что слой руки / кисти (`BrushAnim` / рукав) не выпадает, не перекрывается некорректно и отрисовывается в правильном Z-order.
3. **Автосинхронизация Корешей (`tests/test_social_worker.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py`)**:
   - При ручном принятии заявки в друзья (`POST /api/v1/actions/social/...`) вызывается `notify_mutation("social_changed")`, обновляется кэш и возвращается актуальный увеличенный `friendsCount`.
   - При автоприеме в `SocialWorker` вызывается `notify_mutation("social_changed")` и растет `domain_revisions.social`.
   - Runtime-тест JS через `node`: после принятия заявки счетчик друзей в верхнем блоке «Кореша» мгновенно обновляется на новое число.
4. **Полные награды за боссов (`tests/test_drop_parser.py`, `tests/test_boss_worker.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py`)**:
   - Парсинг реального формата ответа `POST /api/boss/claim` с валютами + заныканным шмотом + частью комплекта одежды («Опасный» с Хирурга) + наколкой + хатой.
   - Тест Pre/Post-Claim Inventory Diff: даже если `claim` вернул только валюты + `Заныканный шмот`, а в инвентаре игрока появилась новая вещь комплекта «Опасный» и новая хата -> `BossWorker` включает их без дублей и в Telegram-сообщение, и в `DropEvent` (Web-уведомления).
   - Тест дедупликации: если предмет присутствует и в `claim`, и в Inventory Diff -> выводится ровно 1 раз.
   - Runtime-тест JS через `node`: рендер карточки уведомления победы над боссом в `#sec-notifications` корректно отображает плашки части комплекта, наколки, хаты и заныканного шмота.
5. **Полный регрессионный прогон**:
   - `node --check web/static/app.js`, `node --check web/static/sw.js` и `python -m pytest -q tests/` - `0` падений по всем существующим (338+) и новым тестам.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Глубокая диагностика всех 4 проблем на реальных данных (`--remote-debugging-port=9222`, `bundle.js`, `reference_archive/pro_prison_bot/`, read-only БД VPS)**:
  - Проследить всю цепочку выбора зоны/мастера (`app.js` <-> `routes.py` <-> `BotConfig` <-> `PrisonWorker`) и точно локализовать сброс на Бутырку.
  - Через `9222`, `bundle.js`, `scratch/bot_renderer.js` и `reference_archive/pro_prison_bot/` выяснить точную причину исчезновения части левой руки в предпросмотре комплекта «Разрушитель» (Крест, Блатной)[cite: 54, 55].
  - Проверить цепочку принятия заявок в друзья в `routes.py`, `social_worker.py`, `state_hub.py` и `app.js`.
  - Через `9222`, `bundle.js`, `reference_archive/pro_prison_bot/` и read-only проверку сегодняшних `ActionLog`/`DropEvent` на VPS (`178.17.60.16`) установить точную причину, почему в уведомлениях побед над Хирургом/Бурятом/Дядей Мишей/Шайбой не отобразились части комплектов, наколки и хаты[cite: 56, 57].
- [ ] **Шаг 2. Фикс выбора зоны/мастера и автосинхронизации Корешей (`web/routes.py`, `workers/prison_worker.py`, `workers/social_worker.py`, `core/state_hub.py`, `web/static/app.js`)**:
  - Устранить сброс выбранной зоны/мастера на Бутырку при сохранениях, перерисовках и фоновом поллинге.
  - Подключить мгновенную синхронизацию `friendsCount` и `notify_mutation("social_changed")` при ручном и автоматическом принятии заявок в друзья + немедленное обновление верхнего блока во вкладке «Кореша».
- [ ] **Шаг 3. Фикс рендера Примерочной для комплекта «Разрушитель» и аналогичных сетов (`web/static/app.js`, `client/api/player.py`, `storage/tattoo_clothing_cache.json`)**:
  - Исправить Z-order / отрисовку слоя руки и предметов комплекта «Разрушитель» 1-в-1 по контракту оригинальной игры без регрессий для остальных комплектов, тату и вида со спины.
- [ ] **Шаг 4. Полная починка наград боссов в Web и Telegram (`core/drop_parser.py`, `workers/boss_worker.py`, `web/routes.py`, `web/static/app.js`, `web/static/styles.css`)**:
  - Доработать `core/drop_parser.py` под все реальные ключи `POST /api/boss/claim` с резолвом имен вещей, комплектов и хат.
  - Добавить страховочный Pre/Post-Claim Inventory Diff (с дедупликацией) в `BossWorker` и ручной `claim` в `web/routes.py`.
  - Обновить форматирование Telegram-уведомлений и верстку карточек Web-уведомлений для отображения частей комплектов, наколок, хат, заныканного шмота и ресурсов.
- [ ] **Шаг 5. Cache-busting, автотесты (Zero Regression) и финальная чистота репозитория**:
  - Синхронно поднять `ASSET_VERSION` (`index.html`, `app.js`) и версию кэша SW (`sw.js`), **не трогая** `version.json`.
  - Добавить все регрессионные unit и `node` runtime-тесты по 4 задачам и прогнать полный `python -m pytest -q tests/` + `node --check`.
  - Удалить любые временные скрипты агента и кэши (`.pytest_cache`, `__pycache__`), проверить `git status --short` (чистый репозиторий готов к `git push` пользователем, сам агент `git push` НЕ делает!).
  - В итоговом отчете четко расписать первопричину и решение по каждой из 4 проблем, результаты тестов и рекомендованное commit-сообщение (например, `fix: ...`) для автоматического SemVer-деплоя через GitHub Actions.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_drop_parser.py tests/test_boss_worker.py tests/test_prison_worker.py tests/test_social_worker.py tests/test_wardrobe_api.py tests/test_web_api.py tests/test_web_endpoints.py
python -m pytest -q tests/
git status --short
```