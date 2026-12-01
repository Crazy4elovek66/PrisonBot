# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ЗАВИСИМОСТИ ОТ ДАТЫ В ТЕСТЕ `tests/test_phase2a_db_and_registry.py` (ПАДЕНИЕ CI ПОСЛЕ 00:00 МСК)

Ты выступаешь в роли Senior Python & QA инженера (Python / AsyncIO / Pytest).

Код Фазы 2Б полностью исправен (`449 passed`), единственное падение в GitHub Actions произошло в новом тесте `tests/test_phase2a_db_and_registry.py::test_db_lifecycle_and_multi_account_isolation` из-за смены календарных суток по МСК (`2026-12-01 -> 2026-12-02`): тест передал захардкоженную дату `"2026-12-01"` в `ensure_daily_resource_baseline()`, а затем вызвал `compute_daily_resource_deltas()` без `now_msk`. После `00:00 МСК` функция `compute_daily_resource_deltas()` взяла текущую дату `"2026-12-02"`, создала новую базу со значением `125` и вернула дельту `0` вместо ожидаемых `25`.

**Жесткие ограничения и правила безопасности:**
- **НЕ изменять** продакшн-код (`core/*`, `web/*`, `workers/*`, `client/*`, `bot/*`, `main.py`), `version.json`, `RELEASE_NOTES.md` и файлы фронтенда (`web/static/*`).
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- Во всех комментариях и коде использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Устранить зависимость от системных часов в `tests/test_phase2a_db_and_registry.py`:**
   - В `test_db_lifecycle_and_multi_account_isolation` использовать единый детерминированный момент времени `fixed_now_msk = datetime(2026, 12, 1, 12, 0, 0, tzinfo=MSK_TZ)` и `day_msk = fixed_now_msk.strftime("%Y-%m-%d")` для обоих вызовов `ensure_daily_resource_baseline(day_msk, ...)` и `compute_daily_resource_deltas(..., now_msk=fixed_now_msk, engine=eng, account_id=1)` (а также проверить дельты для `account_id=2` с тем же `now_msk=fixed_now_msk`, подтвердив изоляцию).
   - В блоке `finally` подчищать тестовые ключи из `legacy_db._last_known_resources` (или сохранять/восстанавливать исходное состояние), чтобы тест не оставлял следов в памяти.
2. **Аудит остальных новых тестов Фазы 2 (`tests/test_phase2a_db_and_registry.py`, `tests/test_phase2b_routers.py`):**
   - Проверить оба файла на любые другие захардкоженные даты (`"2026-12-01"`, `"2026-11-30"` и т.п.) без явной передачи `now_msk` / `now_utc`, чтобы CI гарантированно проходил в любой день года и в любом часовом поясе.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `tests/test_phase2a_db_and_registry.py` - фиксация `now_msk` в `test_db_lifecycle_and_multi_account_isolation` и очистка `_last_known_resources` в `finally`.
- `tests/test_phase2b_routers.py` - правка только при обнаружении аналогичной зависимости от текущей даты.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

1. В `tests/test_phase2a_db_and_registry.py` импортировать `datetime` и `MSK_TZ` из `core.config`:
   ```python
   fixed_now_msk = datetime(2026, 12, 1, 12, 0, 0, tzinfo=MSK_TZ)
   fixed_day_msk = fixed_now_msk.strftime("%Y-%m-%d")
   ```
2. Передавать `fixed_day_msk` в `ensure_daily_resource_baseline(...)` и `now_msk=fixed_now_msk` в `compute_daily_resource_deltas(...)`:
   ```python
   await legacy_db.ensure_daily_resource_baseline(fixed_day_msk, res1, engine=eng, account_id=1)
   await legacy_db.ensure_daily_resource_baseline(fixed_day_msk, res2, engine=eng, account_id=2)

   deltas = await legacy_db.compute_daily_resource_deltas(
       {"cigarettes": 125, "sugar": 20, "rubles": 5, "paper": 30, "soap": 2, "stew": 1},
       now_msk=fixed_now_msk,
       engine=eng,
       account_id=1,
   )
   assert deltas is not None
   assert deltas["day_msk"] == fixed_day_msk
   assert deltas["deltas"]["cigarettes"] == 25
   ```
3. Проверить в `finally` очистку временного ключа `account_id=2` из `legacy_db._last_known_resources`.

---

## 4. ТЕСТИРОВАНИЕ

1. Проверить точечный прогон `tests/test_phase2a_db_and_registry.py` и `tests/test_phase2b_routers.py` - `0 failed`.
2. Проверить полный прогон `python -m pytest -q tests/` - `450 passed`, `0 failed`.
3. Убедиться через `git status --short`, что изменен только тестовый файл (продакшн-код, `version.json` и `RELEASE_NOTES.md` не затронуты).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Фикс даты в `tests/test_phase2a_db_and_registry.py`**:
  - Передать явный `now_msk=datetime(2026, 12, 1, 12, 0, 0, tzinfo=MSK_TZ)` в `compute_daily_resource_deltas()` и очистить тестовое состояние `_last_known_resources` в `finally`.
- [ ] **Шаг 2. Проверка `tests/test_phase2b_routers.py` на хардкод дат**:
  - Убедиться в отсутствии скрытой привязки к текущему дню.
- [ ] **Шаг 3. Полный прогон тестов и очистка кэшей**:
  - Выполнить `python -m pytest -v tests/test_phase2a_db_and_registry.py tests/test_phase2b_routers.py` и полный `python -m pytest -q tests/` (`0 failed`), удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).

### Команды верификации

```bash
python -m pytest -v tests/test_phase2a_db_and_registry.py tests/test_phase2b_routers.py
python -m pytest -q tests/
git status --short
```