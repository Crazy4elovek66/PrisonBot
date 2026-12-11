# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ПОИСКА СЕССИИ В СКАНЕРЕ КОМБО (NO_SESSION) И УСТРАНЕНИЕ ШТОРМА 404 ПО АВАТАРКАМ В WEBAPP

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Telethon / Vanilla JS / Pytest).

**Контекст текущего состояния (`Общак Бот`, `v3.29.2`, PostgreSQL 18.7, `708 passed`, многопользовательский режим):**
- Вкладка «Комбо» открывается корректно и отображает все 33 слота боссов с таймером до `00:00 МСК`, но при сканировании чата «КАПТЕРКА» (`-1002781727919`, тема `29540`) стабильно возвращается `чат: no_session`.
- В диагностическом слепке с прода зафиксировано `25` одинаковых предупреждений:
  `telegram.combo_chat_scanner: [COMBO_CHAT] Файл сессии аккаунта #1 не найден: storage/user_session`
  При этом реальные файлы сессий на сервере присутствуют (`сессии 0.63 МБ`) и штатно используются в `telegram/session_manager.py` / `telegram/webview.py`.
- Параллельно в DevTools браузера при открытии WebApp возникает шторм из `200+` параллельных `404 Not Found` запросов к относительным путям аватарок (`prison/avatars/9000000000496550_1795711768665.png`, `prison/avatars/866010160.png`, `8668683578.png`, `9000000000521527_1796665945511.png`). Эти запросы бьют напрямую в домен бота, забивают лимит одновременных HTTP-соединений браузера к домену и вызывают бесконечную загрузку вкладки WebApp (и блокируют соседнюю вкладку админки на том же домене).

**Жесткие ограничения:**
- Выполнять строго **2 задачи** из этого ТЗ (поиск сессии в `combo_chat_scanner.py` и устранение шторма `404` по аватаркам). Автообновление админки и `GET /api/v1/admin/catalog/status` **НЕ трогать**.
- Не ломать работу существующих модулей, Telethon-авторизации, рендера друзей/кандидатов/рейдов, кворума комбо и всех `708` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис всех измененных JS-файлов через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Исправление резолва Telethon-сессии аккаунта `#1` в сканере комбо (`telegram/combo_chat_scanner.py`)
1. Провести аудит того, как именно в проекте хранятся и открываются Telethon-сессии для аккаунта `#1` (`telegram/session_manager.py`, `telegram/webview.py`, `telegram/raid_channel_scanner.py`, `core/models.py` -> `Account.session_name` / `Account.tg_session_string` / `storage/sessions/` / `storage/user_session.session`).
2. Выяснить точную причину предупреждения `Файл сессии аккаунта #1 не найден: storage/user_session`:
   - Проверка `Path("storage/user_session").exists()` без суффикса `.session` (Telethon всегда хранит файл как `<name>.session`).
   - Возможное хранение сессии аккаунта `#1` в подкаталоге `storage/sessions/` (например, `acc_1.session`, `user_1.session`, `<tg_id>.session`) или в зашифрованном поле `StringSession` в БД (`Account`).
   - Возможный относительный путь вместо пути от корня проекта (`BASE_DIR`).
3. Реализовать единый надежный резолвер сессии аккаунта `#1` в `telegram/combo_chat_scanner.py` (переиспользуя механику `telegram/session_manager.py`, а не дублируя хрупкие проверки путей):
   - Поддержать `StringSession` из БД аккаунта `#1`, если проект использует ее для этого аккаунта.
   - При файловой сессии нормализовать путь: если указано `storage/user_session`, проверять `storage/user_session.session` (и абсолютный путь от корня проекта).
   - Проверить все стандартные пути, по которым в проекте сохраняется сессия аккаунта `#1` (`Account.session_name` с `.session`, `storage/sessions/acc_1.session`, `storage/user_session.session`, `settings.TELEGRAM_SESSION_NAME` с `.session`).
   - В лог при `no_session` выводить полный список проверенных путей (без утечки секретов), чтобы диагностика всегда была прозрачной.
   - После подключения к Telethon сохранить строгий режим **read-only**, `asyncio.Lock` вокруг работы с сессией, прогрев `get_dialogs(limit=300)` при `ValueError` и остановку на `msg_date_msk < today_start_msk`.

### 1.2. Устранение шторма `404` по аватаркам и бесконечной загрузки вкладки WebApp (`web/static/js/*.js`, `web/static/app.js`, при необходимости `web/routers/*`)
1. Найти все места во фронтенде (и при необходимости на бэкенде), откуда в DOM попадают `<img src="prison/avatars/...">` и `<img src="8668683578.png">` (проверить `friends`, `raids`, `candidates`, `bosses`, `profile`, `leaderboard`, `live_sse.js`, `app.js` и шаблоны карточек игроков).
2. Выяснить, почему в консоль летит `200+` запросов `404` сразу при открытии/работе WebApp:
   - Невалидные относительные пути `photoUrl` / `avatar` (`prison/avatars/...` без ведущего `/` и без домена CDN, либо голые имена файлов `<id>.png` без префикса).
   - Отсутствие `loading="lazy"` и `decoding="async"` на массовых списках аватарок.
   - Загрузка/рендер скрытых списков игроков до перехода пользователя на соответствующую вкладку, либо отсутствие безопасного fallback при ошибке загрузки картинки.
3. Реализовать централизованный безопасный хелпер нормализации URL аватарок (например, `resolvePlayerAvatarUrl(rawUrl)` в `web/static/app.js` или общем модуле утилит) и применить его **во всех** списках игроков/друзей/кандидатов/рейдов/боссов:
   - Если `rawUrl` пустой, не строка, содержит голый `<id>.png` или относительный путь без валидного протокола/разрешенного локального префикса (`/static/`, `/prison/`, `https://`, `http://`, `data:image/`) - **НЕ подставлять его в `<img src>`** (не генерировать `404` на домен бота), а сразу возвращать безопасную локальную заглушку (SVG data-URI или инициалы в блоке).
   - Если `rawUrl` начинается с `prison/avatars/...` (без ведущего `/`), проверить по `web/routers/assets.py` и `nginx`, есть ли рабочий прокси `/prison/avatars/...` и существуют ли эти файлы на CDN; если часть аватарок игроков в игре реально удалена (`404` на CDN/прокси), **не допускать массовой одновременной загрузки сотен аватарок на старте страницы**:
     - Всем `<img>` аватарок игроков обязательно добавить `loading="lazy" decoding="async" referrerpolicy="no-referrer"`.
     - Добавить единый обработчик `onerror`, который один раз (`this.onerror=null`) подменяет сломанную аватарку на легкую локальную SVG-заглушку/инициалы и запоминает битый URL в `Set` (в памяти вкладки), чтобы при перерисовке списка по SSE/поллингу браузер не запрашивал тот же `404` повторно.
     - Проверить, чтобы массовый рендер списков друзей/кандидатов не запускал загрузку сотен картинок, пока пользователь находится на другой вкладке (например, «Главная» или «Комбо»).

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `telegram/combo_chat_scanner.py` - исправление резолва сессии аккаунта `#1` (учет `.session`, `StringSession`, `storage/sessions/`, `BASE_DIR` и интеграция с `telegram/session_manager.py`).
- `web/static/app.js` и затронутые фронтенд-модули (`web/static/js/social_friends.js`, `web/static/js/raids.js`, `web/static/js/bosses_prisons.js` и др., где рендерятся аватарки игроков) - централизованный `resolvePlayerAvatarUrl()`, `loading="lazy" decoding="async"`, кэширование битых URL в памяти и безопасный `onerror`-fallback без повторных `404`.
- `web/routers/*` (только если бэкенд отдает битые относительные строки `prison/avatars/...` или `<id>.png` вместо нормализованного URL / `None`).
- `tests/test_combo_chat_scanner.py` - регрессионные тесты на резолв `.session` (когда в конфиге/БД путь без `.session`, когда файл в `storage/sessions/`, и при `StringSession`).
- `tests/test_phase2d_frontend_modules.py` (или `tests/test_web_api.py`) - регрессионный тест на нормализацию URL аватарок (отсутствие относительных `prison/avatars/...` и голых `<id>.png`, наличие `loading="lazy"`).
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Резолв Telethon-сессии в `telegram/combo_chat_scanner.py`
```text
_resolve_account1_session():
  1. Проверка StringSession аккаунта #1 в БД (если используется в проекте)
  2. Проверка Account.session_name (аккаунт #1):
       - raw path -> с добавлением ".session", если не заканчивается на ".session"
       - относительно BASE_DIR и внутри storage/ / storage/sessions/
  3. Проверка settings.TELEGRAM_SESSION_NAME (с суффиксом ".session")
  4. Fallback: стандартные файлы сессии аккаунта #1 в storage/ и storage/sessions/
  └── Только если ни один вариант не найден -> log warning со списком проверенных путей -> chat_status="no_session"
```

### 3.2. Защита от шторма `404` по аватаркам на фронтенде
```text
rawPhotoUrl -> resolvePlayerAvatarUrl(rawPhotoUrl):
  ├── Пусто / null / в Set битых URL -> вернуть локальный fallback (0 HTTP-запросов)
  ├── Голое имя "8668683578.png" или невалидный относительный путь без валидного маршрута -> fallback (0 HTTP-запросов)
  ├── Валидный URL -> рендер <img loading="lazy" decoding="async" onerror="handleAvatarError(this, url)">
  └── При 404 -> handleAvatarError: добавляет url в failedAvatarUrls Set, ставит SVG/инициалы, обнуляет onerror
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлен поиск файла сессии при сканировании чата комбо и устранены массовые ошибки загрузки недоступных аватарок игроков в интерфейсе.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Тесты сканера комбо (`tests/test_combo_chat_scanner.py`):**
   - Резолв файловой сессии, когда путь задан как `storage/user_session`, а на диске лежит `storage/user_session.session` -> сессия успешно находится (НЕ `no_session`).
   - Резолв сессии из `storage/sessions/` и при наличии `StringSession` (если поддерживается в `Account`).
   - При реальном отсутствии файла возвращается `chat_status == "no_session"`.
2. **Тесты нормализации аватарок (`tests/test_phase2d_frontend_modules.py`):**
   - Проверка `resolvePlayerAvatarUrl` в Node-песочнице (`vm` через временный `.js`-файл):
     - `"8668683578.png"`, `"9000000000521527_1796665945511.png"`, `"prison/avatars/866010160.png"` не уходят как сырые относительные пути в `<img src>` на корень домена.
     - После попадания URL в кэш битых аватарок повторный вызов сразу возвращает fallback без сетевого запроса.
   - Проверка наличия `loading="lazy"` на рендере аватарок в списках игроков.
3. **Проверка синтаксиса JS:**
   - `node --check` для всех измененных файлов в `web/static/`.
4. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Починка резолва сессии аккаунта `#1` (`telegram/combo_chat_scanner.py`)**:
  - Сверить реальный механизм хранения и открытия сессий в `telegram/session_manager.py`, `telegram/webview.py` и `telegram/raid_channel_scanner.py`.
  - Исправить проверку существования файла сессии (`.session`, `BASE_DIR`, `storage/sessions/`, `StringSession`) так, чтобы сканер находил реальную сессию аккаунта `#1` и читал тему `29540` в `-1002781727919`.
- [ ] **Шаг 2. Устранение шторма `404` по аватаркам (`web/static/app.js`, `web/static/js/*.js`)**:
  - Найти все места, формирующие `<img src>` для аватарок игроков (`prison/avatars/...` и `<id>.png`).
  - Внедрить единый `resolvePlayerAvatarUrl()`, `loading="lazy" decoding="async"`, кэш битых URL и одноразовый `onerror`-fallback; исключить массовую загрузку аватарок скрытых вкладок.
- [ ] **Шаг 3. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить регрессионные тесты в `tests/test_combo_chat_scanner.py` и `tests/test_phase2d_frontend_modules.py`.
  - Прогнать `node --check` для всех измененных JS-файлов, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать: где именно хранится сессия аккаунта `#1` в проекте и почему `combo_chat_scanner.py` ее не находил, какие файлы генерировали `404` по `prison/avatars/*.png`, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/js/combo.js
python -m pytest -v tests/test_combo_chat_scanner.py tests/test_phase2d_frontend_modules.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```