# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СОВМЕСТИМОСТЬ `requirements.txt` С PYTHON 3.10 (VPS) И PYTHON 3.11 (CI)

Ты выступаешь в роли Senior DevOps & Backend Python инженера (Python 3.10 / 3.11 / pip / FastAPI / GitHub Actions / Linux x86_64).

После фиксации жестких версий в `requirements.txt` все `559` тестов в GitHub Actions (Python 3.11) прошли успешно, но шаг деплоя на боевой VPS (`instance303930.waicore.network`) откатился с ошибкой:
- На VPS в виртуальном окружении установлен **Python 3.10** (Linux `x86_64`), а `fastapi==0.165.0` требует `Requires-Python >= 3.11` (максимальная версия `fastapi` для Python 3.10 - `0.162.5`).
- Аналогичное ограничение `Requires-Python >= 3.11` может быть и у других пакетов, жестко закрепленных под локальный Python 3.11 (например, `starlette`, `uvicorn`, `pytest`, `pillow`, `cryptography`, `pydantic`, `sqlalchemy` и др.).

Необходимо подобрать и зафиксировать в `requirements.txt` совместимые диапазоны/версии для **всех** пакетов так, чтобы:
1. Установка `pip install -r requirements.txt` гарантированно и без конфликтов проходила на **Python 3.10 (Linux x86_64, VPS)**.
2. Установка и прогон тестов гарантированно проходили на **Python 3.11 (GitHub Actions и локальный ПК)** без возврата ошибки `TypeError: get_logger() takes 1 positional argument...` (конфликт `fastapi` и `opentelemetry-api >= 1.46.0`).

**Жесткие ограничения и правила безопасности:**
- **Не трогать прикладной код и статику:** файлы `web/*`, `workers/*`, `core/*`, `client/*`, `bot/*`, `telegram/*` и `version.json` в этой задаче не изменяются.
- **Проверка КАЖДОГО пакета под Python 3.10:** категорически запрещено исправить только `fastapi` вслепую и оставить скрытые 3.11-only пины у других библиотек. Обязательно проверить разрешение всего `requirements.txt` под целевой Python 3.10 (`Linux x86_64`) через `pip` в режиме `--dry-run`.
- **Сохранность контрактов тестов:** сохранить все обязательные пакеты (включая `psutil>=6.0.0`, `httpx[http2]`, `asyncpg`, `pytest` и др.), чтобы проходили `tests/test_ci_workflow.py` и `test_admin_guards_boss_buy_blocklist_details_and_psutil_in_requirements`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные формулировки (`<!-- bump: patch -->`) без упоминания CI, GitHub Actions, VPS и внутренней инфраструктуры.
- Во всех файлах, комментариях и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Аудит `requirements.txt` на совместимость с Python 3.10 и 3.11
- Проверить каждый пакет из текущего `requirements.txt` на поддержку `Python 3.10` (Linux `x86_64`) и `Python 3.11`.
- Использовать симуляцию разрешения зависимостей `pip` под целевую платформу сервера:
  ```bash
  python -m pip install --dry-run --ignore-installed --python-version 3.10 --platform manylinux2014_x86_64 --only-binary=:all: -r requirements.txt
  ```
  (для pure-Python пакетов или при наличии `sdist`-зависимостей проверить также метаданные `Requires-Python` через `pip` / PyPI JSON, чтобы ни один пакет в файле не требовал `>=3.11`).

### 1.2. Обновление `requirements.txt`
- Заменить 3.11-only пины на совместимые диапазоны (или маркеры окружения `; python_version < "3.11"` / `; python_version >= "3.11"`, если для какого-то пакета это оптимальнее, но предпочтительнее единые совместимые диапазоны для 3.10 и 3.11):
  - `fastapi>=0.115.0,<0.162.6` (или точный совместимый верхний порог `<=0.162.5`, чтобы не требовать Python 3.11 на VPS и не конфликтовать с `opentelemetry` на CI);
  - `opentelemetry-api<1.46.0` (жесткая защита от ломающего релиза `1.46.0` с измененной сигнатурой `get_logger()`);
  - для всех остальных пакетов (`starlette`, `uvicorn`, `anyio`, `httpx[http2]`, `h2`, `pydantic`, `pydantic-settings`, `sqlalchemy`, `asyncpg`, `greenlet`, `aiogram`, `telethon`, `apscheduler`, `python-dotenv`, `pytest`, `pytest-asyncio`, `jsbeautifier`, `pyyaml`, `pillow`, `cryptography`, `segno`, `psutil`) выставить безопасные диапазоны, проходящие и под Python 3.10 (`manylinux2014_x86_64`), и под Python 3.11.
- Убедиться, что локальное окружение (`Python 3.11`) проходит `python -m pip check` без конфликтов.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `requirements.txt` - совместимые версии/диапазоны зависимостей для Python 3.10 (VPS) и Python 3.11 (CI / локально), с защитой `opentelemetry-api<1.46.0`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Матрица совместимости сред
```text
Локальный ПК / GitHub Actions (Python 3.11)
  └── pip install -r requirements.txt
        ├── fastapi (<0.162.6 или совместимый) + opentelemetry-api<1.46.0 -> 0 ошибок get_logger()
        └── все тесты (559 passed)

Боевой VPS (Python 3.10, Linux x86_64)
  └── pip install -r requirements.txt
        ├── 0 пакетов с Requires-Python >= 3.11
        └── чистая установка без отката деплоя
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Уточнены требования к версиям библиотек для полной совместимости серверного окружения.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Проверка разрешения зависимостей под Python 3.10 (Linux x86_64) и Python 3.11:**
   - Симуляция `pip install --dry-run` под `--python-version 3.10` завершается с кодом `0` (все пакеты успешно резолвятся без `No matching distribution found` и без конфликтов).
   - Симуляция `pip install --dry-run` под `--python-version 3.11` завершается с кодом `0` и выбирает `opentelemetry-api < 1.46.0`.
   - `python -m pip check` -> `No broken requirements found.` (код `0`).
2. **Целевые тесты и контрольный прогон:**
   - `python -m pytest -v tests/test_ci_workflow.py tests/test_web_hardening.py tests/test_admin_observer.py tests/test_boss_auto_buy_keys_fix.py tests/test_server_health.py tests/test_zaruby.py` -> `0 failed`, `0 errors`.
   - Проверить чистоту `prisonbot_test`, очистить `__pycache__` и `.pytest_cache`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Проверка всех пакетов `requirements.txt` под Python 3.10 (`Linux x86_64`)**:
  - Прогнать `pip install --dry-run` под Python 3.10 и выявить полный список пакетов, требующих `Python >= 3.11`.
- [ ] **Шаг 2. Обновление `requirements.txt` и проверка обеих веток (3.10 и 3.11)**:
  - Заменить несовместимые пины на совместимые диапазоны (с сохранением `opentelemetry-api<1.46.0` и `psutil>=6.0.0`).
  - Подтвердить успешный `--dry-run` для Python 3.10 (`manylinux2014_x86_64`), `--dry-run` для Python 3.11 и `python -m pip check`.
- [ ] **Шаг 3. `RELEASE_NOTES.md` и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая прикладной код, статику и `version.json`.
  - Прогнать целевые тесты, очистить кэши, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести: 1) список пакетов, которые требовали `Python >= 3.11`, 2) итоговое содержимое `requirements.txt`, 3) вывод проверки `--dry-run` для 3.10 и 3.11, 4) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pip install --dry-run --ignore-installed --python-version 3.10 --platform manylinux2014_x86_64 --only-binary=:all: -r requirements.txt
python -m pip install --dry-run --ignore-installed --python-version 3.11 --platform manylinux2014_x86_64 --only-binary=:all: -r requirements.txt
python -m pip check
python -m pytest -v tests/test_ci_workflow.py tests/test_web_hardening.py tests/test_admin_observer.py tests/test_boss_auto_buy_keys_fix.py tests/test_server_health.py tests/test_zaruby.py
git status --short
```