# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 3.1 - ПЛАТЕЖНЫЙ БЭКЕНД ROBOKASSA (БД, ГЕНЕРАЦИЯ ССЫЛОК, ВЕБХУК RESULTURL И ПРОДЛЕНИЕ ПОДПИСКИ)

Ты выступаешь в роли Senior Python / FastAPI / PostgreSQL Systems Engineer. Твоя задача - реализовать серверный платежный контур Robokassa (Шаг 3 монетизации «Общак Бот»): схему хранения платежей и подписок в PostgreSQL, сервис генерации платежных ссылок с подписью `SHA-256` (поддержка тестового `IsTest=1` и боевого режимов), защищенный идемпотентный вебхук `POST /obwak/billing/result` с атомарным продлением подписки, а также защищенные API-эндпоинты для будущего UI Mini App (`GET /api/billing/status`, `POST /api/billing/checkout`).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Поддержка обоих режимов Robokassa (тестовый и боевой):**
  - Все криптографические подписи рассчитываются строго по алгоритму **`SHA-256`**.
  - По умолчанию активен безопасный тестовый режим (`ROBOKASSA_IS_TEST: bool = True`), в котором используются `ROBOKASSA_TEST_PASSWORD_1` / `ROBOKASSA_TEST_PASSWORD_2` и в платежную ссылку добавляется `IsTest=1`.
  - При `ROBOKASSA_IS_TEST=False` используются боевые `ROBOKASSA_PASSWORD_1` / `ROBOKASSA_PASSWORD_2`, а параметр `IsTest` не передается.
- **Единая тарифная сетка (источник истины на бэкенде):**
  - `plan_1m`: 1 месяц (`30` дней) - `169.00` RUB
  - `plan_3m`: 3 месяца (`90` дней) - `449.00` RUB
  - `plan_6m`: 6 месяцев (`180` дней) - `799.00` RUB
  - `plan_12m`: 12 месяцев (`365` дней) - `1490.00` RUB
  - Использовать единый реестр тарифов для витрины `/obwak` и платежного модуля (без дублирования цен).
- **Безопасность и идемпотентность платежей:**
  - Активация или продление подписки происходит **исключительно** внутри `POST /obwak/billing/result` после проверки `SHA-256` подписи (`Password #2`) через `hmac.compare_digest` и сверки суммы `OutSum` с суммой заказа в БД.
  - `GET /obwak/billing/success` **никогда** не активирует подписку - только безопасно отображает номер заказа и статус.
  - Повторные вызовы `ResultURL` от Robokassa для уже оплаченного заказа (`status == 'paid'`) обязаны возвращать `OK{InvId}` (HTTP `200`, `text/plain`) **без повторного начисления дней**.
  - При продлении активной подписки (`expires_at > now`) новые дни **прибавляются к текущему `expires_at`**; при просроченной или отсутствующей подписке отсчет идет от текущего `UTC`-времени.
- **Изоляция от действующих пользователей (без регрессий):**
  - В этом спринте **не включать** принудительную остановку игровых воркеров при отсутствии/истечении подписки (это будет выполнено на Шаге 5).
  - **Не трогать** `web/static/app.js` и фронтенд Mini App (UI оплаты будет добавлен на Шаге 4).
  - Эндпоинт `POST /api/billing/checkout` защитить существующей авторизацией Mini App и проверкой флага `subscriptions_billing` (доступно в `beta` для разрешенных пользователей/админов).
  - **Ноль эмодзи** на всех страницах `/obwak*` и в админке.
  - В `RELEASE_NOTES.md` (`<!-- bump: minor -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Новые переменные в `core/config.py` и `.env.example`:
  - `ROBOKASSA_MERCHANT_LOGIN: str = "obwakbot"`
  - `ROBOKASSA_IS_TEST: bool = True`
  - `ROBOKASSA_PASSWORD_1: str = ""`
  - `ROBOKASSA_PASSWORD_2: str = ""`
  - `ROBOKASSA_TEST_PASSWORD_1: str = ""`
  - `ROBOKASSA_TEST_PASSWORD_2: str = ""`
  - `ROBOKASSA_PAYMENT_URL: str = "https://auth.robokassa.ru/Merchant/Index.aspx"`
- Затрагиваемые и создаваемые файлы (точную структуру сверить с текущей архитектурой проекта):
  - `core/config.py`, `.env.example`
  - `storage/` (миграция/DDL таблицы `payments` и таблицы/методов `subscriptions`, атомарные методы создания платежа и подтверждения оплаты с `SELECT ... FOR UPDATE`)
  - `services/billing.py` (или `core/billing.py` - единый каталог тарифов, генерация и проверка подписей Robokassa `SHA-256`, бизнес-логика checkout и обработки `ResultURL`)
  - `web/routers/billing.py` (подключить в `web/server.py` / `web/app.py`: `POST /obwak/billing/result`, `GET /api/billing/status`, `POST /api/billing/checkout`)
  - `web/routers/storefront.py` (переиспользовать общий каталог тарифов; аккуратно обновить `GET /obwak/billing/success` и `/fail` для отображения `InvId`, если передан)
  - `tests/test_billing.py` (новый комплексный набор тестов)
  - `RELEASE_NOTES.md` (`<!-- bump: minor -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Схема PostgreSQL (`storage/`)

Перед добавлением таблиц изучить существующие файлы в `storage/`, чтобы встроиться в текущий механизм инициализации/миграций (`CREATE TABLE IF NOT EXISTS`) и не сломать существующие таблицы пользователей/подписок.

1. **Таблица `payments`:**
   - `id SERIAL PRIMARY KEY` (32-битный `INTEGER`, так как Robokassa `InvId` ограничен диапазоном `1..2147483647`).
   - `telegram_id BIGINT NOT NULL`
   - `plan_code TEXT NOT NULL`
   - `duration_days INTEGER NOT NULL`
   - `amount_rub NUMERIC(10, 2) NOT NULL`
   - `currency TEXT NOT NULL DEFAULT 'RUB'`
   - `provider TEXT NOT NULL DEFAULT 'robokassa'`
   - `status TEXT NOT NULL DEFAULT 'pending'` (`pending`, `paid`, `failed`, `canceled`, `refunded`)
   - `is_test BOOLEAN NOT NULL DEFAULT FALSE`
   - `source TEXT NOT NULL DEFAULT 'miniapp'` (`miniapp`, `bot`, `storefront`)
   - `provider_payload JSONB NOT NULL DEFAULT '{}'::jsonb` (хранить очищенные параметры вебхука - **строго без паролей**)
   - `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`
   - `updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`
   - `paid_at TIMESTAMPTZ NULL`
   - Индексы: `idx_payments_telegram_created ON payments (telegram_id, created_at DESC)`, `idx_payments_status ON payments (status)`.
2. **Хранение подписок (`subscriptions`):**
   - Если в `storage/` уже существует таблица или поля подписки пользователя - интегрироваться с ними; если нет - создать таблицу `subscriptions`:
     - `telegram_id BIGINT PRIMARY KEY`
     - `plan_code TEXT NOT NULL`
     - `status TEXT NOT NULL DEFAULT 'active'` (`active`, `expired`, `canceled`)
     - `started_at TIMESTAMPTZ NOT NULL`
     - `expires_at TIMESTAMPTZ NOT NULL`
     - `last_payment_id INTEGER NULL REFERENCES payments(id)`
     - `updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`
   - Индекс: `idx_subscriptions_expires_at ON subscriptions (expires_at)`.
3. **Атомарный метод подтверждения оплаты (`confirm_payment_and_extend_subscription`):**
   - Выполняется внутри одной транзакции PostgreSQL:
     1. `SELECT ... FROM payments WHERE id = $1 FOR UPDATE`.
     2. Если заказ не найден - вернуть статус `not_found`.
     3. Если `payment.status == 'paid'` - вернуть статус `already_paid` (идемпотентный выход без изменения `expires_at`).
     4. Если `payment.status != 'pending'` - вернуть статус `invalid_state`.
     5. Проверить совпадение `Decimal(received_out_sum) == payment.amount_rub`; при расхождении вернуть `amount_mismatch`.
     6. Обновить `payments`: `status = 'paid'`, `paid_at = NOW()`, `updated_at = NOW()`, `provider_payload = ...`.
     7. Заблокировать/прочитать текущую подписку пользователя (`FOR UPDATE` или `INSERT ... ON CONFLICT (telegram_id) DO UPDATE`):
        - `base_dt = existing.expires_at` если `existing.expires_at > now_utc`, иначе `now_utc`.
        - `new_expires_at = base_dt + timedelta(days=payment.duration_days)`.
     8. Зафиксировать транзакцию и вернуть данные о платеже и новом `expires_at`.

### 3.2. Сервис Robokassa (`services/billing.py`)

1. **Выбор активных паролей:**
   - Хелпер `get_robokassa_credentials(settings)`: возвращает `(merchant_login, password_1, password_2, is_test)` в зависимости от `settings.ROBOKASSA_IS_TEST`.
   - Если нужный пароль пустой - поднимать явную контролируемую ошибку конфигурации (для `/api/billing/checkout` -> HTTP `503`, для `/obwak/billing/result` -> HTTP `500` без утечки деталей в ответ).
2. **Формирование подписи для платежной ссылки (`Password #1`):**
   - `out_sum_str = f"{amount_rub:.2f}"` (например, `"169.00"`).
   - Дополнительные параметры `Shp_*` (например, `Shp_plan=plan_1m`, `Shp_tg_id=123456789`) сортируются строго в алфавитном порядке по имени ключа.
   - Строка для хеширования:
     ```python
     # MerchantLogin:OutSum:InvId:Password#1[:Shp_key1=val1:Shp_key2=val2...]
     parts = [merchant_login, out_sum_str, str(inv_id), password_1]
     for k in sorted(shp_params.keys()):
         parts.append(f"{k}={shp_params[k]}")
     signature = hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()
     ```
   - Итоговый URL: `settings.ROBOKASSA_PAYMENT_URL` + query-параметры `MerchantLogin`, `OutSum`, `InvId`, `Description` (например, `"Подписка Общак Бот - 1 месяц"`), `SignatureValue`, `Culture=ru`, `Encoding=utf-8`, `Shp_*` и (если `is_test=True`) `IsTest=1`.
3. **Проверка подписи вебхука `ResultURL` (`Password #2`):**
   - **Критично (особенность Robokassa):** для расчета хеша использовать **сырую строку `OutSum`**, ровно в том виде, в каком ее прислала Robokassa (например, `"169.000000"` или `"169.00"`), не переформатируя ее перед хешированием!
   - Собрать все пришедшие параметры, ключи которых начинаются на `Shp_` (без учета регистра префикса, сохраняя оригинальное имя ключа), отсортировать по ключу и добавить `:Key=Value` в конец базовой строки:
     ```python
     # OutSum:InvId:Password#2[:Shp_key1=val1:Shp_key2=val2...]
     parts = [raw_out_sum, raw_inv_id, password_2]
     for k in sorted(shp_params.keys()):
         parts.append(f"{k}={shp_params[k]}")
     expected = hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest().lower()
     is_valid = hmac.compare_digest(expected, received_signature.strip().lower())
     ```
   - Отдельно распарсить `Decimal(raw_out_sum)` (перехватывая `InvalidOperation`) для сравнения с `payment.amount_rub` в БД.

### 3.3. HTTP-маршруты (`web/routers/billing.py`)

1. **`POST /obwak/billing/result` (вебхук Robokassa):**
   - Принимает `application/x-www-form-urlencoded` (основной режим `POST`) с аккуратным fallback на `request.query_params`, если поля переданы в query.
   - Не требует пользовательской авторизации и не зависит от флага `subscriptions_billing` (защищен подписью `SHA-256` на `Password #2`).
   - Проверяет наличие `OutSum`, `InvId`, `SignatureValue`, валидность `InvId` (положительное целое) и `SHA-256` подпись. При невалидной подписи или сумме - возвращает HTTP `400` (`PlainTextResponse("bad sign")`) и пишет безопасную запись в журнал без паролей.
   - Вызывает атомарное подтверждение оплаты.
   - При статусах `paid` (новая оплата) и `already_paid` (повторный вебхук) возвращает HTTP `200` `PlainTextResponse(f"OK{inv_id}")`.
   - Если это **первый** переход заказа в `paid` (не повтор), опционально отправляет пользователю в Telegram сервисное уведомление об успешном продлении подписки (внутри `try/except`, чтобы любой сбой Telegram API никогда не сорвал возврат `OK{inv_id}` Робокассе).
2. **`GET /api/billing/status` (авторизованный эндпоинт для Mini App):**
   - Использует существующую зависимость авторизации Mini App / сессии.
   - Возвращает JSON:
     - `billing_enabled`: `bool` (учитывает флаг `subscriptions_billing` для текущего пользователя)
     - `is_test`: `bool` (`settings.ROBOKASSA_IS_TEST`)
     - `subscription`: `{ "is_active": bool, "status": str, "plan_code": str | None, "expires_at": str | None, "days_left": int }`
     - `plans`: список из 4 тарифов (`code`, `title`, `months`, `duration_days`, `price_rub`, `per_month_rub`, `savings_rub`, `savings_pct`).
3. **`POST /api/billing/checkout` (авторизованный эндпоинт для Mini App):**
   - Принимает JSON `{ "plan_code": "plan_1m" }` (валидация через Pydantic).
   - Проверяет доступность флага `subscriptions_billing` для текущего пользователя (если отключен - HTTP `403`).
   - Создает запись `pending` в таблице `payments` с `telegram_id` из авторизованной сессии (клиент не может подменить чужой `telegram_id`).
   - Генерирует платежную ссылку Robokassa и возвращает JSON: `{ "inv_id": int, "plan_code": str, "amount_rub": str, "is_test": bool, "payment_url": str }`.
4. **Обновление `web/routers/storefront.py`:**
   - Перевести карточки тарифов `/obwak` на общий каталог тарифов из `services/billing.py`.
   - На `/obwak/billing/success` и `/obwak/billing/fail` убедиться, что переданный `InvId` безопасно экранируется и отображается пользователю, а само открытие `SuccessURL` не меняет состояние БД.

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_billing.py` и покрыть следующие сценарии (без реальных сетевых вызовов к Robokassa):

1. **Криптография и генерация ссылок Robokassa (`SHA-256`):**
   - Генерация ссылки в тестовом режиме (`ROBOKASSA_IS_TEST=True`): используется `ROBOKASSA_TEST_PASSWORD_1`, присутствует `IsTest=1`, корректная подпись `SHA-256` с отсортированными `Shp_*`.
   - Генерация ссылки в боевом режиме (`ROBOKASSA_IS_TEST=False`): используется `ROBOKASSA_PASSWORD_1`, параметр `IsTest` отсутствует.
   - Проверка подписи `ResultURL` (`Password #2`): проходит для `OutSum="169.00"`, `OutSum="169.000000"` и с произвольными `Shp_*`; отклоняется при подмене суммы, `InvId`, `Shp_*` или неверном пароле.
2. **Вебхук `POST /obwak/billing/result` и жизненный цикл подписки:**
   - Успешная оплата `pending` заказа: возвращает `200` с телом `OK{inv_id}`, переводит платеж в `paid`, создает/активирует подписку на `duration_days` от текущего времени.
   - **Идемпотентность:** повторный `POST /obwak/billing/result` с тем же `InvId` и валидной подписью возвращает `200` `OK{inv_id}`, но **не добавляет** лишние дни к `expires_at` и не шлет дубль уведомления.
   - **Продление активной подписки (stacking):** оплата нового заказа при уже активной подписке прибавляет `duration_days` к существующему `expires_at`, а не затирает оставшиеся дни.
   - **Продление истекшей подписки:** если `expires_at` в прошлом, новый срок считается от `now_utc`.
   - **Защита от подделки:** неверная подпись -> `400`, статус платежа остается `pending`; несовпадение суммы `OutSum` с суммой заказа в БД -> `400`, подписка не активируется; несуществующий `InvId` -> `400`/`404`.
   - `GET /obwak/billing/success` с любыми параметрами **не активирует** `pending` платеж.
3. **API Mini App (`/api/billing/status`, `/api/billing/checkout`):**
   - Без авторизации -> `401`/`403`.
   - При выключенном флаге `subscriptions_billing` для обычного пользователя `POST /api/billing/checkout` -> `403`.
   - При включенном флаге/доступе `POST /api/billing/checkout` создает запись в `payments` и возвращает валидный `payment_url` с `MerchantLogin`, `InvId`, `SignatureValue`.
   - Невалидный `plan_code` -> `400`/`422`.
4. **Регрессии:**
   - Существующие тесты `tests/test_storefront.py`, `tests/test_admin_panel.py`, `tests/test_versioning.py` (включая `test_release_notes_neutral_and_admin_zero_emoji`) зеленые.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `core/config.py`, `storage/` (схему БД и миграции), `web/routers/storefront.py`, существующую авторизацию API Mini App и механизм feature-флага `subscriptions_billing`.
- [ ] Добавить настройки Robokassa (`ROBOKASSA_MERCHANT_LOGIN`, `ROBOKASSA_IS_TEST`, боевые и тестовые `Password #1/#2`, `ROBOKASSA_PAYMENT_URL`) в `core/config.py` и `.env.example`.
- [ ] Добавить в `storage/` таблицы `payments` и `subscriptions` (с `CREATE TABLE IF NOT EXISTS` и индексами) и атомарные методы работы с платежами и продлением подписки (`SELECT ... FOR UPDATE`).
- [ ] Реализовать `services/billing.py` (общий каталог тарифов, генерация ссылки Robokassa `SHA-256`, проверка подписи `ResultURL` по сырому `OutSum` и `Shp_*`, логика checkout и подтверждения).
- [ ] Реализовать `web/routers/billing.py` (`POST /obwak/billing/result`, `GET /api/billing/status`, `POST /api/billing/checkout`), подключить роутер в FastAPI-приложение и синхронизировать тарифы в `web/routers/storefront.py`.
- [ ] Написать `tests/test_billing.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_billing.py tests/test_storefront.py tests/test_admin_panel.py tests/test_versioning.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js` и воркеры не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.