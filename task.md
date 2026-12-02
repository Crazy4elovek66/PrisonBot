# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ХОТФИКС CI - ПРИВЯЗКА `DB_URL` В `PYTEST` И GITHUB ACTIONS К `prisonbot_test` (ИСПРАВЛЕНИЕ ПАДЕНИЯ `web/app.py:lifespan` В CI)

Ты выступаешь в роли Senior Principal Backend & CI/CD инженера (Python / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Pytest / GitHub Actions).

После Фазы 3В прогон `Test & Syntax Check` в GitHub Actions упал внутри `web/app.py:48` (`lifespan` -> `await init_db(engine)` -> `core/db/engine.py:118` -> `pool._invoke_creator`).

**Причина падения:**
- В Фазе 3В дефолт `core/config.py:DB_URL` был переведен на `postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot`.
- В тестах, которые поднимают `TestClient(create_app())` без явной подмены `bot_context.db_engine`, `web/app.py:lifespan` вызывает `get_engine()` -> берет `settings.DB_URL` -> подключается к БД `prisonbot`.
- На локальном ноутбуке БД `prisonbot` существует, поэтому тесты молча проходили (засоряя dev-БД `prisonbot`). В GitHub Actions сервисный контейнер `postgres:18` создает только `POSTGRES_DB: prisonbot_test` и передает только `TEST_DB_URL`, поэтому подключение к `prisonbot` падает.

Необходимо гарантировать, что в `pytest` и GitHub Actions **ни один тест и ни один `lifespan` никогда не обращается к БД `prisonbot`**, а всегда использует строго `prisonbot_test` (и при этом не оставляет мусорных таблиц в схеме `public`).

**Жесткие ограничения и правила безопасности:**
- **Точечный хотфикс:** НЕ трогать фронтенд (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json`, `/admin` и бизнес-логику воркеров.
- **НЕ выполнять** `git commit`, `git push` и SSH-деплой.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные формулировки без упоминания внутренней архитектуры и названий БД.
- Во всех файлах, комментариях и отчете использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Изоляция `settings.DB_URL` во время `pytest` (`tests/conftest.py`):**
   - В начале `tests/conftest.py` (на уровне загрузки модуля и в session-фикстуре `autouse=True`) принудительно направить `settings.DB_URL` и `os.environ["DB_URL"]` на `get_test_db_url()` (`TEST_DB_URL` -> `.../prisonbot_test`) и вызвать `reset_engine_cache()`.
   - Проверить `web/app.py:lifespan`: если `bot_context.db_engine` уже задан тестом - использовать его; если нет - `get_engine()` получит `TEST_DB_URL` (`prisonbot_test`) с `NullPool`.
   - При старте и завершении pytest-сессии в `tests/conftest.py` очищать как временные схемы `t_*`, так и любые таблицы, созданные в `public` базе `prisonbot_test` (чтобы `public` оставалась чистой).

2. **Синхронизация переменных окружения в `.github/workflows/deploy.yml`:**
   - В job `test` на шаге `Run pytest suite` (или на уровне `env:` всего job `test`) задать обе переменные:
     - `TEST_DB_URL: postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot_test`
     - `DB_URL: postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot_test`

3. **Защита от регрессии (`tests/test_ci_workflow.py` и `tests/test_phase3c_lifecycle_manager.py`):**
   - Добавить проверку в `tests/test_ci_workflow.py`, что `deploy.yml` в job `test` задает и `TEST_DB_URL`, и `DB_URL` на `prisonbot_test`.
   - Проверить локально в условиях, имитирующих GitHub Actions (когда `DB_URL` в окружении указывает на несуществующую БД `.../nonexistent_ci_db`, а `TEST_DB_URL` на `.../prisonbot_test`), что все тесты с `TestClient(create_app())` и полный `pytest -q tests/` проходят со 100% успехом.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `tests/conftest.py` - принудительная привязка `settings.DB_URL` к `get_test_db_url()` и сброс кэша движка + очистка тестовой БД.
- `.github/workflows/deploy.yml` - добавление `DB_URL` рядом с `TEST_DB_URL` в job `test`.
- `web/app.py` - проверить `lifespan` (строка ~48), чтобы при наличии `bot_context.db_engine` использовался он без создания лишнего дефолтного движка.
- `tests/test_ci_workflow.py` - тест на наличие `DB_URL` и `TEST_DB_URL` в `deploy.yml`.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

1. Проверить в `tests/conftest.py`, что при импорте `conftest.py` (до сбора тестовых модулей!) выполняется:
   ```python
   import os
   from core.config import settings
   from core.db.engine import reset_engine_cache
   from tests._db_helpers import get_test_db_url

   _TEST_URL = get_test_db_url()
   os.environ["DB_URL"] = _TEST_URL
   settings.DB_URL = _TEST_URL
   reset_engine_cache()
   ```
2. Проверить в `web/app.py` функцию `lifespan`:
   - если `bot_context.db_engine is not None`, использовать `engine = bot_context.db_engine`, иначе `engine = get_engine()`.
   - убедиться, что `init_db(engine)` на `prisonbot_test` отрабатывает без ошибок и не падает в `TestClient(create_app())`.
3. Проверить все тесты, вызывающие `TestClient(create_app())` (например `test_web_api.py`, `test_security_phase1a.py`, `test_admin_panel.py`, `test_phase2d_frontend_modules.py`), в режиме симуляции CI (`DB_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/nonexistent_ci_db`).

---

## 4. ТЕСТИРОВАНИЕ

1. Запустить целевую проверку с симуляцией отсутствующей БД `prisonbot`:
   - установить в процессе запуска `TEST_DB_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/prisonbot_test` и `DB_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/nonexistent_ci_db`;
   - прогнать `tests/test_ci_workflow.py`, `tests/test_web_api.py`, `tests/test_admin_panel.py`, `tests/test_security_phase1a.py`, `tests/test_phase2d_frontend_modules.py`, `tests/test_phase3c_lifecycle_manager.py` -> `0 failed`.
2. Прогнать полный `python -m pytest -q tests/` -> `0 failed`.
3. Проверить `node --check` по всем JS-файлам и убедиться, что в `prisonbot_test` не осталось висячих схем `t_*`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика и правка `tests/conftest.py`, `web/app.py` и `.github/workflows/deploy.yml`**:
  - Проанализировать `tests/conftest.py`, `web/app.py:lifespan` и `.github/workflows/deploy.yml`.
  - Внедрить принудительную привязку `settings.DB_URL` к `get_test_db_url()` в `tests/conftest.py` и добавить `DB_URL` в job `test` в `.github/workflows/deploy.yml`.
- [ ] **Шаг 2. Тест и верификация в режиме симуляции CI**:
  - Добавить проверку `DB_URL` / `TEST_DB_URL` в `tests/test_ci_workflow.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
  - Прогнать целевые тесты с `DB_URL=.../nonexistent_ci_db`, затем полный `python -m pytest -q tests/`.
- [ ] **Шаг 3. Очистка и отчет**:
  - Удалить `__pycache__` и `.pytest_cache`, убедиться в отсутствии висячих схем `t_*` и проверить `git status --short` (`git commit` / `git push` НЕ делать!).
  - Выдать короткий отчет с подтверждением причины падения, списком правок, результатами тестов и нейтральным русскоязычным commit-сообщением.

### Команды верификации

```bash
python -m pytest -v tests/test_ci_workflow.py tests/test_web_api.py tests/test_admin_panel.py tests/test_security_phase1a.py tests/test_phase2d_frontend_modules.py tests/test_phase3c_lifecycle_manager.py
python -m pytest -q tests/
git status --short
```