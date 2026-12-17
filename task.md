# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ПОЧИНКА ЗАПУСКА POSTGRES 18 В CI PIPELINE

Ты выступаешь в роли Senior DevOps / CI Engineer. Твоя задача - устранить падение контейнера `postgres:18` в `.github/workflows/deploy.yml` (ошибка `Service container postgres failed`), сохранив ускоренный прогон тестов (`pytest -n auto`, `synchronous_commit = off` / `fsync = off` если применимо) и синхронизировав `tests/test_ci_workflow.py`.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Причина падения CI:** в `.github/workflows/deploy.yml` к сервису `postgres:18` добавлен `--tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,size=512m`, что конфликтует с каталогом данных/правами образа `postgres:18` и приводит к падению старта контейнера.
- **Цель:**
  1. Убрать проблемное монтирование `tmpfs` из `services.postgres.options` в `.github/workflows/deploy.yml`, чтобы контейнер `postgres:18` стабильно поднимался и проходил `pg_isready`.
  2. Сохранить разделение CI (`dorny/paths-filter@v3`), `pytest -n auto` и тюнинг производительности БД в шагах проверки (если он не требует рестарта/конфликта с контейнером).
  3. Синхронизировать `tests/test_ci_workflow.py` под актуальную конфигурацию `deploy.yml`.
- **Жесткие ограничения:**
  - Не менять `web/static/app.js` и каталог `storage/`.
  - Не ослаблять и не удалять проверки безопасности CI и деплоя.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) строго запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `.github/workflows/deploy.yml`
  - `tests/test_ci_workflow.py`
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

1. **Сервис `postgres:18` в `.github/workflows/deploy.yml`:**
   - Удалить `--tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,size=512m` из `services.postgres.options`.
   - Оставить стандартный запуск `postgres:18` с `pg_isready` healthcheck; быструю настройку параметров (`synchronous_commit = off` и т.п., если поддерживается без падения) выполнять только после готовности БД в шаге подготовки тестов.
2. **Контракт CI в `tests/test_ci_workflow.py`:**
   - Обновить ассерты, проверяющие `services.postgres`, `paths-filter`, Fast Frontend Path, Full Backend Path (`pytest -n auto`) и зависимость `deploy` от `test`.
3. **Релизные заметки:**
   - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`) без запрещенных слов.

---

## 4. ТЕСТИРОВАНИЕ

- Проверить валидность YAML (`python -c "import yaml; yaml.safe_load(open('.github/workflows/deploy.yml', encoding='utf-8'))"`).
- Прогнать `python -m pytest tests/test_ci_workflow.py tests/test_admin_observability.py::test_release_notes_neutral_and_admin_zero_emoji tests/test_versioning.py -v`.
- Проверить `git status -s` (`storage/` и `web/static/app.js` не затронуты).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Убрать `--tmpfs /var/lib/postgresql/data:...` из `.github/workflows/deploy.yml`.
- [ ] Синхронизировать `tests/test_ci_workflow.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
- [ ] Провалидировать YAML и запустить целевые тесты (`test_ci_workflow.py`, `test_release_notes_neutral_and_admin_zero_emoji`, `test_versioning.py`).
- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.