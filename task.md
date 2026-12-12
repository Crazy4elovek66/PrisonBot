# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ПАДЕНИЯ ТЕСТА `test_webapp_open_tracking_admin_format_and_inline_inputs` В CI (403 FORBIDDEN ПРИ ПУСТОМ `WEB_ADMIN_TOKEN`)

Ты выступаешь в роли Senior Principal Python & QA инженера (Python 3.11 / FastAPI / Pytest / PostgreSQL 18).

**Контекст текущего состояния (`Общак Бот`, GitHub Actions CI упал с `1 failed, 749 passed`):**
- В GitHub Actions упал новый тест `tests/test_admin_panel.py::test_webapp_open_tracking_admin_format_and_inline_inputs` на строке `802`:
  ```python
  headers = {"X-Admin-Token": settings.WEB_ADMIN_TOKEN}
  ...
  r_acc = await client.get("/api/v1/admin/accounts", headers=headers)
  assert r_acc.status_code == 200  # -> 403 Forbidden
  ```
- **Первопричина:** локально у разработчика в `.env` задан `WEB_ADMIN_TOKEN`, поэтому `headers = {"X-Admin-Token": settings.WEB_ADMIN_TOKEN}` проходил. В GitHub Actions `.env` отсутствует и `settings.WEB_ADMIN_TOKEN` пуст (или не задан), из-за чего проверка `X-Admin-Token` в админском API закономерно возвращает `403 Forbidden`.
- Все остальные `749` тестов в CI прошли успешно.

**Жесткие ограничения:**
- Исправить **только** тест `tests/test_admin_panel.py` (не ослаблять безопасность админского API в продакшн-коде!).
- Проверить, как авторизуются остальные тесты в `tests/test_admin_panel.py` (например, временное задание `settings.WEB_ADMIN_TOKEN` в `try/finally` или `monkeypatch`, либо стандартный хелпер авторизации суперадмина) и привести `test_webapp_open_tracking_admin_format_and_inline_inputs` к тому же надежному паттерну.
- Обязательно воспроизвести и проверить прохождение теста при **пустом** `WEB_ADMIN_TOKEN=""` в окружении (имитация GitHub Actions CI).
- Файлы `RELEASE_NOTES.md` и `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. Открыть `tests/test_admin_panel.py` и посмотреть, как другие тесты в этом файле настраивают админскую авторизацию для `/api/v1/admin/accounts` (чтобы не зависеть от локального `.env`).
2. Исправить `test_webapp_open_tracking_admin_format_and_inline_inputs`:
   - Гарантировать валидную админскую авторизацию независимо от внешнего окружения (например, через временную подмену `settings.WEB_ADMIN_TOKEN = "test-admin-token-ci"` с восстановлением исходного значения в `finally`, либо через стандартный токен/сессию суперадмина из того же файла).
   - Убедиться, что тест не оставляет после себя измененный `settings.WEB_ADMIN_TOKEN` для последующих тестов.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `tests/test_admin_panel.py` - изоляция `settings.WEB_ADMIN_TOKEN` (или стандартная админ-авторизация) в `test_webapp_open_tracking_admin_format_and_inline_inputs`.
- `RELEASE_NOTES.md` и `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
Локально: .env содержит WEB_ADMIN_TOKEN -> 200 OK
В CI:     WEB_ADMIN_TOKEN="" -> X-Admin-Token: "" -> 403 Forbidden

Фикс в тесте:
  orig_token = settings.WEB_ADMIN_TOKEN
  settings.WEB_ADMIN_TOKEN = "ci-test-admin-token"
  try:
      headers = {"X-Admin-Token": settings.WEB_ADMIN_TOKEN}
      ...
  finally:
      settings.WEB_ADMIN_TOKEN = orig_token
```

---

## 4. ТЕСТИРОВАНИЕ

1. Прогнать `tests/test_admin_panel.py` с явно пустым `WEB_ADMIN_TOKEN` в переменных окружения (имитация CI).
2. Прогнать полный набор `python -m pytest -q tests/` на PostgreSQL 18.7 -> `750 passed, 0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1.** Проверить паттерн авторизации в `tests/test_admin_panel.py` и исправить `test_webapp_open_tracking_admin_format_and_inline_inputs` так, чтобы он не зависел от `.env` и восстанавливал `settings.WEB_ADMIN_TOKEN` в `finally`.
- [ ] **Шаг 2.** Прогнать `tests/test_admin_panel.py` (включая проверку с пустым `WEB_ADMIN_TOKEN`) и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
- [ ] **Шаг 3.** Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (должен быть изменен только `tests/test_admin_panel.py`). `git commit` и `git push` НЕ делать. В отчете дать результаты проверок и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_admin_panel.py -k test_webapp_open_tracking_admin_format_and_inline_inputs
python -m pytest -v tests/test_admin_panel.py
python -m pytest -q tests/
git status --short
```