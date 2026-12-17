# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОБНОВЛЕНИЕ УСТАРЕВШИХ ТЕСТОВ ПОД НОВЫЕ КОНТРАКТЫ СПРИНТА 1 (ИЗОЛЯЦИЯ 404-КУЛДАУНА И СБРОС КД РУКОПАШКИ)

Ты выступаешь в роли Senior Python / Pytest Backend Engineer. Твоя задача - актуализировать два устаревших теста, упавших в CI после внедрения Спринта 1, приведя их в соответствие с новыми контрактами multi-tenant изоляции (`AUD-34-02`) и сброса КД рукопашки между боями (`AUD-31-02`), а также подтвердить прохождение всех трех ранее упавших в CI тестов.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Контекст:** В полном прогоне CI (`892` теста) упали 3 теста:
  1. `tests/test_web_api.py::test_friends_summary_deltas_and_conversion` - уже исправлен в предыдущем коммите (требуется только контрольная проверка).
  2. `tests/test_db_pool_and_background_fixes.py::test_discovery_global_404_cooldown_shared_across_accounts` - проверяет старое поведение, где `404` на `/api/dungeons/guild-damage` у аккаунта `1` ставил глобальный кулдаун на аккаунт `2`. В Спринте 1 (`AUD-34-02`) кулдаун осознанно изолирован строго по `account_id`.
  3. `tests/test_stability_block2.py::test_melee_server_cooldown_and_insufficient_weapon_stops_repeats` (строка 134) - проверяет старое поведение, где КД рукопашки `kneeEar` с первого боя (`s_cd_1`) переносился на новый бой (`s_cd_2`). По новому железному правилу Спринта 1 (`AUD-31-02`) КД рукопашки сбрасывается при смене/завершении боя.
- **Цель:**
  1. Обновить оба устаревших теста под актуальные контракты Спринта 1 без отката продакшен-исправлений.
  2. Подтвердить прохождение всех трех ранее упавших в CI тестов и сопутствующих регрессий.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `tests/test_db_pool_and_background_fixes.py`
  - `tests/test_stability_block2.py`
- Запрещено:
  - Откатывать или ослаблять исправления Спринта 1 в `client/api/raids.py`, `workers/boss/melee.py`, `web/deps.py`.
  - Изменять `web/static/app.js` и каталог `storage/`.
  - Пропускать или отключать тесты через `skip` / `xfail`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Обновление `tests/test_db_pool_and_background_fixes.py`

1. В тесте `test_discovery_global_404_cooldown_shared_across_accounts` (около строки 225-240):
   - Обновить docstring и проверки под per-account изоляцию (`AUD-34-02`):
     - после `_handle_dungeon_endpoint_error(api1, "guild_damage", err_404)` проверять:
       - `assert _is_dungeon_endpoint_on_cooldown(api1, "guild_damage") is True`
       - `assert _is_dungeon_endpoint_on_cooldown(api2, "guild_damage") is False` (404 у аккаунта `1` не должен блокировать аккаунт `2`).
   - Убедиться, что `_DUNGEON_ENDPOINT_COOLDOWNS.clear()` выполняется в `try ... finally`, чтобы тест не оставлял мусор для соседних тестов.

### 3.2. Обновление `tests/test_stability_block2.py`

1. В тесте `test_melee_server_cooldown_and_insufficient_weapon_stops_repeats` (около строки 125-145):
   - Сохранить проверку внутри одного боя `s_cd_1`:
     - первый вызов `trigger_auto_melee(bootstrap=bs, config=cfg)` бьет `kneeEar` и фиксирует серверный КД;
     - второй вызов для того же `bs` (`s_cd_1`) блокируется локальным КД: `assert hit_calls == ["kneeEar"]`.
   - Обновить проверку при переходе к новому бою `bs2` (`sessionId="s_cd_2"`):
     - в новом бою КД от `s_cd_1` не должен блокировать первый удар: после `await w.trigger_auto_melee(bootstrap=bs2, config=cfg)` проверять `assert hit_calls == ["kneeEar", "kneeEar"]`;
     - повторный вызов в рамках того же `bs2` (`s_cd_2`) снова должен блокироваться новым КД: `await w.trigger_auto_melee(bootstrap=bs2, config=cfg)` -> `assert hit_calls == ["kneeEar", "kneeEar"]`.
   - Убедиться, что `_MELEE_COOLDOWN_BY_ACCOUNT.clear()` выполняется и в `finally` блока теста.

### 3.3. Контроль `tests/test_web_api.py`

1. Проверить, что `tests/test_web_api.py::test_friends_summary_deltas_and_conversion` проходит без дополнительных правок. Если обнаружится остаточная проблема с кэшем - устранить ее без нарушения multi-tenant изоляции в `web/deps.py`.

---

## 4. ТЕСТИРОВАНИЕ

Выполнить прогон всех трех ранее упавших тестов вместе в одном процессе, а также ключевых сьютов Спринта 1 и фронтенда:

1. Совместный прогон трех ранее упавших в CI тестов (`0 failed`).
2. Прогон `tests/test_sprint1_stability_and_isolation.py`, `tests/test_modal_scroll_and_webview_compat.py`, `tests/test_phase2d_frontend_modules.py`, `tests/test_versioning.py` (`0 failed`).
3. Прогон полных файлов `tests/test_db_pool_and_background_fixes.py` и `tests/test_stability_block2.py` (`0 failed`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Открыть `tests/test_db_pool_and_background_fixes.py` и обновить `test_discovery_global_404_cooldown_shared_across_accounts` под per-account изоляцию 404-кулдауна (с очисткой в `finally`).
- [ ] Открыть `tests/test_stability_block2.py` и обновить `test_melee_server_cooldown_and_insufficient_weapon_stops_repeats` под сброс КД рукопашки при смене боя `s_cd_1 -> s_cd_2` и повторную блокировку внутри `s_cd_2` (с очисткой в `finally`).
- [ ] Запустить контрольные тесты и убедиться, что все проверки зеленые:

```bash
python -m pytest tests/test_db_pool_and_background_fixes.py tests/test_stability_block2.py tests/test_web_api.py::test_friends_summary_deltas_and_conversion -v
python -m pytest tests/test_sprint1_stability_and_isolation.py tests/test_modal_scroll_and_webview_compat.py tests/test_phase2d_frontend_modules.py tests/test_versioning.py -q
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`) и проверить `git status -s` (убедиться, что изменены только нужные тестовые файлы, а `storage/` не затронута).