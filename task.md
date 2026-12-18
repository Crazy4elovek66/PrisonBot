# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 2.5 - СИНХРОНИЗАЦИЯ И ПЛАВНОСТЬ АДМИНКИ, ЭСТЕТИКА БЕЙДЖА «ПОЛНАЯ ФРАЗА» И АВТОМАТИЧЕСКОЕ ОПОВЕЩЕНИЕ ОЧЕРЕДИ WAITLIST

Ты выступаешь в роли Senior Python / FastAPI / PostgreSQL / Frontend Systems Engineer. Твоя задача - довести админ-панель и систему управления слотами/очередью до продакшен-стандарта:
1. Исправить рассинхронизацию и смешивание статусов в карточке «Аккаунты платформы» (четко отделить `active`, `paused`, `pending_auth` и `waitlisted`).
2. Сделать админку плавной и отзывчивой без лишней нагрузки на VPS (`1 vCPU / 2 ГБ RAM`): убрать лишние и дублирующиеся polling-запросы, добавить diff-защиту от лишних перерисовок DOM и короткий кэш тяжелых агрегаций `/overview`.
3. Исправить визуальный перенос бейджа «Полная фраза» в разделе «Мысль персонажа».
4. Замкнуть цикл очереди `waitlisted`: при любом освобождении слота (автоочистка `pending_auth` через 1 час, удаление пользователя или расширение лимита слотов) автоматически продвигать следующих из очереди и отправлять им уведомление в Telegram с кнопкой открытия приложения и предупреждением про 1 час на вход.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Проблемы, выявленные по коду и продакшену:**
  1. **Некорректный подсчет «Аккаунты платформы» (`29 / 46`, «ожидание входа: 17»):** в `core/db/accounts_repo.py::get_account_classification_stats()` счетчик `pending_auth_accounts` считается как `registered_accounts - authorized_accounts`, смешивая в одну цифру реальных `pending_auth` (2 чел.), очередь `waitlisted` (15 чел.) и заблокированных без сессии.
  2. **Лишняя нагрузка и микролаги админки:**
     - `loadOverview()` в `web/static/admin/admin.js` на каждом 12-секундном авто-тике безусловно дергает `GET /appearance` и `GET /feature-flags`, даже если открыта другая вкладка.
     - На вкладке «Система» параллельно работают `_autoRefreshTimerId` (12 с) и `_telemetryTimerId` (20 с), вызывая тяжелый `GET /system` вдвое чаще нужного.
     - На каждый тик таблицы и карточки (`renderModules`, `renderGuards`, `loadAdminAccounts`, `renderAdminTelemetry`, `renderStatusGuardUsersTable`) полностью переписывают `innerHTML` и пересоздают обработчики, даже если данные не изменились.
     - В `web/admin_routes.py::get_admin_overview` на каждый 12-секундный запрос заново выполняются тяжелые SQL-агрегации (`collect_global_candidates_summary` и др.) без короткого кэша.
  3. **Бейдж «Полная фраза» в «Мысль персонажа»:** у `.admin-sg-mode-badge` в `web/static/admin/admin.css` отсутствует `white-space: nowrap`, из-за чего длинный текст переносится на две строки внутри овальной капсулы (`border-radius: 999px`) и выбивается из стиля рядом с «Подпись» и «Админ».
  4. **Выгорание очереди `waitlisted` впустую:**
     - `cleanup_stale_pending_auth_accounts()` вызывает `promote_next_from_waitlist()`, который переводит аккаунт в `pending_auth` и ставит `waitlist_notified_at = now`, но **не отправляет уведомление в Telegram**. Пользователь не знает, что его очередь подошла, и через 1 час (`PENDING_AUTH_TTL_SECONDS = 3600`) удаляется навсегда.
     - При удалении аккаунта (`DELETE /api/v1/admin/accounts/{account_id}`) и при расширении лимита слотов (`POST /api/v1/admin/slots/config`) очередь `waitlisted` автоматически не продвигается и не оповещается.
- **Бизнес-правила:**
  - Время на вход и авторизацию для всех `pending_auth` (и прямых, и продвинутых из `waitlisted`) остается **ровно 1 час (`PENDING_AUTH_SLOT_TTL_SECONDS = 3600`)** - параметр настраивается через конфиг.
  - Как только слот освобождается (автоочистка по таймеру, удаление пользователя или расширение лимита слотов), система сразу продвигает доступное число пользователей из `waitlisted` (по `priority_score DESC, waitlist_joined_at ASC, id ASC`) и отправляет каждому уведомление в Telegram с кнопкой WebApp. Если пользователь не авторизуется за 1 час - автоочистка удаляет его и продвигает + оповещает следующего.
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js` и каталог `storage/`.
  - **Ноль эмодзи** в админ-панели (`web/static/admin/*` и `web/templates/admin.html`).
  - Не ломать существующие контракты API админки, `ProxyPool`, формат времени `дд.мм ЧЧ:ММ` и текущие тесты.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) строго запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `core/db/accounts_repo.py` (точная классификация аккаунтов по статусам БД, единая функция оповещения продвинутого из `waitlisted` в Telegram и хелпер `promote_available_waitlist_slots`)
  - `web/admin_routes.py` (передача точных счетчиков и `slots` в `/overview`, короткий 5-секундный кэш на тяжелые read-only сводки `/overview` с инвалидацией при мутациях, авто-продвижение и оповещение `waitlisted` при `DELETE /accounts/{id}` и увеличении лимита в `POST /slots/config`, передача `pending_auth_expires_in_sec` в `GET /accounts`)
  - `web/static/admin/admin.js` (синхронизация карточки «Аккаунты платформы», удаление лишних запросов из `loadOverview()` и дублирующего `_telemetryTimerId`, diff-проверка перед перерисовкой DOM, отображение оставшегося времени слота для `pending_auth`)
  - `web/static/admin/admin.css` (однострочная эстетичная капсула для `.admin-sg-mode-badge`, `.admin-sg-sync-badge`, `.admin-sg-paused-tag`)
  - Тесты: `tests/test_admin_panel.py`, `tests/test_admin_observability.py`, профильные тесты слотов/очереди (`tests/test_phase3a_multiuser_auth_and_slots.py` или отдельный блок в `tests/test_admin_panel.py`)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Прямая синхронизация карточки «Аккаунты платформы» (`core/db/accounts_repo.py`, `web/admin_routes.py`, `web/static/admin/admin.js`)

1. **В `core/db/accounts_repo.py::get_account_classification_stats()`:**
   - Считать статусы строго по реальным значениям `Account.status` (исключая `deleted`, `deleting`):
     - `registered_accounts`: всего не удаленных аккаунтов;
     - `authorized_accounts`: с валидной `SessionData`;
     - `active_accounts`: активные с валидной сессией, без паузы (`status == 'active'`, не в `paused_cfg_ids` и `subscription_paused_at IS NULL`);
     - `paused_accounts`: на паузе (`BotConfig.is_paused == True` или `status == 'paused'` или `subscription_paused_at IS NOT NULL`);
     - `pending_auth_accounts`: **строго** `Account.status == "pending_auth"`;
     - `waitlisted_accounts`: **строго** `Account.status == "waitlisted"`;
     - `suspended_accounts`: **строго** `Account.status == "suspended"`.
2. **В `web/admin_routes.py::get_admin_overview()` и `get_admin_accounts()`:**
   - Возвращать все поля классификации (`accounts_total`, `authorized_accounts`, `active_accounts`, `paused_accounts`, `pending_auth_accounts`, `waitlisted_accounts`, `suspended_accounts`) и актуальный объект `slots` (`get_slot_capacity_stats(engine=engine)`).
   - В `get_admin_accounts()` дополнительно возвращать для каждого `pending_auth` аккаунта поле `pending_auth_expires_in_sec` (сколько секунд осталось до автоочистки по 1-часовому TTL `PENDING_AUTH_SLOT_TTL_SECONDS`, отсчитанному от `waitlist_notified_at` или `max(created_at, terms_accepted_at)`).
3. **В `web/static/admin/admin.js`:**
   - Карточка «Аккаунты платформы» в `loadOverview()` должна отображать актуальные синхронизированные данные:
     - крупное значение: `${accAct} / ${accTot}` (плюс в подписи слоты и точная разбивка: `Слоты: ${slotsUsed}/${slotsMax} | На паузе: ${accPaused} | Ждут входа: ${accPend} | Очередь: ${accWait}`).
   - Обновлять бейдж вкладки `#tab-cnt-users` из единого источника (`accounts_total` / `accounts.length`).
   - В таблице «Пользователи и слоты» для `pending_auth` аккуратно дописывать остаток таймера (например, `осталось 42 мин.`), чтобы было прозрачно видно, когда слот освободится.

### 3.2. Отзывчивость и плавность админки без лишней нагрузки на VPS (`web/static/admin/admin.js`, `web/admin_routes.py`)

1. **Убрать лишний и дублирующийся polling в `web/static/admin/admin.js`:**
   - Из `loadOverview()` убрать безусловные вызовы `loadAdminAppearance()` и `loadAdminFeatureFlags()`. Загружать их один раз при первичном входе в панель (`showAppView` / стартовая инициализация) и при явном переключении на вкладку `modules`.
   - Удалить дублирующий таймер `_telemetryTimerId` (20 с) - вкладка `system` уже обновляется единым `_autoRefreshTimerId` (`refreshActiveAdminTab`), когда она активна.
   - На вкладке `users` в тихом автообновлении не дергать `loadAdminChannelSub()` каждые 12 секунд (достаточно грузить при открытии вкладки, после сохранения/проверки подписки и при ручном нажатии «Обновить»).
2. **Diff-защита DOM от пустых перерисовок (`web/static/admin/admin.js`):**
   - Добавить легковесный кэш сигнатур `_adminRenderSigs = {}` (например `JSON.stringify` данных перед рендером).
   - В `renderModules`, `renderGuards`, `renderStatusGuardUsersTable`, `renderAdminTelemetry`, `renderProxyPoolStatus` и рендере таблицы `loadAdminAccounts`: если новая сигнатура совпадает с предыдущей - **пропускать перерисовку DOM** (`return`), не ломая hover, выделение текста, открытый `<select>` и не нагружая браузер.
3. **Короткий кэш тяжелых агрегаций на бэкенде (`web/admin_routes.py`):**
   - Ввести потокобезопасный (в рамках event loop) короткий TTL-кэш (`6.0` сек) для `collect_global_candidates_summary(engine)` в `get_admin_overview()`, чтобы 12-секундный polling админки не гонял лишние `COUNT` по ~10,000 строк `tracked_candidates`.
   - При любой мутации аккаунтов/слотов/модулей в `admin_routes.py` (переключение модулей, `master-switch`, `delete_admin_account`, `post_admin_slots_config`, `post_admin_account_action`, `post_admin_promote_next`) сбрасывать кэш, чтобы интерфейс мгновенно видел изменения.

### 3.3. Эстетика бейджа «Полная фраза» (`web/static/admin/admin.css`)

- В `web/static/admin/admin.css` обновить стили `.admin-sg-mode-badge`, `.admin-sg-sync-badge`, `.admin-sg-paused-tag`:
  - задать `display: inline-flex; align-items: center; justify-content: center; white-space: nowrap; padding: 3px 9px; line-height: 1.2;` (и `vertical-align: middle;`).
  - убедиться, что в `.admin-sg-users-table` колонка `РЕЖИМ` не сжимает бейдж до переноса строки - «Полная фраза» должна всегда рендериться в одну аккуратную строку, визуально идентичную «Подпись» и «Админ».

### 3.4. Замкнутый цикл очереди `waitlisted` и обязательное оповещение в Telegram (`core/db/accounts_repo.py`, `web/admin_routes.py`)

1. **Единая функция уведомления `notify_waitlist_promoted_user(account)` в `core/db/accounts_repo.py`:**
   - Получает бота (`bot_context.bot` или через `runtime_registry`, с безопасным fallback на Telegram Bot API по `PUBLIC_BOT_TOKEN` / `TG_BOT_TOKEN` через `httpx.AsyncClient(timeout=8.0)`, если `bot` не привязан).
   - Формирует понятное сообщение в HTML без длинных тире:
     - текст: `"Для вас освободился слот в Общак Боте! Откройте приложение и подключите игровой аккаунт в течение 1 часа, иначе слот автоматически перейдет следующему пользователю в очереди."`
     - при наличии `settings.WEBAPP_PUBLIC_URL` (начинается с `http`) прикрепляет инлайн-кнопку `Открыть Общак` (`WebAppInfo` / `build_welcome_keyboard`).
   - В тестах (`PYTEST_CURRENT_TEST` без явно переданного мок-бота) не ходит в реальную сеть Telegram, все сетевые ошибки перехватывает с `logger.warning(...)` (не роняя транзакцию БД).
2. **Единый хелпер `promote_available_waitlist_slots(engine=None, *, max_active_slots=None, notify=True, bot=None) -> List[Dict[str, Any]]` в `core/db/accounts_repo.py`:**
   - Проверяет `free_slots_left` через `get_slot_capacity_stats(engine=engine, cleanup_stale=False)`.
   - Пока `free_slots_left > 0`, вызывает `promote_next_from_waitlist(engine=engine, max_active_slots=max_active_slots)`.
   - Для каждого продвинутого аккаунта (если `notify=True`) вызывает `await notify_waitlist_promoted_user(promoted, bot=bot)` и логирует `[WAITLIST_PROMOTE] account_id=... tg_id=... notified=...`.
   - Возвращает список словарей по продвинутым аккаунтам (`id`, `owner_tg_id`, `owner_username`, `status`, `tier`, `notified`).
3. **Подключить `promote_available_waitlist_slots()` во все точки освобождения слотов:**
   - В `core/db/accounts_repo.py::cleanup_stale_pending_auth_accounts()`: заменить текущий цикл без уведомлений на `await promote_available_waitlist_slots(engine=eng, notify=True)`.
   - В `web/admin_routes.py::delete_admin_account()`: после `purge_account_completely` вызвать `await promote_available_waitlist_slots(engine=engine, notify=True)` и вернуть `promoted_from_waitlist` в ответе (плюс обновленные `slots`).
   - В `web/admin_routes.py::post_admin_slots_config()`: если `max_active_user_slots` увеличился и появились свободные слоты (`free_slots_left > 0`), вызвать `await promote_available_waitlist_slots(engine=engine, notify=True)` и вернуть `promoted_from_waitlist` и обновленные `slots`.
   - В `web/admin_routes.py::post_admin_promote_next()`: переиспользовать `notify_waitlist_promoted_user()` вместо дублирования кода отправки.
   - Убедиться, что при истечении 1 часа (`PENDING_AUTH_SLOT_TTL_SECONDS = 3600`) от `waitlist_notified_at` аккаунт в `pending_auth` (в том числе с `Оферта: Нет`) гарантированно удаляется и сразу продвигается + оповещается следующий в очереди.

---

## 4. ТЕСТИРОВАНИЕ

Обязательные новые и регрессионные тесты:

1. **Классификация аккаунтов и `/overview`:**
   - Создать в тестовой БД набор аккаунтов: активный с сессией, на паузе, `pending_auth` (без сессии), `waitlisted` (2 шт.).
   - Проверить, что `get_account_classification_stats()` и `GET /api/v1/admin/overview` возвращают **раздельно** `pending_auth_accounts == 1` и `waitlisted_accounts == 2` (не складывая их в `pending_auth_accounts == 3`), а также корректный блок `slots`.
2. **Замкнутый цикл очереди `waitlisted` + уведомления:**
   - При `cleanup_stale_pending_auth_accounts()` с просроченным (> 3600 с) `pending_auth` (включая `terms_accepted_at=None`) аккаунт удаляется, следующий `waitlisted` переводится в `pending_auth` с `waitlist_notified_at`, и для него вызывается отправка уведомления в Telegram с кнопкой WebApp.
   - При `DELETE /api/v1/admin/accounts/{id}` (удаление активного пользователя при наличии `waitlisted`) следующий из очереди автоматически продвигается и получает уведомление.
   - При увеличении лимита в `POST /api/v1/admin/slots/config` (например с `1` до `3` при 2 пользователях в `waitlisted`) оба пользователя автоматически продвигаются и получают уведомление.
3. **Эстетика и чистота фронтенда админки:**
   - Проверить в `web/static/admin/admin.css` наличие `white-space: nowrap` для `.admin-sg-mode-badge`.
   - Проверить `node --check web/static/admin/admin.js web/static/app.js web/static/js/*.js`.
   - Проверить `test_release_notes_neutral_and_admin_zero_emoji` (ноль эмодзи в админке и отсутствие запрещенных слов в `RELEASE_NOTES.md`).
4. **Полный прогон:**
   - Запустить целевые тесты и полный параллельный прогон `python -m pytest -n auto -q tests/` (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `core/db/accounts_repo.py`, `web/admin_routes.py`, `web/static/admin/admin.js`, `web/static/admin/admin.css` и `tests/test_admin_panel.py`.
- [ ] Обновить `core/db/accounts_repo.py`: разделить `pending_auth_accounts` и `waitlisted_accounts` в `get_account_classification_stats()`, реализовать `notify_waitlist_promoted_user()` и `promote_available_waitlist_slots()`, подключить их в `cleanup_stale_pending_auth_accounts()`.
- [ ] Обновить `web/admin_routes.py`: передавать точные статусы и `slots` в `/overview`, добавить 6-секундный кэш на `collect_global_candidates_summary` с инвалидацией, добавить `pending_auth_expires_in_sec` в `/accounts`, подключить `promote_available_waitlist_slots()` в `delete_admin_account`, `post_admin_slots_config` и `post_admin_promote_next`.
- [ ] Обновить `web/static/admin/admin.js` (точная карточка «Аккаунты платформы», удаление лишних запросов и `_telemetryTimerId`, diff-проверка перед перерисовкой DOM, таймер для `pending_auth`) и `web/static/admin/admin.css` (однострочный бейдж `.admin-sg-mode-badge` с `white-space: nowrap`).
- [ ] Дополнить тесты и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, без запрещенных слов).
- [ ] Запустить проверки и полный прогон:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_admin_panel.py tests/test_admin_observability.py tests/test_phase3a_multiuser_auth_and_slots.py tests/test_versioning.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js` и `storage/` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.