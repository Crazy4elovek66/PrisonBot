# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЭКСТРЕННОЕ ВОССТАНОВЛЕНИЕ ОБРЕЗАННОГО ХВОСТА `WEB/STATIC/APP.JS` И АУДИТ ЦЕЛОСТНОСТИ РЕПОЗИТОРИЯ

Ты выступаешь в роли Senior Full-Stack & DevOps инженера (JavaScript / Python / Git / CI). После последнего пуша в GitHub Actions упала проверка синтаксиса `node --check web/static/app.js` со следующей ошибкой:

```text
/home/runner/work/PrisonBot/PrisonBot/web/static/app.js:11682
...[truncated for diff preview]
^^^

SyntaxError: Unexpected token '...'
```

Причина - в конец большого файла `web/static/app.js` при редактировании попала буквальная служебная заглушка `...[truncated for diff preview]` вместо реального хвоста кода. Твоя задача - аккуратно восстановить целый хвост `web/static/app.js` из истории Git (`HEAD~1` или последнего целого коммита), полностью сохранив все рабочие правки последнего 12-пунктного обновления, проверить весь репозиторий на отсутствие подобных обрезков и забытых временных файлов, и подтвердить `0` ошибок через `node --check` и `pytest`.

**Жесткие ограничения:**
- При правке `web/static/app.js` (размер > 500 КБ) **НЕ переписывать** файл через усеченный diff/preview - выполнять восстановление точным Python-скриптом на диске с проверкой конца файла и `node --check`.
- **НЕ трогать** боковое меню (`#drawer` / `#sidebar`), `version.json` и бизнес-логику других модулей.
- **НЕ выполнять** `git commit`, `git push` и ручной деплой на VPS - оставить чистое рабочее дерево, готовое к коммиту и пушу пользователем.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Полное восстановление синтаксиса и логики `web/static/app.js`**:
   - Удалить служебную заглушку `...[truncated for diff preview]` около строки `11682` и вернуть отсутствующее окончание файла из последнего целого коммита в Git (`HEAD~1` / `HEAD~2`).
   - Убедиться, что при восстановлении хвоста **не потеряна ни одна правка** последнего апдейта (версионирование по МСК без коммитов, разделение `stashed_gear` и `stash` с синей изолентой, некликабельность `stashed_gear`, таймер зеленых спичек без `(+1 скоро)`, `renderUiIcon` и 0 Unicode Emoji, дельты всех ресурсов на Главной, новые игровые иконки внутри разделов, одиночная примерка из уведомлений и кнопка одевания вещи).
   - Убедиться, что в хвосте файла нет дубликатов объявлений (`const`/`let`/`function`, включая `UI_THEME_STORAGE_KEY` и обработчики `DOMContentLoaded`).
2. **Аудит целостности всех остальных файлов репозитория**:
   - Просканировать все текстовые файлы проекта (`.js`, `.py`, `.html`, `.css`, `.yml`, `.json`, `.md`) на наличие строк `truncated for diff preview`, `...[truncated`, `... [truncated` и иных артефактов обрезки, чтобы исключить скрытые повреждения в других крупных файлах (например, `web/routes.py` или `tests/test_web_endpoints.py`).
3. **Проверка чистоты рабочего дерева и индекса**:
   - Проверить, не попали ли в последний коммит или в корень проекта временные скрипты/картинки из прошлой сессии (`inspect_bundle.py`, `find_game_icons.py`, `fetch_cdn_icons.py`, `build_game_icons.py`, `cdn_icons_sheet*.png`, `built_icons_sheet.png`, `cur_games.png`, `scan_emojis.py`, `strip_app_js_emojis.py`, `restore_app_js.py`, `guard_render_ui_icon.py`, `update_index_html_icons.py` и т.п.). При обнаружении - удалить временный мусор.
4. **Стопроцентное прохождение всех CI-проверок локально**:
   - `node --check web/static/app.js`, `node --check web/static/sw.js` и весь `python -m pytest -q tests/` обязаны завершаться с `exit code 0`.

---

## 2. КОНФИГУРАЦИЯ

### Проверяемые и затрагиваемые файлы
- Основной файл восстановления: `web/static/app.js`.
- Потенциальная зона аудита целостности: `web/static/sw.js`, `web/static/index.html`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`, `web/routes.py`, `core/*.py`, `workers/*.py`, `tests/*.py`.
- Эталон для сравнения хвоста: история Git (`git log -n 5 --oneline`, `git show HEAD~1:web/static/app.js` / `git diff HEAD~1 -- web/static/app.js`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

1. **Диагностика повреждения (`web/static/app.js`)**:
   - Проверить строки `11650..конец` в текущем `web/static/app.js` и сравнить с концом `HEAD~1:web/static/app.js` (и при необходимости `HEAD~2:web/static/app.js`, если `HEAD~1` тоже задет).
   - Найти точную границу разрыва, где реальный JS-код сменился строкой `...[truncated for diff preview]`.
2. **Точное восстановление хвоста**:
   - Взять отсутствующий оригинальный хвост из последнего неповрежденного коммита.
   - Аккуратно склеить его с текущей верхней частью `web/static/app.js` без дублирования функций/констант (`UI_THEME_STORAGE_KEY`, `initTheme`, `loadAppVersion` и т.д.).
   - Проверить, какие правки последнего апдейта находились именно в восстановленном хвосте (например, замена оставшихся Emoji на `renderUiIcon`, вызов инициализации темы/версии/таймера), и аккуратно донести их в восстановленный хвост при необходимости.
3. **Глобальный скан на артефакты обрезки и мусор**:
   - Проверить все файлы проекта поиском по подстроке `truncated for diff preview` и `...[truncated`.
   - Удалить любые оставшиеся одноразовые `.py` / `.png` файлы из корня репозитория (не трогая `main.py`, `vps.py`, `vps_audit.md`, `.env_server`, `new_admin_token.txt`, `AGENTS.md`, `RELEASE_NOTES.md`, `version.json`, `task.md`).

---

## 4. ТЕСТИРОВАНИЕ

1. **Синтаксис JS и проверка конца файла**:
   - `node --check web/static/app.js` -> `OK` (`exit code 0`).
   - `node --check web/static/sw.js` -> `OK` (`exit code 0`).
   - Проверка отсутствия строки `truncated for diff preview` во всем репозитории.
2. **Полный регрессионный прогон `pytest`**:
   - Запустить целевые тесты фронтенда, версий и тем (`tests/test_web_endpoints.py`, `tests/test_ui_theme.py`, `tests/test_versioning.py`, `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`) и затем полный `python -m pytest -q tests/` - подтвердить `0 failed` (все 364+ тестов зеленые).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика повреждения и скан репозитория**:
  - Просмотреть хвост `web/static/app.js` вокруг строки `11682` и сверить с `HEAD~1:web/static/app.js` (и `HEAD~2` при необходимости).
  - Просканировать весь репозиторий на любые вхождения `truncated for diff preview` / `...[truncated` и проверить корень на оставшиеся временные скрипты/картинки.
- [ ] **Шаг 2. Восстановление `web/static/app.js` без потерь правок**:
  - Восстановить целый хвост `web/static/app.js` из неповрежденного коммита Git, устранить возможные дубликаты объявлений и убедиться, что все правки последнего обновления (в т.ч. `0` Emoji и `renderUiIcon`) сохранены.
  - Удалить временные скрипты/картинки, если они остались в репозитории.
- [ ] **Шаг 3. Верификация и чистая подготовка к пушу**:
  - Выполнить `node --check web/static/app.js`, `node --check web/static/sw.js` и полный `python -m pytest -q tests/`.
  - Очистить кэши `.pytest_cache` и `__pycache__` (и не оставлять собственных временных скриптов).
  - Выполнить `git status --short` и в кратком отчете указать: что именно было обрезано, сколько строк восстановлено, все ли тесты зеленые и готов ли репозиторий к `git push` (сам агент `git commit` и `git push` НЕ делает!).

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_web_endpoints.py tests/test_ui_theme.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```