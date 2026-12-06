# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СИНХРОННЫЙ БАМП ВЕРСИИ СТАТИЧЕСКИХ АССЕТОВ (`20261206_01` / `prisonbot-assets-v79`) ДЛЯ СБРОСА КЭША SERVICE WORKER

Ты выступаешь в роли Senior Full-Stack инженера (Python / FastAPI / Vanilla JavaScript / PWA Service Worker / Pytest).

В рамках предыдущей задачи были изменены клиентские файлы `web/static/js/fitting_room.js`, `web/static/js/friends.js`, `web/static/styles.css` и `web/static/index.html`, но синхронный бамп версий статических ассетов (`ASSET_VERSION` и `ASSET_CACHE_NAME`) не был выполнен. Без этого Service Worker в Telegram Mini App продолжит отдавать пользователям старые кэшированные JS и CSS.

Необходимо выполнить строго точечный синхронный бамп версий ассетов до `20261206_01` / `prisonbot-assets-v79` и обновить связанные проверки в тестах, не меняя никакой бизнес-логики и не затрагивая `version.json` и `RELEASE_NOTES.md`.

**Жесткие ограничения и правила безопасности:**
- **Никаких изменений в бизнес-логике и UI:** менять только строки версий ассетов (`20261205_01` -> `20261206_01` и `prisonbot-assets-v78` -> `prisonbot-assets-v79`) и соответствующие ожидания в тестах.
- **Не трогать `version.json` и `RELEASE_NOTES.md`:** `RELEASE_NOTES.md` уже содержит актуальную заметку `<!-- bump: minor -->` от предыдущего шага.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- Во всех правках и отчете использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. Синхронно обновить версию статических ассетов с `20261205_01` на `20261206_01` во всех точках:
   - `web/static/app.js` (`ASSET_VERSION = "20261206_01"` и любые ссылки с `?v=20261205_01`, если есть);
   - `web/static/index.html` (все подключения `?v=20261205_01` -> `?v=20261206_01`);
   - `core/version.py` (`ASSET_VERSION = "20261206_01"`).
2. Обновить имя кэша Service Worker в `web/static/sw.js`:
   - `ASSET_CACHE_NAME = "prisonbot-assets-v79"` (было `prisonbot-assets-v78`).
3. Обновить ожидания версий ассетов и имени кэша во всех тестах, проверяющих синхронность версий (найти все вхождения `20261205_01` и `prisonbot-assets-v78` по `tests/`).

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/static/app.js` - обновление `ASSET_VERSION` до `"20261206_01"`.
- `web/static/index.html` - обновление query-параметров `?v=20261206_01`.
- `core/version.py` - обновление `ASSET_VERSION` до `"20261206_01"`.
- `web/static/sw.js` - обновление `ASSET_CACHE_NAME` до `"prisonbot-assets-v79"`.
- Тесты версий ассетов в `tests/` (`test_asset_cache.py`, `test_improvements_v2.py`, `test_phase2d_frontend_modules.py`, `test_post_launch_fixes.py`, `test_pre_phase2_fixes.py`, `test_ui_theme.py`, `test_web_endpoints.py` - все файлы, где зафиксированы `20261205_01` / `prisonbot-assets-v78`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
core/version.py:       ASSET_VERSION    = "20261206_01"
web/static/app.js:     ASSET_VERSION    = "20261206_01"
web/static/index.html: ?v=20261206_01   (все статические ресурсы)
web/static/sw.js:      ASSET_CACHE_NAME = "prisonbot-assets-v79"
```

Проверить через поиск по репозиторию, что в `web/static/`, `core/version.py` и `tests/` не осталось ни одного устаревшего вхождения `20261205_01` или `prisonbot-assets-v78`.

---

## 4. ТЕСТИРОВАНИЕ

1. Проверка синтаксиса JS:
   - `node --check web/static/app.js` -> код `0`.
   - `node --check web/static/sw.js` -> код `0`.
2. Целевой прогон тестов синхронности ассетов и фронтенда:
   - `python -m pytest -v tests/test_asset_cache.py tests/test_improvements_v2.py tests/test_phase2d_frontend_modules.py tests/test_post_launch_fixes.py tests/test_pre_phase2_fixes.py tests/test_ui_theme.py tests/test_web_endpoints.py tests/test_versioning.py` -> `0 failed`, `0 errors`.
3. Полный регрессионный прогон на PostgreSQL 18.7:
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Поиск и синхронный бамп**:
  - Найти все вхождения `20261205_01` и `prisonbot-assets-v78` в `web/static/`, `core/version.py` и `tests/`.
  - Обновить их на `20261206_01` и `prisonbot-assets-v79` соответственно, не меняя `version.json` и `RELEASE_NOTES.md`.
- [ ] **Шаг 2. Верификация и очистка**:
  - Прогнать `node --check web/static/app.js` и `node --check web/static/sw.js`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете подтвердить, что все 4 файла ассетов синхронизированы (`20261206_01` / `prisonbot-assets-v79`), и указать результаты прогона тестов.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_asset_cache.py tests/test_improvements_v2.py tests/test_phase2d_frontend_modules.py tests/test_post_launch_fixes.py tests/test_pre_phase2_fixes.py tests/test_ui_theme.py tests/test_web_endpoints.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```