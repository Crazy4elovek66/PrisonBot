# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФИНАЛИЗАЦИЯ ДИЗАЙНА «БЕТОН И МЕДЬ», АДАПТИВНЫЕ TOAST-УВЕДОМЛЕНИЯ, ГИБРИДНЫЙ БАННЕР ОБНОВЛЕНИЯ UI, КЛИКАБЕЛЬНЫЙ ИНДИКАТОР СНА, ТОЧНЫЙ ПАРСИНГ ДРОПА/ПРОГРЕССА СЕТОВ И СИНХРОНИЗАЦИЯ УВЕДОМЛЕНИЙ WEB + TELEGRAM

Ты выступаешь в роли Senior Principal Full-Stack & Reverse-Engineering архитектора (Python / AsyncIO / FastAPI / SQLAlchemy / SQLite / Aiogram / Vanilla JS / HTML5 / CSS3 / Chrome DevTools MCP).

Твоя задача - провести аудит текущего состояния `PrisonBot` и реализовать 8 взаимосвязанных продуктовых и технических улучшений, опираясь строго на реальные игровые контракты и живые данные приложения.

**Обязательные источники правды (НИЧЕГО не придумывать от себя!):**
1. **Живое приложение «Тюряга» в Telegram WebApp через Chrome DevTools MCP (`--remote-debugging-port=9222`)** - подключись к открытой сессии и проверь реальные ответы игрового API (`GET /api/boss/list?categoryId=1|2|3`, `GET /api/boss/bootstrap`, `POST /api/boss/claim`, `GET /api/stashgear/all`, `GET /api/collection/player/full`, `GET /api/clothing/inventory`), чтобы 100% точно верифицировать контракты заныканного шмота, нычек и прогресса сетов/комплектов.
2. **Игровой бандл `parsed_js/bundle.js`** - для сверки клиентской логики игры.
3. **Референсный архив `reference_archive/pro_prison_bot/`** (`API_CONTRACTS.md`, `ARCHITECTURE_AND_FEATURES.md`, `parsed_js/`, `api_snapshots/`) - для сверки спорных кейсов и UX-паттернов.

**Жесткие ограничения и правила безопасности:**
- **НЕ трогать** структуру и иконки бокового меню (`#drawer` / `#sidebar`) в `web/static/index.html`.
- **НЕ трогать** изолированную админ-панель `/admin` (`web/admin_routes.py`, `web/static/admin/*`).
- **0 Unicode Emoji** в WebApp UI (`web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`) - использовать строго векторные inline SVG и локальные `.webp`/`.png` ассеты. (В Telegram-сообщениях `bot/notifier.py` оформление в стиле Telegram сохраняется.)
- При редактировании крупных файлов (`web/routes.py`, `web/static/app.js`, `web/static/index.html`) **запрещено** переписывать файлы через усеченный diff/preview - обязательно проверять целостность и прогонять `node --check`.
- **НЕ редактировать** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` описывать **только пользовательские улучшения WebApp и уведомлений** - запрещено упоминать админ-панель или внутреннюю инфраструктуру.
- Во всех строках, коде, комментариях, UI и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Полное удаление старой темы - остается только дизайн «Бетон и Медь»:**
   - Удалить переключатель тем из интерфейса «Настроек» и всю логику переключения тем в `web/static/index.html`, `web/static/app.js`, `web/static/styles.css` и `web/static/theme_concrete_copper.css`.
   - Сделать «Бетон и Медь» единственной постоянной темой приложения без FOUC, без чтения `localStorage` для выбора старой темы и без условных веток `classic` / `default` / `legacy`.
   - В `core/models.py` / `web/routes.py` сохранить безопасную обратную совместимость БД (не делать деструктивный `DROP COLUMN` в SQLite, просто фиксировать/игнорировать смену темы на бэкенде или всегда отдавать `concrete_copper`).

2. **Адаптивное расположение всплывающих Toast-уведомлений для любых экранов и устройств:**
   - Перенести контейнер всплывающих toast-уведомлений в адаптивную позицию, которая не перекрывает верхний HUD, системные шапки Telegram Mini App, модальные окна и не ломается на узких мобильных экранах и широких десктопах:
     - **Десктоп (`>= 768px`):** нижний правый угол (`position: fixed; right: 20px; bottom: 20px; width: min(380px, calc(100vw - 32px));`), выравнивание стека снизу вверх.
     - **Мобильные и узкие экраны (`< 768px`, Telegram WebApp iOS/Android):** по центру сверху строго под закрепленной шапкой HUD с учетом `env(safe-area-inset-top)` (`top: calc(var(--hud-height, 60px) + env(safe-area-inset-top, 0px) + 10px); left: 50%; transform: translateX(-50%); width: min(400px, calc(100vw - 24px));`), чтобы уведомления не перекрывали HUD, не прятались за мобильной клавиатурой и не уезжали за вырез экрана.
   - Обеспечить `pointer-events: none` на контейнере (и `pointer-events: auto` на каждом тосте), ограничение стека (максимум 3-4 одновременных уведомления), возможность мгновенного закрытия по клику/крестику и плавную анимацию в палитре «Бетон и Медь».

3. **Гибридный подход уведомлений об обновлении интерфейса (`ASSET_VERSION`):**
   - Бэкенд-релизы (фиксы воркеров, оптимизация БД и т.д.), не меняющие `ASSET_VERSION`, остаются **полностью тихими и бесшовными** - никаких плашек пользователю не показывается.
   - Когда реально меняется `ASSET_VERSION` (обновились HTML/CSS/JS фронтенда):
     - сервер передает актуальный `asset_version` (из единого источника правды) в ответах `/api/v1/state`, `/api/v1/version` и в SSE-потоке (`LiveStateHub`);
     - открытая вкладка сравнивает свой загруженный `CLIENT_ASSET_VERSION` с `server_asset_version`;
     - при несовпадении появляется **аккуратная неблокирующая плашка** в стиле «Бетон и Медь» (0 Unicode Emoji, векторная SVG-иконка): текст «Вышло обновление интерфейса» + кнопка **«Обновить»** + кнопка закрытия `×` (прячет плашку до появления следующей новой версии);
     - нажатие **«Обновить»** инициирует обновление/активацию нового Service Worker (`registration.update()` + `SKIP_WAITING`, сброс старых кэшей статики) и делает чистый `window.location.reload()`.

4. **Кликабельная индикация режима сна:**
   - Сделать бейдж/индикатор сна в верхнем HUD кликабельным (`role="button"`, `tabindex="0"`, `cursor: pointer`, понятный hover-эффект и `title="Открыть настройки графика сна"`).
   - По клику (или `Enter`/`Space`) приложение сразу переключается на вкладку **«Настройки»**, плавно прокручивает экран строго к карточке настройки графика сна (`sleep_mode_enabled`, часы начала и конца сна по МСК) и на `1.5-2` секунды подсвечивает эту карточку медным акцентом.

5. **Исправление распознавания дропа с боссов (Заныканный шмот vs Нычки) в меню боссов и по всей системе:**
   - На текущих скриншотах в карточке босса (например, «Пресс», режим «Блатной») предметы **`Шуруп`**, **`Пропеллер`**, **`Лезвие`**, **`Паяльник`**, **`Тряпка`** все еще подписываются как **`Нычка`** и рисуются с иконкой нычки/книги, хотя в уведомлениях дропа они уже определяются как **`Заныканный шмот`**.
   - Через Chrome DevTools MCP (`--remote-debugging-port=9222`), `parsed_js/bundle.js` и `storage/bosses_catalog.json` / `/api/stashgear/all` / `/api/collection/player/full` выверить 100% точный классификатор для всех боссов всех категорий и режимов.
   - Унифицировать распознавание по **всей системе** (меню боссов / превью возможных наград на карточках боссов, активный бой, `core/drop_parser.py`, веб-уведомления и Telegram-уведомления):
     - **Заныканный шмот** (`stashgear`, например `Шуруп`, `Пропеллер`, `Лезвие`, `Паяльник`, `Тряпка` и остальные детали шмота) везде имеет тип `stashed_gear`, подпись **`Заныканный шмот`** и правильную иконку (`stashed_gear.webp` или реальную иконку предмета из игры);
     - **Нычки** (коллекционные предметы для обмена коллекций) везде имеют тип `stash`, подпись **`Нычка`** и иконку нычки.

6. **Удаление лишнего текста в блоке «Меняла и акции»:**
   - Полностью убрать дублирующую текстовую строку **`Фургон Менялы ещё в пути. До следующего приезда: ...`** из карточки Менялы (таймер в шапке `ЧЕРЕЗ X д XX : XX : XX` уже показывает точный обратный отсчет). Не оставлять пустых лишних отступов/блоков, при этом сохранить корректное отображение всех акций и обменов во время приезда фургона.

7. **Корректный прогресс комплектов/сетов в наградах (вместо вечных `1/34`, `1/3`, `1/4`) + отключение трекинга собранных сетов:**
   - Устранить баг, при котором каждое убийство босса (например, «Хирург (Авторитетный)» в `11:22` и `13:02` -> оба раза `Комплект "Ганнибал" 1/3`, «Бурят (Пацанский)» в `7:23` и `7:24` -> оба раза `Комплект "Восток" 1/34`) всегда показывает `1/N` вместо реального накопленного количества вещей/наколок в комплекте.
   - Опираясь на реальные данные из Chrome DevTools MCP (`--remote-debugging-port=9222`: `POST /api/boss/claim`, `GET /api/clothing/inventory`, `storage/tattoo_clothing_cache.json`):
     - при выпадении 1-й вещи/наколки из комплекта/сета отображать реальное `1/34` (или `1/3`, `1/4`);
     - при выпадении 2-й вещи/наколки - уже `2/34` (или `2/3`, `2/4`), 3-й - `3/34` и т.д. вплоть до полной сборки `34/34` (`3/3`, `4/4`);
     - в момент сборки полного комплекта/сета (`owned_before < total` и `owned_after >= total`) показать финальный прогресс `N/N` и отправить уже настроенное оповещение о сборке полного комплекта/сета;
     - **после того как комплект/сет уже полностью собран** (и уведомление о сборке отправлено), перестать отслеживать и показывать прибавление вещей/наколок этого уже собранного комплекта в последующих дропах, пока награда не сменится на другой несобранный сет/комплект (при смене режима или босса).
   - Обеспечить одинаковое отображение реального прогресса `X/Y` как в веб-уведомлениях, так и в Telegram-уведомлениях.

8. **Синхронизация уведомлений между WebApp и Telegram (одновременная доставка):**
   - Провести полный аудит всех мест генерации уведомлений (воркеры `workers/*.py`, ручные действия в `web/routes.py`, `bot/notifier.py`, `core/database.py`, `core/state_hub.py`).
   - Устранить любые задержки, пропуски и расхождения между WebApp и Telegram: каждое уведомление, которое согласно настройкам пользователя (`BotConfig`) должно приходить в Telegram, должно уходить в **WebApp (БД + SSE)** и в **Telegram** **одновременно** из единого централизованного диспетчера уведомлений, с единым отформатированным содержимым (одинаковые награды, `Заныканный шмот`, реальный прогресс сета `X/Y`).

---

## 2. КОНФИГУРАЦИЯ

### Основные файлы под анализ и доработку
- **Бэкенд - единая версия ассетов и обновление UI:**
  - `core/version.py`, `web/app.py`, `web/routes.py`, `core/state_hub.py`.
- **Бэкенд - классификация дропа (Заныканный шмот vs Нычки) и прогресс сетов (`X/Y`):**
  - `core/drop_parser.py`, `client/api/boss.py`, `workers/boss_worker.py`, `web/routes.py`, `core/catalog_cache.py`, `storage/bosses_catalog.json`, `storage/tattoo_clothing_cache.json`.
- **Бэкенд - синхронизация уведомлений WebApp + Telegram:**
  - `bot/notifier.py`, `core/database.py`, `core/state_hub.py`, `workers/boss_worker.py`, `workers/routine_worker.py`, `workers/prison_worker.py`, `workers/social_worker.py`, `workers/poker_worker.py`, `workers/fartovy_worker.py`, `workers/zaruby_worker.py`, `web/routes.py`.
- **Фронтенд WebApp (`/prison`):**
  - `web/static/index.html`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`, `web/static/app.js`, `web/static/sw.js`.
- **Заметки релиза и тесты:**
  - `RELEASE_NOTES.md` (`<!-- bump: minor -->`, строго пользовательские изменения без упоминания админки).
  - `tests/test_ui_theme.py`, `tests/test_drop_parser.py`, `tests/test_boss_keys_and_stashed_gear.py`, `tests/test_boss_worker.py`, `tests/test_bot_handlers.py`, `tests/test_web_api.py`, `tests/test_web_endpoints.py` + новые целевые тесты.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Обязательное исследование через Chrome DevTools MCP (`--remote-debugging-port=9222`)
Перед внесением правок в парсер дропа, карточки боссов и счетчик комплектов подключись к открытому Telegram WebApp «Тюряга» на `127.0.0.1:9222` (и сверься с `parsed_js/bundle.js` и `reference_archive/pro_prison_bot`):
1. Проверь реальную структуру ответа `GET /api/boss/list?categoryId=1`, `categoryId=2`, `categoryId=3` (включая босса «Пресс» во всех режимах и боссов «Хирург», «Бурят»): как именно в массиве возможных наград босса закодированы предметы заныканного шмота (`Шуруп`, `Пропеллер`, `Лезвие`, `Паяльник`, `Тряпка` и др.) и как - коллекционные нычки.
2. Проверь реальный ответ `GET /api/stashgear/all` и `GET /api/collection/player/full` - составь точное правило разделения `stashed_gear` vs `stash` по ID/типу/справочнику (без хрупких эвристик).
3. Проверь реальный ответ `GET /api/clothing/inventory` (`ownedClothing`, `ownedTattoos`) и структуру выпадения частей комплекта в `POST /api/boss/claim` (какие поля приходят при дропе тату/одежды комплекта и как сопоставляются с `storage/tattoo_clothing_cache.json`).

### 3.2. Удаление старой темы (`web/static/index.html`, `styles.css`, `theme_concrete_copper.css`, `app.js`)
1. В `web/static/index.html`:
   - убрать UI-блок переключения темы в разделе «Настройки»;
   - зафиксировать тему «Бетон и Медь» безусловно (например, сразу в `<body>` / `:root` без скриптов-переключателей на старую тему).
2. В `web/static/styles.css` и `web/static/theme_concrete_copper.css`:
   - удалить мертвые стили старой классической темы, условные селекторы переключения старой темы (`body.theme-classic`, `:not(.theme-concrete-copper)` и т.п.), оставив чистый и единый визуал «Бетон и Медь».
3. В `web/static/app.js`:
   - удалить функции переключения темы и чтение/запись старого выбора темы в `localStorage` и `PATCH /api/v1/config`.
4. Проверить и обновить `tests/test_ui_theme.py`, чтобы тесты фиксировали отсутствие старой темы и единственность дизайна «Бетон и Медь».

### 3.3. Адаптивные Toast-уведомления (`web/static/index.html`, `styles.css` / `theme_concrete_copper.css`, `app.js`)
1. Вынести контейнер `#toast-container` на верхний уровень `<body>` (вне скроллируемых контейнеров, чтобы `position: fixed` работал идеально на iOS Safari / Telegram WebView).
2. Стилизовать адаптивно:
   ```css
   #toast-container {
     position: fixed;
     z-index: 9500;
     display: flex;
     flex-direction: column;
     gap: 8px;
     pointer-events: none;
     right: 20px;
     bottom: 20px;
     width: min(380px, calc(100vw - 32px));
     align-items: flex-end;
   }

   @media (max-width: 767px) {
     #toast-container {
       top: calc(var(--hud-height, 60px) + env(safe-area-inset-top, 0px) + 10px);
       bottom: auto;
       left: 50%;
       right: auto;
       transform: translateX(-50%);
       width: min(400px, calc(100vw - 24px));
       align-items: stretch;
     }
   }
   ```
3. В `showToast(...)` в `web/static/app.js`:
   - ограничивать количество одновременно открытых тостов (например, максимум `3` - при переполнении удалять самый старый);
   - каждый тост имеет `pointer-events: auto`, векторную SVG-иконку статуса (0 Emoji) и кнопку закрытия/клик для скрытия.

### 3.4. Гибридный баннер обновления интерфейса по `ASSET_VERSION` (`core/version.py`, `web/routes.py`, `core/state_hub.py`, `web/static/index.html`, `app.js`, `sw.js`)
1. **Единый источник `ASSET_VERSION` на бэкенде:**
   - В `core/version.py` добавить хелпер `get_client_asset_version() -> str` (читает актуальный `ASSET_VERSION` из `web/static/app.js` или единой константы, кэшируется в памяти при старте процесса).
   - Включить поле `"asset_version": get_client_asset_version()` в ответы `GET /api/v1/version`, `GET /api/v1/state` и в SSE-пакеты `LiveStateHub` (`web/routes.py`, `core/state_hub.py`).
2. **Обнаружение обновления на клиенте (`web/static/app.js`, `web/static/index.html`, `web/static/sw.js`):**
   - В `web/static/app.js` сравнивать локальную константу `ASSET_VERSION` с `serverAssetVersion`, приходящим в `/api/v1/state`, `/api/v1/version` или SSE.
   - Если `serverAssetVersion && serverAssetVersion !== ASSET_VERSION` и эта версия не скрыта пользователем в текущей сессии (`dismissedAssetVersion !== serverAssetVersion`):
     - показать компактную неблокирующую плашку `#ui-update-banner` (в палитре «Бетон и Медь», с SVG-иконкой, 0 Emoji): «Вышло обновление интерфейса» + кнопка **«Обновить»** + кнопка `×`.
   - По клику **«Обновить»**:
     - если активен Service Worker - вызвать `reg.update()`, отправить `waiting.postMessage({ type: "SKIP_WAITING" })` (добавить обработчик `message` в `web/static/sw.js`), дождаться `controllerchange` (с таймаутом 1.5 сек) и выполнить `window.location.reload()`.
   - Проверить: смена `version.json` при неизменном `ASSET_VERSION` **не показывает** плашку.

### 3.5. Кликабельный индикатор сна (`web/static/index.html`, `app.js`, `theme_concrete_copper.css`)
1. Найти элемент индикации сна в HUD (проверить все варианты отображения сна в шапке - отдельный бейдж и/или статус бота «Сон»).
2. Сделать его кликабельным элементом (`cursor: pointer`, `role="button"`, `tabindex="0"`, hover-подсветка).
3. Реализовать функцию `openSleepSettings()` в `web/static/app.js`:
   - переключает вкладку на «Настройки» (`switchTab('settings')`);
   - находит секцию/карточку настроек графика сна (добавить ей явный `id="settings-sleep-section"`, если еще нет);
   - выполняет `el.scrollIntoView({ behavior: "smooth", block: "center" })` и вешает временный CSS-класс `.highlight-focus-pulse` (медная подсветка рамки на `2s`).

### 3.6. Унификация распознавания «Заныканный шмот» vs «Нычки» (`core/drop_parser.py`, `client/api/boss.py`, `web/routes.py`, `web/static/app.js`)
1. Построить единый детерминированный справочник/классификатор (на основе реальных данных с `--remote-debugging-port=9222`, `/api/stashgear/all`, `/api/collection/player/full` и `parsed_js/bundle.js`):
   - четко различать предметы **Заныканного шмота** (`stashgear`: `Шуруп`, `Пропеллер`, `Лезвие`, `Паяльник`, `Тряпка` и полный перечень ID/ключей из игры) и **Нычек** (коллекционные предметы тюрем).
2. Исправить классификацию во **всех** местах отображения:
   - в `web/routes.py` / `client/api/boss.py` при сборке `rewards` для списка боссов (`/api/v1/live/boss`, карточки боссов, «Пресс» и все остальные боссы);
   - в `web/static/app.js` при рендере наград на карточках боссов (подпись `Заныканный шмот` и иконка `stashed_gear.webp` / реальная иконка предмета вместо подписи `Нычка` и иконки книги);
   - в `core/drop_parser.py` при парсинге фактического дропа после `claim`.

### 3.7. Убрать дублирующий текст у Менялы (`web/static/app.js`, `web/static/index.html`)
1. Найти в `web/static/app.js` (и/или `index.html`) генерацию строки `Фургон Менялы ещё в пути. До следующего приезда:` и полностью удалить этот текст (и контейнер, если он больше ничего не выводит).
2. Убедиться, что split-flap таймер в заголовке карточки «Меняла и акции» продолжает тикать точно, а при активном Меняле все слоты обмена отображаются без изменений.

### 3.8. Реальный прогресс комплектов/сетов (`X/Y`) и остановка трекинга собранных сетов (`core/drop_parser.py`, `workers/boss_worker.py`, `web/routes.py`, `bot/notifier.py`)
1. **Точный расчет `owned / total`:**
   - При обработке результата `POST /api/boss/claim` (как в `BossWorker`, так и при ручном сборе награды в `web/routes.py`):
     - до или сразу после `claim` получить актуальный инвентарь игрока (`GET /api/clothing/inventory` -> `ownedClothing`, `ownedTattoos`) и кэш комплектов (`storage/tattoo_clothing_cache.json`).
     - определить множество всех ID, входящих в выпавший комплект/сет (`set_item_ids`, `total = len(set_item_ids)`), и множество уже имеющихся у игрока ID в этом комплекте (`owned_ids = set_item_ids & player_owned_ids`, обязательно добавляя ID только что выпавших предметов из ответа `claim`, чтобы избежать рассинхрона кэша).
     - вычислить `owned_after = min(total, len(owned_ids))` и `owned_before = max(0, owned_after - newly_added_count)`.
   - Передавать эти реальные числа (`owned_after`, `total`, `just_completed`, `already_completed`) в `core/drop_parser.py` вместо наивного `count = 1`:
     - если `owned_after < total` (сет в процессе сборки): отображать точный прогресс **`{owned_after}/{total}`** (например, `1/34`, затем `2/34`, `3/34`... или `1/3`, `2/3`...);
     - если `owned_before < total and owned_after >= total` (только что собран полный комплект/сет!): отобразить **`{total}/{total}`** и отправить уведомление о полной сборке комплекта/сета (и зафиксировать этот собранный сет, чтобы не дублировать событие);
     - если `already_completed` (`owned_before >= total`, комплект/сет уже был полностью собран ранее и оповещение о сборке уже было): **не отслеживать и не показывать** повторные инкременты `1/34` или `34/34` по этому уже собранному комплекту в следующих дропах (пока награда босса/режима не сменится на другой несобранный сет/комплект).
2. Убедиться, что и в WebApp-уведомлениях, и в Telegram-уведомлениях выводится **один и тот же** точный прогресс `X/Y` (и отсутствует баг с вечным `1/3` / `1/34`).

### 3.9. Единый синхронный диспетчер уведомлений WebApp + Telegram (`bot/notifier.py`, `core/database.py`, `core/state_hub.py`, `workers/*.py`, `web/routes.py`)
1. Провести аудит всех вызовов `create_notification`, `notify_drop`, `send_telegram_notification`, `notifier.send_*` по всему проекту и составить карту всех типов событий (победа над боссом, сборка комплекта, дроп ходок/мастеров, делюги, игры, техработы/предохранители и т.д.).
2. Устранить рассинхрон и задержки:
   - Ввести единую точку входа `dispatch_notification(...)` (в `bot/notifier.py` или `core/database.py` с привязкой к `notifier` и `state_hub`), которую используют все воркеры и `web/routes.py`:
     1. Записывает `Notification` в SQLite (с дедупликацией, чтобы ручной и фоновый сбор не создавали дубли).
     2. Запускает **одновременно** (`asyncio.gather(..., return_exceptions=True)` или мгновенный параллельный dispatch без очередей с минутными задержками):
        - мгновенный push в `LiveStateHub` -> WebApp получает карточку в ту же секунду;
        - проверку флагов Telegram-уведомлений в `BotConfig` -> если данный тип уведомлений включен для TG, немедленно отправляет сообщение в Telegram через `bot/notifier.py` (в ту же секунду, что и WebApp!).
   - Проверить случай, когда `notifier` мог не пробрасываться в какой-то воркер или в `web/routes.py` (например, ручной `claim_boss` из WebApp создавал запись в БД, но не слал в TG, или наоборот) - обеспечить передачу единого экземпляра `notifier` и `state_hub` во все контексты (`bot_context` в `main.py`).
   - Ошибки сети Telegram логировать (`logger.warning/error`), не прерывая запись в БД и SSE-push в WebApp.

### 3.10. Cache-Busting и `RELEASE_NOTES.md`
- Синхронно поднять `ASSET_VERSION` в `web/static/index.html`, `web/static/app.js`, `core/version.py` (если вынесено константой) и имя кэша в `web/static/sw.js`.
- Обновить `RELEASE_NOTES.md` с меткой `<!-- bump: minor -->` (строго пользовательские улучшения, без упоминаний админ-панели):
  ```markdown
  <!-- bump: minor -->
  Интерфейс полностью переведен на единый стиль «Бетон и Медь», улучшено адаптивное расположение всплывающих уведомлений, добавлена аккуратная плашка обновления интерфейса и быстрый переход к графику сна по клику на индикатор. Исправлено распознавание заныканного шмота в меню боссов, реальный счетчик прогресса комплектов в наградах, убран лишний текст у Менялы и синхронизирована мгновенная доставка уведомлений между WebApp и Telegram.
  ```

---

## 4. ТЕСТИРОВАНИЕ

Добавить и обновить автотесты в `tests/`:

1. **Единая тема «Бетон и Медь» (`tests/test_ui_theme.py`):**
   - В `web/static/index.html` и `web/static/app.js` отсутствует переключатель старой темы и нет возврата на классическую тему; дизайн «Бетон и Медь» активен всегда.
   - 0 Unicode Emoji в `web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`.
   - `#drawer` / `#sidebar` не поврежден.
2. **Адаптивные toast-уведомления, кликабельный сон и баннер обновления (`tests/test_ui_theme.py`, `tests/test_web_endpoints.py`):**
   - В CSS есть адаптивные правила `#toast-container` для десктопа (`right`/`bottom`) и мобильных (`@media (max-width: 767px)` с `safe-area-inset-top`).
   - В `web/static/index.html` и `app.js` присутствует кликабельный индикатор сна и секция `#settings-sleep-section`, а также удален текст `Фургон Менялы ещё в пути`.
   - `GET /api/v1/version` и `GET /api/v1/state` возвращают `asset_version`, совпадающий с `ASSET_VERSION` в `web/static/app.js` и `web/static/index.html`.
   - В `web/static/sw.js` есть обработка `SKIP_WAITING`.
3. **Распознавание «Заныканный шмот» vs «Нычки» (`tests/test_boss_keys_and_stashed_gear.py`, `tests/test_drop_parser.py`):**
   - В наградах босса («Пресс» и др.) `Шуруп`, `Пропеллер`, `Лезвие`, `Паяльник`, `Тряпка` классифицируются строго как `stashed_gear` («Заныканный шмот»), а не `stash` («Нычка»).
   - Реальные коллекционные предметы по-прежнему классифицируются как `stash` («Нычка»).
4. **Реальный счетчик прогресса комплектов/сетов (`tests/test_drop_parser.py`, `tests/test_boss_worker.py`):**
   - Последовательный дроп 1-й, 2-й и 3-й части комплекта «Ганнибал» (`total=3`) выдает прогресс `1/3` -> `2/3` -> `3/3` (плюс флаг/событие полной сборки на `3/3`).
   - Последовательный дроп 1-й и 2-й наколки комплекта «Восток» (`total=34`) выдает `1/34` -> `2/34` (а не дважды `1/34`).
   - При последующем убийстве босса, когда комплект уже полностью собран (`owned_before == total`), инкремент уже собранного комплекта не трекается и не выводит ложный `1/34`.
5. **Синхронная доставка уведомлений WebApp + Telegram (`tests/test_bot_handlers.py`, `tests/test_boss_worker.py`, `tests/test_web_api.py`):**
   - Единый диспетчер уведомлений в рамках одного вызова сохраняет `Notification` в БД, пушит событие в `LiveStateHub` и одновременно вызывает отправку в Telegram (если включен соответствующий флаг в `BotConfig`), передавая одинаковый прогресс сета `2/34` и `Заныканный шмот`.
   - При выключенном флаге TG-уведомлений в `BotConfig` уведомление сохраняется в WebApp (БД + SSE), но в Telegram не уходит.
   - При ошибке Telegram API уведомление в БД и SSE все равно гарантированно доставляется без падения.
6. **Синтаксис и полный регрессионный прогон:**
   - `node --check web/static/app.js`, `node --check web/static/sw.js`, `node --check web/static/admin/admin.js`.
   - Полный `python -m pytest -q tests/` - `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Исследование живого приложения через Chrome DevTools MCP (`--remote-debugging-port=9222`) и референса (`parsed_js/bundle.js`, `reference_archive/pro_prison_bot/`)**:
  - Снять реальные структуры ответов `/api/boss/list`, `/api/stashgear/all`, `/api/collection/player/full`, `/api/clothing/inventory` и формат дропа комплектов в `/api/boss/claim`.
  - Провести аудит текущей цепочки уведомлений (`bot/notifier.py`, `core/database.py`, `core/state_hub.py`, `workers/*.py`, `web/routes.py`) и всех упоминаний старой темы.
- [ ] **Шаг 2. Исправление классификации дропа и реального прогресса комплектов (`core/drop_parser.py`, `client/api/boss.py`, `workers/boss_worker.py`, `web/routes.py`)**:
  - Унифицировать разделение `Заныканный шмот` vs `Нычка` в меню боссов, активном бое, парсере дропа и уведомлениях.
  - Реализовать точный подсчет `owned/total` по реальному инвентарю (`1/34 -> 2/34 -> ... -> 34/34`, `1/3 -> 2/3 -> 3/3`) и отключение трекинга уже полностью собранного комплекта до смены награды на другой сет.
- [ ] **Шаг 3. Единый синхронный диспетчер уведомлений WebApp + Telegram (`bot/notifier.py`, `core/database.py`, `core/state_hub.py`, `workers/*.py`, `web/routes.py`, `main.py`)**:
  - Свести создание уведомлений к единой точке с одновременной записью в БД, SSE-пушем в WebApp и мгновенной отправкой в Telegram с соблюдением фильтров `BotConfig` и защитой от дублей.
- [ ] **Шаг 4. Фронтенд и гибридные обновления (`web/static/index.html`, `styles.css`, `theme_concrete_copper.css`, `app.js`, `sw.js`, `core/version.py`, `web/routes.py`, `core/state_hub.py`)**:
  - Полностью удалить старую тему и переключатель тем (оставить только «Бетон и Медь»).
  - Перенести `#toast-container` в адаптивное расположение (desktop bottom-right / mobile top-center под HUD с `safe-area-inset-top`).
  - Реализовать гибридный баннер обновления UI строго при смене `ASSET_VERSION` + `SKIP_WAITING` в `sw.js`.
  - Сделать индикатор сна в HUD кликабельным с плавной прокруткой и подсветкой настроек графика сна.
  - Убрать дублирующую строку `Фургон Менялы ещё в пути. До следующего приезда:`.
  - Синхронно обновить `ASSET_VERSION`, кэш `sw.js` и `RELEASE_NOTES.md` (`<!-- bump: minor -->`).
- [ ] **Шаг 5. Тестирование, проверка целостности и подготовка к `git push`**:
  - Дописать и обновить тесты по всем 8 пунктам, прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`).
  - Проверить 0 Unicode Emoji в Web UI и нетронутость `#drawer` и `/admin`.
  - Удалить временные кэши (`__pycache__`, `.pytest_cache`), проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете описать подтвержденные через MCP DevTools контракты, изменения по каждому из 8 пунктов, результаты тестов и рекомендованное русскоязычное commit-сообщение (без упоминаний админ-панели).

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_ui_theme.py tests/test_drop_parser.py tests/test_boss_keys_and_stashed_gear.py tests/test_boss_worker.py tests/test_bot_handlers.py tests/test_web_api.py tests/test_web_endpoints.py
python -m pytest -q tests/
git status --short
```