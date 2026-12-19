# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 5.2 - АВТОВЫКЛЮЧЕНИЕ И БЛОКИРОВКА ТУМБЛЕРА БЕЗ ПОДПИСКИ, МГНОВЕННАЯ ПАУЗА ПРИ REVOKE И ФИКС ПРОПОРЦИЙ МИНИ-ЧИПА

Ты выступаешь в роли Senior Full-Stack (Python / FastAPI / PostgreSQL / Vanilla JS / CSS) Engineer. Твоя задача - закрыть 3 дефекта, выявленных при живом тестировании Спринта 5.1 на продакшен-VPS:
1. Реализовать мгновенное автовыключение и жесткую блокировку главного тумблера `БОТ: ВКЛ` в Mini App без перезагрузки страницы, когда для пользователя активен `subscriptions_enforcement` и нет действующей подписки (исключить визуальное залипание тумблера в положении `ВКЛ` при повторных кликах).
2. Исправить баг в `revoke` (кнопка «Снять» в админке), из-за которого возвращалось `paused_accounts=0` и аккаунт ставился на паузу только через 2-5 минут фоновым циклом `subscription_enforcer` вместо мгновенной остановки.
3. Исправить визуальные пропорции мини-чипа `#header-sub-pill` на узких экранах (убрать сплющивание в вертикальный овал и наложение цветной точки на иконку щита).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Жесткая защита и автосинхронизация тумблера `БОТ: ВКЛ` в Mini App:**
  - `GET /api/billing/status` должен явно возвращать флаг `enforcement_enabled: bool` (результат `is_feature_enabled("subscriptions_enforcement", ...)` для текущего пользователя), чтобы фронтенд точно знал, действует ли ограничение подписки.
  - Когда `enforcement_enabled === true` и `subscription.is_active === false`:
    - При любом обновлении статуса в `web/static/js/billing.js` (при загрузке, возврате в окно, фоновом поллинге) главный тумблер `БОТ: ВКЛ` в шапке **автоматически переключается в `ВЫКЛ` без перезагрузки страницы**, если он визуально горел включенным.
    - При попытке пользователя нажать на тумблер `БОТ: ВКЛ` (включая повторные быстрые клики) включение **жестко блокируется еще до/вместо визуального переключения** (capture-phase перехват клика/изменения в `billing.js`): тумблер гарантированно остается в `ВЫКЛ`, не залипает в `ВКЛ`, пользователю показывается аккуратное уведомление «Требуется активная подписка» (через существующий toast/уведомление Mini App) и открывается вкладка «Подписка» (`#sec-billing`).
  - Когда `enforcement_enabled === false` (режим `off` или обычный пользователь вне `beta`) - поведение тумблера **не меняется ни на миллиметр**.
  - Когда подписка снова становится активной (`subscription.is_active === true`) - блокировка тумблера сразу снимается без перезагрузки страницы.
- **Мгновенная остановка аккаунтов при снятии подписки (`revoke`) из админки:**
  - При нажатии «Снять» (`POST /api/v1/admin/billing/subscriptions/revoke`), если для данного `telegram_id` активен `subscriptions_enforcement`, сервер должен **мгновенно** находить все активные аккаунты этого пользователя и ставить их на паузу в рамках того же запроса (`paused_accounts >= 1`), не дожидаясь следующего 5-минутного тика `subscription_enforcer`.
  - Разобраться, почему ранее в логе было `paused_accounts=0` при том, что через 2 минуты `subscription_enforcer` нашел `account_id=1` и поставил его на паузу (`changed=True`): выровнять логику поиска и паузы аккаунтов между `revoke_subscription_admin` и `run_subscription_enforcement_cycle` через единую общую функцию в `core/subscription_enforcer.py`.
- **Аккуратный визуал мини-чипа `#header-sub-pill` на узких экранах:**
  - На скриншоте узкого экрана кнопка `#header-sub-pill` сжалась в узкий вертикальный овал, а красная точка наползла сверху на иконку щита.
  - В icon-only режиме (`@media (max-width: 429px)` и при необходимости до `520px`, если строка шапки тесная) зафиксировать жесткие квадратные пропорции кнопки (`width: 30px; min-width: 30px; max-width: 30px; height: 30px; padding: 0; flex-shrink: 0; border-radius: 9px;`), чтобы она идеально совпадала по форме и высоте с кнопками меню и колокольчика.
  - Иконку щита (`14x14`) центрировать строго по центру кнопки, а точку-индикатор `.sub-pill-dot` (`6x6px`) вынести в правый верхний угол (`top: 3px; right: 3px;`) с тонкой темной обводкой (`box-shadow: 0 0 0 1.5px var(--bg-card, #0f141c)`), чтобы она никогда не сливалась и не накладывалась на контур щита.
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js` (в файле ровно `1199` строк при бюджетном тесте `< 1200`) - всю фронтенд-логику синхронизации и блокировки тумблера реализовать изолированно в `web/static/js/billing.js`.
  - **Не трогать** `web/routers/storefront.py` и игровые воркеры (`workers/`).
  - **Ноль эмодзи** во всем измененном HTML/CSS/JS и админке.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Файлы для предварительного анализа:
  - `services/billing.py` (методы `get_user_billing_status`, `revoke_subscription_admin`)
  - `core/subscription_enforcer.py` (логика поиска аккаунтов по `telegram_id` и их паузы)
  - `web/static/index.html` (ID/разметка главного тумблера `БОТ: ВКЛ` и `#header-sub-pill`)
  - `web/static/app.js` (только чтение: узнать, какие события и функции/классы обновляют визуальное состояние тумблера `БОТ: ВКЛ` и показывают toast)
- Изменяемые файлы:
  - `core/subscription_enforcer.py` (вынести/исправить единую функцию `pause_user_accounts_for_subscription(telegram_id, ...)` и использовать ее и в периодическом аудите, и при мгновенном `revoke`)
  - `services/billing.py` (добавить `enforcement_enabled` в ответ `get_user_billing_status`; вызывать общую функцию паузы из `revoke_subscription_admin` так, чтобы `paused_accounts` реально отражал остановленные аккаунты)
  - `web/static/js/billing.js` (синхронизация состояния тумблера `БОТ: ВКЛ` без перезагрузки + capture-phase блокировка включения без подписки + переход на `#sec-billing` с уведомлением)
  - `web/static/styles.css` (исправление пропорций и позиционирования `.sub-pill-dot` у `#header-sub-pill` в icon-only режиме)
  - `web/static/index.html` (обновить `?v=...` у `js/billing.js` по конвенции проекта; не менять версию `styles.css`, если она закреплена в `test_phase2d_index_html_script_order_and_versions`)
  - `tests/test_billing.py` и `tests/test_billing_admin.py` (тесты на `enforcement_enabled`, мгновенный `paused_accounts >= 1` при `revoke`, CSS-пропорции и JS-защиту тумблера)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Единая мгновенная пауза при `revoke` (`core/subscription_enforcer.py` + `services/billing.py`)

1. Сравнить, как `run_subscription_enforcement_cycle` находит активные аккаунты по `telegram_id` (где он успешно нашел `account_id=1`) и как это делал `revoke_subscription_admin` (где получилось `paused_accounts=0` - проверить, не было ли расхождения по `tg_username` при проверке `beta`-флага или по полю/типу `telegram_id` в `accounts`).
2. При проверке `is_feature_enabled("subscriptions_enforcement", tg_username=..., tg_id=telegram_id)` в `revoke_subscription_admin` обязательно подтягивать `tg_username` пользователя из БД (если флаг `beta` настроен по username или ID) и загружать актуальную конфигурацию флагов через `await load_feature_flags_config(eng)`.
3. Вызывать единую функцию `pause_user_accounts_for_subscription(telegram_id, engine=eng, notify=True)` из `revoke_subscription_admin`, возвращающую точное число остановленных аккаунтов `paused_accounts`.

### 3.2. Поле `enforcement_enabled` в `GET /api/billing/status` (`services/billing.py`)

1. В `get_user_billing_status(...)` добавить булево поле `"enforcement_enabled": bool(...)`, вычисляемое через `is_feature_enabled("subscriptions_enforcement", tg_username=..., tg_id=...)` (после `await load_feature_flags_config(eng)`).
2. Сохранить обратную совместимость со всеми существующими полями ответа (`billing_enabled`, `is_test`, `subscription`, `plans`).

### 3.3. Автовыключение и блокировка тумблера в `web/static/js/billing.js`

1. Определить по `web/static/index.html` и `web/static/app.js` точные селекторы главного тумблера бота (checkbox / кнопка / контейнер / текстовый лейбл `БОТ: ВКЛ` / `БОТ: ВЫКЛ`).
2. Сохранять в состоянии модуля `billing.js` флаг `isSubscriptionBlocked = Boolean(data && data.enforcement_enabled && !(data.subscription && data.subscription.is_active))`.
3. Добавить функцию `syncBotToggleWithSubscription(blocked)`:
   - Если `blocked === true`:
     - Принудительно перевести визуальное состояние тумблера в `ВЫКЛ` (`checked = false`, снять активные классы, обновить текст на `БОТ: ВЫКЛ`), чтобы при снятии подписки из админки тумблер выключался сам на следующем обновлении статуса без перезагрузки страницы.
     - Добавить на контейнер тумблера класс `.is-sub-locked` (визуально аккуратно, без поломки верстки).
   - Если `blocked === false`:
     - Снять класс `.is-sub-locked`.
4. Повесить **capture-phase** слушатели (`addEventListener("click", handler, true)` и `addEventListener("change", handler, true)`) на главный тумблер бота (и его обёртку-label):
   - Если `isSubscriptionBlocked === true`:
     - Вызвать `event.preventDefault()`, `event.stopPropagation()`, `event.stopImmediatePropagation()`.
     - Принудительно удержать `input.checked = false` и состояние `БОТ: ВЫКЛ` (защита от визуального залипания при любых повторных кликах).
     - Показать пользователю уведомление «Требуется активная подписка» (через существующий `showToast` / инлайн-уведомление) и переключить на вкладку «Подписка» (`#sec-billing`).
5. Убедиться, что фоновый поллинг статуса подписки в `billing.js` при видимой вкладке работает предсказуемо (например, раз в 60 секунд, чтобы снятие подписки админом подхватывалось в открытом Mini App в течение минуты без перезагрузки, плюс мгновенно по `visibilitychange` / `focus`).

### 3.4. Исправление пропорций мини-чипа (`web/static/styles.css`)

1. В правилах `#header-sub-pill` на узких экранах (`@media (max-width: 429px)`):
   - Задать жесткие размеры квадратной кнопки:
     ```css
     #header-sub-pill {
       position: relative;
       width: 30px;
       min-width: 30px;
       max-width: 30px;
       height: 30px;
       min-height: 30px;
       padding: 0;
       gap: 0;
       border-radius: 9px;
       flex: 0 0 30px;
     }
     ```
   - Зафиксировать размер иконки щита (`width: 14px; height: 14px; flex: 0 0 14px; display: block;`).
   - Вынести `.sub-pill-dot` в правый верхний угол без наложения на щит (`top: 3px; right: 3px; width: 6px; height: 6px; box-shadow: 0 0 0 1.5px #0f141c;`).
2. Проверить, что на экранах `430px - 1099px` (компактный чип с `DD.MM` / `Нет`) и `>= 1100px` (полный текст) кнопка также не сжимается (`flex: 0 0 auto; white-space: nowrap;`) и не превращается в вертикальный овал.

---

## 4. ТЕСТИРОВАНИЕ

1. **Синтаксис JS:**
   - `node --check web/static/app.js web/static/admin/*.js web/static/js/*.js` -> `exit code 0`.
2. **Автотесты (`tests/test_billing.py`, `tests/test_billing_admin.py`):**
   - `GET /api/billing/status` возвращает `enforcement_enabled: false` при `subscriptions_enforcement=off` и `enforcement_enabled: true` при `subscriptions_enforcement=beta` (для бета-пользователя) / `on`.
   - `POST /api/v1/admin/billing/subscriptions/revoke` при активном `subscriptions_enforcement` (включая `beta` по `tg_username` или `tg_id`) и запущенном аккаунте пользователя **сразу** возвращает `paused_accounts >= 1` и ставит аккаунт на паузу в БД без ожидания фонового цикла.
   - Проверить наличие capture-phase блокировки тумблера в `web/static/js/billing.js` и жестких квадратных размеров `min-width: 30px` / `flex: 0 0 30px` для `#header-sub-pill` в `web/static/styles.css`.
3. **Регрессии:**
   - `tests/test_billing.py`, `tests/test_billing_admin.py`, `tests/test_admin_panel.py`, `tests/test_versioning.py`, `tests/test_phase2d_frontend_modules.py` зеленые (включая бюджет `web/static/app.js` < `1200` строк и ноль эмодзи).
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `core/subscription_enforcer.py`, `services/billing.py` (`get_user_billing_status`, `revoke_subscription_admin`), разметку тумблера в `web/static/index.html` и обработку тумблера в `web/static/app.js` (только чтение).
- [ ] Исправить мгновенную паузу при `revoke` через единую функцию в `core/subscription_enforcer.py` с корректной передачей `tg_username` и `tg_id` в `is_feature_enabled`.
- [ ] Добавить `enforcement_enabled` в ответ `get_user_billing_status` в `services/billing.py`.
- [ ] Реализовать автовыключение и capture-phase блокировку тумблера `БОТ: ВКЛ` без подписки в `web/static/js/billing.js` (не трогая `web/static/app.js`) и обновить `?v=...` для `billing.js` в `web/static/index.html`.
- [ ] Исправить квадратные пропорции и позиционирование `.sub-pill-dot` у `#header-sub-pill` в `web/static/styles.css`.
- [ ] Расширить `tests/test_billing.py` и `tests/test_billing_admin.py`, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
node --check web/static/app.js web/static/admin/*.js web/static/js/*.js
python -m pytest tests/test_billing.py tests/test_billing_admin.py tests/test_admin_panel.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js`, `web/routers/storefront.py` и `workers/` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.