# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФИКСАЦИЯ СОВМЕСТИМЫХ ВЕРСИЙ ЗАВИСИМОСТЕЙ В `requirements.txt` ДЛЯ CI И ИЗОЛЯЦИЯ `server_health_monitor` В ТЕСТАХ

Ты выступаешь в роли Senior DevOps & Backend Python инженера (Python 3.11 / FastAPI / Starlette / HTTPX / Pytest / GitHub Actions).

Сборка GitHub Actions (`Deploy PrisonBot #78`, шаг `Test & Syntax Check`) завершилась падением (`144 failed, 413 passed`) по двум причинам окружения, не связанным с бизнес-логикой приложения:
1. **Несовместимое обновление FastAPI / OpenTelemetry на CI-раннере:** из-за отсутствия фиксации версий в `requirements.txt` на раннере установился свежий релиз `fastapi` с модулем `fastapi/telemetry/_api.py`, который вызывает `opentelemetry._logs.get_logger(...)` с 3 позиционными и 1 именованным аргументом, что приводит к массовому `TypeError: get_logger() takes 1 positional argument but 3 positional arguments (and 1 keyword-only argument) were given` во всех тестах `TestClient` (а также к пустому ответу `JSONDecodeError` в `test_unhandled_500_exception_sanitized` и сбою `test_user_lifecycle_cards_and_http_500_event`).
2. **Каскадное загрязнение глобального `server_health_monitor` между тестами:** после падения `test_server_health_endpoints_and_state_maintenance_field` глобальный `server_health_monitor` остался в состоянии `maintenance`, из-за чего последующий `tests/test_zaruby.py::test_zaruby_worker_run_cycle_publishes_state_and_records_health` пропустил цикл (`assert 'skipped' == 'ok'`).

Необходимо сделать установку зависимостей в CI и на VPS полностью воспроизводимой, зафиксировав проверенные рабочие версии в `requirements.txt`, а также добавить надежный автосброс `server_health_monitor` в `tests/conftest.py`.

**Жесткие ограничения и правила безопасности:**
- **Не трогать прикладной код и статику:** файлы `web/static/*`, `web/routers/*`, `workers/*`, `core/version.py` и `version.json` в этой задаче не изменяются.
- **Сохранность контрактов тестов:** не удалять и не ослаблять существующие проверки (включая `tests/test_ci_workflow.py` и `test_admin_guards_boss_buy_blocklist_details_and_psutil_in_requirements`).
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные формулировки (`<!-- bump: patch -->`) без упоминания CI, GitHub Actions и внутренней инфраструктуры.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Фиксация совместимых версий в `requirements.txt`
- Снять фактические рабочие версии всех пакетов, перечисленных в `requirements.txt`, из текущей локальной среды Python (где проходят все `557` тестов без ошибок `get_logger()` и `StarletteDeprecationWarning`).
- Обновить `requirements.txt`:
  - зафиксировать совместимые версии (точные пины `==` или жесткие верхние границы `<next_breaking>`, гарантированно исключающие ломающий релиз `fastapi` с несовместимым `fastapi/telemetry/_api.py` и `starlette`/`httpx`-несовместимость);
  - сохранить все необходимые пакеты проекта (включая `psutil`, `asyncpg`, `psycopg` / драйверы PostgreSQL, `pytest`, `httpx`, `Pillow` и др., проверяемые в `tests/test_ci_workflow.py` и других тестах);
  - проверить через `pip check`, что в локальном окружении нет конфликтов зависимостей.
- Проверить `.github/workflows/deploy.yml`: убедиться, что шаг установки зависимостей ставит пакеты строго из `requirements.txt` без сторонних конфликтующих флагов или незафиксированных доустановок (при необходимости зафиксировать совместимость и там, не нарушая `tests/test_ci_workflow.py`).

### 1.2. Автоматический сброс глобального `server_health_monitor` в `tests/conftest.py`
- В `tests/conftest.py` добавить легкую `autouse=True` фикстуру (например, `_reset_server_health_monitor`), которая перед и после каждого теста приводит глобальный `core.server_health.server_health_monitor` к чистому состоянию `online`:
  - `server_health_monitor._state = HealthSnapshot()`
  - `server_health_monitor._failure_timestamps.clear()`
  - `server_health_monitor._last_probe_mono = 0.0`
  - `server_health_monitor._last_skip_log_mono = 0.0`
  - сброс `probe_fn`, `refresh_token_fn`, `on_maintenance_start`, `on_maintenance_end` в `None` и отмена незавершенного `_watchdog_task` (если остался запущен после теста).
- Убедиться, что фикстура не ломает тесты в `tests/test_server_health.py` и полностью исключает каскадное падение `tests/test_zaruby.py` и других воркеров при сбое любого предыдущего теста.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `requirements.txt` - фиксация проверенных совместимых версий зависимостей (`fastapi`, `starlette`, `uvicorn`, `httpx` и остальных пакетов проекта).
- `tests/conftest.py` - `autouse`-фикстура гарантированного сброса `server_health_monitor` между тестами.
- `.github/workflows/deploy.yml` - только если в ходе аудита обнаружится незафиксированная установка `fastapi`/`starlette`/`httpx` мимо `requirements.txt`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Диагностика и фиксация стека FastAPI
- Выполнить локально `python -m pip list` / `python -m pip show fastapi starlette uvicorn httpx pydantic sqlalchemy aiogram apscheduler opentelemetry-api` (если установлен), чтобы точно зафиксировать, какие версии работают стабильно.
- В `requirements.txt` закрепить рабочую версию `fastapi` (и при необходимости `starlette`, `httpx`, `uvicorn`, `anyio`), чтобы `pip install -r requirements.txt` в GitHub Actions и на VPS всегда устанавливал детерминированный совместимый набор библиотек без регрессий `fastapi/telemetry/_api.py`.

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Повышена стабильность сборки и воспроизводимость серверного окружения.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Проверка целостности зависимостей:**
   - `python -m pip check` -> `No broken requirements found.` (код `0`).
2. **Целевые тесты:**
   - `tests/test_ci_workflow.py`
   - `tests/test_server_health.py`
   - `tests/test_zaruby.py`
   - `tests/test_web_hardening.py`
   - `tests/test_admin_observer.py`
   - `tests/test_boss_auto_buy_keys_fix.py`
   - Дополнительно проверить, что если перевести `server_health_monitor` в `maintenance` в одном тесте, то следующий тест стартует со статусом `online`.
3. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит `requirements.txt`, локальных версий и `.github/workflows/deploy.yml`**:
  - Проверить текущее содержимое `requirements.txt` и фактические локальные версии установленных пакетов (`fastapi`, `starlette`, `httpx`, `uvicorn` и др.).
  - Проверить `.github/workflows/deploy.yml` на предмет дополнительных `pip install`, которые могли подтянуть несовместимые пакеты.
- [ ] **Шаг 2. Фиксация версий и изоляция `server_health_monitor`**:
  - Зафиксировать рабочие совместимые версии в `requirements.txt` и проверить `python -m pip check`.
  - Добавить `autouse`-фикстуру сброса `server_health_monitor` в `tests/conftest.py`.
- [ ] **Шаг 3. `RELEASE_NOTES.md` и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `web/static/*`, `core/version.py` и `version.json`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете перечислить зафиксированные версии ключевых пакетов (`fastapi`, `starlette`, `httpx`, `uvicorn` и др.), подтвердить работу сброса `server_health_monitor`, привести результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pip check
python -m pytest -v tests/test_ci_workflow.py tests/test_server_health.py tests/test_zaruby.py tests/test_web_hardening.py tests/test_admin_observer.py tests/test_boss_auto_buy_keys_fix.py
python -m pytest -q tests/
git status --short
```