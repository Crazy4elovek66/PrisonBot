# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ДВУХ ПАДАЮЩИХ ТЕСТОВ В CI ПОСЛЕ ФИКСА ПЕРЕЗАГРУЗКИ (RELEASE_NOTES И CACHE-CONTROL ДЛЯ /ADMIN)

Ты выступаешь в роли Senior Python / FastAPI / Pytest Engineer. Твоя задача - исправить 2 падения, возникших в GitHub Actions после фикса кнопки перезагрузки версии, не ломая сам фикс перезагрузки в Mini App.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Контекст:** В полном прогоне CI (`900` тестов) упали ровно 2 проверки:
  1. `tests/test_admin_observability.py::test_release_notes_neutral_and_admin_zero_emoji` - в `RELEASE_NOTES.md` попало запрещенное слово `"кэш"` (`"сброс кэша"`).
  2. `tests/test_admin_panel.py::test_admin_auth_cookie_logout_bruteforce_and_acl` - для `/admin` и `/admin/` тест ожидает точный заголовок `Cache-Control: no-store`, а изменение в `web/app.py` заменило его на `no-store, no-cache, must-revalidate, max-age=0`.
- **Цель:**
  1. Заменить формулировку в `RELEASE_NOTES.md` на нейтральную пользовательскую без запрещенных слов.
  2. Согласовать заголовок `Cache-Control`: сохранить строгий `no-store, no-cache, must-revalidate, max-age=0` для пользовательского `index.html` (или вернуть `no-store` для `/admin` и `/admin/`, не меняя старый тест), чтобы одновременно работала и принудительная перезагрузка в Mini App, и контракт админ-панели.
  3. Подтвердить прохождение затронутых и смежных сьютов.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `RELEASE_NOTES.md`
  - `web/app.py` (либо разделить заголовки: `no-store` для `/admin`, `no-store, no-cache, must-revalidate, max-age=0` для `/`, `/prison/`, `index.html`)
- Ограничения:
  - Не менять логику `web/static/js/profile_routine.js`, `web/static/js/live_sse.js` и `web/static/app.js`.
  - Не ослаблять и не пропускать тесты `test_release_notes_neutral_and_admin_zero_emoji` и `test_admin_auth_cookie_logout_bruteforce_and_acl`.
  - Не затрагивать каталог `storage/`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

1. **`RELEASE_NOTES.md`:**
   - Сохранить метку `<!-- bump: patch -->`.
   - Заменить фразу со словом `"кэш"` на нейтральную (например: `"Исправлена кнопка обновления версии: страница теперь перезагружается стабильно и не зависает в мобильном приложении и браузере."`).
   - Убедиться, что в файле нет ни одного слова из списка запрещенных: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.
2. **`web/app.py` (`Cache-Control`):**
   - Оставить `Cache-Control: no-store` для `/admin` и `/admin/` (чтобы `test_admin_auth_cookie_logout_bruteforce_and_acl` проходил без изменения его контракта).
   - Для пользовательских маршрутов отдачи `index.html` (`/` и `/prison/`) сохранить `Cache-Control: no-store, no-cache, must-revalidate, max-age=0`, `Pragma: no-cache`, `Expires: 0` (чтобы принудительное обновление версии всегда подтягивало свежий `index.html`).

---

## 4. ТЕСТИРОВАНИЕ

Выполнить прогон:
- `tests/test_admin_observability.py::test_release_notes_neutral_and_admin_zero_emoji`
- `tests/test_admin_panel.py::test_admin_auth_cookie_logout_bruteforce_and_acl`
- `tests/test_version_reload_flow.py`
- `tests/test_versioning.py`

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Переписать строку в `RELEASE_NOTES.md` без слова `"кэш"` и других запрещенных слов.
- [ ] Разделить `Cache-Control` в `web/app.py`: `no-store` для `/admin` и `/admin/`, `no-store, no-cache, must-revalidate, max-age=0` для пользовательского `index.html`.
- [ ] Запустить контрольные тесты:

```bash
python -m pytest tests/test_admin_observability.py::test_release_notes_neutral_and_admin_zero_emoji tests/test_admin_panel.py::test_admin_auth_cookie_logout_bruteforce_and_acl tests/test_version_reload_flow.py tests/test_versioning.py -v
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`storage/` не затронута) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.