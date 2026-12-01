# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 2Г - ДЕКОМПОЗИЦИЯ `web/static/app.js` НА ТЕМАТИЧЕСКИЕ МОДУЛИ `web/static/js/` С ПОДДЕРЖКОЙ REVERSE-PROXY `/prison/` И СОХРАНЕНИЕМ 100% ФУНКЦИОНАЛЬНОСТИ UI

Ты выступаешь в роли Senior Principal Frontend & Full-Stack архитектора (Vanilla JavaScript / Browser DOM / FastAPI / Starlette / Nginx Reverse Proxy / Pytest / Node.js).

Это финальный этап **Фазы 2** (модульная нормализация кодовой базы перед переходом к многопользовательской платформе). После успешного разбиения бэкенд-монолитов `core/database.py` (Фаза 2А), `web/routes.py` (Фаза 2Б), `core/drop_parser.py` и `workers/boss_worker.py` (Фаза 2В) остался последний крупный монолит проекта - `web/static/app.js` (~12 650 строк, 535 КБ).

Необходимо аккуратно разбить `web/static/app.js` на компактное ядро `web/static/app.js` (~600-900 строк) и 10 чистых тематических браузерных модулей в `web/static/js/*.js` **без тяжелых сборщиков (без webpack/vite/npm)**, обеспечив полную поддержку проксирования с префиксом (`X-Forwarded-Prefix: /prison`) и авто-версионирования кэша в `web/app.py`, синхронный бамп `ASSET_VERSION` и 100% прохождение всех `455+` автотестов и `node --check`.

**Жесткие ограничения и правила безопасности:**
- **Строго структурный рефакторинг (Zero UI / Logic Regression):** НЕ изменять визуальный дизайн (тема «Бетон и Медь»), верстку, CSS-классы, игровые таймеры, логику Примерочной, SSE-стриминг и поведение кнопок/модалок.
- **Никаких `SyntaxError: Identifier already declared` в браузере:** классические теги `<script>` разделяют общую лексическую область видимости в `window` (включая top-level `let`/`const`). Порядок подключения `<script>` в `web/static/index.html` должен точно сохранять исходный порядок объявления переменных и функций без дублирования имен.
- **Обязательная поддержка reverse-proxy `/prison/` для всех `web/static/js/*.js`:** в `web/app.py` обновить `forwarded_prefix_middleware`, `_get_static_cache_mtime()` и `serve_index()`, чтобы все запросы `/js/*.js` и `/static/js/*.js` переписывали `"/static/...` и `"/api/v1...` на `"/prison/static/...` и `"/prison/api/v1...`, отдавали `Cache-Control: no-cache, must-revalidate` и `Vary: X-Forwarded-Prefix`, а `serve_index()` учитывал `max(mtimes)` всех `web/static/js/*.js` и подставлял `?v={v_tag}` во все `<script src="js/...">`.
- **НЕ трогать** бэкенд-логику воркеров (`workers/*`, `core/db/*`, `core/drops/*`, `web/routers/*`), изолированную админ-панель `/admin` и `version.json` вручную.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели и внутренних архитектурных терминов.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Декомпозиция `web/static/app.js` (~12 650 строк) на ядро + 10 тематических модулей `web/static/js/*.js`:**
   - Оставить `web/static/app.js` (~600-1000 строк) как корневой модуль ядра (чтобы сохранить 100% совместимость с `core/version.py`, `scripts/bump_version.py`, `tests/test_web_api.py` и `GET /app.js`):
     - `const API_BASE = "/api/v1";` и `const ASSET_VERSION = "20261202_01";`
     - `escapeHtml`, `sanitizeNewsHtml`, `GAME_ICONS`, `UI_SVG_ICONS`, `UI_SVG_PATHS`, `resolveAppAssetUrl`, `gameIcon`, `RESOURCE_ICON_MAP`, `getAppBasePrefix`;
     - объявления разделяемого состояния (`activeSection`, `botConfig`, `playerProfile`, `bossData`, `prisonsData`, `catalogsData`, `wardrobeData` и т.д.);
     - Telegram WebApp Auth & `apiFetch`, `ping`, SWR-кэш, `showToast`, навигация/Drawer (`switchSection`) и форматтеры чисел/времени (`formatNum`, `formatCountdown`, `formatMoscowTime`).
   - Вынести остальные секции в 10 тематических файлов в `web/static/js/` строго в естественном порядке зависимостей:
     1. `web/static/js/profile_routine.js` - базовое состояние/конфиг, `refreshState`, `loadProfile`/`renderProfileData`, `loadCatalogs`, бизнесы и рутина, месячные делюги, таланты, коллекции (нычки), баулы;
     2. `web/static/js/bosses_prisons.js` - `loadBoss`/`renderBossData`, `updateMeleeTimers`, `loadPrisons`/`renderPrisonsData`, усиления боссов (`boss-buffs`), обработчики ударов, ходок, мастеров, рутины, Master Switch и авто-сохранения конфига;
     3. `web/static/js/notifications.js` - Центр дропов (`loadNotifications`, рендер карточек, `prependRealtimeNotification`, счетчики, очистка/прочтение);
     4. `web/static/js/friends.js` - сводка корешей (счетчик, дельта 24ч, конверсия), аудит/чистка друзей, входящие заявки в друзья;
     5. `web/static/js/wardrobe.js` - контроллер раздела «Тату и Шмот», фильтры, Слепой кольщик, надевание и покупка предметов;
     6. `web/static/js/fitting_room.js` - Примерочная и анимированный Canvas-рендерер (спина/перед, хаты Spine/bundle, `isWardrobePreviewableReward`, `isDropItemPreviewable`, `openNotificationDropPreview`, `openItemPreviewModal`, `openFittingRoom`);
     7. `web/static/js/live_sse.js` - клиент `LiveStateHub` (`/live/ticket`, `/live/stream`, `/live/delta`), локальные таймеры, аккордеоны и обработчик `DOMContentLoaded`;
     8. `web/static/js/boss_menu_presets.js` - меню очереди боссов, одиночная атака («Выбрать босса» -> «Атаковать») и пресеты боссов с расписанием МСК;
     9. `web/static/js/raids.js` - Рейды, Новости, Радар дамагеров, сканеры бригад/каналов, парсер постов и рассылка (`outreach`);
     10. `web/static/js/games_ui.js` - мини-игры (Покер, Фартовый, Колесо фортуны, Зарубы, Меняла, синхронизация ревизий доменов) и инициализация темы «Бетон и Медь» (`initConcreteCopperUi`).

2. **Поддержка модульного JS в сервере, CI и версионировании (`web/app.py`, `core/version.py`, `.github/workflows/deploy.yml`):**
   - В `web/app.py`:
     - `_get_static_cache_mtime(req_path)`: для `/` учитывать `max(mtimes)` из `index.html`, `styles.css`, `theme_concrete_copper.css`, `app.js` и всех `web/static/js/*.js`; для `/js/<name>.js` и `/static/js/<name>.js` возвращать `mtime` конкретного файла;
     - `forwarded_prefix_middleware`: выставлять `Vary: X-Forwarded-Prefix` и кэшировать переписанные ответы для `/`, `/app.js`, `/static/app.js`, `/js/*.js`, `/static/js/*.js` (и проверять валидность пути без path traversal);
     - `serve_index()`: включать `web/static/js/*.js` в расчет `max_mtime` / `v_tag` и обновлять query-версию `?v={v_tag}` на всех `<script src="js/....js?v=...">`;
     - `add_cache_control_headers`: убедиться, что все `/js/*.js` и `/static/js/*.js` получают `Cache-Control: no-cache, must-revalidate`.
   - В `core/version.py`: добавить распознавание `web/static/js/` в проверке изменений UI-ассетов (чтобы правка любого `web/static/js/*.js` корректно классифицировалась как `web_frontend` / изменение клиентского интерфейса).
   - В `.github/workflows/deploy.yml`: добавить проверку `node --check` для всех `web/static/js/*.js` в шаг `Syntax & Lint Check`.

3. **Синхронизация `ASSET_VERSION` и кэша Service Worker:**
   - Обновить `ASSET_VERSION = "20261202_01"` в `web/static/app.js` и все `?v=20261202_01` в `web/static/index.html` (включая теги `<script src="js/....js?v=20261202_01">`), а в `web/static/sw.js` поднять `ASSET_CACHE_NAME = "prisonbot-assets-v59"`.

4. **Обновление статических JS-тестов на чтение всего модульного фронтенда:**
   - Создать тестовый хелпер `tests/_frontend_helpers.py` (`read_all_frontend_js()`, `iter_frontend_js_files()`), объединяющий `web/static/app.js` и все `web/static/js/*.js` в порядке подключения в `index.html`.
   - Перевести статические проверки исходников JS в существующих тестах (`test_web_endpoints.py`, `test_ui_theme.py`, `test_improvements_v2.py`, `test_asset_cache.py`, `test_audit_fixes.py`, `test_boss_keys_and_stashed_gear.py`, `test_menyala.py`, `test_state_hub.py`, `test_zaruby.py`, `test_pre_phase2_fixes.py`, `test_admin_panel.py`) на `read_all_frontend_js()`, сохранив **100% строгости всех ассертов** (включая проверку отсутствия emoji, пустых кнопок, битых путей, логики Примерочной и всех контрактов).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `web/static/js/profile_routine.js`
- `web/static/js/bosses_prisons.js`
- `web/static/js/notifications.js`
- `web/static/js/friends.js`
- `web/static/js/wardrobe.js`
- `web/static/js/fitting_room.js`
- `web/static/js/live_sse.js`
- `web/static/js/boss_menu_presets.js`
- `web/static/js/raids.js`
- `web/static/js/games_ui.js`
- `tests/_frontend_helpers.py` - общий хелпер чтения всех JS-модулей фронтенда для статических тестов.
- `tests/test_phase2d_frontend_modules.py` - комплексная проверка модульного фронтенда, отсутствия конфликтов глобальных имен через Node.js VM, работы `X-Forwarded-Prefix: /prison` + `GZip` на `js/*.js` и авто-версионирования `serve_index()`.

### Изменяемые файлы
- `web/static/app.js` - компактное ядро (< 1200 строк) с `API_BASE`, `ASSET_VERSION`, иконками, общим состоянием, `apiFetch`, SWR, навигацией и форматтерами.
- `web/static/index.html` - подключение 10 модулей `<script src="js/...js?v=20261202_01"></script>` после `app.js?v=20261202_01` и синхронный бамп `?v=20261202_01`.
- `web/static/sw.js` - бамп `ASSET_CACHE_NAME = "prisonbot-assets-v59"`.
- `web/app.py` - поддержка `web/static/js/*.js` в `_get_static_cache_mtime()`, `forwarded_prefix_middleware` и `serve_index()`.
- `core/version.py` - учет `web/static/js/` в детекторе UI-изменений.
- `.github/workflows/deploy.yml` - `node --check` для всех `web/static/js/*.js`.
- Существующие статические JS-тесты (`tests/test_web_endpoints.py`, `tests/test_ui_theme.py`, `tests/test_improvements_v2.py`, `tests/test_asset_cache.py`, `tests/test_audit_fixes.py`, `tests/test_boss_keys_and_stashed_gear.py`, `tests/test_menyala.py`, `tests/test_state_hub.py`, `tests/test_zaruby.py`, `tests/test_pre_phase2_fixes.py`, `tests/test_admin_panel.py`) - перевод чтения исходников на `read_all_frontend_js()`.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Порядок подключения `<script>` в `web/static/index.html`
Внизу `web/static/index.html` после `vendor/bundle-codec.js`, `vendor/spine-runtime.js`, `spine_room_player.js` подключить скрипты строго в следующем порядке:
```html
  <script src="app.js?v=20261202_01"></script>
  <script src="js/profile_routine.js?v=20261202_01"></script>
  <script src="js/bosses_prisons.js?v=20261202_01"></script>
  <script src="js/notifications.js?v=20261202_01"></script>
  <script src="js/friends.js?v=20261202_01"></script>
  <script src="js/wardrobe.js?v=20261202_01"></script>
  <script src="js/fitting_room.js?v=20261202_01"></script>
  <script src="js/live_sse.js?v=20261202_01"></script>
  <script src="js/boss_menu_presets.js?v=20261202_01"></script>
  <script src="js/raids.js?v=20261202_01"></script>
  <script src="js/games_ui.js?v=20261202_01"></script>
```
**Критическая проверка перед завершением переноса:**
- Проверить через Node.js (`vm.runInContext` последовательно по всем 11 файлам в одном контексте со стабами `window`/`document`/`localStorage`/`navigator`/`Telegram`), что:
  - ни один файл не выбрасывает `SyntaxError` или `ReferenceError` (включая `Identifier '...' has already been declared` и TDZ для `let`/`const`);
  - все ключевые функции определены в глобальной области видимости после последовательной загрузки (`switchSection`, `refreshState`, `loadProfile`, `loadBoss`, `updateMeleeTimers`, `loadPrisons`, `loadNotifications`, `openFittingRoom`, `openItemPreviewModal`, `isWardrobePreviewableReward`, `isDropItemPreviewable`, `connectLiveStream`, `initConcreteCopperUi`).

### 3.2. Поддержка `web/static/js/*.js` в `web/app.py`
1. В `_get_static_cache_mtime(req_path: str)`:
   - для `req_path == "/"`: к списку файлов (`index.html`, `styles.css`, `theme_concrete_copper.css`, `app.js`) добавить все файлы `js_dir = static_dir / "js"` (`sorted(js_dir.glob("*.js"))` если `js_dir.exists()`);
   - для `req_path` вида `/js/<name>.js` или `/static/js/<name>.js`: резолвить `(static_dir / "js" / name).resolve()`, проверить `is_relative_to((static_dir / "js").resolve())` и `is_file()`, вернуть `stat().st_mtime`.
2. В `forwarded_prefix_middleware`:
   - расширить проверку `_is_js_asset_path = req_path in ("/", "/app.js", "/static/app.js") or (req_path.startswith(("/js/", "/static/js/")) and req_path.endswith(".js"))`:
     - всегда добавлять `_ensure_vary_prefix(response)`;
     - использовать `_prefix_rewrite_cache[(prefix, req_path)]` с `static_mtime` для мгновенной отдачи переписанных `/js/*.js` за Nginx `/prison/`.
   - **Важно:** убедиться, что в любом из `web/static/js/*.js` пути к `/static/assets/...` и `/api/v1...` используют кавычки `"`, `'` или `` ` `` (как и раньше), поэтому байтовая замена в `forwarded_prefix_middleware` перепишет их на `/prison/static/assets/...` и `/prison/api/v1...` 1-в-1!
3. В `serve_index()`:
   - вычислять `max_mtime` с учетом всех `web/static/js/*.js`;
   - подставлять `v_tag = str(int(max_mtime))` во все `js/*.js`:
     ```python
     content = re.sub(r'(js/[A-Za-z0-9_.-]+\.js)(?:\?v=[^"\'\s>]+)?', rf'\1?v={v_tag}', content)
     ```

### 3.3. Обновление `core/version.py` и `.github/workflows/deploy.yml`
1. В `core/version.py`:
   - в проверке UI-изменений (`_has_ui_changes` / строка с `("app.js", "styles.css", ...)`) учитывать `f.startswith("web/static/js/")` и `f.endswith(".js")` внутри `web/static/`;
   - оставить чтение `ASSET_VERSION` из `web/static/app.js` без изменений (константа остается на верхнем уровне `web/static/app.js`).
2. В `.github/workflows/deploy.yml`:
   - в шаге `Syntax & Lint Check` проверять синтаксис всех `web/static/js/*.js`:
     ```bash
     node --check web/static/app.js
     for f in web/static/js/*.js; do node --check "$f"; done
     node --check web/static/sw.js
     node --check web/static/admin/admin.js
     ```

### 3.4. Тестовый хелпер `tests/_frontend_helpers.py`
```python
from pathlib import Path
from typing import List

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_JS_ORDER = [
    "web/static/app.js",
    "web/static/js/profile_routine.js",
    "web/static/js/bosses_prisons.js",
    "web/static/js/notifications.js",
    "web/static/js/friends.js",
    "web/static/js/wardrobe.js",
    "web/static/js/fitting_room.js",
    "web/static/js/live_sse.js",
    "web/static/js/boss_menu_presets.js",
    "web/static/js/raids.js",
    "web/static/js/games_ui.js",
]

def iter_frontend_js_files(root: Path = PROJECT_ROOT) -> List[Path]:
    return [root / rel for rel in FRONTEND_JS_ORDER if (root / rel).exists()]

def read_all_frontend_js(root: Path = PROJECT_ROOT) -> str:
    return "\n\n".join(p.read_text(encoding="utf-8") for p in iter_frontend_js_files(root))
```

### 3.5. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Проведена модульная реструктуризация клиентского интерфейса для ускорения загрузки и дальнейшего развития функционала без изменения внешнего вида и логики разделов.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase2d_frontend_modules.py` и прогнать всю тестовую базу:

1. **Проверка модульной структуры и синтаксиса:**
   - `web/static/app.js` < 1200 строк (было ~12 650).
   - Все 10 файлов `web/static/js/*.js` существуют, непустые, подключены в `web/static/index.html` ровно 1 раз в правильном порядке и проходят `node --check`.
2. **Проверка совместного исполнения в едином глобальном контексте Node.js (`vm`):**
   - Запустить короткий `node -e` скрипт из теста, который последовательно выполняет `app.js` и все 10 файлов `js/*.js` в одном `vm.createContext(...)` с базовым моком `window`/`document`/`localStorage`/`navigator` и проверяет:
     - `0` ошибок синтаксиса/переобъявления (`SyntaxError` / `ReferenceError`);
     - `typeof isWardrobePreviewableReward === "function"`, `typeof isDropItemPreviewable === "function"`, `typeof openFittingRoom === "function"`, `typeof switchSection === "function"`, `typeof updateMeleeTimers === "function"`, `typeof initConcreteCopperUi === "function"`;
     - `isWardrobePreviewableReward({ id: 298, name: "Ураган", zone: 2 }, "tattoos") === true` и `isWardrobePreviewableReward({ kind: "stashed_gear", name: "Гвоздь" }) === false`.
3. **Проверка reverse-proxy `/prison/`, GZip, `Vary` и `Cache-Control` для `js/*.js`:**
   - `GET /` с `X-Forwarded-Prefix: /prison` и `Accept-Encoding: gzip` -> содержит `js/profile_routine.js?v=`, `js/fitting_room.js?v=` и все 10 модулей с актуальным `v_tag`.
   - `GET /js/fitting_room.js` с `X-Forwarded-Prefix: /prison` и `Accept-Encoding: gzip` -> `200 OK`, `Cache-Control` содержит `no-cache`, `Vary` содержит `X-Forwarded-Prefix`, все `"/static/assets/..."` переписаны на `"/prison/static/assets/..."` (нет непереписанных `"/static/assets/`).
   - `GET /js/fitting_room.js` без префикса после прокси-запроса -> отдает чистые `"/static/assets/..."` (кэши с префиксом и без префикса изолированы).
4. **Проверка `core/version.py` и `.github/workflows/deploy.yml`:**
   - `_file_domain("web/static/js/fitting_room.js") == "web_frontend"`.
   - `deploy.yml` содержит проверку `node --check` для `web/static/js/*.js`.
5. **Полный регрессионный прогон:**
   - `node --check` по всем `web/static/app.js`, `web/static/js/*.js`, `web/static/sw.js`, `web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed` (все 455+ тестов зеленые, включая `test_ui_theme.py`, `test_web_endpoints.py`, `test_web_api.py`, `test_versioning.py`, `test_ci_workflow.py`, `test_pre_phase2_fixes.py`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Подготовка карты границ и разрезание `web/static/app.js` на ядро + 10 модулей `web/static/js/*.js`**:
  - Проверить актуальные границы секций в `web/static/app.js` на диске (включая все свежие правки пред-Фазы 2: Примерочная, таймеры рукопашки, иконки делюг).
  - Вынести 10 модулей в `web/static/js/{profile_routine,bosses_prisons,notifications,friends,wardrobe,fitting_room,live_sse,boss_menu_presets,raids,games_ui}.js`, оставив компактное ядро в `web/static/app.js`.
  - Прогнать `node --check` по каждому файлу и проверить последовательное исполнение всех 11 файлов в едином Node.js `vm`-контексте без ошибок переобъявления.
- [ ] **Шаг 2. Обновление `index.html`, `sw.js`, `web/app.py`, `core/version.py` и `deploy.yml`**:
  - Подключить все 10 модулей в `web/static/index.html`, синхронно обновить `ASSET_VERSION = "20261202_01"` (`app.js`, `index.html`, `core/version.py` при необходимости) и `ASSET_CACHE_NAME = "prisonbot-assets-v59"` (`sw.js`).
  - Обновить `web/app.py` (`_get_static_cache_mtime`, `forwarded_prefix_middleware`, `serve_index`) для полной поддержки `/js/*.js` и `/static/js/*.js` за Nginx `/prison/`.
  - Обновить `core/version.py` и `.github/workflows/deploy.yml` для учета `web/static/js/*.js`.
- [ ] **Шаг 3. Обновление статических тестов, создание `test_phase2d_frontend_modules.py` и `RELEASE_NOTES.md`**:
  - Создать `tests/_frontend_helpers.py` и перевести статические JS-ассерты в существующих тестах на `read_all_frontend_js()`.
  - Написать `tests/test_phase2d_frontend_modules.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json` и `/admin`.
- [ ] **Шаг 4. Верификация и очистка**:
  - Прогнать `node --check` по всем JS-файлам, целевой набор и полный `python -m pytest -q tests/` (`0 failed`).
  - Удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести таблицу всех модулей `web/static/app.js` + `web/static/js/*.js` с числом строк (до/после), подтверждение работы Node.js VM и reverse-proxy `/prison/`, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase2d_frontend_modules.py tests/test_ui_theme.py tests/test_web_api.py tests/test_web_endpoints.py tests/test_versioning.py tests/test_ci_workflow.py tests/test_pre_phase2_fixes.py
python -m pytest -q tests/
git status --short
```