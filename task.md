# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 5.1 - ПОЛНЫЙ КОНТРОЛЬ ПОДПИСОК В АДМИНКЕ И КОНТУР ПРИНУДИТЕЛЬНОЙ ПРОВЕРКИ ПОДПИСКИ В ВОРКЕРАХ

Ты выступаешь в роли Senior Full-Stack (Python / FastAPI / PostgreSQL / Vanilla JS) Systems Engineer. Твоя задача - реализовать полноценный центр управления подписками и платежами в админ-панели (метрики, поиск, фильтрация, ручная выдача, продление, установка точной даты, аннулирование/снятие подписки, история платежей) и безопасный контур проверки активности подписки для игровых воркеров под отдельным feature-флагом `subscriptions_enforcement` (по умолчанию строго `off`, чтобы не отключить текущих пользователей до официального запуска продаж).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Полный контроль подписочной базы в админ-панели:**
  - Новый раздел **«Подписки»** в существующей админ-панели (`web/static/admin/`) с единым стилем интерфейса и **строго без эмодзи** (только текст и векторные SVG-иконки).
  - **Сводные KPI-карточки вверху раздела (автообновляемые):**
    - Активных подписок (`active`, `expires_at > NOW()`).
    - Истекают в ближайшие 3 дня (`days_left <= 3`).
    - Истекших / снятых подписок.
    - Всего оплаченных боевых платежей и сумма выручки в рублях (`status = 'paid' AND is_test = FALSE`), отдельно счетчик тестовых платежей (`is_test = TRUE`), чтобы тестовые оплаты не искажали реальную выручку.
  - **Таблица пользователей и подписок:**
    - Отображает всех пользователей/аккаунты с привязкой `telegram_id`, именем/ником, количеством/статусом игровых профилей, статусом подписки (`active`, `expiring`, `expired`, `canceled`, `none`), кодом тарифа (`plan_code`), точной датой окончания (`expires_at`), остатком дней (`days_left`).
    - Поиск по `telegram_id` / нику и фильтры по статусу: `Все`, `Активные`, `Истекают (<= 3д)`, `Истекшие / снятые`, `Без подписки`.
  - **Полное ручное управление подписками (кнопки в строке + форма выдачи по произвольному `telegram_id`):**
    - **Выдать / Продлить (+N дней):** быстрые пресеты `+7 дн.`, `+30 дн.`, `+90 дн.`, `+180 дн.`, `+365 дн.` и произвольное число дней (`1..3650`), выбор метки тарифа (`manual`, `gift`, `promo`, `plan_1m`, `plan_3m`, `plan_6m`, `plan_12m`) и опциональный комментарий/причина. Если подписка уже активна (`expires_at > NOW()`), дни прибавляются к текущему `expires_at`; если нет - от текущего `UTC`-времени.
    - **Установить точную дату окончания (`set_expires_at`):** позволяет задать конкретные дату и время окончания подписки (как продлить, так и сократить срок).
    - **Снять / Аннулировать подписку (`revoke`):** мгновенно переводит подписку в статус `canceled` и выставляет `expires_at = NOW()` (с подтверждением действия в UI). При включенном `subscriptions_enforcement` воркеры аккаунта останавливаются.
    - **История платежей:** вкладка/блок ниже таблицы подписок со списком последних записей из `payments` (`id`, `telegram_id`, `plan_code`, `amount_rub`, `status`, `is_test`, `source`, `created_at`, `paid_at`) с фильтром по статусу (`all`, `paid`, `pending`, `failed`) и режиму (`all`, `live`, `test`).
    - Все ручные операции администратора логируются в `[INFO]` с префиксом `[BILLING_ADMIN]` (`admin_id`, `action`, `telegram_id`, `delta_days`/`expires_at`, `reason`) и, если в проекте есть таблица аудита админ-действий, фиксируются и в ней.
- **Безопасный контур проверки подписки в воркерах (`subscriptions_enforcement`):**
  - Добавить новый feature-флаг **`subscriptions_enforcement`** (по умолчанию **`off`** в конфиге/БД, поддерживает режимы `off` / `beta` / `on`, как и `subscriptions_billing`).
  - Пока `subscriptions_enforcement` выключен для пользователя - **ни один воркер не останавливается** и запуск бота не блокируется (нулевой риск регрессий для текущих пользователей).
  - Когда `subscriptions_enforcement` активен для пользователя (`is_feature_enabled("subscriptions_enforcement", telegram_id) == True`):
    - **Бизнес-правило:** `1 подписка = 1 Telegram-аккаунт = 1 игровой профиль`.
    - Если подписка не активна (`expires_at <= NOW()` или `status != 'active'` или записи нет):
      - Периодический аудит подписок автоматически останавливает/ставит на паузу запущенные воркеры данного пользователя (переиспользовать существующий безопасный механизм паузы аккаунтов по аналогии с `core/channel_subscription.py`, не удаляя игровые сессии и настройки) и отправляет однократное уведомление в Telegram (внутри `try/except`, без спама на каждом тике).
      - Попытка включить бота/запустить воркер через API Mini App отклоняется с понятным кодом (`HTTP 403`) и сообщением «Требуется активная подписка. Оформите или продлите доступ в разделе "Подписка"».
    - При последующей оплате через Robokassa или ручной выдаче/продлении подписки в админке блокировка снимается сразу (пользователь может свободно включить бота; если аккаунт был автоматически поставлен на паузу именно из-за истечения подписки - корректно снимать флаг паузы по подписке).
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js` (в файле ровно `1199` строк при бюджетном тесте `< 1200`).
  - **Не трогать** `web/routers/storefront.py` и публичную витрину `/obwak*`.
  - **Ноль эмодзи** во всей админ-панели (HTML/CSS/JS) и новых сообщениях UI.
  - В `RELEASE_NOTES.md` (`<!-- bump: minor -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Предварительно изучить:
  - `core/feature_flags.py` (механизм регистрации и проверки флагов, аналогично `subscriptions_billing`)
  - `core/channel_subscription.py` (существующий паттерн периодического аудита, паузы/возобновления аккаунтов и антиспам-уведомлений)
  - `core/db/billing_repo.py` и `services/billing.py`
  - Существующие роутеры админки (`web/routers/admin*.py`) и фронтенд админки (`web/static/admin/`)
  - Точки включения/запуска воркеров аккаунта (API toggle бота и менеджер воркеров)
- Изменяемые и создаваемые файлы:
  - `core/feature_flags.py` (зарегистрировать `subscriptions_enforcement`, по умолчанию `off`)
  - `core/db/billing_repo.py` (методы админ-аналитики, списка пользователей+подписок, списка платежей, ручной выдачи/продления `grant_or_extend_subscription`, установки даты `set_subscription_expiry`, аннулирования `revoke_subscription`, выборки просроченных подписок)
  - `services/billing.py` (бизнес-методы для админ-управления с валидацией и `[BILLING_ADMIN]` логами + хелпер `has_active_subscription_access(telegram_id)` с учетом `subscriptions_enforcement`)
  - `core/subscription_enforcer.py` (новый изолированный модуль периодического аудита платных подписок и паузы воркеров при истечении, по образцу `core/channel_subscription.py`, подключенный к жизненному циклу приложения)
  - Роутер админки (`web/routers/admin_billing.py` или расширение существующего админ-роутера, подключенного в `web/app.py`): эндпоинты `/api/admin/billing/*` строго под существующей админ-авторизацией
  - Точка включения бота/воркеров (проверка `has_active_subscription_access` при включенном `subscriptions_enforcement`)
  - Фронтенд админки (`web/static/admin/index.html` или аналогичный шаблон, `web/static/admin/admin.js`, `web/static/admin/admin.css` - либо отдельный модуль `web/static/admin/admin_billing.js`, подключенный в HTML админки)
  - `tests/test_billing_admin.py` (новый комплексный набор тестов на админ-API, ручное управление, KPI и enforcement под флагом)
  - `RELEASE_NOTES.md` (`<!-- bump: minor -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Репозиторий (`core/db/billing_repo.py`)

Добавить атомарные методы для работы с PostgreSQL:

1. `get_billing_summary() -> dict`:
   - Возвращает агрегаты: `active_count`, `expiring_3d_count`, `expired_or_canceled_count`, `live_paid_count`, `live_revenue_rub` (строка с 2 знаками), `test_paid_count`, `pending_count`.
2. `list_subscriptions_admin(*, search: str = "", status_filter: str = "all", limit: int = 100, offset: int = 0) -> dict`:
   - Объединяет (`LEFT JOIN` / `FULL OUTER JOIN`) таблицу пользователей/аккаунтов и `subscriptions` по `telegram_id`, чтобы видеть как пользователей с подпиской, так и пользователей без подписки (`status = 'none'`).
   - Поддерживает поиск по `telegram_id` (точное или подстрока) и имени/нику, а также фильтры `all`, `active`, `expiring`, `expired`, `none`.
   - Возвращает `items` и `total`.
3. `list_payments_admin(*, status_filter: str = "all", mode_filter: str = "all", telegram_id: int | None = None, limit: int = 50, offset: int = 0) -> dict`:
   - Возвращает последние записи из `payments` (`mode_filter`: `all` / `live` (`is_test=False`) / `test` (`is_test=True`)).
4. `grant_or_extend_subscription(*, telegram_id: int, days: int, plan_code: str = "manual") -> Subscription`:
   - В транзакции с `SELECT ... FOR UPDATE`:
     - Если у пользователя есть запись с `status == 'active'` и `expires_at > now_utc`, то `new_expires_at = existing.expires_at + timedelta(days=days)`.
     - Иначе `new_expires_at = now_utc + timedelta(days=days)`, `started_at = now_utc`.
     - Устанавливает `status = 'active'`, `plan_code = plan_code`, `updated_at = now_utc`.
5. `set_subscription_expiry(*, telegram_id: int, expires_at: datetime, plan_code: str = "manual") -> Subscription`:
   - В транзакции с `SELECT ... FOR UPDATE` выставляет точную дату окончания (`UTC`).
   - Статус вычисляется корректно: `'active'` если `expires_at > now_utc`, иначе `'expired'`.
6. `revoke_subscription(*, telegram_id: int) -> Subscription | None`:
   - В транзакции с `SELECT ... FOR UPDATE` переводит запись в `status = 'canceled'`, `expires_at = now_utc`, `updated_at = now_utc`. Если записи не было - возвращает `None` (или создает `canceled` запись, задокументировать и обработать предсказуемо).

### 3.2. Админ-API (`/api/admin/billing/*`)

Все маршруты защищены существующей проверкой админ-доступа (как и остальные `/api/admin/*`).

1. `GET /api/admin/billing/overview` - KPI-сводка (`get_billing_summary`) + текущий статус флагов `subscriptions_billing`, `subscriptions_enforcement` и режима `ROBOKASSA_IS_TEST`.
2. `GET /api/admin/billing/subscriptions?search=&status=all&limit=100&offset=0` - список пользователей и их подписок.
3. `GET /api/admin/billing/payments?status=all&mode=all&telegram_id=&limit=50&offset=0` - история платежей.
4. `POST /api/admin/billing/subscriptions/grant` - тело `{ "telegram_id": int, "days": int (1..3650), "plan_code": str = "manual", "reason": str = "" }`. Вызывает `grant_or_extend_subscription`, пишет `[BILLING_ADMIN]` `[INFO]` лог, при наличии паузы по подписке снимает ее, возвращает обновленную подписку.
5. `POST /api/admin/billing/subscriptions/set-expiry` - тело `{ "telegram_id": int, "expires_at": str (ISO-8601), "plan_code": str = "manual", "reason": str = "" }`. Выставляет точную дату, пишет `[BILLING_ADMIN]` лог, возвращает обновленную подписку.
6. `POST /api/admin/billing/subscriptions/revoke` - тело `{ "telegram_id": int, "reason": str = "" }`. Аннулирует подписку, пишет `[BILLING_ADMIN]` лог; если для этого пользователя активен `subscriptions_enforcement` - немедленно ставит на паузу его запущенные воркеры.

### 3.3. Контур принудительной проверки подписки (`core/subscription_enforcer.py`)

1. **Функция `check_user_subscription_allowed(telegram_id: int) -> tuple[bool, str]`:**
   - Если `is_feature_enabled("subscriptions_enforcement", telegram_id)` возвращает `False` -> всегда `(True, "enforcement_disabled")`.
   - Иначе проверяет таблицу `subscriptions`: если `status == 'active'` и `expires_at > now_utc` -> `(True, "active")`, иначе `(False, "subscription_required")`.
2. **Блокировка ручного старта воркеров:**
   - В API-обработчике включения бота/воркера (проверить, где обрабатывается тумблер `БОТ: ВКЛ` на бэкенде) добавить вызов `check_user_subscription_allowed(telegram_id)`.
   - Если `(False, "subscription_required")` -> вернуть `HTTP 403` с понятным JSON-сообщением (без краша и без влияния на других пользователей).
3. **Периодический аудит (`run_subscription_enforcement_cycle`):**
   - Запускается фоновой задачей раз в `300` секунд (5 минут) аналогично `core/channel_subscription.py` (с защитой от падений через `try/except` и корректной отменой при остановке сервера).
   - Для каждого активного аккаунта проверяет `check_user_subscription_allowed(account.telegram_id)`.
   - Если доступ запрещен -> останавливает/ставит на паузу воркеры этого аккаунта, выставляет признак паузы по подписке (чтобы не слать повторные уведомления каждые 5 минут) и однократно отправляет пользователю в Telegram сервисное сообщение с предложением продлить доступ в Mini App.
   - При наличии `ROBOKASSA_IS_TEST` или `subscriptions_enforcement=off` аудит корректно завершается в no-op режиме (`paused=0`).

### 3.4. Интерфейс админ-панели (`web/static/admin/`)

1. Добавить пункт навигации **«Подписки»** в боковое/верхнее меню админки (без эмодзи, с чистой SVG-иконкой).
2. В разделе «Подписки» реализовать:
   - **Панель статуса системы:** бейджи режима Robokassa (`TEST` / `LIVE`), флагов `subscriptions_billing` и `subscriptions_enforcement`.
   - **4 KPI-карточки:** Активные, Истекают (<= 3 дн.), Истекшие/снятые, Выручка (боевые оплаты + отдельная подпись по тестовым).
   - **Форма быстрой выдачи по `telegram_id`:** поле `Telegram ID`, быстрые кнопки `+7д`, `+30д`, `+90д`, `+180д`, `+365д`, поле произвольных дней, выбор `plan_code`, комментарий, кнопка «Выдать / Продлить».
   - **Таблица пользователей и подписок:** строка поиска, фильтры статуса (`Все`, `Активные`, `Истекают`, `Истекшие`, `Без подписки`), колонки `Telegram ID`, `Пользователь`, `Статус`, `Тариф`, `Действует до`, `Осталось`, и компактные кнопки действий в каждой строке: `+30д`, `Изменить` (модалка/инлайн-форма: добавить дни или задать точную дату `datetime-local`), `Снять` (с диалогом подтверждения).
   - **Блок «История платежей»:** переключатель `Все / Боевые / Тестовые`, фильтр статуса и таблица последних транзакций из `payments`.
   - Все пользовательские данные вставлять безопасно через `textContent` / экранирование (защита от XSS).
   - **Ноль эмодзи** во всем HTML/JS/CSS админки (проверить тестом `test_release_notes_neutral_and_admin_zero_emoji`).

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_billing_admin.py` и покрыть:

1. **Авторизация и изоляция:**
   - Все `/api/admin/billing/*` без админ-сессии возвращают `401`/`403`.
   - Флаг `subscriptions_enforcement` по умолчанию имеет режим `off`.
2. **Ручное управление подписками (через API и БД):**
   - `POST /api/admin/billing/subscriptions/grant` создает подписку новому пользователю на `N` дней; повторный вызов суммирует дни к `expires_at` (stacking); в `caplog` фиксируется `[BILLING_ADMIN]`.
   - `POST /api/admin/billing/subscriptions/set-expiry` точно устанавливает будущую дату (`status='active'`) и прошедшую дату (`status='expired'`).
   - `POST /api/admin/billing/subscriptions/revoke` переводит подписку в `status='canceled'` и `expires_at <= now`.
   - Валидация границ: `days <= 0` или `days > 3650` -> `422`.
3. **Аналитика и списки:**
   - `GET /api/admin/billing/overview` корректно разделяет боевую выручку (`is_test=False`) и тестовые платежи (`is_test=True`).
   - `GET /api/admin/billing/subscriptions` корректно фильтрует по `active`, `expiring`, `expired`, `none` и ищет по `telegram_id`.
   - `GET /api/admin/billing/payments` фильтрует по `mode=live` / `mode=test` и `status=paid`.
4. **Контур enforcement (`subscriptions_enforcement`):**
   - При `subscriptions_enforcement = off` пользователь без подписки проходит проверку `check_user_subscription_allowed` -> `(True, "enforcement_disabled")` и может включать бота.
   - При `subscriptions_enforcement = on` (или `beta` для конкретного пользователя):
     - без подписки или с истекшей/снятой подпиской `check_user_subscription_allowed` -> `(False, "subscription_required")`, попытка включить бота отклоняется (`403`), а `run_subscription_enforcement_cycle` ставит активный аккаунт на паузу (и не шлет дубли уведомлений при повторном тике);
     - после выдачи подписки через админ-API (`grant`) доступ мгновенно восстанавливается -> `(True, "active")`.
5. **Регрессии и проверки качества:**
   - `node --check web/static/app.js web/static/admin/admin.js web/static/admin/*.js web/static/js/*.js` -> `exit code 0`.
   - `tests/test_billing_admin.py`, `tests/test_billing.py`, `tests/test_admin_panel.py`, `tests/test_versioning.py` (включая `test_release_notes_neutral_and_admin_zero_emoji`), `tests/test_phase2d_frontend_modules.py` зеленые.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `core/feature_flags.py`, `core/channel_subscription.py`, `core/db/billing_repo.py`, `services/billing.py`, существующие админ-роутеры, точку включения воркеров аккаунта и структуру `web/static/admin/`.
- [ ] Добавить feature-флаг `subscriptions_enforcement` (по умолчанию `off`) в `core/feature_flags.py`.
- [ ] Расширить `core/db/billing_repo.py` и `services/billing.py` методами сводки, списков подписок/платежей, ручной выдачи/продления, установки даты окончания, снятия подписки и безопасного `[BILLING_ADMIN]` логирования.
- [ ] Реализовать `core/subscription_enforcer.py` (проверка доступа, периодический аудит паузы воркеров по образцу `core/channel_subscription.py`, однократное уведомление) и интегрировать проверку в обработчик включения бота/воркеров и жизненный цикл приложения.
- [ ] Добавить админ-эндпоинты `/api/admin/billing/*` под существующей админ-авторизацией и подключить роутер в `web/app.py`.
- [ ] Реализовать раздел «Подписки» в `web/static/admin/` (KPI-карточки, быстрая выдача, таблица подписок с поиском/фильтрами и кнопками `+30д` / `Изменить` / `Снять`, история платежей; строго без эмодзи и без правок `web/static/app.js`).
- [ ] Написать `tests/test_billing_admin.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
node --check web/static/app.js web/static/admin/*.js web/static/js/*.js
python -m pytest tests/test_billing_admin.py tests/test_billing.py tests/test_admin_panel.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js` и `web/routers/storefront.py` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.