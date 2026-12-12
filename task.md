# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ЗАВИСИМОСТИ ОТ AIOSQLITE В ТЕСТАХ БЕТА-СРЕДЫ (ПЕРЕВОД НА POSTGRESQL)

Ты выступаешь в роли Senior Python & QA инженера (Python 3.11 / SQLAlchemy 2.0 Async / PostgreSQL 18 / Pytest).

**Контекст падения CI (`GitHub Actions`, `2 failed, 731 passed`):**
- Код встроенной бета-среды полностью исправен, но в GitHub Actions упали 2 новых теста из `tests/test_feature_flags.py`:
  - `tests/test_feature_flags.py::test_stage_matrix_off_beta_public`
  - `tests/test_feature_flags.py::test_admin_feature_flags_crud_and_non_admin_isolation`
- **Причина падения:** в этих двух тестах движок БД создавался напрямую через `create_async_engine(f"sqlite+aiosqlite:///{db_path}")`. Локально пакет `aiosqlite` установлен, но в CI (и в `requirements.txt`) его нет - вся тестовая инфраструктура проекта работает на PostgreSQL 18 через `tests/_db_helpers.py`.

**Жесткие ограничения:**
- Полностью убрать использование `sqlite+aiosqlite` и `aiosqlite` из `tests/test_feature_flags.py`.
- Использовать стандартный PostgreSQL-хелпер проекта (`tests/_db_helpers.py`), аналогично `tests/test_admin_panel.py` и `tests/test_combo_module.py`.
- **НЕ изменять** `RELEASE_NOTES.md` (предыдущий пуш не задеплоился, поэтому текущая заметка `<!-- bump: minor -->` должна уйти в этот успешный релиз) и **НЕ изменять** `version.json`.
- **НЕ добавлять** `aiosqlite` в `requirements.txt`.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. Перевести тесты `test_stage_matrix_off_beta_public` и `test_admin_feature_flags_crud_and_non_admin_isolation` в `tests/test_feature_flags.py` на стандартную тестовую БД PostgreSQL через `tests/_db_helpers.py` (с корректной изоляцией/очисткой `GlobalSetting` и кэша `core/feature_flags.py` до и после теста).
2. Проверить, что во всем файле `tests/test_feature_flags.py` (и в остальных недавно добавленных тестах) нет ни одного прямого вызова `sqlite+aiosqlite`.
3. Убедиться, что оба теста полностью сохраняют исходный объем проверок:
   - матрица стадий `off` / `beta` / `public` и персистентность в PostgreSQL;
   - CRUD флагов и белого списка тестеров через `/api/v1/admin/feature-flags` и `/api/v1/admin/beta-testers`, а также изоляция прав для обычного аккаунта `@wick_mode` (`HTTP 403` на админке, доступ к `beta`-фичам).

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `tests/test_feature_flags.py` - перевод двух тестов с `sqlite+aiosqlite` на PostgreSQL через `tests/_db_helpers.py`.
- `RELEASE_NOTES.md` - оставить без изменений (`<!-- bump: minor -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
Было (падало в CI):
  eng = create_async_engine(f"sqlite+aiosqlite:///{db_path}")  -> ModuleNotFoundError: No module named 'aiosqlite'

Стало (работает локально и в GitHub Actions на PostgreSQL 18):
  Использование стандартного async PostgreSQL engine/session из tests/_db_helpers.py
  + сброс кэша feature_flags и очистка тестовых записей GlobalSetting
```

---

## 4. ТЕСТИРОВАНИЕ

1. Проверить отсутствие `aiosqlite` в `tests/test_feature_flags.py`.
2. Прогнать целевые тесты на PostgreSQL:
   - `python -m pytest -v tests/test_feature_flags.py tests/test_versioning.py tests/test_admin_panel.py tests/test_admin_observability.py`
3. Прогнать полный набор тестов на PostgreSQL 18.7:
   - `python -m pytest -q tests/` -> `733 passed, 0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Изучить стандартный паттерн БД-хелперов (`tests/_db_helpers.py`, `tests/test_admin_panel.py`)**:
  - Посмотреть, как другие тесты инициализируют и изолируют PostgreSQL-сессию и патчат `core.db.engine` / `async_session_factory`.
- [ ] **Шаг 2. Перевести `tests/test_feature_flags.py` на PostgreSQL**:
  - Заменить `sqlite+aiosqlite` в `test_stage_matrix_off_beta_public` и `test_admin_feature_flags_crud_and_non_admin_isolation` на стандартный PostgreSQL-хелпер.
  - Гарантировать очистку кэша `feature_flags` и возврат состояния БД после теста, чтобы не влиять на соседние тесты.
- [ ] **Шаг 3. Верификация**:
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (изменен должен быть только `tests/test_feature_flags.py`).
  - `git commit` и `git push` НЕ делать. В отчете указать рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_feature_flags.py tests/test_versioning.py tests/test_admin_panel.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```