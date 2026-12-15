# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЭКСТРЕННАЯ СТАБИЛИЗАЦИЯ ПУЛА БД (ASYNCPG), УСТРАНЕНИЕ УТЕЧКИ IDLE IN TRANSACTION И ФИКС MIDDLEWARE

Ты выступаешь в роли Senior Python Backend Engineer (Python 3.10, FastAPI, Starlette ASGI, SQLAlchemy 2.0, asyncpg, PostgreSQL 18, APScheduler). Твоя задача - экстренно устранить первопричины продакшен-аварии на `v3.33.0`, приведшей к отравлению пула `asyncpg`, зависанию транзакций в `idle in transaction`, каскаду `InternalClientError` / `ConnectionDoesNotExistError` / `PendingRollbackError` / `QueuePool TimeoutError` и падениям `RuntimeError: No response returned.` в FastAPI. Изменения должны быть максимально безопасными, хирургически точными и не ломать существующую бизнес-логику.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### Диагностированная цепочка аварии (по логам и `pg_stat_activity`)
1. **Зависание транзакций и переполнение пула БД (`20/20`):**
   - В `pg_stat_activity` зафиксировано 8 соединений в состоянии `idle in transaction` при остановленном планировщике и `222` ошибки `QueuePool limit of size 10 overflow 10 reached, connection timed out, timeout 30.00`.
   - Причина: часть воркеров держит открытую сессию/транзакцию БД во время сетевых `await` или не закрывает/не откатывает ее корректно при исключении, а фоновые джобы (`Boss Preset Scheduler`, `Fast Friend Requests Check`, `Background Profile & Obshak Enrichment`) при 29 аккаунтах и 617 задачах одновременно бьют в пул без ограничения параллелизма.
2. **Отравление соединений `asyncpg` и каскад `InternalClientError`:**
   - В логах зафиксированы сотни ошибок `(sqlalchemy.dialects.postgresql.asyncpg.InternalClientError): cannot switch to state 11/12/15; another operation (2) is in progress` и `ConnectionDoesNotExistError: connection was closed in the middle of operation`.
   - Точки первого появления и массового повторения: фоновая задача `ensure_daily_resource_baseline()` (`core/db/snapshots_repo.py:290`, `Task exception was never retrieved` - 27 раз), `[ENRICHMENT]` в `workers/friend_outreach_worker.py` (432 раза), запись урона друзей по боссу в `workers/boss_worker.py` (170 раз), а также `POST /api/v1/account/register` (`PendingRollbackError`).
   - Когда корутина отменяется (`CancelledError`) или две корутины делят одну сессию посреди SQL-операции, испорченное соединение `asyncpg` возвращается обратно в `AsyncAdaptedQueuePool` и роняет все последующие запросы других воркеров и HTTP-эндпоинтов.
3. **Падения `BaseHTTPMiddleware` при обрыве клиента (`web/app.py:432`):**
   - `forwarded_prefix_middleware` регулярно падает с `RuntimeError: No response returned.` на `GET /api/v1/ping` и `GET /api/v1/state` при отвале клиента по таймауту, что дополнительно генерирует `CancelledError` и обрывает SQL-запросы на полпути.

### Цели
1. Гарантировать, что ни одно отравленное или прерванное соединение `asyncpg` никогда не возвращается в пул (автоматическая инвалидация + серверные таймауты PostgreSQL).
2. Исключить `idle in transaction`, `PendingRollbackError` и одновременное использование одной `AsyncSession` из нескольких корутин.
3. Убрать `RuntimeError: No response returned.` путем перевода `forwarded_prefix_middleware` на чистый ASGI middleware.
4. Ограничить конкурентность тяжелых фоновых джобов, чтобы пул БД оставался ниже 80% загрузки при 29+ аккаунтах.

---

## 2. КОНФИГУРАЦИЯ

Добавить параметры защиты PostgreSQL и ограничения фонового параллелизма в `core/config.py` и `.env.example` с безопасными значениями по умолчанию (обратная совместимость при отсутствии в `.env` обязательна):

```env
# Серверные таймауты PostgreSQL (в миллисекундах) для защиты от зависших транзакций
DB_IDLE_IN_TRANSACTION_TIMEOUT_MS=15000
DB_STATEMENT_TIMEOUT_MS=20000
DB_LOCK_TIMEOUT_MS=5000

# Максимальное время жизни соединения в пуле (в секундах)
DB_POOL_RECYCLE_SEC=1800

# Лимит параллельных фоновых DB-джобов (enrichment, fast_friends, boss_presets)
BG_DB_JOB_MAX_CONCURRENCY=4
```

### Требования к конфигурации
- Провалидировать значения при старте: таймауты `>= 1000`, `DB_POOL_RECYCLE_SEC >= 300`, `BG_DB_JOB_MAX_CONCURRENCY >= 1`.
- Не менять текущие дефолты размера пула (`pool_size=10`, `max_overflow=10`), так как на VPS 2 ГБ RAM дальнейшее расширение пула нежелательно.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Защита движка и пула `asyncpg` (`core/db/engine.py`)
1. **Серверные таймауты PostgreSQL в `connect_args`:**
   - При создании `create_async_engine(...)` для PostgreSQL (`asyncpg`) передать `connect_args["server_settings"]`:
     ```python
     "server_settings": {
         "idle_in_transaction_session_timeout": str(settings.DB_IDLE_IN_TRANSACTION_TIMEOUT_MS),
         "statement_timeout": str(settings.DB_STATEMENT_TIMEOUT_MS),
         "lock_timeout": str(settings.DB_LOCK_TIMEOUT_MS),
     }
     ```
   - Убедиться, что включены `pool_pre_ping=True`, `pool_recycle=settings.DB_POOL_RECYCLE_SEC`, `pool_reset_on_return="rollback"`.
   - Сохранить полную совместимость с SQLite (если в тестах используется `sqlite+aiosqlite`, `server_settings` передавать только для диалекта `postgresql`).
2. **Принудительная инвалидация отравленных соединений в `get_session()` / фабрике сессий:**
   - В контекстном менеджере `get_session()` (и в FastAPI dependency, если он отдельный):
     - В блоке `except BaseException as exc:` (включая `asyncio.CancelledError` и `sqlalchemy.exc.DBAPIError` / `InternalError`):
       - Если ошибка связана с поврежденным состоянием `asyncpg` (`InternalClientError`, `ConnectionDoesNotExistError`, `InterfaceError`, `CancelledError` или сообщение содержит `another operation` / `cannot switch to state` / `connection was closed`):
         - Принудительно инвалидировать подлежащее соединение (`await conn.invalidate()` или `session.sync_session.connection().invalidate()` в `try/except`), чтобы пул **уничтожил** это TCP-соединение, а не вернул его следующему воркеру.
       - Для остальных исключений гарантированно выполнять `await session.rollback()` внутри `try/except` (защита от `PendingRollbackError`).
       - Пробрасывать исходное исключение дальше без замалчивания.
     - В блоке `finally:` гарантированно закрывать сессию (`await session.close()`), безопасно перехватывая ошибки закрытия уже разорванного соединения.

### 3.2. Изоляция `ensure_daily_resource_baseline()` и аудит `create_task` / `gather`
1. **Исправить `core/db/snapshots_repo.py:290` (`ensure_daily_resource_baseline`):**
   - Проверить все места вызова `ensure_daily_resource_baseline()`.
   - Гарантировать, что функция **всегда** создает собственную короткоживущую `AsyncSession` внутри себя и никогда не принимает/не переиспользует внешнюю сессию.
   - Обернуть тело фоновой задачи (или хелпер ее запуска через `asyncio.create_task`) в `try/except Exception` с логированием на уровне `WARNING`, и сохранять ссылку на задачу (или `add_done_callback`), чтобы полностью исключить `asyncio: Task exception was never retrieved`.
   - Добавить дедупликацию по `(account_id, day_key)`, чтобы параллельные вызовы не плодили десятки конкурирующих фоновых задач для одного аккаунта.
2. **Аудит точек массовых `InternalClientError` и `idle in transaction`:**
   - Проверить следующие модули на предмет (а) шаринга одной `AsyncSession` между `asyncio.gather` / `create_task`, (б) удержания открытой сессии БД во время HTTP/MTProto запросов (`await self.http...`):
     - `workers/friend_outreach_worker.py` (`[ENRICHMENT]`)
     - `workers/boss_worker.py` (запись урона друзей по боссу и `get_bootstrap`)
     - `workers/social_worker.py` (получение заявок в друзья и `ActionLog`)
     - `web/routers/accounts.py` (`POST /api/v1/account/register` - причина `PendingRollbackError`)
   - Везде, где найдено удержание сессии БД во время сетевого вызова, разделить поток на короткие транзакции: `read DB -> close session -> HTTP/network I/O -> open short session -> write DB & commit -> close session`.
   - Везде, где найдено параллельное использование одной сессии в `asyncio.gather` / `create_task`, выдать каждой корутине отдельную короткую сессию или выполнять DB-операции последовательно.

### 3.3. Перевод `forwarded_prefix_middleware` на чистый ASGI (`web/app.py:432`)
1. В `web/app.py` переписать `forwarded_prefix_middleware` (строка ~432) с `@app.middleware("http")` (`BaseHTTPMiddleware`) на **чистый ASGI middleware класс** (например, `ForwardedPrefixMiddleware`), который модифицирует `scope["root_path"]` / путь напрямую и вызывает `await self.app(scope, receive, send)`.
2. Это полностью устраняет известный баг Starlette `BaseHTTPMiddleware` с `RuntimeError: No response returned.` при отвале клиента во время длинного ответа и предотвращает лишние `CancelledError` в эндпоинтах.
3. Проверить остальные `@app.middleware("http")` в `web/app.py`: если среди них есть легкие прослойки, оборачивающие все `/api/v1/*` запросы, убедиться, что они корректно работают при `ClientDisconnect` и не глотают/не ломают `response`.

### 3.4. Ограничение конкурентности фоновых DB-джобов планировщика
1. В `core/scheduler.py` / `core/module_registry.py` ввести общий `asyncio.Semaphore(settings.BG_DB_JOB_MAX_CONCURRENCY)` (дефолт `4`) для высокочастотных фоновых джобов, которые не проходят через основной воркер-семафор:
   - `Boss Preset Scheduler`
   - `Fast Friend Requests Check`
   - `Background Profile & Obshak Enrichment`
2. Захватывать семафор строго **до** открытия сессии БД (и освобождать сразу после завершения цикла или на время длинных сетевых пауз).
3. Убедиться, что `coalesce=True` и `misfire_grace_time` в APScheduler настроены так, чтобы при кратковременной задержке не копилась лавина пропущенных запусков.

---

## 4. ТЕСТИРОВАНИЕ

Создать файл тестов `tests/test_db_pool_resilience.py`, покрывающий:
1. **Конфигурация таймаутов PostgreSQL:** проверка, что при построении `connect_args` для PostgreSQL корректно передаются `idle_in_transaction_session_timeout`, `statement_timeout`, `lock_timeout`, а для SQLite `server_settings` не добавляется.
2. **Инвалидация отравленного соединения:** эмуляция `InternalClientError` (`another operation is in progress`) и `asyncio.CancelledError` внутри `get_session()` - проверка, что вызывается `invalidate()` соединения, сессия закрывается, а ошибка корректно пробрасывается без `PendingRollbackError`.
3. **Гарантированный `rollback` при обычном исключении:** эмуляция ошибки внутри `get_session()` и проверка, что выполняется `rollback()`, а следующая сессия работает штатно.
4. **Безопасность `ensure_daily_resource_baseline()`:** проверка, что задача использует изолированную сессию, не падает с необработанным исключением при сбое БД и дедуплицирует параллельные вызовы.
5. **Чистый ASGI `ForwardedPrefixMiddleware`:** тест с заголовком `X-Forwarded-Prefix` и имитацией разрыва соединения клиента без `RuntimeError: No response returned.`.
6. **Семафор фоновых DB-джобов:** проверка, что одновременно выполняется не более `BG_DB_JOB_MAX_CONCURRENCY` джобов.
7. **Полный регрессионный прогон** всей существующей тестовой базы проекта.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] Изучить `core/db/engine.py`, `core/db/snapshots_repo.py` (около строки 290), `workers/friend_outreach_worker.py`, `workers/boss_worker.py`, `workers/social_worker.py`, `web/routers/accounts.py` и `web/app.py` (около строки 432).
- [ ] Добавить `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`, `DB_STATEMENT_TIMEOUT_MS`, `DB_LOCK_TIMEOUT_MS`, `DB_POOL_RECYCLE_SEC` и `BG_DB_JOB_MAX_CONCURRENCY` в `core/config.py` и `.env.example`.
- [ ] Обновить `core/db/engine.py`: добавить `server_settings` для PostgreSQL, `pool_pre_ping=True`, `pool_recycle`, `pool_reset_on_return="rollback"` и принудительную инвалидацию соединения в `get_session()` при `asyncpg`-сбоях и `CancelledError`.
- [ ] Изолировать и защитить `ensure_daily_resource_baseline()` в `core/db/snapshots_repo.py`; устранить удержание сессий БД поверх сетевых вызовов и шаринг сессий в `enrichment`, записи урона друзей, `social_worker` и `POST /api/v1/account/register`.
- [ ] Переписать `forwarded_prefix_middleware` в `web/app.py` на чистый ASGI middleware.
- [ ] Добавить `BG_DB_JOB_MAX_CONCURRENCY` семафор для `Boss Preset Scheduler`, `Fast Friend Requests Check` и `Background Profile & Obshak Enrichment`.
- [ ] Написать тесты в `tests/test_db_pool_resilience.py`, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и прогнать весь набор тестов.

### Команды для проверки
```bash
pytest tests/test_db_pool_resilience.py -v
pytest -q
```