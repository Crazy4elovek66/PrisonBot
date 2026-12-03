# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СДЕРЖАННАЯ «МОРОЗНАЯ» СЕЗОННАЯ ТЕМА WEBAPP С ГЛОБАЛЬНЫМ УПРАВЛЕНИЕМ ИЗ `/admin`

Ты выступаешь в роли Senior Principal Full-Stack & Frontend инженера (Python / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / HTML5 / CSS3 / Vanilla JavaScript / Telegram Mini Apps SDK / Pytest).

Для платформы **Общак Бот** (`ObwakBot`) необходимо реализовать сдержанное зимнее («морозное») оформление клиентского Mini App, которое гармонично продолжает заснеженный баннер Telegram-бота и усиливает фирменную эстетику **«Бетон и Медь»** без визуального шума и перегрузки:
1. **Единый глобальный рубильник только в `/admin`:** включение и выключение зимней темы для всех пользователей происходит в один клик из админ-панели `/admin` без редеплоя и перезапуска сервера. В клиентском разделе «Настройки» никаких переключателей темы НЕ добавлять.
2. **Сдержанная эстетика «Холодный бетон, иней и теплая медь» (`web/static/theme_winter.css`):**
   - Полная изоляция всех зимних стилей в отдельном файле `web/static/theme_winter.css`, активируемом строго через атрибут `html[data-season="winter"]` (при выключении интерфейс на 100% возвращается в классический «Бетон и Медь»).
   - Деликатный сдвиг бетонной палитры в холодный морозный графит (`#0d1014` фон, `#131820` карточки, тонкий ледяной иней-блик по верхнему краю `.hud-header` и главных карточек), при этом **теплые медные кнопки и акценты остаются без изменений**, создавая выразительный контраст.
   - Никаких гирлянд, кричащих голубых снежинок и пестрого декора (в модели данных и API заложить расширяемую структуру, чтобы позже при желании можно было легко добавить отдельный флаг под гирлянду).
3. **Невесомый фоновый снег (`web/static/js/seasonal_effects.js`):**
   - Всего `18-24` медленных полупрозрачных частиц на отдельном фиксированном `<canvas>` строго позади интерактивных элементов (`pointer-events: none`), не мешающих кликам, прокрутке, примерочной и Spine-хатам.
   - Автоматическая пауза при сворачивании вкладки (`visibilitychange`), уважение системной настройки `prefers-reduced-motion: reduce` и полная очистка `requestAnimationFrame` + удаление `<canvas>` при отключении темы.
4. **Бесшовная синхронизация Telegram WebApp Chrome:**
   - При активной зимней теме шапка, фон и нижняя полоса Telegram (`setHeaderColor`, `setBackgroundColor`, `setBottomBarColor`) и `<meta name="theme-color">` автоматически подстраиваются под холодный базовый цвет `#0d1014`, а при отключении возвращаются в `#0e0e0f`.

**Жесткие ограничения и правила безопасности:**
- **Управление только в `/admin`:** маршруты изменения темы строго защищены `require_admin` и пишутся в `AdminAuditLog`. В клиентском Mini App («Настройки») никаких переключателей темы не добавлять.
- **Запрет Emoji в клиентском WebApp UI:** во всех файлах `web/static/index.html`, `web/static/app.js`, `web/static/js/*.js` строго запрещены символы Emoji и пустые `<button></button>` (`tests/test_ui_theme.py` обязан проходить!).
- **Сохранность предыдущих фиксов WebApp:** НЕ ломать корневой скролл (`overflow-x: clip` на `html`/`body`, отсутствие `overscroll-behavior-y: none`), адаптивный перенос текста кнопок (`white-space: normal`), `isMobileTelegramPlatform` для `disableVerticalSwipes()` и `syncTelegramViewport()`.
- **НЕ менять** `version.json` вручную, **НЕ трогать** Telegram-бота (`bot/handlers.py`) и бизнес-логику воркеров.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания админ-панели, БД и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Хранение глобальной настройки сезонной темы в БД (`database/models.py`, `core/ui_appearance.py`):**
   - Проверить существующую структуру БД (`database/models.py`) - если уже есть таблица глобальных key-value настроек (например, `SystemSetting` / `AppSetting`), использовать ее; если нет - добавить компактную таблицу `global_settings` (`key: String(64) PK`, `value_json: Text`, `updated_at: DateTime`) с идемпотентным созданием через `Base.metadata.create_all` и безопасной миграцией при старте.
   - Создать легкий модуль `core/ui_appearance.py` с in-memory кэшем и async-функциями `get_ui_appearance(session)` / `set_ui_appearance(session, season, ...)` и расширяемой схемой:
     ```json
     {
       "season": "none",
       "winter_snow": true,
       "winter_garland": false
     }
     ```
     - Допустимые значения `season`: `"none"` (по умолчанию) и `"winter"`.
     - Поле `winter_garland` по умолчанию `false` (задел под будущее новогоднее обновление без изменения контракта API и схемы БД).

2. **API для клиента и админ-панели (`web/routes/...` или `web/server.py`, `web/admin_routes.py`):**
   - **Публичный легкий клиентский эндпоинт:**
     - `GET /api/v1/ui/appearance` (без `require_admin`, отдает JSON `{"season": "none"|"winter", "winter_snow": true, "winter_garland": false}`, заголовок `Cache-Control: no-store`).
     - При ошибке БД - безопасный fail-open fallback `{"season": "none", "winter_snow": true, "winter_garland": false}` без 500-й ошибки.
   - **Админские эндпоинты в `web/admin_routes.py` (строго под `require_admin`):**
     - `GET /api/v1/admin/appearance` - возвращает текущее состояние сезонного оформления.
     - `POST /api/v1/admin/appearance` - принимает `{"season": "none" | "winter"}` (валидация через Pydantic, неизвестные значения -> `422`), сохраняет в БД, сбрасывает кэш и пишет запись в `AdminAuditLog` (`action="set_ui_appearance"`).

3. **Управление сезонной темой в админ-панели `/admin` (`web/static/admin/index.html`, `web/static/admin/admin.js`, `web/static/admin/admin.css`):**
   - Добавить в `/admin` (на обзорную вкладку или в блок управления системой, где видна сразу без долгого поиска) аккуратную компактную карточку **«Сезонное оформление»** с одним понятным тумблером:
     - **«Морозная тема (Зима)»** + краткая подпись: `Холодный бетон, легкий иней на панелях и невесомый фоновый снег для всех пользователей WebApp`.
     - Статусный бейдж рядом: `Выключена (Бетон и Медь)` / `Включена (Морозная зима)`.
   - При переключении тумблера: отправлять `POST /api/v1/admin/appearance`, обновлять бейдж и показывать краткое уведомление об успехе/ошибке.

4. **Изолированный «морозный» слой стилей и невесомый снег в клиентском WebApp (`web/static/theme_winter.css`, `web/static/js/seasonal_effects.js`, `web/static/index.html`, `web/static/app.js`):**
   - **Стили (`web/static/theme_winter.css`):**
     - Все правила строго под селектором `html[data-season="winter"]`.
     - Холодная сдержанная палитра поверх «Бетона и Меди»:
       - базовый фон: `#0d1014` (`html`, `body`, `.hud-header`);
       - поверхности карточек: `#131820` / `#171d27` с тонкой морозной кромкой `border-color: rgba(168, 206, 236, 0.14)` и легким верхним ледяным бликом `box-shadow: inset 0 1px 0 rgba(210, 236, 255, 0.12)`;
       - `.hud-header`: полупрозрачный холодный графит `rgba(13, 16, 20, 0.92)` с `backdrop-filter: blur(10px)` и тонкой нижней морозно-медной кромкой (сдержанный иней сверху + сохраненные теплые медные акценты кнопок и тумблеров);
       - скроллбар в зимнем режиме: трек `#0d1014`, ползунок `#32404f` (при наведении `#4a5d72`).
     - Сохранить `overflow-x: clip; overflow-y: auto` на `html` и `overflow-x: clip; overflow-y: visible` на `body` без `overscroll-behavior-y: none`!
   - **Невесомый снег (`web/static/js/seasonal_effects.js`):**
     - Реализовать легкий контроллер `window.SeasonalEffects = { apply(config), stop() }`:
       - При `season === "winter"` и `winter_snow !== false` (и отсутствии `prefers-reduced-motion: reduce`): создает один `<canvas id="seasonal-snow-canvas">` с `position: fixed; inset: 0; width: 100%; height: 100%; pointer-events: none; z-index: 1;`, рисует `20` мягких полупрозрачных снежинок (радиус `1.0 - 2.6px`, прозрачность `0.15 - 0.42`, медленное падение + легкое покачивание по синусоиде).
       - Поверхностные слои интерфейса (`.app-shell` / `.hud-header` / модалки) остаются полностью кликабельными и читаемыми; снег не перекрывает текст и не мешает Spine-анимациям.
       - При `document.hidden === true` - ставит цикл `requestAnimationFrame` на паузу, при возврате - возобновляет.
       - При `season === "none"` - отменяет `requestAnimationFrame`, снимает слушатели и удаляет `<canvas>` из DOM.
   - **Интеграция без мигания (`web/static/index.html`, `web/static/app.js`):**
     - Подключить `<link rel="stylesheet" href="/static/theme_winter.css?v=20261203_03">` строго после `theme_concrete_copper.css` и `<script src="/static/js/seasonal_effects.js?v=20261203_03"></script>`.
     - В раннем inline-скрипте `<head>` (`syncTelegramChrome`): читать закэшированное значение `localStorage.getItem("obwak_seasonal_theme")` - если `"winter"`, сразу выставлять `document.documentElement.setAttribute("data-season", "winter")` и использовать `#0d1014` для `setHeaderColor` / `setBackgroundColor` / `setBottomBarColor` и `<meta name="theme-color">` (иначе `#0e0e0f`).
     - В `web/static/app.js` при запуске запрашивать `GET /api/v1/ui/appearance`, сохранять `season` в `localStorage.setItem("obwak_seasonal_theme", ...)`, применять `data-season`, вызывать `applyTelegramChromeColors()` (которая берет `#0d1014` при `winter` и `#0e0e0f` при `none`) и `window.SeasonalEffects.apply(cfg)`.

5. **Синхронный бамп версий ассетов:**
   - Обновить `ASSET_VERSION = "20261203_03"` в `web/static/app.js`, `web/static/index.html` и `core/version.py`.
   - Обновить `ASSET_CACHE_NAME = "prisonbot-assets-v67"` в `web/static/sw.js` (и добавить новые `theme_winter.css` и `js/seasonal_effects.js`, если в `sw.js` есть статический список прекэша).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `core/ui_appearance.py` - сервис чтения/сохранения и кэширования глобальной настройки сезонного оформления (`get_ui_appearance`, `set_ui_appearance`).
- `web/static/theme_winter.css` - полностью изолированные стили морозной темы под `html[data-season="winter"]`.
- `web/static/js/seasonal_effects.js` - легкий фоновый контроллер невесомого снега с паузой на `visibilitychange` и поддержкой `prefers-reduced-motion`.
- `tests/test_seasonal_winter_theme.py` - целевые тесты на БД/кэш `ui_appearance`, публичный `GET /api/v1/ui/appearance`, админские `GET/POST /api/v1/admin/appearance` (включая `403` без токена, `422` на невалидное значение и запись в `AdminAuditLog`), наличие тумблера в `/admin` и отсутствие переключателя в клиентских «Настройках».

### Изменяемые файлы
- `database/models.py` (и при необходимости `database/db.py`) - таблица `global_settings` (если еще нет подходящей key-value таблицы).
- `web/server.py` (или профильный роутер UI) - публичный маршрут `GET /api/v1/ui/appearance`.
- `web/admin_routes.py` - маршруты `GET /api/v1/admin/appearance` и `POST /api/v1/admin/appearance` под `require_admin`.
- `web/static/admin/index.html`, `web/static/admin/admin.js`, `web/static/admin/admin.css` - карточка «Сезонное оформление» с тумблером «Морозная тема (Зима)».
- `web/static/index.html`, `web/static/app.js`, `web/static/sw.js`, `core/version.py` - подключение зимнего слоя, динамический выбор `#0d1014` / `#0e0e0f` в Telegram Chrome, бамп `ASSET_VERSION = "20261203_03"` и `prisonbot-assets-v67`.
- `tests/test_ui_theme.py` и тесты версий ассетов (`test_asset_cache.py`, `test_improvements_v2.py`, `test_phase2d_frontend_modules.py`, `test_pre_phase2_fixes.py`, `test_web_endpoints.py`, `test_post_launch_fixes.py`).
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Палитра и цвет Telegram Chrome
```javascript
function getActiveTelegramBgHex() {
  var season = document.documentElement.getAttribute("data-season");
  return season === "winter" ? "#0d1014" : "#0e0e0f";
}
```
- При `season === "none"`: классический «Бетон и Медь» (`#0e0e0f`), `theme_winter.css` не влияет ни на один элемент, `<canvas>` снега отсутствует.
- При `season === "winter"`: `html[data-season="winter"]` активирует холодный графитовый бетон (`#0d1014`), ледяную кромку инея на карточках/HUD, сохраняя теплую медь кнопок и запуская 20 невесомых частиц снега на фоне.

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Добавлена сезонная морозная тема оформления интерфейса с холодным оттенком бетона, легким инеем и невесомым фоновым снегом.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Целевые тесты (`tests/test_seasonal_winter_theme.py`):**
   - По умолчанию `GET /api/v1/ui/appearance` возвращает `{"season": "none", "winter_snow": true, "winter_garland": false}`.
   - `POST /api/v1/admin/appearance` без токена администратора -> `403 Forbidden`.
   - `POST /api/v1/admin/appearance` с токеном и `{"season": "winter"}` -> `200 OK`, последующий `GET /api/v1/ui/appearance` сразу отдает `season == "winter"`, а в `AdminAuditLog` фиксируется `action == "set_ui_appearance"`.
   - `POST /api/v1/admin/appearance` с `{"season": "invalid"}` -> `422 Unprocessable Entity`.
   - Повторное переключение в `{"season": "none"}` возвращает `season == "none"`.
   - В `web/static/admin/index.html` присутствует тумблер зимней темы, а в клиентском `web/static/index.html` НЕТ пользовательского переключателя зимней темы в «Настройках».
2. **Проверки клиентского UI и синтаксиса:**
   - `tests/test_ui_theme.py`: отсутствие Emoji и пустых кнопок во всех клиентских файлах (включая новый `web/static/js/seasonal_effects.js`), сохранность `overflow-x: clip`, `white-space: normal`, `isMobileTelegramPlatform` и `syncTelegramViewport`.
   - `node --check` для `web/static/app.js`, всех `web/static/js/*.js` (включая `seasonal_effects.js`), `web/static/sw.js` и `web/static/admin/admin.js` -> код `0`.
3. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Хранилище и API сезонного оформления**:
  - Проверить `database/models.py` (переиспользовать существующую key-value таблицу или добавить `global_settings`).
  - Создать `core/ui_appearance.py` с кэшем и расширяемой схемой (`season`, `winter_snow`, `winter_garland`).
  - Добавить `GET /api/v1/ui/appearance` и админские `GET/POST /api/v1/admin/appearance` под `require_admin` с записью в `AdminAuditLog`.
- [ ] **Шаг 2. Карточка «Сезонное оформление» в `/admin`**:
  - Добавить в `web/static/admin/index.html`, `admin.js`, `admin.css` аккуратную карточку с тумблером «Морозная тема (Зима)» и бейджем статуса.
- [ ] **Шаг 3. Изолированная морозная тема и фоновый снег в WebApp**:
  - Создать `web/static/theme_winter.css` (`html[data-season="winter"]`, холодный бетон `#0d1014`, тонкий иней на HUD и карточках, сохранение теплой меди и чистого `overflow-x: clip` скролла).
  - Создать `web/static/js/seasonal_effects.js` (20 невесомых снежинок на `pointer-events: none` canvas, пауза на `visibilitychange`, поддержка `prefers-reduced-motion`, полная очистка при выключении).
  - Подключить в `web/static/index.html` и `web/static/app.js` с кэшем в `localStorage`, динамическим цветом Telegram Chrome (`#0d1014` / `#0e0e0f`) и без каких-либо тумблеров в клиентских «Настройках».
  - Синхронно обновить `ASSET_VERSION = "20261203_03"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v67` (`sw.js`).
- [ ] **Шаг 4. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_seasonal_winter_theme.py`, обновить ожидания `ASSET_VERSION` в тестах и `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, проверить чистоту `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести: описание нового API и места расположения тумблера в `/admin`, параметры зимней палитры и снега, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_seasonal_winter_theme.py tests/test_ui_theme.py tests/test_admin_panel.py tests/test_asset_cache.py tests/test_phase2d_frontend_modules.py tests/test_web_endpoints.py
python -m pytest -q tests/
git status --short
```