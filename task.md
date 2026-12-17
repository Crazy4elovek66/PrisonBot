# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСТРАНЕНИЕ УТЕЧКИ СОСТОЯНИЯ В ТЕСТАХ ПОСЛЕ СПРИНТА 1 ПЕРЕД ПУШЕМ В MAIN

Ты выступаешь в роли Senior Python / Pytest / AsyncIO инженера. Твоя задача - найти и устранить точную причину утечки состояния между тестами в одном процессе, из-за которой в общем прогоне `pytest tests/ -k "security or isolation or auth or guard"` падают `test_three_level_thoughts_modes_auto_transition_and_api` и `test_auth_success_with_telegram_init_data`, и добиться 100% зеленого прогона без единого падения.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Проблема:** После реализации Спринта 1 в общем прогоне `python -m pytest tests/ -k "security or isolation or auth or guard" -q` падают 2 теста из 145:
  - `test_three_level_thoughts_modes_auto_transition_and_api`
  - `test_auth_success_with_telegram_init_data`
  При изолированном запуске оба теста проходят, что указывает на утечку разделяемого состояния между тестами в рамках одного процесса. В GitHub Actions весь `tests/` запускается в одном процессе, поэтому текущий коммит сломает CI и заблокирует деплой.
- **Цель:**
  1. Воспроизвести оба падения в общем прогоне и получить полные traceback-и.
  2. Найти конкретный тест или изменение из Спринта 1, которое оставляет грязное глобальное состояние (или меняет поведение сброса кэша/рантайма/контекста).
  3. Исправить первопричину утечки, не ослабляя проверки безопасности, multi-tenant изоляции и контрактов Спринта 1.
  4. Подтвердить 100% прохождение (`0 failed`) в общем прогоне без изоляции.

---

## 2. КОНФИГУРАЦИЯ

- Затрагиваемые области для проверки и исправления:
  - `tests/test_sprint1_stability_and_isolation.py`
  - Тестовые файлы, содержащие `test_three_level_thoughts_modes_auto_transition_and_api` и `test_auth_success_with_telegram_init_data`, а также `tests/conftest.py` (если есть).
  - Измененные в Спринте 1 модули с глобальным/разделяемым состоянием: `web/deps.py`, `core/runtime_registry.py`, `workers/boss/melee.py`, `client/api/raids.py`.
- Ограничения:
  - Не отключать и не пропускать (`skip`/`xfail`) падающие тесты.
  - Не откатывать защиту multi-tenant изоляции `_flight_cache.invalidate(..., account_id=...)` в `web/deps.py`.
  - Не затрагивать `web/static/app.js` (бюджет `< 1200` строк) и каталог `storage/`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Диагностика первопричины

1. Запустить воспроизведение с коротким traceback для получения точных ошибок:
   ```bash
   python -m pytest tests/ -k "security or isolation or auth or guard" --tb=short -q
   ```
2. Проверить в первую очередь следующие источники утечки состояния:
   - **Новые тесты в `tests/test_sprint1_stability_and_isolation.py`:**
     - не остаются ли после их выполнения мутированные объекты в `core.runtime_registry` (глобальный реестр рантаймов, fallback-словарь локов `_FALLBACK_CURRENCY_LOCKS` или аналогичный), `bot.handlers.bot_context`, `web.deps._flight_cache`, `workers.boss.melee._MELEE_COOLDOWN_BY_ACCOUNT`, `client.api.raids._DUNGEON_ENDPOINT_COOLDOWNS`, `core.config.settings` или `game_guard` состоянии;
     - гарантирован ли полный teardown в `try ... finally` или через `monkeypatch` для каждого теста.
   - **Изменение `web/deps.py` (`_SingleFlightCache.invalidate`):**
     - проверить, не полагаются ли соседние тесты или сам код на очистку кэша при сбросе состояния, и не остается ли закэшированный ответ от предыдущего теста в `_flight_cache`.
   - **Влияние порядка тестов (`test_sprint1_stability_and_isolation.py` vs остальные):**
     - проверить запуск пары: `tests/test_sprint1_stability_and_isolation.py` + файлы с двумя упавшими тестами, чтобы точно определить тест-виновник.

### 3.2. Исправление

1. В тесте-виновнике (и во всех тестах `tests/test_sprint1_stability_and_isolation.py`) обеспечить полную изоляцию и очистку разделяемых глобальных структур (`runtime_registry`, `_flight_cache`, `bot_context`, `settings`, словари кулдаунов и локов) через `monkeypatch` и блоки `finally`.
2. Если в ходе диагностики обнаружится реальный баг в продакшен-коде Спринта 1 (например, неверная работа `get_account_currency_lock`, `invalidate` или побочный эффект в `web/deps.py` / `web/auth.py`), исправить его непосредственно в исходном модуле с сохранением всех контрактов Спринта 1.

---

## 4. ТЕСТИРОВАНИЕ

После исправления выполнить последовательную проверку в одном процессе без изоляции отдельных тестов:

1. Прогнать целевой набор Спринта 1 вместе с файлами ранее упавших тестов.
2. Прогнать полный фильтр `security or isolation or auth or guard` - ожидается `0 failed`.
3. Прогнать ключевые регрессии (`test_sprint1_stability_and_isolation.py`, `test_phase2d_frontend_modules.py`, `test_versioning.py`) - ожидается `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Воспроизвести падение `test_three_level_thoughts_modes_auto_transition_and_api` и `test_auth_success_with_telegram_init_data` в общем прогоне и зафиксировать точные traceback-и.
- [ ] Определить конкретный тест и глобальное состояние, вызывающее утечку.
- [ ] Внести точечное исправление (чистый teardown / фикстуры / фикс в коде при необходимости) без ослабления изоляции и контрактов Спринта 1.
- [ ] Прогнать контрольные тесты и убедиться, что `0 failed`:

```bash
python -m pytest tests/test_sprint1_stability_and_isolation.py -v
python -m pytest tests/ -k "security or isolation or auth or guard" --tb=short -q
python -m pytest tests/test_phase2d_frontend_modules.py tests/test_versioning.py -q
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`) и проверить `git status -s` (убедиться, что `storage/` не затронута).