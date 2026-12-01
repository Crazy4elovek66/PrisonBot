# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СТАБИЛИЗАЦИЯ ИГРОВОЙ ЛОГИКИ БОССОВ, УВЕДОМЛЕНИЙ, ПРИМЕРОЧНОЙ, РУКОПАШНЫХ ТАЙМЕРОВ И ИКОНОК ДЕЛЮГ ПЕРЕД ФАЗОЙ 2

Ты выступаешь в роли Senior Principal Full-Stack & Backend инженера (Python / AsyncIO / FastAPI / HTTPX / SQLAlchemy / JavaScript / Chrome DevTools MCP).

Перед переходом к Фазе 2 (декомпозиция монолитов и подготовка к многопользовательской платформе) необходимо полностью устранить 5 выявленных функциональных багов и регрессий после последних оптимизаций (плюс 1 точечный фикс `Singleflight` GZip-клонирования из живого лога).

**Обязательный источник истины:**
- В браузере пользователя уже открыто оригинальное приложение «Тюряга» в Telegram WebApp с включенным `--remote-debugging-port=9222`. **Подключайся через Chrome DevTools MCP (`http://127.0.0.1:9222`)** для проверки реальных контрактов API, структуры ответов (`/api/boss/bootstrap`, `/api/boss/list`, `/api/boss/weapons`, `/api/boss/use-weapon`, `/api/boss/buy-keys`, `/api/boss/start-attack`, `/api/clothing/inventory`), реального состояния сета «Ураган» и получения оригинальных игровых иконок.
- Также используй локальный эталонный дамп `reference_archive/pro_prison_bot/` и `parsed_js/bundle.js` (если присутствует локально). **Ничего не выдумывай и не подставляй на глаз - опирайся только на факты из живой игры и кода.**

**Жесткие ограничения и правила безопасности:**
- **Мультитенантный задел:** все новые кэши, трекеры кулдаунов, блокировки покупок ключей и состояния инвентаря обязаны быть строго привязаны к `account_id` (никаких глобальных переменных «на одного пользователя»).
- **Никаких лишних трат валюты в живой игре через CDP:** при диагностике через `--remote-debugging-port=9222` использовать **только read-only** запросы / инспекцию сети и DOM (не тратить рубли/бумагу/оружие пользователя впустую!).
- **НЕ ухудшать** сетевые оптимизации Фазы 1А/1Б/1В и **НЕ замедлять** таймеры живого эфира.
- **НЕ трогать** изолированную админ-панель `/admin`, `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели и внутренних деталей.
- Во всех строках, коде, комментариях и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

0. **Попутный фикс `Singleflight` GZip-клонирования (`client/http_client.py`):**
   - В живом логе зафиксирована ошибка `Error -3 while decompressing data: incorrect header check` в `_clone_httpx_response()`: `resp.content` уже распакован `httpx`, но заголовок `Content-Encoding: gzip` переносился в клон и вызывал повторную декомпрессию.
   - Очищать `content-encoding` и `content-length` при клонировании `httpx.Response`.

1. **Убрать дублирование текста комплекта (и заныканного шмота) в Telegram-уведомлениях о победе над боссом (`workers/boss_worker.py`, `core/drop_parser.py`):**
   - Сейчас в Telegram-уведомлении строка `🔥 Награды:` содержит `Заныканный шмот: Лезвие, Комплект "Супермен" 1/3 - Подкинуть яда +45`, а сразу ниже эти же позиции дублируются отдельными строками `👕 Шмот комплекта: Комплект "Супермен" 1/3 - ...`, `🧩 Наколки: Комплект "Чикано" 1/34 - ...`, `🎒 Заныканный шмот: Лезвие`.
   - В строке `🔥 Награды:` оставить **только валюты/ресурсы** (Сахар, Шпроты, Авторитет, Ключи и т.п.), полностью убрав оттуда дублирующийся текст комплектов, наколок, хат и заныканного шмота - оставить их **ровно один раз** на своих выделенных строках с эмодзи (`👕 Шмот комплекта:`, `🧩 Наколки:`, `🏠 Хата:`, `🎒 Заныканный шмот:`).

2. **Исправление счетчика комплектов/сетов (скачок `14/34 -> 15/34 -> 19/34`) И восстановление открытия Примерочной по клику на наколки/шмот (`core/drop_parser.py`, `workers/boss_worker.py`, `web/routes.py`, `web/static/app.js`):**
   - **2А. Точный и исторически неизменный счетчик прогресса сетов (`X/N`):**
     - Проверить через CDP (`9222`) и анализ кода (`core/drop_parser.py`, `workers/boss_worker.py`, `web/routes.py`, `storage/tattoo_clothing_cache.json`), почему на 3 победах над Раисой прогресс `Комплект "Ураган"` (34 части) показал `14/34` (`15:30`), `15/34` (`15:32`) и внезапно `19/34` (`15:34`) вместо `16/34`.
     - Устранить все причины рассинхрона:
       - в `GET /api/v1/notifications` (`web/routes.py`) **запретить перезаписывать исторический `owned_count` / `set_progress`** уже сохраненных уведомлений текущим состоянием инвентаря - каждое уведомление должно показывать прогресс именно на момент того боя;
       - в момент `claim_reward` (`workers/boss_worker.py` и `web/routes.py:action_boss_claim`) принудительно запрашивать свежий `clothing/inventory` (минуя кэши `wardrobe_inv:{account_id}` и не склеивая `before_inv` и `after_inv` через `Singleflight`), проверять реальный diff `after_set - before_set` внутри `part_ids` целевого сета и валидировать точность `part_ids` в `SetCatalogIndex` (сравнив с живыми данными из игры через CDP `9222`);
       - гарантировать отсутствие смешения `owned_tattoos` / `owned_clothing` между разными `account_id`.
   - **2Б. Восстановление кликабельности и открытия Примерочной для наколок, шмота и хат:**
     - Найдена конкретная регрессия в `web/static/app.js`: в `openFittingRoom(previewData)` стоит guard `!isWardrobePreviewableReward(previewData.item)`, но `openItemPreviewModal()` передает `item: matchedPart` (или fallback-объект), у которого **нет поля `kind`/`type`** (оно лежит уровнем выше в `previewData.kind` в виде `"tattoos"` / `"clothing"`). В итоге `isWardrobePreviewableReward` возвращает `false`, и Примерочная молча не открывается для наколок и шмота (а хаты открываются, потому что у них `previewData.camera`, а не `previewData.item`).
     - Также исправить мертвый блок `if kind in ("stash", "nycka", "hides"):` с ошибочным отступом в `core/drop_parser.py` (~L644).
     - Сделать так, чтобы в уведомлениях и карточках боссов **наколки, шмот комплектов и хаты всегда прокликивались и открывались в Примерочной**, а нычки (`stash`), заныканный шмот (`stashed_gear`), валюты, ключи и прочие не-косметические дропы строго **не** прокликивались и не открывали Примерочную.

3. **Исправление запуска таймеров рукопашки при ручной атаке босса кнопкой «Выбрать босса» (`POST /api/v1/actions/boss/start`) и аудит автоударов (`web/routes.py`, `workers/boss_worker.py`, `web/static/app.js`):**
   - **Реальный сценарий бага:** пользователь вручную призывает босса кнопкой **«Выбрать босса» -> «Атаковать»** (`POST /api/v1/actions/boss/start`) при включенной авто-рукопашке (`boss_auto_melee = True`), при этом **руками на кнопки ударов не нажимает**. Бот сам наносит автоудары рукопашкой (`Личный урон: 75` на боссе Махно, HP `49 502 / 50 000`), но **все 4 таймера рукопашных атак в интерфейсе не запускаются и продолжают показывать `Готов! / Ударить`**.
   - **Выявленная первопричина (гонка + устаревший 300-секундный кэш `boss_weapons`):**
     - `action_boss_start()` запускает `asyncio.create_task(bot_context.boss_worker.trigger_auto_melee())` в фоне, а в `finally` немедленно сбрасывает `boss_weapons:{account_id}` и запускает `_schedule_hub_refresh(account_id, "boss", "profile")` (и фронт вызывает `loadBoss()` без `force=true`).
     - `get_live_boss(force=True)` успевает выполнить `GET /api/boss/weapons` **до** того, как `trigger_auto_melee()` завершит все 4 удара (с джиттером ~4-6 сек), получает старые/пустые `lastPunchChestTime..lastKneeEarTime` и **кэширует этот устаревший ответ `boss_weapons:{account_id}` на 300 секунд**!
     - Когда `trigger_auto_melee()` завершает удары, он делает `state_hub.update_slice("boss", patched)`, но **не инвалидирует `_flight_cache` ключ `boss_weapons:{account_id}`** (коллбэк `_on_hub_invalidation` срабатывает только от `emit_change`/`notify_mutation`, а не от `update_slice`).
     - На ближайшем тике `LiveStateHub Tier 1` (или при следующем `get_live_boss(force=True)`) бэкенд снова берет закэшированный на 300с до-ударный `boss_weapons:{account_id}` и **перезатирает** `meleeTimestamps` обратно в `Готов!`.
     - Дополнительно проверить через CDP `9222` реальные поля и формат `lastPunchChestTime..lastKneeEarTime` и `cooldownSec` в ответах `/api/boss/weapons` и `/api/boss/bootstrap` после старта боя и автоударов.
   - **Требуемое поведение:**
     - После ручного призыва кнопкой «Выбрать босса» (`POST /api/v1/actions/boss/start`) с включенной авто-рукопашкой:
       - переводить планировщик в быстрый боевой режим (`scheduler_controller.set_boss_fast_mode(True)`), чтобы `BattleWatcher` сразу подхватил бой;
       - в `BossWorker.trigger_auto_melee()` после каждого/всех выполненных автоударов обязательно сбрасывать `boss_weapons:{account_id}` (через `state_hub.emit_change` / callback инвалидации кэша), обновлять `state_hub` и публиковать актуальные `meleeTimestamps` в SSE (а по завершении `trigger_auto_melee()` делать чистый `refresh_hub_slice(account_id, "boss", force=True)` со свежим `GET /api/boss/weapons`, чтобы в интерфейсе отображались точные серверные таймеры отката!);
       - в `web/routes.py:get_live_boss()` гарантировать, что `boss_weapons` не перетирает более свежие `meleeTimestamps` устаревшими (выбирать максимальный по времени timestamp из `weapons_data`, `bootstrap` и `BossWorker.melee_ready_at`, либо не кэшировать `boss_weapons` на 300с при активном бое, когда время последнего удара старше начала боя);
       - в `web/static/app.js` при успешном `POST /actions/boss/start` вызывать `loadBoss(true)` (`?force=true`), а также корректно обрабатывать SSE-обновления `meleeTimestamps` (и попутно убедиться, что ручной клик по удару `/actions/boss/hit` тоже мгновенно запускает таймер и инвалидирует `boss_weapons`).

4. **Замена SVG-иконок «Плевать в баланду» и «Кидать дрожжи» на оригинальные игровые иконки без красного фона (`web/static/assets/icons/`, `web/static/index.html`, `web/static/app.js`, `web/static/sw.js`, `core/version.py`):**
   - Подключиться к открытой игре через `--remote-debugging-port=9222` (и проверить CDN / `reference_archive`), найти оригинальные ассеты для действий **«Плевать в баланду»** (голова верблюда) и **«Кидать дрожжи»** (пачка дрожжей).
   - Если у найденного спрайта есть красный фон/рамка - аккуратно удалить красный фон с помощью `Pillow` (сохранив чистый прозрачный альфа-канал, антиалиасинг и пропорции объекта); если на CDN спрайт уже на прозрачном фоне - сохранить оригинал в оптимизированный `.webp`.
   - Сохранить иконки в `web/static/assets/icons/spit_balanda.webp` и `web/static/assets/icons/throw_yeast.webp`.
   - Заменить `<svg class="ui-svg-icon"...>` рядом с «Плевать в баланду» и «Кидать дрожжи» в `web/static/index.html` (и при наличии упоминаний в `web/static/app.js`) на `<img src="/static/assets/icons/spit_balanda.webp?v=..." class="game-icon-sm" alt="Плевать в баланду">` и `<img src="/static/assets/icons/throw_yeast.webp?v=..." class="game-icon-sm" alt="Кидать дрожжи">`.

5. **Нормализация очереди автоатаки боссов и жесткий Just-in-Time автодокуп ключей (`workers/boss_worker.py`, `client/api/boss.py`, `web/routes.py`):**
   - Проверить через CDP `9222` реальные ответы `/api/boss/list`, `/api/boss/bootstrap`, `/api/boss/buy-keys`, `/api/boss/start-attack` и провести полный аудит, **почему при включенном автодокупе ключи покупаются (рубли списываются), но босс с лимитом `2/7` и имеющимися ключами не атакуется**.
   - Проверить все возможные точки отказа:
     - корректность маппинга `bossId` vs `requiredKeyBossId`, `requiredKeysCount` (в том числе по режимам `pacansky`/`blotnoy`/`avtoritetny`/`odin`) и структуры `playerStats.keys` / `dailyWins` / `dailyAttacks` / `dailyLimit` в `evaluate_bosses_availability()` и `check_boss_attack_eligibility()`;
     - корректность логики обхода очереди `boss_targets` (добивать доступного босса по очереди до его лимита, затем переходить к следующему, не застревая на первом и не пропуская атакуемого босса с лимитом `2/7`);
     - почему рубли могли уходить без атаки (например: повторный вызов `_maybe_auto_buy_keys_for_boss` на следующих тиках из-за локального `cycle_bought_keys`, несоответствие требуемого числа ключей реальной стоимости старта, покупка ключей до проверки `canAttack` конкретного режима, либо неинвалидированный кэш ключей).
   - Внедрить строгую двухфакторную **Just-in-Time покупку ключей строго перед атакой на конкретного босса**:
     1) **Условие 1 (Доступность и суточный лимит):** босс открыт, выбранный режим доступен, нет активного боя/кулдауна, и `daily_count < min(server_daily_limit, user_limit)` (суточный лимит `7` атак не исчерпан).
     2) **Условие 2 (Точечный докуп только недостающих ключей ровно перед вызовом `start_battle`):**
        - перечитать свежие `keys` (не из старого кэша!) и вычислить точную нехватку `missing = max(0, req_keys_for_this_attack - owned_keys)`;
        - если `missing == 0` -> **не покупать ничего**, сразу атаковать;
        - если `missing > 0` -> проверить `All-or-Nothing` баланс + резерв рублей/бумаги, купить **ровно `missing` ключей** (не хватает 1 -> купить 1 и сразу атаковать; не хватает 3 -> купить 3 и сразу атаковать; **полный запрет на массовую закупку впрок**!) и **немедленно** в том же шаге вызвать `start_battle(boss_id, mode)`.
     3) **Anti-Drain Circuit Breaker:** если после покупки ключей `start_battle` вернул ошибку или отказ -> немедленно записать блокировку автодокупа для `(account_id, boss_id, mode)` с подробным логированием причины (чтобы на следующем тике рубли гарантированно НЕ списывались повторно!), а при успешной покупке обновить остаток ключей в `bootstrap`/`StateHub` и инвалидировать `boss_list:{account_id}` и `boss_bootstrap:{account_id}`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые и создаваемые файлы
- `client/http_client.py` - очистка `content-encoding` и `content-length` в `_clone_httpx_response()`.
- `core/drop_parser.py` - параметр `include_drops` в `format_boss_rewards_inline()`, фикс отступа `stash` в `normalize_drop_item()`, аудит и исправление `SetCatalogIndex` / `enrich_drops_with_set_progress()` (без перезаписи исторического `owned_count`).
- `workers/boss_worker.py` - чистое Telegram-уведомление без дублирования комплекта/заныканного шмота в `🔥 Награды:`, свежий некэшированный `after_inv` при `claim_reward`, синхронизация `melee_ready_at` при ручном ударе, нормализация очереди `boss_targets` и двухфакторный Just-in-Time автодокуп ключей с Anti-Drain Guard (per `account_id`).
- `client/api/boss.py` - сверка и фикс `evaluate_bosses_availability()`, `check_boss_attack_eligibility()` и контракта `buy_key()` / `start_battle()` по живым данным из CDP `9222`.
- `web/routes.py` - запрет перезаписи исторического `owned_count`/`set_progress` в `GET /api/v1/notifications`, фикс `action_boss_hit()` (мгновенная инвалидация `LiveStateHub` среза `boss`, `boss_bootstrap`, `boss_weapons`, синхронизация `BossWorker.melee_ready_at`, возврат свежих `meleeTimestamps`), приоритет самых свежих `meleeTimestamps` в `get_live_boss()`.
- `web/static/assets/icons/spit_balanda.webp` (новый) и `web/static/assets/icons/throw_yeast.webp` (новый) - игровые иконки с прозрачным фоном (без красной рамки/фона).
- `web/static/index.html`, `web/static/app.js`, `web/static/sw.js`, `core/version.py` - фикс `isWardrobePreviewableReward` / `openFittingRoom` / `openItemPreviewModal` (восстановление открытия Примерочной для наколок и шмота при сохранении запрета для нычек и заныканного шмота), мгновенный запуск и обновление таймеров рукопашки после ручного удара (`loadBoss(true)` / `?force=true` + локальный старт таймера), замена SVG «Плевать в баланду» и «Кидать дрожжи» на новые игровые `.webp` иконки, синхронный бамп `ASSET_VERSION = "20261201_01"` и `sw.js` (`prisonbot-assets-v58`).
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.
- `tests/test_pre_phase2_fixes.py` (новый) + точечное обновление затронутых тестов (`test_boss_keys_and_stashed_gear.py`, `test_boss_worker.py`, `test_drop_parser.py`, `test_ui_theme.py`, `test_web_api.py`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Исследование живой игры через Chrome DevTools MCP (`--remote-debugging-port=9222`)
Перед внесением правок выполнить read-only диагностику через подключенный Chrome DevTools MCP:
1. Сверить реальную структуру ответов игрового API:
   - `GET /api/boss/bootstrap` и `GET /api/boss/weapons` (где именно и в каком формате приходят `lastPunchChestTime`..`lastKneeEarTime`, `cooldownSec`, `playerStats.keys`, `dailyWins`, `dailyAttacks`, `dailyBossBattleLimit`);
   - `GET /api/boss/list?categoryId=1..3` (поля `requiredKeyBossId`, `requiredKeysCount`, `keyPrice`, `dailyLimit`, `dailyWins`, `modes` и требования ключей по режимам);
   - `GET /api/clothing/inventory` и `storage/tattoo_clothing_cache.json` для сета `Комплект "Ураган"` (сколько реально наколок этого сета у игрока сейчас и почему счетчик прыгнул с `15/34` на `19/34`!).
2. Найти в игре / CDN / сети оригинальные иконки для **«Плевать в баланду»** (верблюд) и **«Кидать дрожжи»** (дрожжи), скачать их и обработать (удалить красный фон/рамку при наличии, сохранить прозрачный `RGBA` -> `.webp`).

### 3.2. Singleflight GZip Fix (`client/http_client.py`)
В `_clone_httpx_response(resp: httpx.Response) -> httpx.Response`:
```python
def _clone_httpx_response(resp: httpx.Response) -> httpx.Response:
    """Создает независимую копию httpx.Response без заголовка content-encoding (тело уже распаковано)."""
    clean_headers = [
        (k, v)
        for k, v in resp.headers.raw
        if k.lower() not in (b"content-encoding", b"content-length")
    ]
    return httpx.Response(
        status_code=resp.status_code,
        headers=clean_headers,
        content=resp.content,
        request=resp.request,
    )
```

### 3.3. Telegram-уведомление без дублирования комплектов (`workers/boss_worker.py`, `core/drop_parser.py`)
1. В `DropParser.format_boss_rewards_inline(parsed: Dict[str, Any], *, include_drops: bool = True) -> str`:
   - Если `include_drops=False`, форматировать **только** `parsed.get("rewards") or []` (валюты/ресурсы: Сахар, Шпроты, Авторитет, Ключи и т.п.).
   - Если `include_drops=True` (дефолт для обратной совместимости), сохранять прежнее поведение.
2. В `workers/boss_worker.py:format_boss_victory_message()`:
   - Вызывать `DropParser.format_boss_rewards_inline(vic, include_drops=False)` для строки `🔥 Награды: ...` (если валют нет, но есть дропы - либо не выводить пустую строку `🔥 Награды: нет данных`, либо выводить только непустые валюты).
   - Выпавшие предметы выводятся ровно один раз ниже:
     - `👕 Шмот комплекта: ...`
     - `🧩 Наколки: ...`
     - `🏠 Хата: ...`
     - `🎒 Заныканный шмот: ...`
     - и прочие редкие дропы (если есть) без дублирования.

### 3.4. Точный счетчик сетов и Примерочная по клику (`core/drop_parser.py`, `web/routes.py`, `web/static/app.js`)
1. **Историческая неизменность и точность `X/N`:**
   - В `core/drop_parser.py:enrich_drops_with_set_progress()` добавить параметр `preserve_existing_progress: bool = False` (или определять автоматически): если у дропа уже зафиксирован валидный исторический `owned_count` / `set_progress` (из момента получения награды в БД), то при чтении в `GET /api/v1/notifications` (`web/routes.py`) **не перезаписывать** его текущим инвентарем! Пересчитывать только если в старой записи БД прогресс вообще отсутствует (`None`).
   - Проверить в `workers/boss_worker.py:_claim_pending_rewards()` и `web/routes.py:action_boss_claim()`:
     - перед `after_inv = await self._fetch_wardrobe_inventory_safe()` сбрасывать кэш `wardrobe_inv:{account_id}` и не допускать возврата устаревшего ответа;
     - проверить, как `SetCatalogIndex` считает `part_ids` для сетов наколок и шмота (в частности `Комплект "Ураган"`): убедиться, что не происходит ложного слияния с другими сетами и что дублирующиеся ID или несетовые тату не искажают `owned_count`;
     - проверить, не возвращает ли сам ответ `/api/boss/claim` поле `owned` / `total` (или несколько тату за раз) - зафиксировать точную причину скачка `15/34 -> 19/34` в отчете и гарантировать корректный подсчет.
2. **Восстановление кликабельности и открытия Примерочной:**
   - В `core/drop_parser.py:normalize_drop_item()` исправить ошибочный отступ у блока `if kind in ("stash", "nycka", "hides"):` (вынести на уровень выше из-под `if is_stashed_gear:`).
   - В `web/static/app.js`:
     - Обновить `isWardrobePreviewableReward(item, fallbackKind = "")`:
       - разрешить `kind` из `item.kind || item.type || fallbackKind`, включая `"tattoos"`, `"tattoo"`, `"tattoo_set"`, `"tattoo_pool"`, `"clothing"`, `"clothing_set"`, `"complect"`, `"camera"`, `"room"`;
       - строго возвращать `false` для `stashed_gear`, `stash_gear`, `stashgear`, `stash`, `nycka`, `hides`, `currency`, `key`, `keys`, `resource`, `weapon`, `other`, а также если `item.previewable === false` или в `icon`/`title` есть `stashed_gear`/`stash.webp`/`заныкан`.
     - В `openFittingRoom(previewData)`: передавать `previewData.kind || previewData.type` вторым аргументом в `isWardrobePreviewableReward(previewData.item, previewData.kind || previewData.type)`.
     - В `openItemPreviewModal(opts)`: явно прокидывать `kind: matchedKind === "clothing" ? "clothing" : "tattoo"` внутрь объекта `item`, передаваемого в `openFittingRoom(...)`, а в `isDropItemPreviewable(item)` гарантировать `true` для наколок, шмота и хат из уведомлений (даже если присутствует только `setName`/`set_name`/`setId` или `tattooId`/`clothingId`/`itemId`/`id`) и `false` для нычек, заныканного шмота и валют.

### 3.5. Таймеры рукопашки после ручного удара и аудит автоударов (`web/routes.py`, `workers/boss_worker.py`, `web/static/app.js`)
1. В `web/routes.py:action_boss_hit()`:
   - Если `weapon in ("punchChest", "kickBalls", "pokeEyes", "kneeEar")`:
     - после успешного `boss_api.hit_boss(weapon, count)` немедленно обновить `melee_ts` (из ответа `res`, либо свежим `now_utc.isoformat()`, если сервер не вернул timestamp в ответе удара);
     - синхронизировать `bot_context.boss_worker` (если существует и относится к тому же `account_id`): обновить `melee_ready_at[weapon]` и `_melee_next_ready_at[weapon]` на `now + cd_sec`, чтобы авто-рукопашка не пыталась бить в КД и перепланировала следующее пробуждение точно к откату;
     - немедленно **инвалидировать** в `LiveStateHub` срез `boss` (или пропатчить его новым `meleeTimestamps[last_key]` и `currentHp` из `res`) и сбросить `_flight_cache` ключи `boss:{account_id}`, `boss_bootstrap:{account_id}`, `boss_weapons:{account_id}`;
     - вернуть в ответе `action_boss_hit` поля `meleeTimestamps` (или `hitTimestamp` + `cooldownSec`), `currentHp` и `server_now_ts`, чтобы фронтенд мог запустить таймер за `0 мс`.
2. В `web/routes.py:get_live_boss()`:
   - При слиянии `melee_ts` из `weapons_data` и `bootstrap` выбирать **более свежую (максимальную по timestamp)** дату из обоих источников (а не слепо предпочитать закэшированный `weapons_data`, если в свежем `bootstrap` есть более новая метка!). Проверить через CDP `9222`, какой именно эндпоинт отдает реальные метки времени ударов - если это только `GET /api/boss/weapons`, убедиться, что `boss_weapons:{account_id}` всегда инвалидируется и после ручного удара, и после автоудара `BossWorker`.
3. В `web/static/app.js`:
   - В `loadBoss(force = false)`: передавать `?force=true`, когда `force === true`.
   - В обработчике `.btn-melee-hit`:
     - после успешного `POST /actions/boss/hit` немедленно записать `bossData.meleeTimestamps[timeKey] = res.hitTimestamp || new Date(getSyncedNowMs()).toISOString()`, вызвать `updateMeleeTimers()` (который сам выставит `btn.disabled = true` и запустит обратный отсчет!) и следом выполнить `await loadBoss(true)` для синхронизации с сервером;
     - в блоке `finally` разблокировать кнопку **только при ошибке** (или делегировать состояние `disabled` вызову `updateMeleeTimers()`), чтобы кнопка не разблокировалась поверх запущенного КД!

### 3.6. Новые игровые иконки «Плевать в баланду» и «Кидать дрожжи»
1. Получить оригинальные спрайты верблюда («Плевать в баланду») и дрожжей («Кидать дрожжи») через CDP `9222` / CDN игры.
2. Очистить красный фон/рамку (если присутствует) через `Pillow` до чистого прозрачного `RGBA`, обрезать лишние пустые поля с небольшим отступом, привести к четкому квадратному виду (например `64x64` или `96x96` `.webp`) и сохранить в:
   - `web/static/assets/icons/spit_balanda.webp`
   - `web/static/assets/icons/throw_yeast.webp`
3. В `web/static/index.html` (строки ~1481 и ~1496) заменить `<svg class="ui-svg-icon"...>` на:
   - `<img src="/static/assets/icons/spit_balanda.webp?v=20261201_01" class="game-icon-sm" alt="Плевать в баланду">`
   - `<img src="/static/assets/icons/throw_yeast.webp?v=20261201_01" class="game-icon-sm" alt="Кидать дрожжи">`
4. Проверить в `web/static/app.js`, нет ли еще SVG/эмодзи заглушек для «Плевать в баланду» и «Кидать дрожжи` (в уведомлениях, тостах, `GAME_ICONS`) и подключить те же `.webp`.
5. Синхронно обновить `ASSET_VERSION = "20261201_01"` (`web/static/app.js`, `web/static/index.html`, `core/version.py`) и `ASSET_CACHE_NAME = "prisonbot-assets-v58"` (`web/static/sw.js`).

### 3.7. Нормализация очереди автоатаки боссов и Just-in-Time автодокуп ключей (`workers/boss_worker.py`, `client/api/boss.py`)
1. **Диагностика и фикс причины «ключи купились, но босс `2/7` не атакован»:**
   - Сверить с живым ответом игры (`--remote-debugging-port=9222`) поля `playerStats.keys`, `dailyWins`, `dailyAttacks`, `dailyBossBattleLimit`, `requiredKeyBossId`, `requiredKeysCount`, `modes` и ответ `POST /api/boss/buy-keys` (сколько ключей дает 1 вызов и обновляется ли `keys` сразу!).
   - Проверить все места в `BossWorker._try_summon_next_boss()` и `_maybe_auto_buy_keys_for_boss()`:
     - Перед покупкой ключей для цели `(b_id_int, b_mode)` проверять **полную готовность цели к немедленной атаке**:
       - `eligible == True` (лимит `daily_count < min(server_limit, b_limit)`, нет кулдауна, босс не в блоклисте);
       - `is_locked == False`;
       - конкретный режим `b_mode` в `modesAccess` имеет `available != False` и не заблокирован ни по какой причине, кроме нехватки ключей;
       - автопризыв (`auto_boss_enabled` или `auto_boss_summon`) активен и конфиг очереди свежий.
     - Пересчитывать `missing_keys = max(0, req_keys_count - current_owned_keys)` по **свежему** `bootstrap` (не по устаревшему кэшу!).
     - Покупать **ровно `missing_keys`** штук (не впрок, не сверх текущей атаки!), предварительно проверив `All-or-Nothing` (баланс хватает на все `missing_keys` с учетом резерва `min_rubles`/`min_paper`).
     - Сразу после успешной покупки `bought == missing_keys`:
       - обновить локальный `keys_map` и `b_meta` (`missingKeysCount = 0`, `canAttack = True`, `modesAccess[b_mode]["canAttack"] = True`);
       - **немедленно** вызвать `await self.api.start_battle(boss_id=b_id_int, mode=b_mode)` без промежуточного выхода/пропуска;
       - если `start_battle` вернул отказ или ошибку -> зафиксировать в `daily_buy_blocklist` для `(b_id_int, b_mode)` (с привязкой к `account_id` в `BotConfig`!), чтобы на следующих тиках **полностью исключить повторную трату рублей** на того же проблемного босса, и перейти к следующему боссу в очереди!
       - если `start_battle` успешен -> сбросить кэши `boss_list:{account_id}`, `boss_bootstrap:{account_id}`, `boss_weapons:{account_id}` и вернуть свежий `bootstrap`.
   - Убедиться, что если у босса в очереди `missing_keys == 0` и `daily_count < b_limit` (например `2/7`), он гарантированно атакуется до достижения лимита, и только потом очередь переходит к следующему боссу.

### 3.8. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Устранено дублирование описания комплектов в уведомлениях о победе над боссами, исправлен подсчет прогресса комплектов и открытие Примерочной для выпавших наколок и шмота, починен запуск таймеров рукопашных атак после ручного удара, обновлены игровые иконки делюг и улучшена логика очереди боссов с точечной докупкой ключей.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_pre_phase2_fixes.py` и убедиться в 100% прохождении всех тестов:

1. **Singleflight GZip клон (`client/http_client.py`):**
   - Два параллельных `GET` запроса на транспорт, возвращающий gzip-сжатый JSON с заголовком `Content-Encoding: gzip`, оба успешно декодируют `.json()` без `Error -3 while decompressing data`.
2. **Уведомления о победе над боссом без дублирования (`workers/boss_worker.py`, `core/drop_parser.py`):**
   - `format_boss_victory_message()` для победы с валютами + заныканным шмотом + комплектом одежды (`👕`) + наколками (`🧩`):
     - строка `🔥 Награды:` содержит только валюты (`Сахар +500, Шпроты +3, Авторитет +500, Ключи +1`) и **НЕ** содержит `Комплект "Супермен"` и `Заныканный шмот: Лезвие`;
     - ниже ровно один раз присутствуют `👕 Шмот комплекта: Комплект "Супермен" 1/3 - ...` и `🎒 Заныканный шмот: Лезвие`.
3. **Точность и историческая неизменность счетчика сетов (`core/drop_parser.py`, `web/routes.py`):**
   - Три последовательных уведомления о победе над Раисой с выпадением разных частей `Комплект "Ураган"` сохраняют и отдают через `GET /api/v1/notifications` строго `14/34`, `15/34`, `16/34` (старые записи не перезаписываются на `16/34` или `19/34`!).
   - `normalize_drop_item` корректно обрабатывает `stash` (`previewable=False`) - мертвый блок исправлен.
4. **Кликабельность и открытие Примерочной (JS-логика через Node или unit-тест + Python-тесты):**
   - `isWardrobePreviewableReward({ id: 298, name: "Ураган", zone: 2 }, "tattoos")` -> `true`.
   - `isWardrobePreviewableReward({ id: 13, name: "Куртка", zone: 4 }, "clothing")` -> `true`.
   - `isWardrobePreviewableReward({ kind: "stashed_gear", name: "Гвоздь" })` -> `false`.
   - `isWardrobePreviewableReward({ kind: "stash", name: "Нычка" })` -> `false`.
   - Проверить в `app.js`, что `openFittingRoom` передает `previewData.kind || previewData.type` и что `isDropItemPreviewable` возвращает `true` для наколок, шмота и хат и `false` для заныканного шмота и нычек.
5. **Ручной удар рукопашкой и запуск таймера (`web/routes.py`, `workers/boss_worker.py`):**
   - После `POST /api/v1/actions/boss/hit` с `{"weapon": "punchChest", "count": 1}`:
     - ответ содержит свежий timestamp удара / обновленные `meleeTimestamps`;
     - сразу следующий `GET /api/v1/live/boss` (даже без `force=true`!) возвращает непустой свежий `meleeTimestamps.lastPunchChestTime`, а не старый закэшированный срез;
     - `BossWorker.melee_ready_at["punchChest"]` обновляется в будущее (авто-рукопашка не бьет повторно в КД).
6. **Новые игровые иконки делюг:**
   - Файлы `web/static/assets/icons/spit_balanda.webp` и `web/static/assets/icons/throw_yeast.webp` существуют, являются валидными изображениями `RGBA` (проверка через `PIL.Image`, наличие прозрачности и отсутствие сплошного красного фона по углам), и подключены в `web/static/index.html` вместо `<svg>`.
7. **Очередь автоатаки боссов и Just-in-Time докуп ключей (`workers/boss_worker.py`):**
   - Босс в очереди с `dailyWins=2/7` и `missingKeysCount=0` -> атакуется без покупки ключей.
   - Босс в очереди с `dailyWins=2/7` и `missingKeysCount=1` -> покупается ровно `1` ключ и сразу вызывается `start_battle`.
   - Босс в очереди с `dailyWins=2/7` и `missingKeysCount=3` -> покупается ровно `3` ключа (при достаточном балансе) и сразу вызывается `start_battle` (не больше `3`, никакой массовой закупки!).
   - Босс в очереди с `dailyWins=7/7` -> `0` покупок ключей, переход к следующему боссу в очереди.
   - Если после покупки ключей `start_battle` вернул ошибку -> на следующем тике `run_cycle()` повторной покупки ключей для этого босса **не происходит** (Anti-Drain Guard).
8. **Полный регрессионный прогон:**
   - `node --check web/static/app.js && node --check web/static/sw.js && node --check web/static/admin/admin.js`
   - `python -m pytest -q tests/` -> `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Read-only диагностика через Chrome DevTools MCP (`--remote-debugging-port=9222`)**:
  - Подключиться к открытой игре, проверить живые структуры `/api/boss/bootstrap`, `/api/boss/list`, `/api/boss/weapons`, `/api/clothing/inventory` (включая реальное состояние сета «Ураган» и ключей боссов), а также найти оригинальные иконки «Плевать в баланду» и «Кидать дрожжи».
- [ ] **Шаг 2. Фикс Singleflight GZip + исправление текста уведомлений и счетчика сетов**:
  - Очистить `content-encoding`/`content-length` в `client/http_client.py:_clone_httpx_response()`.
  - Убрать дублирование комплекта и заныканного шмота в `workers/boss_worker.py:format_boss_victory_message()` и `core/drop_parser.py:format_boss_rewards_inline(include_drops=False)`.
  - Устранить причину скачка счетчика сета (`14/34 -> 15/34 -> 19/34`), запретить перезапись исторического прогресса в `GET /api/v1/notifications`, обеспечить свежий `after_inv` при `claim_reward` и исправить отступ `stash` в `normalize_drop_item()`.
- [ ] **Шаг 3. Фикс Примерочной для наколок/шмота, ручных таймеров рукопашки и новых иконок делюг**:
  - Починить `isWardrobePreviewableReward` / `openFittingRoom` / `openItemPreviewModal` в `web/static/app.js` (открывать Примерочную для наколок, шмота и хат; блокировать для нычек и заныканного шмота).
  - Починить запуск таймеров рукопашки после ручного удара в `web/routes.py` (`action_boss_hit`, `get_live_boss`), `workers/boss_worker.py` и `web/static/app.js` (мгновенный старт таймера + инвалидация `LiveStateHub` + `loadBoss(true)` + синхронизация `melee_ready_at`).
  - Сохранить очищенные от красного фона игровые `.webp` иконки `spit_balanda.webp` и `throw_yeast.webp`, подключить их в `web/static/index.html` и `web/static/app.js`, синхронно обновить `ASSET_VERSION = "20261201_01"` и `sw.js` (`prisonbot-assets-v58`).
- [ ] **Шаг 4. Нормализация очереди боссов и Just-in-Time автодокуп ключей**:
  - Устранить причину, по которой покупались ключи, но босс `2/7` не атаковался; внедрить строгий двухфакторный Just-in-Time докуп (ровно `missing_keys` строго перед атакой доступного по лимитам босса) + Anti-Drain Guard (per `account_id`).
- [ ] **Шаг 5. Тестирование, `RELEASE_NOTES.md` и проверка чистоты**:
  - Написать `tests/test_pre_phase2_fixes.py`, обновить затронутые тесты и `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
  - Прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`), очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете расписать найденные первопричины по каждому из 5 пунктов (включая причину скачка `15/34 -> 19/34` и причину списания рублей без атаки босса), перечень внесенных исправлений, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_pre_phase2_fixes.py tests/test_boss_keys_and_stashed_gear.py tests/test_boss_worker.py tests/test_drop_parser.py tests/test_ui_theme.py tests/test_web_api.py -k "not slow"
python -m pytest -q tests/
git status --short
```