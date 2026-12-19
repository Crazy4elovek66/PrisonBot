# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ ОПТ-3 - НАДЕЖНОСТЬ ПОДПИСОК, LIFECYCLE, ПАМЯТЬ VPS И УВЕДОМЛЕНИЯ

Ты выступаешь в роли Senior Python / FastAPI / Asyncio / PostgreSQL 18 Systems Engineer. Твоя задача - закрыть критичные проблемы надежности контура подписок, жизненного цикла аккаунтов, утечек RAM/Swap и доставки уведомлений, выявленные аудитом и живым слепком VPS (`603 MB RSS` + `648-1463 MB Swap`, `bot_context.bot = None`, потеря паузы платной подписки после рестарта, конфликт с `channel_subscription`, фризы event loop от `psutil` и уязвимости конкурентных оплат), без добавления внешней инфраструктуры и без регрессий в игровой логике.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Четкое разграничение платной подписки и подписки на Telegram-канал (утвержденная бизнес-логика):**
  - **Вход (онбординг) не меняется:** без обязательной подписки на Telegram-канал пользователь по-прежнему не может впервые войти в бота.
  - **Иммунитет активной платной подписки:** если у пользователя активирована действующая платная подписка (`subscriptions.status == "active"` и `expires_at > now_utc`), фоновый модуль контроля подписки на канал (`ChannelSubscriptionService`) **не следит за ним** и не ставит его аккаунты на паузу при отписке от канала.
  - **Защита от обхода платной подписки через канал:** если аккаунт поставлен на паузу из-за отсутствия/истечения платной подписки (`paid_sub_paused_at IS NOT NULL`), переподписка на Telegram-канал (`resume_account_after_subscription`) **не имеет права** переводить аккаунт в `"active"` и запускать его воркеры.
  - **Устойчивость к рестартам VPS:** признак паузы по платной подписке должен храниться в PostgreSQL (`accounts.paid_sub_paused_at`), а не только в RAM. После оплаты или ручной выдачи подписки (`clear_paid_subscription_pause`) пауза должна сниматься (включая `paid_sub_paused_at = None` и `subscription_paused_at = None`, так как платный пользователь освобождается от контроля канала), а аккаунт гарантированно запускаться через `lifecycle_manager` - даже если между паузой и оплатой сервис перезапускался.
  - *Примечание по скоупу:* 7-дневный пробный период для новых и существующих пользователей будет реализован отдельным предрелизным спринтом до перевода `subscriptions_enforcement` в `public` и в текущий спринт ОПТ-3 не входит.
- **Восстановление доставки уведомлений и экономия TLS-соединений:**
  - Инициализировать `bot_context.bot = bot` в `main.py` (плюс фоллбэк `getattr(bot_context.notifier, "bot", None)`), чтобы уведомления об истечении платной подписки реально доходили до пользователей, а `ChannelSubscriptionService` не создавал новый `httpx.AsyncClient` с новым TCP+TLS хендшейком на каждый `getChatMember` / `sendMessage`.
  - В `ChannelSubscriptionService` при работе через фоллбэк `public_bot_token` переиспользовать один постоянный `httpx.AsyncClient` с корректным `aclose()` при остановке.
  - В `core/event_lifecycle.py` заменить сломанный импорт несуществующего `enqueue_admin_alert` на рабочий `emit_admin_event` из `core.admin_observer`.
- **Устранение утечек RAM/Swap и фризов Event Loop на 1 vCPU VPS:**
  - Исправить опечатку в `core/lifecycle_manager.py`: вызывать `self.state_hub.clear_account(acc_id)` вместо несуществующего `invalidate_account`, а внутри `LiveStateHub.clear_account()` дополнительно очищать `_domain_locks` и `_wakeup_callbacks_by_account` (и чистить `_locks` в `lifecycle_manager` при удалении аккаунта).
  - Вынести синхронный `_collect_os_process_metrics()` в `core/admin_telemetry.py` (`record_system_metrics_tick`) в `await asyncio.to_thread(_collect_os_process_metrics)`, чтобы убрать 2-минутные фризы главного event loop.
  - Оптимизировать `LiveStateHub.set_domain_data()` в `core/state_hub.py` (избегать избыточного `copy.deepcopy` на горячих тиках при неизменившихся данных или неизменяемых структурах без нарушения изоляции ссылок).
  - Устранить утечку стартовых объектов и неиспользованных корутин в `main.py` (не создавать лишний `once_mode`-стек в daemon-режиме; в `_run_startup_workers` передавать фабрики корутин вместо заранее созданных объектов корутин) и удалить дублирующий блок инициализации `AdminObserverLogHandler` в `web/app.py`.
- **Надежность биллинга, `catalog_sync`, демо-SSE и бэкапов:**
  - В `core/catalog_sync.py` исключить приостановленные аккаунты (`rt.is_paused()`) из `_iter_active_http_clients()` и добавить перебор резервных клиентов `clients[1:]` при `401`/`403`.
  - В `core/db/billing_repo.py` защитить первичное создание подписки от гонки (`IntegrityError / UniqueViolation`) через PostgreSQL `INSERT ... ON CONFLICT (telegram_id) DO UPDATE`.
  - В `services/billing.py` / `core/db/billing_repo.py` сверять режим платежа `payment.is_test == ROBOKASSA_IS_TEST` при обработке вебхука `process_robokassa_result`.
  - В `web/app.py` добавить префиксы `"/api/billing/"` и `"/obwak/billing/result"` в `api_rate_limit_middleware` (защита от флуда `pending`-заказами).
  - В `web/auth.py` сохранять `(is_demo, tg_id)` в `_LIVE_TICKETS`, чтобы 15-секундный watchdog отзыва демо-доступа в `web/routers/system.py` реально срабатывал.
  - Проверить `scripts/backup_pg_to_s3.py` и `.github/workflows/deploy.yml` на зависимость `boto3` (добавить `boto3` в `requirements.txt`, если скрипт бэкапа в S3 используется на VPS/CI).
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js` (`1199 < 1200` строк), `web/routers/storefront.py` и игровые воркеры (`workers/`).
  - **Ноль эмодзи** во всем измененном коде админки.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Файлы для предварительного анализа:
  - `core/models.py` (модель `Account`, колонка `subscription_paused_at`) и `alembic/versions/` (последняя ревизия миграций)
  - `core/db/engine.py` (проверить `init_db` / `_migrate_*` для совместимости с тестами)
  - `core/subscription_enforcer.py` (`L30-L350`)
  - `core/channel_subscription.py` (`L340-L700`, `L920-L1000`)
  - `main.py` (`L85-L275`, `L355-L405`)
  - `core/event_lifecycle.py` (`L145-L175`)
  - `core/lifecycle_manager.py` (`L75-L95`, `L345-L440`)
  - `core/state_hub.py` (`L140-L245`)
  - `core/admin_telemetry.py` (`L850-L875`)
  - `core/catalog_sync.py` (`L95-L245`)
  - `core/db/billing_repo.py` (`L165-L215`, `L485-L535`) и `services/billing.py` (`L250-L315`)
  - `web/app.py` (`L80-L140`, `L545-L575`), `web/auth.py` (`L290-L335`, `L905-L930`), `web/routers/system.py` (`L1385-L1420`)
  - `scripts/backup_pg_to_s3.py`, `requirements.txt`, `.github/workflows/deploy.yml`
- Изменяемые и создаваемые файлы:
  - `core/models.py` + новая Alembic-миграция в `alembic/versions/` (+ безопасная идемпотентная проверка колонки `paid_sub_paused_at` в `core/db/engine.py`, если тесты поднимают схему через `init_db`)
  - `core/subscription_enforcer.py`
  - `core/channel_subscription.py`
  - `main.py`
  - `core/event_lifecycle.py`
  - `core/lifecycle_manager.py`
  - `core/state_hub.py`
  - `core/admin_telemetry.py`
  - `core/catalog_sync.py`
  - `core/db/billing_repo.py` и `services/billing.py`
  - `web/app.py` и `web/auth.py`
  - `requirements.txt` (при подтверждении использования `boto3` в продакшен-бэкапе)
  - `tests/test_lifecycle_subscriptions_opt3.py` (новый комплексный набор тестов на все исправления Спринта ОПТ-3)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Постоянная пауза платной подписки и развязка с `channel_subscription`

1. **Схема БД (`core/models.py` + Alembic):**
   - Добавить в `Account` поле `paid_sub_paused_at = Column(DateTime(timezone=True), nullable=True, index=True)`.
   - Создать Alembic-миграцию (проверить `down_revision` по текущей голове `alembic/versions/`), добавляющую колонку `paid_sub_paused_at` и индекс на нее. Обеспечить идемпотентность в `init_db` (если используется в тестовом окружении).
2. **`core/subscription_enforcer.py`:**
   - В `pause_account_for_paid_subscription(...)`: при переводе `acc.status = "paused"` записывать `acc.paid_sub_paused_at = datetime.now(timezone.utc)` в PostgreSQL (сохранив `changed=True` и остановку рантайма через `lifecycle_manager`).
   - В `clear_paid_subscription_pause(telegram_id, ...)`:
     - Искать аккаунты пользователя в БД по условию `Account.paid_sub_paused_at.is_not(None)` (а не по in-memory множеству `_paused_for_paid_sub_account_ids`), чтобы восстановление работало после любого рестарта сервера.
     - Сбрасывать `acc.paid_sub_paused_at = None` и `acc.subscription_paused_at = None`, переводить `acc.status = "active"`, сохранять в БД и запускать/возобновлять аккаунт через `lifecycle_manager` (если передан или доступен через `bot_context`).
     - Удалить/минимизировать зависимость от RAM-множества `_paused_for_paid_sub_account_ids`.
3. **`core/channel_subscription.py`:**
   - **Не трогать** проверку подписки на канал при первичном онбординге (вход нового пользователя).
   - В фоновом аудите подписки на канал (`audit_all_accounts` / проверка конкретного аккаунта): предварительно загружать множество `telegram_id` с действующей платной подпиской (`Subscription.status == "active"` и `Subscription.expires_at > now_utc`) одним SQL-запросом и **пропускать** их (активная платная подписка освобождает от контроля канала).
   - В `resume_account_after_subscription(...)`: если у аккаунта `acc.paid_sub_paused_at is not None`, очищать только `acc.subscription_paused_at = None`, но **не** переводить `acc.status` в `"active"` и **не** запускать воркеры (возвращать `resumed=False, reason="paid_subscription_required"`).
   - В логике автоудаления аккаунтов через 72ч после паузы по каналу: гарантировать, что аккаунты с `paid_sub_paused_at IS NOT NULL` и `subscription_paused_at IS NULL` никогда не попадают под автоудаление за отписку от канала.

### 3.2. `main.py`, `core/event_lifecycle.py` и `ChannelSubscriptionService` HTTP-клиент

1. В `main.py`:
   - Присвоить `bot_context.bot = bot` сразу после создания `bot` (рядом с `bot_context.notifier = notifier`).
   - В `core/subscription_enforcer.py` и `core/channel_subscription.py` добавить фоллбэк: если `bot_context.bot is None`, пробовать `getattr(bot_context.notifier, "bot", None)`.
   - В `ChannelSubscriptionService`: хранить переиспользуемый `self._http_client: Optional[httpx.AsyncClient]` для запросов к Telegram Bot API (с `aclose()` при `stop()`), вместо создания нового клиента на каждый `getChatMember` / `sendMessage`.
   - В `main.py`: создавать `once_mode` клиент/воркеры строго внутри ветки `if once_mode:` (убрать создание и перезапись лишних объектов в daemon-режиме); в `_run_startup_workers` передавать список `(name, lambda_or_fn)` вместо заранее созданных корутин, чтобы при раннем `break` не возникало `RuntimeWarning: coroutine was never awaited`.
2. В `core/event_lifecycle.py`:
   - Заменить сломанный импорт `enqueue_admin_alert` на `emit_admin_event` из `core.admin_observer` с корректной сигнатурой.

### 3.3. Память VPS и Event Loop (`lifecycle_manager`, `state_hub`, `admin_telemetry`, `web/app.py`)

1. `core/lifecycle_manager.py` и `core/state_hub.py`:
   - В `_stop_account_locked()` заменить `invalidate_account` на `self.state_hub.clear_account(acc_id)`.
   - В `LiveStateHub.clear_account(account_id)`: дополнительно удалять все ключи `(account_id, ...)` из `self._domain_locks` и ключ `account_id` из `self._wakeup_callbacks_by_account`.
   - В `AccountLifecycleManager`: при полном удалении/выгрузке аккаунта удалять его `acc_id` из `self._locks` (если лок не занят).
   - В `LiveStateHub.set_domain_data()`: если сериализованный/текущий payload эквивалентен предыдущему (`current == data`), пропускать лишний `copy.deepcopy` и лишний broadcast (сохранив корректное обновление `updated_at` и контракты существующих тестов `LiveStateHub`).
2. `core/admin_telemetry.py`:
   - В `record_system_metrics_tick()` заменить синхронный вызов `os_m = _collect_os_process_metrics()` на `os_m = await asyncio.to_thread(_collect_os_process_metrics)`.
3. `web/app.py`:
   - Удалить дублирующийся блок инициализации `AdminObserverLogHandler` (`L123-L133`), чтобы хендлер корректно снимался при shutdown.

### 3.4. `core/catalog_sync.py`, биллинг (`ON CONFLICT`, `is_test`, rate-limit) и демо-SSE

1. `core/catalog_sync.py`:
   - В `_iter_active_http_clients()` пропускать рантаймы, у которых `rt.is_paused()` возвращает `True` (или статус аккаунта не `"active"`).
   - В `sync_catalog()`: при получении `401`/`403` от `clients[0]` перебирать резервные клиенты `clients[1:]` вместо мгновенного отказа.
2. `core/db/billing_repo.py` и `services/billing.py`:
   - В `grant_or_extend_subscription` / `set_subscription_expiry`: для безопасного конкурентного создания новой строки `Subscription` использовать PostgreSQL `INSERT ... ON CONFLICT (telegram_id) DO UPDATE` (или перехват/upsert в транзакции), чтобы два параллельных вебхука/выдачи для нового `telegram_id` никогда не падали с `UniqueViolation`.
   - В `process_robokassa_result`: проверять соответствие `bool(payment.is_test) == bool(expected_is_test)` (текущий `settings.ROBOKASSA_IS_TEST`), отклоняя несовпадающий режим с четким логом.
3. `web/app.py` и `web/auth.py`:
   - В `api_rate_limit_middleware` (`web/app.py`) добавить проверку для путей, начинающихся с `"/api/billing/"` и `"/obwak/billing/result"`.
   - В `web/auth.py` (`issue_live_ticket` / `consume_live_ticket`): сохранять в `_LIVE_TICKETS` метаданные `is_demo` и `tg_id`, чтобы watchdog отзыва демо-доступа в `web/routers/system.py` корректно закрывал SSE-поток отозванного демо-пользователя.
4. `scripts/backup_pg_to_s3.py` и `requirements.txt`:
   - Проверить импорты `scripts/backup_pg_to_s3.py` и шаги `.github/workflows/deploy.yml`; если `boto3` требуется для продакшен-бэкапов на VPS и отсутствует в `requirements.txt`, добавить его.

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_lifecycle_subscriptions_opt3.py` и покрыть:

1. **Постоянная пауза платной подписки и развязка с `channel_subscription`:**
   - `pause_account_for_paid_subscription` записывает `accounts.paid_sub_paused_at` в PostgreSQL; после очистки RAM-множеств (симуляция рестарта) `clear_paid_subscription_pause` находит аккаунт по БД, сбрасывает `paid_sub_paused_at`, переводит в `"active"` и вызывает запуск через `lifecycle_manager`.
   - `ChannelSubscriptionService.audit` пропускает пользователя с активной платной подпиской (не ставит на паузу даже при отписке от канала).
   - `ChannelSubscriptionService.resume_account_after_subscription` **не** переводит аккаунт в `"active"`, если `paid_sub_paused_at IS NOT NULL` (нельзя обойти платную подписку переподпиской на канал).
2. **`bot_context.bot`, `LiveStateHub`, `psutil` и `catalog_sync`:**
   - При остановке аккаунта `AccountLifecycleManager` вызывает `state_hub.clear_account(acc_id)`, очищая снапшоты, `_domain_locks` и `_wakeup_callbacks_by_account`.
   - `record_system_metrics_tick` вызывает `_collect_os_process_metrics` через `asyncio.to_thread`.
   - `catalog_sync` пропускает приостановленный (`is_paused() == True`) рантайм и переходит к следующему живому клиенту при `401`/`403`.
   - `core/event_lifecycle.py` корректно импортирует и вызывает `emit_admin_event` (без `ImportError`).
3. **Биллинг и демо-SSE:**
   - Параллельные вызовы `grant_or_extend_subscription` для нового `telegram_id` не падают с `UniqueViolation` и корректно суммируют срок.
   - `process_robokassa_result` отклоняет платеж с несовпадающим `is_test` vs `ROBOKASSA_IS_TEST`.
   - `issue_live_ticket` + `consume_live_ticket` сохраняют и возвращают `is_demo` и `tg_id`.
   - `/api/billing/checkout` попадает под `api_rate_limit_middleware`.
4. **Регрессии и полный прогон:**
   - `python -m pytest tests/test_lifecycle_subscriptions_opt3.py tests/test_billing.py tests/test_billing_admin.py tests/test_channel_subscription.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v` -> все зеленые.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` -> `0 failed, 0 skipped`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `core/models.py`, `alembic/versions/`, `core/subscription_enforcer.py`, `core/channel_subscription.py`, `main.py`, `core/event_lifecycle.py`, `core/lifecycle_manager.py`, `core/state_hub.py`, `core/admin_telemetry.py`, `core/catalog_sync.py`, `core/db/billing_repo.py`, `services/billing.py`, `web/app.py`, `web/auth.py` и `scripts/backup_pg_to_s3.py`.
- [ ] Добавить колонку `accounts.paid_sub_paused_at` (модель + Alembic-миграция + идемпотентный fallback в `init_db`) и реализовать персистентную паузу/возобновление в `core/subscription_enforcer.py` + иммунитет платных подписчиков и запрет обхода в `core/channel_subscription.py`.
- [ ] Присвоить `bot_context.bot = bot` и убрать лишнюю инициализацию `once_mode` / заранее созданные корутины в `main.py`; переиспользовать `httpx.AsyncClient` в `ChannelSubscriptionService`; починить `emit_admin_event` в `core/event_lifecycle.py`.
- [ ] Починить утечку `LiveStateHub.clear_account` в `core/lifecycle_manager.py` и `core/state_hub.py`, вынести `_collect_os_process_metrics` в `asyncio.to_thread` в `core/admin_telemetry.py`, удалить дубль `AdminObserverLogHandler` в `web/app.py`.
- [ ] Починить `core/catalog_sync.py` (исключение `is_paused()` + фоллбэк на `clients[1:]`), добавить `ON CONFLICT` и проверку `is_test` в биллинг, добавить `/api/billing/` и `/obwak/billing/result` в `api_rate_limit_middleware`, сохранить `(is_demo, tg_id)` в `_LIVE_TICKETS` и проверить `boto3` в `requirements.txt`.
- [ ] Написать `tests/test_lifecycle_subscriptions_opt3.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
python -m pytest tests/test_lifecycle_subscriptions_opt3.py tests/test_billing.py tests/test_billing_admin.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js`, `web/routers/storefront.py` и `workers/` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.