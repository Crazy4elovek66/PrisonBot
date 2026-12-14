# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОПТИМИЗАЦИЯ ПУЛА СОЕДИНЕНИЙ БД (SQLALCHEMY QUEUEPOOL) И СГЛАЖИВАНИЕ ПИКОВЫХ НАГРУЗОК

Ты выступаешь в роли Senior Python Backend Engineer (FastAPI, SQLAlchemy 2.0, PostgreSQL 18, asyncio, APScheduler). Твоя задача - устранить исчерпание пула соединений `QueuePool` (`QueuePool limit of size 6 overflow 6 reached, connection timed out, timeout 15.00`), провести аудит жизненного цикла сессий БД в воркерах и веб-роутерах, а также ограничить пиковый параллелизм фоновых задач без избыточного потребления RAM на текущем сервере (1 vCPU / 2 ГБ RAM).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### Проблема
При росте числа активных аккаунтов (29+ пользователей) и в периоды пиковой активности (сброс суточных лимитов в 00:00 МСК, массовые циклы `boss_worker`, `Boss Preset Scheduler` и `routine_worker`) исчерпывается текущий лимит пула SQLAlchemy (6 + 6 = 12 соединений). В результате падают по `sqlalchemy.exc.TimeoutError` (15с) критичные задачи и пользовательские запросы WebApp:
- `core.module_registry` (`Managed job boss error`)
- `workers.boss_worker` (`Ошибка при получении bootstrap босса`)
- `apscheduler.executors.default` (`Boss Preset Scheduler`)
- `web.routers.profile` (`Error fetching talents`)

### Цели
1. Устранить `TimeoutError` в `QueuePool` при 30-50 активных аккаунтах.
2. Исключить удержание открытых соединений БД во время сетевых запросов к игровому API, вызовов Telethon и пауз `asyncio.sleep` (включая ретраи HTTP 429).
3. Обеспечить приоритет и отзывчивость WebApp-запросов (`web/routers/*`) во время фоновых циклов воркеров.
4. Сохранить потребление RAM PostgreSQL в безопасных пределах для VPS 2 ГБ RAM (не раздувать пул до 50+ соединений).
5. Добавить телеметрию состояния пула БД в диагностический слепок.

---

## 2. КОНФИГУРАЦИЯ

Вынести параметры пула SQLAlchemy и лимиты параллелизма в конфигурацию проекта (через переменные окружения `.env` и модуль настроек, например `core/config.py` или аналогичный в репозитории), чтобы при будущем переезде на более мощный VPS их можно было менять без правки кода.

### Переменные окружения (значения по умолчанию для текущего VPS 2 ГБ RAM)
```env
# Настройки SQLAlchemy QueuePool (итого макс. 20 соединений вместо 12)
DB_POOL_SIZE=10
DB_MAX_OVERFLOW=10
DB_POOL_TIMEOUT=30
DB_POOL_RECYCLE=1800
DB_POOL_PRE_PING=true

# Ограничение параллелизма фоновых воркеров
BOSS_WORKER_MAX_CONCURRENCY=5
ROUTINE_WORKER_MAX_CONCURRENCY=4
SCHEDULER_START_JITTER_MAX_SEC=15
```

### Требования к конфигурации
- Значения должны валидироваться при старте (`DB_POOL_SIZE >= 2`, `DB_MAX_OVERFLOW >= 0`, `DB_POOL_TIMEOUT >= 5`).
- Сохранить обратную совместимость: если переменные не заданы в `.env`, применяются указанные дефолты.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Инициализация движка SQLAlchemy
Найти точку создания `Engine` (в `core/db/` или аналогичном модуле) и передать параметры из конфигурации:
```python
engine = create_engine(
    database_url,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_timeout=settings.DB_POOL_TIMEOUT,
    pool_recycle=settings.DB_POOL_RECYCLE,
    pool_pre_ping=settings.DB_POOL_PRE_PING,
)
```
*(Если в проекте дополнительно используется отдельный движок или `async_engine`, применить аналогичную конфигурацию с учетом суммарного лимита соединений, чтобы общее число не превышало 20-24.)*

### 3.2. Аудит и рефакторинг долгих сессий БД (Критично)
Проверить все места, где открывается сессия БД (`SessionLocal()`, контекстные менеджеры БД, `Depends(get_db)`), в первую очередь в:
- `workers/boss_worker.py`
- `core/module_registry.py`
- `core/scheduler.py` (включая `Boss Preset Scheduler`)
- `workers/routine_worker.py`
- `web/routers/profile.py` (особенно обработчик `talents`) и остальных роутерах `web/routers/*.py`, которые выполняют запросы к внешнему API игры.

**Обязательный паттерн работы с БД:**
1. **Запрещено** держать открытую сессию БД во время:
   - любых HTTP-запросов к игровому серверу (`client/http_client.py`, `client/api/*`);
   - вызовов Telethon MTProto (`telegram/*`);
   - пауз `asyncio.sleep(...)`, ретраев HTTP 429/5xx и ожиданий семафоров.
2. Перевести все найденные длинные транзакции на схему **«Прочитал -> Закрыл сессию -> Сходил в сеть -> Открыл сессию -> Записал -> Закрыл»**:
   ```python
   # 1. Короткое чтение нужных данных в plain-объекты / dict / dataclass
   with session_scope() as db:
       account_ctx = load_account_context(db, account_id)

   # 2. Сетевой вызов БЕЗ открытой сессии БД
   api_result = await game_client.get_bootstrap(account_ctx)

   # 3. Короткая запись результата
   with session_scope() as db:
       save_bootstrap_result(db, account_id, api_result)
   ```
3. **Для FastAPI роутеров (`web/routers/profile.py` и др.):**
   - Убрать `db: Session = Depends(get_db)` из сигнатуры эндпоинтов, которые внутри делают `await` к внешнему API (потому что FastAPI держит зависимость `get_db` открытой до самого завершения HTTP-ответа, блокируя слот пула на все время ответа игрового сервера).
   - Вместо этого открывать короткоживущую сессию внутри эндпоинта только на момент чтения/записи в PostgreSQL и немедленно закрывать ее перед `await` сетевых вызовов.
4. Проверить, что при любых исключениях внутри сессии гарантированно выполняется `rollback()` и `close()` (нет утечек незакрытых сессий).

### 3.3. Ограничение пикового параллелизма и джиттер планировщика
1. **Семафоры для воркеров:**
   - Ввести `asyncio.Semaphore(settings.BOSS_WORKER_MAX_CONCURRENCY)` для циклов `boss_worker` / `Boss Preset Scheduler` и `asyncio.Semaphore(settings.ROUTINE_WORKER_MAX_CONCURRENCY)` для `routine_worker`.
   - Захват семафора должен происходить **до** открытия сессии БД и старта сетевого цикла аккаунта, чтобы одновременно не запускалось 25+ тяжелых циклов.
2. **Разброс старта задач (Jitter):**
   - В `core/scheduler.py` при регистрации периодических джобов `APScheduler` для аккаунтов добавить случайный начальный сдвиг `next_run_time` (или `jitter` в триггере) в пределах `0..SCHEDULER_START_JITTER_MAX_SEC` секунд (пропорционально интервалу джоба), чтобы аккаунты не стартовали синхронным залпом в одну секунду.

### 3.4. Телеметрия и мониторинг пула
1. Добавить хелпер `get_db_pool_stats() -> dict`, возвращающий:
   - `pool_size` (`pool.size()`)
   - `checked_in` (`pool.checkedin()`)
   - `checked_out` (`pool.checkedout()`)
   - `overflow` (`pool.overflow()`)
   - `max_capacity` (`pool_size + max_overflow`)
2. При достижении загрузки пула `>= 80%` (или при перехвате `sqlalchemy.exc.TimeoutError`) писать структурированное предупреждение в лог с текущими счетчиками `checked_out`, `overflow`, `pool_size`.
3. Добавить строку со статистикой пула БД в генератор диагностического слепка (раздел `2. Система и Сервис`), чтобы в следующих слепках было видно фактическое использование пула.

---

## 4. ТЕСТИРОВАНИЕ

Написать модульные тесты (например, `tests/test_db_pool_optimization.py`), покрывающие:
1. **Конфигурацию пула:** корректное чтение дефолтных значений (`10 / 10 / 30 / 1800 / True`) и переопределение через переменные окружения.
2. **Короткоживущие сессии:** тест с моком медленного сетевого вызова (`asyncio.sleep(0.2)`) в `boss_worker` и в обработчике `web/routers/profile.py` (talents), проверяющий, что во время выполнения сетевого вызова количество занятых соединений в пуле (`checked_out`) равно `0` (или сессия уже закрыта до входа в сетевой вызов).
3. **Семафор параллелизма:** запуск 15 параллельных корутин воркера при `max_concurrency=4` - проверка, что максимальное число одновременно активных выполнений не превышает `4`.
4. **Телеметрию пула:** проверка формата и корректности значений `get_db_pool_stats()`.
5. **Отсутствие регрессий:** прогон всего существующего набора тестов проекта.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] Найти и проанализировать инициализацию SQLAlchemy `Engine` и `SessionLocal` в проекте.
- [ ] Добавить параметры `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_POOL_RECYCLE`, `DB_POOL_PRE_PING`, `BOSS_WORKER_MAX_CONCURRENCY`, `ROUTINE_WORKER_MAX_CONCURRENCY`, `SCHEDULER_START_JITTER_MAX_SEC` в конфиг и `.env.example`.
- [ ] Провести полный аудит `workers/boss_worker.py`, `core/module_registry.py`, `core/scheduler.py`, `workers/routine_worker.py` и `web/routers/profile.py` (плюс смежных роутеров) на предмет удержания сессий БД во время `await` сетевых запросов и `sleep`.
- [ ] Перевести найденные длинные сессии на короткоживущий паттерн (read -> close -> I/O -> write -> close) и убрать долгий `Depends(get_db)` из сетевых эндпоинтов.
- [ ] Внедрить `asyncio.Semaphore` для ограничения параллелизма тяжелых воркеров и добавить jitter при планировании джобов в `APScheduler`.
- [ ] Реализовать `get_db_pool_stats()`, логирование высокой загрузки пула и вывод метрик пула в диагностический слепок.
- [ ] Написать тесты `tests/test_db_pool_optimization.py` и убедиться, что все тесты проходят.

### Команды для проверки
```bash
pytest tests/test_db_pool_optimization.py -v
pytest -q
```