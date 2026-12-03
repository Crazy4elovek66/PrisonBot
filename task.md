# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ПРОКРУТКИ КОЛЕСИКОМ МЫШИ В ОСНОВНОМ ОКНЕ WEBAPP (TELEGRAM DESKTOP / WEBVIEW)

Ты выступаешь в роли Senior Principal Frontend & Telegram Mini Apps инженера (HTML5 / CSS3 / Vanilla JavaScript / Telegram WebApp SDK / Pytest).

После предыдущего патча бесшовного оформления Mini App («Бетон и Медь») зафиксирован регрессионный баг в Telegram Desktop:
- В **основном окне WebApp** перестала работать прокрутка **колесиком мыши (`wheel`)** - страницу можно прокручивать только кликом и перетаскиванием ползунка скроллбара.
- При этом внутри **модальных окон и подмодулей** (у которых собственный внутренний скролл-контейнер) прокрутка колесиком мыши продолжает работать исправно.
- Визуальный стиль бесшовного окна (`#0e0e0f` в шапке, фоне и нижней панели Telegram + тонкий темный скроллбар) пользователя полностью устраивает и должен быть сохранен без потерь.

**Жесткие ограничения и правила безопасности:**
- **Сохранить бесшовный визуал:** НЕ откатывать перекраску `HeaderColor`, `BackgroundColor`, `BottomBarColor` (`#0e0e0f`), `<meta name="theme-color">`, `themeChanged` и темный тонкий скроллбар.
- **Запрет Emoji в клиентском WebApp UI:** во всех файлах `web/static/index.html`, `web/static/app.js` и `web/static/js/*.js` строго запрещены символы Emoji и пустые `<button></button>` (`tests/test_ui_theme.py` обязан проходить!).
- **НЕ менять** `version.json` вручную, **НЕ трогать** админ-панель (`/admin`), Telegram-бота (`bot/handlers.py`) и бизнес-логику воркеров.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`).
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Точная диагностика причины поломки `wheel`-скролла в основном окне (`web/static/theme_concrete_copper.css`, `web/static/styles.css`, `web/static/index.html`, `web/static/app.js`):**
   - Выполнить аудит последнего коммита (`git show HEAD -- web/static/`) и полную ревизию правил `overflow`, `overflow-x`, `overflow-y`, `height`, `min-height`, `max-height`, `overscroll-behavior`, `position`, `touch-action` для `html`, `body` и корневых контейнеров приложения (`.app`, `.app-shell`, `main`, `.hud-header`).
   - Проверить все 3 классические причины, из-за которых в Telegram Desktop (`Chromium` / `WebView2` / `WKWebView`) ломается колесико мыши на корневой странице при работающем перетаскивании ползунка и скролле в модалках:
     1. **Конфликт двойного скролл-контейнера `html` + `body`:** сочетание `overflow-x: hidden` (которое по спецификации CSS неявно переводит `overflow-y` в `auto`) с `overscroll-behavior-y: none` и/или `height: 100%` одновременно на `html` и `body` создает вложенный scroll-контейнер на `body`, из-за чего `wheel`-события в Telegram Desktop WebView не прокидываются в прокручиваемый контейнер (при этом перетаскивание ползунка продолжает работать).
     2. **Безусловный вызов `tg.disableVerticalSwipes()` на десктопе:** в `index.html` и `app.js` вызов `tg.disableVerticalSwipes()` выполняется на всех платформах, включая `tdesktop`, `macos` и `web`, хотя нужен исключительно на мобильных touch-клиентах (`ios`, `android`, `android_x`) для защиты от случайного смахивания шторки Mini App.
     3. **Побочный эффект `overscroll-behavior-y: none` на `html`/`body` или перехват событий:** в некоторых версиях Telegram Desktop WebView `overscroll-behavior-y: none` на корневом документе в связке с `overflow-x: hidden` или кастомными `wheel`/`touchmove` обработчиками блокирует прокрутку колесиком.

2. **Полное восстановление плавной прокрутки колесиком мыши и сохранение бесшовного вида:**
   - **Корневой скролл (`web/static/styles.css`, `web/static/theme_concrete_copper.css`):**
     - Убедиться, что в документе существует **строго один** корневой прокручиваемый элемент (стандартный viewport `html`), без конкурирующего `overflow-y: auto` / `overflow-x: hidden` на `body` и без `height: 100%` на `body`, зажимающего высоту.
     - Заменить `overflow-x: hidden` на `html` и `body` на безопасный **`overflow-x: clip`** (он обрезает горизонтальный вылет, НЕ создавая scroll container и НЕ меняя вычисляемое значение `overflow-y`), оставив на `html` нормальную прокрутку (`overflow-y: auto; height: auto; min-height: 100%;`), а на `body` - `overflow-y: visible; height: auto; min-height: 100%;`.
     - Убрать `overscroll-behavior-y: none` с `html` и `body` (синий фон при overscroll уже полностью устранен за счет `background-color: #0e0e0f` и `tg.setBackgroundColor("#0e0e0f")`).
     - Убедиться, что тонкий темный скроллбар (`::-webkit-scrollbar` / `scrollbar-width: thin`) корректно применяется к основному окну и модалкам, а двойной скроллбар не появляется.
     - Проверить, что фиксированные/липкие элементы (`.hud-header`, фоновые слои, оверлеи) не перекрывают область скролла и не вешают `overflow: hidden` на `body` при закрытых модалках.
   - **Ограничение `disableVerticalSwipes()` только мобильными платформами (`web/static/index.html`, `web/static/app.js`):**
     - Вызывать `tg.disableVerticalSwipes()` строго при проверке `isMobileTouchPlatform(tg)` (платформы `ios`, `android`, `android_x`), НЕ вызывая его на `tdesktop`, `macos`, `web`, `weba`, `webk` и неизвестных десктоп-клиентах.
     - Проверить все `addEventListener("wheel", ...)` и `addEventListener("touchmove", ...)` по всему `web/static/`, убедившись, что ни один обработчик не делает `e.preventDefault()` на основном экране.

3. **Синхронный бамп версий ассетов:**
   - Обновить `ASSET_VERSION = "20261203_01"` в `web/static/app.js`, `web/static/index.html` и `core/version.py`.
   - Обновить `ASSET_CACHE_NAME = "prisonbot-assets-v65"` в `web/static/sw.js`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/static/theme_concrete_copper.css` и `web/static/styles.css` - устранение конфликта скролл-контейнеров на `html`/`body` (`overflow-x: clip`, единый viewport-скролл, снятие `overscroll-behavior-y: none` с корня).
- `web/static/index.html` и `web/static/app.js` - ограничение `tg.disableVerticalSwipes()` строго мобильными платформами (`ios`, `android`, `android_x`), бамп `ASSET_VERSION = "20261203_01"`.
- `web/static/sw.js`, `core/version.py` - синхронное обновление `prisonbot-assets-v65` и `ASSET_VERSION = "20261203_01"`.
- `tests/test_ui_theme.py` - добавление регрессионных проверок на корректный корневой скролл (`overflow-x: clip`, отсутствие `overscroll-behavior-y: none` на `html, body`, мобильный guard для `disableVerticalSwipes`) и актуализация версий ассетов.
- Актуализация ожиданий `ASSET_VERSION` / SW cache в `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`, `tests/test_phase2d_frontend_modules.py`, `tests/test_pre_phase2_fixes.py`, `tests/test_web_endpoints.py`, `tests/test_post_launch_fixes.py`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Безопасный корневой скролл в CSS (`web/static/styles.css` + `web/static/theme_concrete_copper.css`)
```css
html {
  background-color: #0e0e0f;
  overflow-x: clip;
  overflow-y: auto;
  height: auto;
  min-height: 100%;
  scrollbar-width: thin;
  scrollbar-color: #3a342f #0e0e0f;
}

body {
  background-color: #0e0e0f;
  overflow-x: clip;
  overflow-y: visible;
  height: auto;
  min-height: 100%;
  margin: 0;
}
```
*Примечание:* перед применением обязательно проверить `web/static/styles.css` на наличие старых правил `html, body { overflow-x: hidden; height: 100%; }` или `body { overflow-x: hidden; }` и переопределить/исправить их так, чтобы ни в одном каскаде на `body` не оставалось вычисляемое `overflow-y: auto` при `height: 100%` (иначе снова возникнет двойной скролл-контейнер). Также проверить классы блокировки прокрутки при открытии модальных окон (например, `body.modal-open`), чтобы они продолжали работать штатно и всегда снимались при закрытии.

### 3.2. Мобильный guard для `disableVerticalSwipes()` (`web/static/index.html` + `web/static/app.js`)
```javascript
function isMobileTelegramPlatform(tg) {
  var platform = String((tg && tg.platform) || "").toLowerCase();
  return platform === "ios" || platform === "android" || platform === "android_x";
}

if (isMobileTelegramPlatform(tg) && typeof tg.disableVerticalSwipes === "function") {
  try { tg.disableVerticalSwipes(); } catch (_) {}
}
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена прокрутка колесиком мыши на главном экране мини-приложения в десктопной версии Telegram.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Регрессионные проверки в `tests/test_ui_theme.py`:**
   - В `web/static/theme_concrete_copper.css` и `web/static/styles.css` у корневых `html` и `body` нет `overscroll-behavior-y: none` и нет конфликтующей пары `overflow-x: hidden` на обоих селекторах одновременно (используется `overflow-x: clip`, `body` не зажат в `height: 100%` + внутренний скролл).
   - В `web/static/index.html` и `web/static/app.js` вызов `disableVerticalSwipes()` защищен проверкой мобильной платформы (`ios`, `android`, `android_x`), а перекраска `#0e0e0f` (`setHeaderColor`, `setBackgroundColor`, `setBottomBarColor`) сохранена.
   - Проверки на отсутствие Emoji и пустых кнопок проходят без ошибок.
2. **Проверка JS и версий ассетов:**
   - `node --check` для `web/static/app.js`, всех `web/static/js/*.js`, `web/static/sw.js` и `web/static/admin/admin.js` -> код `0`.
   - Тесты версий ассетов и SW кэша (`20261203_01` / `prisonbot-assets-v65`) проходят на 100%.
3. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика последнего коммита и CSS/JS-скролла**:
  - Просмотреть `git show HEAD -- web/static/` и все правила `html` / `body` / `.hud-header` в `web/static/styles.css` и `web/static/theme_concrete_copper.css`, а также все слушатели `wheel` / `touchmove` в `web/static/`.
  - Зафиксировать точную первопричину блокировки колесика мыши на главном экране.
- [ ] **Шаг 2. Исправление корневого скролла и `disableVerticalSwipes`**:
  - Привести `html` и `body` к единому чистому viewport-скроллу (`overflow-x: clip`, убрать `overscroll-behavior-y: none` с корня и конфликт `overflow-x: hidden` на `html`/`body`), сохранив `#0e0e0f`, `safe-area` и темный скроллбар.
  - Ограничить вызов `tg.disableVerticalSwipes()` в `web/static/index.html` и `web/static/app.js` строго мобильными платформами (`ios`, `android`, `android_x`).
- [ ] **Шаг 3. Бамп ассетов, тесты и `RELEASE_NOTES.md`**:
  - Синхронно обновить `ASSET_VERSION = "20261203_01"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v65` (`sw.js`), не трогая `version.json`.
  - Добавить регрессионный тест в `tests/test_ui_theme.py`, обновить ожидания `ASSET_VERSION` в тестах и `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
- [ ] **Шаг 4. Финальная верификация и отчет**:
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, проверить чистоту `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете указать **найденную первопричину** блокировки колесика мыши, внесенные правки, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_ui_theme.py tests/test_asset_cache.py tests/test_phase2d_frontend_modules.py tests/test_web_endpoints.py tests/test_improvements_v2.py tests/test_pre_phase2_fixes.py tests/test_post_launch_fixes.py
python -m pytest -q tests/
git status --short
```