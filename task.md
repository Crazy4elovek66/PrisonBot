# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ХОТФИКС CI - УСТРАНЕНИЕ `deadlock detected` ПРИ `DROP SCHEMA CASCADE` В TEARDOWN ТЕСТОВ POSTGRESQL 18

Ты выступаешь в роли Senior Principal Backend & QA Infrastructure инженера (Python / AsyncIO / SQLAlchemy 2.0 / asyncpg / PostgreSQL 18 / Pytest / GitHub Actions).

После коммита `#54` прогон `Test & Syntax Check` в GitHub Actions показал `499 passed`, но упал с `1 error` на этапе teardown теста `tests/test_web_api.py::test_live_delta_and_sse_stream_with_query_token` (повторный запуск `Re-run` воспроизводит ошибку):

```text
ERROR tests/test_web_api.py::test_live_delta_and_sse_stream_with_query_token - sqlalchemy.exc.DBAPIError: (sqlalchemy.dialects.postgresql.asyncpg.Error) deadlock detected
[SQL: DROP SCHEMA IF EXISTS "t_557d165ca8" CASCADE]
```

**Причина проблемы:**
- Во время teardown изолированной тестовой схемы `t_*` фоновое соединение (от SSE-стрима, `TestClient` lifespan или пула SQLAlchemy) все еще держит открытую транзакцию/блокировку на таблицах схемы `t_*`, пока `tests/_db_helpers.py` выполняет `DROP SCHEMA IF EXISTS "t_..." CASCADE`. В PostgreSQL 18 на медленном CI-раннере это приводит к `deadlock detected` (SQLSTATE `40P01`).

Необходимо надежно устранить гонку закрытия соединений и сделать удаление временных схем `t_*` в тестах на 100% устойчивым к `deadlock detected` и висячим соединениям в CI.

**Жесткие ограничения и правила безопасности:**
- **Точечный инфраструктурный хотфикс:** НЕ трогать клиентский фронтенд (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json`, `/admin` и бизнес-логику воркеров.
- **НЕ перезаписывать `RELEASE_NOTES.md`:** коммит `#54` еще не задеплоен на VPS из-за падения CI, поэтому текущие заметки в `RELEASE_NOTES.md` должны сохраниться для предстоящего деплоя.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH-деплой.
- Во всех файлах, комментариях и отчете использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Устойчивый teardown схем в `tests/_db_helpers.py`:**
   - Проанализировать `tests/_db_helpers.py` (создание/удаление временного движка и схемы `t_*`, функцию `cleanup_stale_test_schemas`).
   - Гарантировать строгий порядок освобождения ресурсов при teardown:
     1. сначала закрыть и очистить тестовый движок (`await eng.dispose()`) и кэш глобального движка (`reset_engine_cache()`);
     2. выдержать короткую передачу управления event loop (`await asyncio.sleep(0)`), чтобы завершились отменяемые задачи;
     3. выполнять `DROP SCHEMA IF EXISTS "{schema}" CASCADE` через отдельное админ-соединение с механизмом **retry (до 5 попыток с паузой `0.15 * attempt` сек)** при `deadlock detected` (`40P01`), `lock_not_available` (`55P03`) или `ObjectInUseError`;
     4. если на первой попытке пойман deadlock/lock-конфликт - перед повторной попыткой аккуратно завершить зависшие фоновые соединения в тестовой БД `prisonbot_test` (строго с проверкой `datname = current_database() AND pid <> pg_backend_pid() AND current_database() LIKE '%test%'` через `pg_terminate_backend(pid)`), чтобы ни один «осиротевший» коннект не мог заблокировать `DROP SCHEMA`.
   - Применить ту же retry-обертку в `cleanup_stale_test_schemas()`.

2. **Корректное закрытие SSE-стрима и `TestClient` в `tests/test_web_api.py` (и `web/routers/system.py` при необходимости):**
   - Проанализировать `tests/test_web_api.py::test_live_delta_and_sse_stream_with_query_token` и смежные SSE-тесты:
     - убедиться, что `TestClient(app)` используется строго через `with TestClient(app) as client:`, поток SSE закрывается до выхода из контекста, а `bot_context.db_engine` возвращается в исходное состояние в `finally`;
     - проверить, не остаются ли в `state_hub` активные подписчики или фоновые `asyncio.Task` после закрытия SSE-клиента в тесте (при необходимости очищать подписчиков/задачи `state_hub` для тестового аккаунта в teardown).

3. **Стресс-проверка против флаков (`tests/test_web_api.py` и `tests/test_db_helpers`):**
   - Добавить unit-тест на retry-логику `drop_schema` при имитации `deadlock detected` на первых попытках.
   - Прогнать `test_live_delta_and_sse_stream_with_query_token` **10 раз подряд** без единого сбоя, затем прогнать полный `python -m pytest -q tests/` на PostgreSQL 18.7 -> `0 failed`, `0 errors`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `tests/_db_helpers.py` - строгий порядок `dispose()` + `reset_engine_cache()`, retry с backoff при `deadlock detected` / lock-ошибках и безопасный `pg_terminate_backend` для `*_test` БД при повторной попытке.
- `tests/test_web_api.py` - проверка и усиление детерминированного закрытия `TestClient`, SSE-стрима и `state_hub` в `test_live_delta_and_sse_stream_with_query_token` (и других тестах файла, если есть незакрытые стримы/контексты).
- `tests/conftest.py` - при необходимости убедиться, что глобальный `state_hub` и `reset_engine_cache()` корректно сбрасываются между тестами.
- `tests/test_phase3b_postgres.py` (или новый компактный тест в `tests/test_db_optimization.py`) - тест на устойчивость retry-удаления схемы при `deadlock detected`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Безопасный хелпер `_drop_schema_with_retry(conn_or_url, schema_name)` в `tests/_db_helpers.py`
```python
async def _drop_schema_with_retry(admin_engine, schema_name: str, retries: int = 5) -> None:
    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            async with admin_engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            return
        except Exception as exc:
            msg = str(exc).lower()
            is_lock_err = (
                "deadlock detected" in msg
                or "40p01" in msg
                or "lock timeout" in msg
                or "55p03" in msg
                or "being accessed by other users" in msg
            )
            if not is_lock_err or attempt == retries:
                raise
            last_exc = exc
            # Завершаем чужие зависшие бэкенды строго внутри тестовой БД
            try:
                async with admin_engine.begin() as term_conn:
                    await term_conn.execute(
                        text(
                            "SELECT pg_terminate_backend(pid) "
                            "FROM pg_stat_activity "
                            "WHERE datname = current_database() "
                            "  AND current_database() LIKE '%test%' "
                            "  AND pid <> pg_backend_pid()"
                        )
                    )
            except Exception:
                pass
            await asyncio.sleep(0.15 * attempt)
    if last_exc:
        raise last_exc
```

### 3.2. Порядок teardown в `temp_pg_engine` / `tests/_db_helpers.py`
1. В `finally` контекстного менеджера тестового движка:
   - `await engine.dispose()`
   - `reset_engine_cache()`
   - `await asyncio.sleep(0)`
   - вызвать `_drop_schema_with_retry(admin_engine, schema_name)`
   - закрыть `admin_engine` (`await admin_engine.dispose()`).

---

## 4. ТЕСТИРОВАНИЕ

1. Прогнать `tests/test_web_api.py::test_live_delta_and_sse_stream_with_query_token` 10 раз подряд в цикле (в режиме симуляции CI с `TEST_DB_URL` и `DB_URL` на `prisonbot_test`) -> `10/10 passed`, `0 errors`.
2. Прогнать новый unit-тест на `_drop_schema_with_retry` (имитация `deadlock detected` на попытках 1-2 и успех на попытке 3).
3. Прогнать полный `python -m pytest -q tests/` на PostgreSQL 18.7 -> `0 failed`, `0 errors`.
4. Проверить, что в `prisonbot_test` не осталось висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика `tests/_db_helpers.py` и `tests/test_web_api.py`**:
  - Изучить `tests/_db_helpers.py` и `tests/test_web_api.py::test_live_delta_and_sse_stream_with_query_token`, выявить источник незакрытого соединения/блокировки.
- [ ] **Шаг 2. Реализация retry-teardown и чистого закрытия SSE в тестах**:
  - Внедрить `dispose()` + `reset_engine_cache()` + `_drop_schema_with_retry()` (с безопасным `pg_terminate_backend` строго для `current_database() LIKE '%test%'`) в `tests/_db_helpers.py`.
  - Устранить утечку открытого соединения/подписчика в `tests/test_web_api.py::test_live_delta_and_sse_stream_with_query_token` (если обнаружена).
  - Добавить unit-тест на retry при `deadlock detected`.
  - Убедиться, что `RELEASE_NOTES.md`, `version.json`, `web/static/*` и бизнес-логика НЕ затронуты.
- [ ] **Шаг 3. Верификация и очистка**:
  - Прогнать `test_live_delta_and_sse_stream_with_query_token` 10 раз подряд, затем полный `python -m pytest -q tests/` (`0 failed`, `0 errors`).
  - Удалить `__pycache__` и `.pytest_cache`, проверить чистоту `prisonbot_test` и `git status --short` (`git commit` / `git push` НЕ делать!).
  - Выдать короткий отчет с первопричиной, списком правок, результатами 10x-прогона и полного `pytest`, а также нейтральным русскоязычным commit-сообщением.

### Команды верификации

```bash
python -m pytest -v tests/test_web_api.py -k "test_live_delta_and_sse_stream_with_query_token"
python -m pytest -q tests/
git status --short
```