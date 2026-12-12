# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: АУДИТ И ИСПРАВЛЕНИЕ ТРЕБОВАНИЯ КЛЮЧЕЙ ДЛЯ ХИРУРГА И КОМБО-БОССОВ (УСТРАНЕНИЕ ОШИБОЧНОГО «3 КЛЮЧА»)

Ты выступаешь в роли Senior Principal Python & QA инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `744 passed`, незапушенные локальные изменения в 5 файлах):**
- В предыдущем ТЗ была допущена ошибка в исходной предпосылке: для босса **«Хирург» (`id=8`)** было ошибочно указано требование `3` ключа (ошибочно спутано с показателем `(3/3)` на скриншоте), тогда как на деле для запуска боя с Хирургом требуется **`1` ключ** (как и указано в реальном каталоге игры `storage/bosses_catalog.json`: `requiredKeysCount: 1`).
- Перед пушем обновления необходимо провести жесткую ревизию всех текущих незапушенных правок в `client/api/boss.py`, `client/api/combo.py`, `web/routers/combo.py` и `tests/test_combo_module.py`:
  1. Убедиться, что в продакшн-коде **нигде** не захардкожено `3` ключа и что `required_keys` берется строго из реального поля стоимости ключей (`keysRequired.count` / `requiredKeysCount` / `availability.requirements[type=keys].required`), а не из счетчиков побед/разблокировки/лимитов.
  2. Проверить реальные поля `keysRequired` / `requiredKeysCount` и требования ключей по режимам комбо для **всех 11 комбо-боссов** строго по `storage/bosses_catalog.json` и коду `BossAPI` (без домыслов).
  3. Исправить регрессионный тест `test_combo_real_boss_keys_via_evaluate_availability_and_multiuser_isolation` в `tests/test_combo_module.py` на реальный контракт Хирурга (`required_keys == 1`, `owned_keys == 5`).

**Жесткие ограничения:**
- **Никаких выдуманных чисел:** все требования по ключам в коде и в тестах обязаны на 100% совпадать с реальными данными из `storage/bosses_catalog.json` и реальными структурами `BossAPI.get_all_bosses()` / `BossAPI.evaluate_bosses_availability()`.
- **Сохранить полезный фикс из предыдущей итерации:** сохранение `ownedKeys` / `availableKeys` в `BossAPI.evaluate_bosses_availability()` и корректное извлечение `owned_keys` (чтобы `5` ключей Хирурга не превращались в `0`) и `int`/`str` ключей в `ctx["bosses"]` должны остаться рабочими.
- Не ломать существующие модули и все тесты на PostgreSQL 18.7.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Ревизия продакшн-кода (`client/api/boss.py`, `client/api/combo.py`, `web/routers/combo.py`)
1. Проверить `git diff` по файлам `client/api/boss.py`, `client/api/combo.py`, `web/routers/combo.py`:
   - Убедиться, что для Хирурга (`id=8`) и остальных 10 комбо-боссов `required_keys` определяется **строго** по реальному требованию ключей (`keysRequired.count` / `requiredKeysCount` / `requirements[type=="keys"].required`).
   - Проверить, какое именно значение `required_keys` вернется на проде для Хирурга (`id=8`) при `owned_keys = 5`:
     - Для `Хирург - Пацанский` -> `keys_required == 1` (если в реальном `storage/bosses_catalog.json` и `BossAPI` стоит `1`), `keys_owned == 5`, `has_enough_keys == True`.
     - Для `Хирург - Блатной` -> `keys_required == 1`, `keys_owned == 5`, `has_enough_keys == True`.
     - Для `Хирург - Авторитетный` -> проверить реальное требование доп. ключей комбо в `storage/bosses_catalog.json` (если требуется ключ другого босса или доп. ключи - проверять строго по реальному полю из каталога/API, без догадок).
   - Вывести в отчет реальную таблицу из `storage/bosses_catalog.json` по всем `11` комбо-боссам: `boss_id`, имя, `requiredKeysCount` / `requiredKeyBossId` и требования по режимам комбо, чтобы исключить любые расхождения с игрой.

### 1.2. Исправление теста (`tests/test_combo_module.py`)
1. Обновить `test_combo_real_boss_keys_via_evaluate_availability_and_multiuser_isolation` в `tests/test_combo_module.py`:
   - Заменить ошибочные `3` ключа у Хирурга на реальные данные из `storage/bosses_catalog.json` (`required_keys = 1`, `owned_keys = 5`).
   - Проверить, что при `owned_keys = 5` и `required_keys = 1`:
     - `Хирург - Пацанский` -> `keys_owned == 5`, `keys_required == 1`, `has_enough_keys == True`;
     - `Хирург - Блатной` -> `keys_owned == 5`, `keys_required == 1`, `has_enough_keys == True`;
     - при `owned_keys = 0` -> `keys_owned == 0`, `keys_required == 1`, `has_enough_keys == False`, `blocking_reason == "insufficient_keys"`, текст `Ключи: нужно 1 (есть 0)`.

---

## 2. КОНФИГУРАЦИЯ

### Проверяемые и изменяемые файлы
- `client/api/boss.py` - аудит `evaluate_bosses_availability()` (оставить фикс `ownedKeys`/`availableKeys`, проверить корректность `required`).
- `web/routers/combo.py` - аудит `_extract_boss_ctx_entry()` (проверить, что `required_keys` берется строго из ключа, а не из лимита/побед).
- `client/api/combo.py` - аудит `compute_combo_execution_check()` (проверить `keys_required` и `combo_extra_keys` по реальному `storage/bosses_catalog.json`).
- `tests/test_combo_module.py` - исправление фикстуры и ассертов Хирурга с `3` на реальный `1` ключ.
- `RELEASE_NOTES.md` - оставить корректную нейтральную заметку (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
Реальный контракт Хирурга (id=8) из storage/bosses_catalog.json и BossAPI:
  - owned_keys (из playerStats.keys[requiredKeyBossId] -> evaluate_bosses_availability -> ownedKeys/availableKeys): 5
  - required_keys (из keysRequired.count / requiredKeysCount): 1
  - Хирург Пацанский / Блатной: keys_required = 1, keys_owned = 5 -> has_enough_keys = True
  - Если у другого аккаунта 0 ключей: keys_required = 1, keys_owned = 0 -> "Ключи: нужно 1 (есть 0)"
```

---

## 4. ТЕСТИРОВАНИЕ

1. Прогнать целевой набор тестов на PostgreSQL 18.7:
   - `python -m pytest -v tests/test_combo_module.py tests/test_combo_chat_scanner.py tests/test_versioning.py tests/test_admin_observability.py`
2. Прогнать полный набор тестов на PostgreSQL 18.7:
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Проверить реальный `storage/bosses_catalog.json` и `git diff` (`client/api/boss.py`, `client/api/combo.py`, `web/routers/combo.py`)**:
  - Подтвердить точные значения `requiredKeysCount` и `combo`-ключей для Хирурга (`id=8`) и всех остальных 10 комбо-боссов.
  - Убедиться, что в продакшн-коде нигде нет хардкода `3` и нет подмены `required_keys` счетчиком побед/разблокировки. При обнаружении ошибки - немедленно исправить.
- [ ] **Шаг 2. Исправить `tests/test_combo_module.py`**:
  - Заменить ошибочные `3` ключа Хирурга в `test_combo_real_boss_keys_via_evaluate_availability_and_multiuser_isolation` на реальное значение `1` (из `storage/bosses_catalog.json`).
- [ ] **Шаг 3. Верификация**:
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете обязательно привести реальную таблицу ключей для всех 11 комбо-боссов из `storage/bosses_catalog.json`, подтвердить отсутствие хардкода `3`, указать результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_combo_module.py tests/test_combo_chat_scanner.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```