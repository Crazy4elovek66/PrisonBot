# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОБЯЗАТЕЛЬНАЯ ПОДПИСКА НА КАНАЛ @OBWAK_CHANNEL (ТУМБЛЕР В АДМИНКЕ, ПОШАГОВЫЙ ОНБОРДИНГ, ФОНОВЫЙ МОНИТОР, ПАУЗА И АВТО-УДАЛЕНИЕ ЧЕРЕЗ 3 СУТОК)

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / Aiogram / SQLAlchemy 2.0 Async / PostgreSQL 18 / APScheduler / Vanilla JS / Telegram Mini Apps SDK / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, 2 ГБ VPS, `662 passed`):**
- Создан официальный канал проекта `@obwak_channel` (`https://t.me/obwak_channel`), бот `@obwak_bot` уже добавлен в администраторы канала и имеет право проверять участников через Bot API (`getChatMember`).
- В системе уже есть таблица `platform_settings` в PostgreSQL 18 (персистентные настройки платформы), многошаговый онбординг (`Оферта -> Авторизация`) и выверенная логика полного удаления аккаунта.
- Требуется реализовать целостную систему контроля подписки на канал `@obwak_channel` с единым тумблером Вкл/Выкл в админке:
  1. **Пошаговый первый запуск (онбординг):** `Шаг 1: Оферта -> Шаг 2: Обязательная подписка на @obwak_channel с автопроверкой -> Шаг 3: Вход в игровую сессию (Номер / QR / initData)`.
  2. **Глобальный фоновый монитор подписок:** периодически проверяет подписку у всех пользователей; при отписке (и для уже существующих неподписанных пользователей после включения тумблера) ставит аккаунт на полную паузу (`0` запросов в игру), шлет уведомление в Telegram-чат с кнопками и показывает блокирующее оповещение в WebApp (в стиле баннера техработ) с автопроверкой.
  3. **Мгновенный возврат в работу:** как только пользователь подписывается (из кнопки в чате, из WebApp или при следующей проверке монитора) - аккаунт сразу автоматически снимается с паузы и возвращается в работу.
  4. **Защита от «висяков» (3 суток):** если аккаунт стоит на паузе без подписки `>= 72 часов` (3 суток) - система автоматически полностью удаляет этого пользователя (по полному пайплайну удаления) и отправляет прощальное уведомление.

**Жесткие ограничения и защита от регрессий:**
- **Неприкосновенность администратора:** аккаунт администратора (`account.id == 1` или `tg_user_id == settings.ADMIN_TG_ID`) **НИКОГДА** не блокируется гейтом подписки, не ставится на паузу и не удаляется авто-очисткой.
- **Fail-open при сбоях Telegram API:** если `getChatMember` вернул сетевую ошибку, таймаут, `429 Too Many Requests` или ошибку прав бота (`ChatAdminRequired`/`Forbidden`), система **НЕ имеет права** ставить пользователей на паузу или удалять их (логирует предупреждение, отправляет дедуплицированный алерт админу и пропускает цикл). Пауза ставится **только** при явном статусе отсутствия подписки (`left`, `kicked` или `restricted` с `is_member=False`).
- **Дефолт и совместимость тестов:** по умолчанию при отсутствии ключа в `platform_settings` тумблер `channel_sub_required` имеет значение `false` (чтобы все существующие `662` теста работали без регрессий; после деплоя админ включает тумблер в админке, что сразу запускает проверку всех текущих пользователей).
- **Чистота админки и релиз-нотов:** в админ-панели строго **0 эмодзи**, в `RELEASE_NOTES.md` (`<!-- bump: minor -->`) и commit-сообщении - нейтральные пользовательские формулировки (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис всех измененных JS через `node --check` и актуальность `ASSET_VERSION` / `sw.js`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Персистентные настройки и поля БД (`core/models.py`, `core/db/migrations.py`, `core/db/accounts_repo.py`)
1. В `Account` (`core/models.py`) и идемпотентные миграции (`core/db/migrations.py`) добавить колонки:
   - `subscription_paused_at`: `DateTime(timezone=True)`, `nullable=True` - время постановки аккаунта на паузу из-за отсутствия подписки на канал (точка отсчета для 72-часового таймера авто-удаления; `None`, если паузы по подписке нет).
   - `subscription_notified_at`: `DateTime(timezone=True)`, `nullable=True` - время отправки последнего Telegram-уведомления о паузе (защита от повторного спама).
2. В `platform_settings` (используя существующие `get_platform_setting` / `set_platform_setting`) хранить конфигурацию проверки подписки (переживает любые рестарты и деплои):
   - `channel_sub_required`: `"true"` / `"false"` (единый тумблер Вкл/Выкл, по умолчанию `"false"`).
   - `channel_sub_username`: строка вида `"@obwak_channel"` (по умолчанию `"@obwak_channel"`).
   - `channel_sub_url`: строка вида `"https://t.me/obwak_channel"` (по умолчанию `"https://t.me/obwak_channel"`).
   - `channel_sub_grace_hours`: число часов до авто-удаления (по умолчанию `"72"`, т.е. 3 суток).

### 1.2. Сервис проверки и фоновый монитор подписок (`core/channel_subscription.py`, `core/lifecycle_manager.py`, `bot/handlers.py`)
1. Создать единый сервис `ChannelSubscriptionService` (`core/channel_subscription.py`):
   - `get_settings()` / `update_settings(enabled, channel_username, channel_url)`: чтение/запись в `platform_settings`.
     - При **включении** тумблера (`False -> True`): немедленно запускает фоновый цикл `run_global_subscription_audit()` (через `asyncio.create_task`), чтобы все текущие неподписанные пользователи сразу получили паузу и уведомления.
     - При **выключении** тумблера (`True -> False`): автоматически снимает с паузы всех пользователей, у которых `subscription_paused_at IS NOT NULL`, и возвращает их воркеры в работу.
   - `check_member_status(tg_user_id, force=False) -> Literal["subscribed", "unsubscribed", "error"]`:
     - Вызывает Bot API `getChatMember(chat_id=channel_username, user_id=tg_user_id)` через активный экземпляр бота (или `httpx` к Bot API, если бот не передан).
     - Статусы `member`, `administrator`, `creator` (и `restricted` при `is_member=True`) -> `"subscribed"`.
     - Статусы `left`, `kicked` (и `restricted` при `is_member=False`) -> `"unsubscribed"`.
     - Любые ошибки сети, `429`, неверный токен или отсутствие прав админа у бота -> `"error"` (строгий fail-open!).
     - Короткий in-memory кэш (60 сек для `"subscribed"`, сбрасывается при `force=True`).
   - `pause_account_for_subscription(account_id, tg_user_id)`:
     - Останавливает все воркеры и задачи планировщика аккаунта через `LifecycleManager.stop_account(account_id)` (0 запросов в игру!).
     - Ставит `status="paused"`, `subscription_paused_at=now_utc`, `subscription_notified_at=now_utc` в БД.
     - Отправляет пользователю в Telegram-чат сообщение:
       *«Работа бота приостановлена: вы не подписаны на канал @obwak_channel. Чтобы продолжить пользоваться ботом, подпишитесь на канал и нажмите кнопку проверки ниже. Если не возобновить подписку в течение 3 суток, аккаунт будет автоматически удален из системы.»*
       с двумя inline-кнопками:
       - URL-кнопка: **«Подписаться на @obwak_channel»** (`https://t.me/obwak_channel`)
       - Callback-кнопка: **«Я подписался - проверить»** (`callback_data="channel_sub_check"`)
     - Отправляет SSE-событие `subscription_status` в `StateHub` для этого `account_id`, чтобы открытый WebApp мгновенно показал окно паузы.
   - `resume_account_after_subscription(account_id, tg_user_id, notify_user=True)`:
     - Сбрасывает `subscription_paused_at=None`, `subscription_notified_at=None`, ставит `status="active"` в БД.
     - Запускает воркеры аккаунта через `LifecycleManager.start_account(account_id)`.
     - При `notify_user=True` отправляет короткое сообщение в Telegram: *«Подписка на @obwak_channel подтверждена! Бот снова запущен в работу.»*
     - Отправляет SSE-событие `subscription_status` (`paused=False, subscribed=True`) в `StateHub`, чтобы открытый WebApp мгновенно скрыл окно паузы.
   - `delete_expired_unsubscribed_account(account_id, tg_user_id)`:
     - Вызывает **единую каноническую функцию полного удаления аккаунта** (ту же, что используется в `DELETE /admin/accounts/{account_id}` - вынести/переиспользовать общую helper-функцию `purge_account_completely(...)`, чтобы гарантированно останавливались воркеры, очищались `StateHub`/SSE, онбординг, тикеты и каскадно БД).
     - Отправляет пользователю одно прощальное сообщение в Telegram: *«Ваш аккаунт был автоматически удален из системы, так как подписка на канал @obwak_channel отсутствовала более 3 суток. Вы всегда можете подключиться заново после подписки.»*
   - `run_global_subscription_audit()`:
     - Регистрируется в `core/lifecycle_manager.py` как **единая глобальная задача** `global_channel_subscription_audit` с интервалом раз в **10 минут**.
     - Защищена `asyncio.Lock` от параллельного наложения циклов.
     - Если тумблер выключен -> сразу выходит (`0` запросов).
     - Проходит по всем не-админским аккаунтам (`id != 1`, `tg_user_id != ADMIN_TG_ID`, `tg_user_id IS NOT NULL`, `status IN ("active", "paused")`) с мягкой паузой `0.15` сек между запросами к Bot API:
       - Активный (`subscription_paused_at is None`) + `"unsubscribed"` -> `pause_account_for_subscription(...)`.
       - На паузе (`subscription_paused_at is not None`) + `"subscribed"` -> `resume_account_after_subscription(...)`.
       - На паузе (`subscription_paused_at is not None`) + `"unsubscribed"` -> если `(now_utc - subscription_paused_at) >= timedelta(hours=grace_hours)` -> `delete_expired_unsubscribed_account(...)`.
       - При `"error"` -> пропускает аккаунт без каких-либо санкций.
   - `verify_user_now(tg_user_id) -> dict`:
     - Принудительно (`force=True`) проверяет подписку пользователя.
     - Если `"subscribed"` и аккаунт был на паузе (`subscription_paused_at is not None`) -> мгновенно вызывает `resume_account_after_subscription(...)`.
2. **Обработчик inline-кнопки в `bot/handlers.py`:**
   - Добавить `@public_bot_router.callback_query(F.data == "channel_sub_check")`:
     - Вызывает `channel_subscription_service.verify_user_now(callback.from_user.id)`.
     - Если подписался -> отвечает `callback.answer("Подписка подтверждена! Бот запущен.", show_alert=False)` и обновляет текст сообщения (убирает кнопки).
     - Если еще не подписан -> `callback.answer("Подписка на @obwak_channel пока не найдена. Подпишитесь и нажмите снова.", show_alert=True)`.

### 1.3. Пошаговый онбординг `Оферта -> Подписка -> Вход` и API (`web/routers/accounts.py`, `web/routers/system.py`, `web/static/js/onboarding.js`)
1. **Бэкенд-гейты (`web/routers/accounts.py`, `web/routers/system.py`):**
   - В `GET /api/v1/account/me` и `GET /api/v1/onboarding/status` возвращать поля:
     - `channel_sub_required`: `bool`
     - `channel_subscribed`: `bool`
     - `channel_username`: `str` (`"@obwak_channel"`)
     - `channel_url`: `str` (`"https://t.me/obwak_channel"`)
     - `subscription_paused`: `bool`
     - `subscription_paused_at`: `Optional[str]`
     - `subscription_delete_in_sec`: `Optional[int]` (сколько секунд осталось до 3-суточного авто-удаления)
     - `onboarding_step`: строго в порядке `"offer"` -> `"subscribe_channel"` (если `channel_sub_required` и не подписан, не админ) -> `"choose_method"` / `"waiting_code"` / `"waiting_2fa"` / `"waiting_qr"` / `"connecting_game"` -> `"completed"`.
   - В `POST /api/v1/onboarding/phone/start`, `POST /api/v1/account/connect/tg/qr/start` и `POST /api/v1/account/connect/game/initdata` добавить серверную проверку: если `channel_sub_required == True` и пользователь (не админ) не подписан -> возвращать `403 {"detail": "subscription_required", "channel_url": ...}`.
   - Добавить эндпоинт `POST /api/v1/account/subscription/check` (доступен авторизованному по `initData` пользователю, включая `pending_auth` и `paused` аккаунты): вызывает `verify_user_now(tg_user_id)` и возвращает `{ "subscribed": bool, "resumed": bool, "channel_url": str, "channel_username": str }`.
   - В `GET /api/v1/state` (`web/routers/system.py`) отдавать объект `subscription_gate`: `{ "required": bool, "paused": bool, "channel_username": str, "channel_url": str, "delete_in_sec": Optional[int] }`.
2. **Фронтенд: пошаговый онбординг (`web/static/js/onboarding.js`, `web/static/styles.css`):**
   - Переработать первый этап запуска в наглядный пошаговый экран с индикатором шагов:
     - **Этап 1.1:** Пользовательское соглашение (оферта) -> кнопка «Принять».
     - **Этап 1.2 (если тумблер включен):** Подписка на канал `@obwak_channel`:
       - Понятный текст, почему нужна подписка (новости, обновления и статус бота).
       - Кнопка **«Подписаться на @obwak_channel»** (вызывает `Telegram.WebApp.openTelegramLink(channel_url)` с фоллбэком `window.open`).
       - Кнопка **«Я подписался - проверить»** (вызывает `POST /api/v1/account/subscription/check`).
       - **Автопроверка при возврате:** слушатель `visibilitychange` / `focus` автоматически дергает `POST /api/v1/account/subscription/check`, как только пользователь вернулся из канала в WebApp - при успехе экран сам без лишних кликов переходит к Этапу 2 (вход в игровую сессию).
     - **Этап 2:** Вход в игровую сессию (Номер телефона / QR / `initData`) - без каких-либо поломок.
3. **Фронтенд: окно паузы при отписке в WebApp (`web/static/index.html`, `web/static/js/onboarding.js` / `web/static/app.js`, `web/static/js/live_sse.js`):**
   - Если у уже подключенного пользователя `subscription_paused === true` (получено из `/api/v1/state`, `/api/v1/account/me` или SSE-события `subscription_status`):
     - Поверх интерфейса отображается аккуратное блокирующее оповещение (по стилю аналогичное оверлею недоступности игрового сервера):
       - Заголовок: *«Бот поставлен на паузу»*
       - Текст: *«Для продолжения работы подпишитесь на канал @obwak_channel. После подписки бот автоматически вернется в работу. При отсутствии подписки более 3 суток аккаунт будет удален.»*
       - Индикатор оставшегося времени до удаления (если есть `delete_in_sec`).
       - Кнопка **«Подписаться на @obwak_channel»** (`openTelegramLink`) + кнопка **«Проверить подписку»**.
       - **Автопроверка по `visibilitychange`:** как только человек перешел в канал, подписался и вернулся в WebApp -> оверлей сам проверяет подписку, запускает бота и исчезает!

### 1.4. Управление в админ-панели (`web/admin_routes.py`, `web/static/admin/index.html`, `web/static/admin/admin.js`)
1. Добавить эндпоинты (под админ-авторизацией):
   - `GET /api/v1/admin/channel-subscription` -> возвращает `{ enabled, channel_username, channel_url, grace_hours, paused_count, last_audit_at }`.
   - `POST /api/v1/admin/channel-subscription` -> сохраняет `{ enabled, channel_username, channel_url }` в `platform_settings`; при включении сразу запускает проверку текущих пользователей, при выключении снимает подписочные паузы.
   - `POST /api/v1/admin/channel-subscription/check-now` -> принудительно запускает цикл `run_global_subscription_audit()` и возвращает статистику (`checked`, `paused`, `resumed`, `deleted`, `errors`).
2. В `web/static/admin/index.html` и `web/static/admin/admin.js` (строго **без эмодзи**):
   - Добавить компактный блок **«Обязательная подписка на канал»** с тумблером Вкл/Выкл, полем `@obwak_channel`, счетчиком аккаунтов на паузе и кнопкой «Проверить сейчас».
   - В таблице «Пользователи и слоты» для аккаунтов с `subscription_paused_at != None` выводить статус `Пауза - нет подписки (удаление через X ч.)`.

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые и изменяемые файлы
- `core/models.py`, `core/db/migrations.py` - поля `subscription_paused_at`, `subscription_notified_at` в таблице `accounts`.
- `core/channel_subscription.py` (новый) - `ChannelSubscriptionService`, работа с `getChatMember`, пауза, авто-возобновление, 72-часовое авто-удаление, глобальный аудит.
- `core/lifecycle_manager.py` - регистрация глобальной задачи `global_channel_subscription_audit` (раз в 10 мин) и проверка `subscription_paused_at is None` при старте аккаунтов (чтобы после рестарта сервиса аккаунты на подписочной паузе случайно не запускались!).
- `web/admin_routes.py` - вынос/переиспользование `purge_account_completely(...)`, эндпоинты `/api/v1/admin/channel-subscription*` и статус паузы в `GET /admin/accounts`.
- `bot/handlers.py` - обработчик inline-кнопки `channel_sub_check` для мгновенной проверки и запуска бота из Telegram-чата.
- `web/routers/accounts.py`, `web/routers/system.py` - пошаговый онбординг (`offer -> subscribe_channel -> auth`), `POST /api/v1/account/subscription/check`, блок `subscription_gate` в `/api/v1/state`.
- `web/static/js/onboarding.js`, `web/static/js/live_sse.js`, `web/static/js/profile_routine.js`, `web/static/index.html`, `web/static/styles.css` - шаг подписки в онбординге, оверлей паузы в WebApp, автопроверка по `visibilitychange` и SSE.
- `web/static/admin/index.html`, `web/static/admin/admin.js` - тумблер Вкл/Выкл, кнопка «Проверить сейчас» и отображение подписочной паузы в таблице (без эмодзи).
- `tests/test_channel_subscription.py` - новый файл с полным набором регрессионных тестов.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: minor -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Новый пользователь (при включенном тумблере)
```text
Открытие WebApp новым пользователем:
  ├── Шаг 1.1: Оферта -> POST /api/v1/account/accept-offer
  ├── Шаг 1.2: Подписка на @obwak_channel
  │     ├── Клик «Подписаться» -> Telegram.WebApp.openTelegramLink("[https://t.me/obwak_channel](https://t.me/obwak_channel)")
  │     └── Возврат (visibilitychange) или клик «Проверить» -> POST /api/v1/account/subscription/check
  │           └── Bot API getChatMember == member/admin/creator -> переход к Шагу 2
  └── Шаг 2: Авторизация игровой сессии (Номер / QR / initData) -> Авто-дожим -> Рабочий бот
```

### 3.2. Жизненный цикл действующего пользователя (отписка -> пауза -> возврат или удаление через 3 суток)
```text
Глобальный монитор (раз в 10 мин) или клик «Проверить сейчас» в админке:
  ├── Для каждого не-админского аккаунта (id != 1):
  │     ├── getChatMember == "error" -> FAIL-OPEN (ничего не трогаем)
  │     ├── Активен + "unsubscribed":
  │     │     ├── stop_account() (0 запросов в игру) + subscription_paused_at = now_utc
  │     │     ├── Сообщение в TG-чат с кнопками [Подписаться] + [Я подписался - проверить]
  │     │     └── SSE subscription_status -> оверлей паузы в WebApp
  │     ├── На паузе + "subscribed" (через кнопку в чате, WebApp или монитор):
  │     │     ├── subscription_paused_at = None + start_account() (бот сразу работает)
  │     │     ├── Сообщение в TG-чат «Бот снова запущен» + SSE скрывает оверлей в WebApp
  │     └── На паузе + "unsubscribed" + прошло >= 72 часов (3 суток):
  │           ├── purge_account_completely() (полная очистка БД, рантайма, StateHub, сессий)
  │           └── Прощальное сообщение в TG-чат
```

### 3.3. Защита при перезапуске сервиса
- В `LifecycleManager.start_all()` (или при автозапуске аккаунтов на старте приложения) строго проверять `account.subscription_paused_at is None`: аккаунты, стоящие на подписочной паузе, **не должны** самопроизвольно запускаться после рестарта VPS.

### 3.4. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: minor -->
Добавлена проверка подписки на официальный канал при первом запуске и в процессе работы бота: при отписке работа приостанавливается с уведомлением и мгновенным возобновлением после повторной подписки, а в панели управления появился переключатель этой настройки.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_channel_subscription.py`):**
   - **Пошаговый онбординг:** при включенном тумблере новый пользователь проходит строго `offer -> subscribe_channel -> auth`; попытка вызвать `phone/start` или `qr/start` до подписки возвращает `403 subscription_required`; после мока `getChatMember -> member` шаг разблокируется.
   - **Пауза при отписке и существующие неподписанные пользователи:** при включении тумблера и аудите активный неподписанный пользователь (`id != 1`) ставится на паузу (`subscription_paused_at` заполнен, воркеры остановлены), отправляется TG-сообщение с inline-кнопками, а `/api/v1/state` отдает `subscription_gate.paused == True`.
   - **Мгновенный возврат в работу:** при проверке подписки (`POST /api/v1/account/subscription/check` или callback `channel_sub_check` или аудит) с `getChatMember -> member` аккаунт мгновенно снимается с паузы (`subscription_paused_at is None`, воркеры запускаются).
   - **Авто-удаление через 3 суток (`>= 72 ч`):** аккаунт с `subscription_paused_at = now - 73h` и статусом `"unsubscribed"` при аудите полностью удаляется из БД (и отправляется прощальное сообщение); аккаунт с `71h` еще НЕ удаляется.
   - **Защита админа и fail-open:** аккаунт `id == 1` никогда не ставится на паузу и не удаляется даже при `"unsubscribed"`; при сетевой ошибке / `ChatAdminRequired` в `getChatMember` ни один пользователь не ставится на паузу и не удаляется.
   - **Тумблер в админке и персистентность:** переключение тумблера сохраняется в `platform_settings` (переживает сброс кэша); при выключении тумблера аккаунты, стоявшие на подписочной паузе, автоматически возвращаются в работу.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/app.js`
   - `node --check web/static/js/onboarding.js`
   - `node --check web/static/js/live_sse.js`
   - `node --check web/static/js/profile_routine.js`
   - `node --check web/static/admin/admin.js`
   - `node --check web/static/sw.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Модель, миграция и `ChannelSubscriptionService` (`core/models.py`, `core/db/migrations.py`, `core/channel_subscription.py`, `core/lifecycle_manager.py`)**:
  - Добавить `subscription_paused_at` / `subscription_notified_at` в `Account` и миграции.
  - Реализовать `ChannelSubscriptionService` (персистентный тумблер в `platform_settings`, `getChatMember` с fail-open, пауза с 0 запросов в игру, мгновенное возобновление, 72-часовое полное удаление, глобальная задача раз в 10 мин, защита `id == 1` и защита при рестарте).
- [ ] **Шаг 2. Bot API callback и Web API (`bot/handlers.py`, `web/routers/accounts.py`, `web/routers/system.py`, `web/admin_routes.py`)**:
  - Добавить callback `channel_sub_check` в `bot/handlers.py`.
  - Встроить шаг `subscribe_channel` между офертой и входом в онбординге + `POST /api/v1/account/subscription/check` + `subscription_gate` в `/api/v1/state`.
  - Вынести/переиспользовать `purge_account_completely(...)` и добавить админ-эндпоинты `/api/v1/admin/channel-subscription*`.
- [ ] **Шаг 3. Фронтенд WebApp и Админка (`onboarding.js`, `live_sse.js`, `profile_routine.js`, `index.html`, `styles.css`, `admin/index.html`, `admin/admin.js`)**:
  - Добавить экран подписки на `@obwak_channel` в онбординге (с автопроверкой по `visibilitychange`).
  - Добавить блокирующее окно паузы в WebApp при отписке (в стиле баннера техработ, с автопроверкой и SSE-обновлением).
  - Добавить тумблер Вкл/Выкл и статус подписочной паузы в админ-панель (строго без эмодзи).
- [ ] **Шаг 4. Релиз-ноты, тесты и финальный отчет**:
  - Проверить `ASSET_VERSION` / `sw.js`, обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`), не трогая `version.json`.
  - Создать `tests/test_channel_subscription.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты всех проверок и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/js/onboarding.js
node --check web/static/js/live_sse.js
node --check web/static/js/profile_routine.js
node --check web/static/admin/admin.js
node --check web/static/sw.js
python -m pytest -v tests/test_channel_subscription.py tests/test_phone_onboarding.py tests/test_ux_and_friends_stats_fixes.py tests/test_admin_delete_account.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```