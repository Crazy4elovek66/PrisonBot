# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: АДАПТИВНЫЙ ПЕРЕНОС ТЕКСТА КНОПОК И СИНХРОНИЗАЦИЯ НАЧАЛЬНОГО VIEWPORT В TELEGRAM WEBAPP

Ты выступаешь в роли Senior Principal Frontend & Telegram Mini Apps инженера (HTML5 / CSS3 / Vanilla JavaScript / Telegram WebApp SDK / Pytest).

После восстановления прокрутки колесиком мыши в Telegram Desktop выявлен визуальный дефект верстки при начальном открытии Mini App (узкая стартовая ширина окна Telegram Desktop ~380-395px и мобильные экраны `< 410px`):
1. **Выход длинного текста за границы кнопки в «Настройках»:** кнопка запуска внеочередного цикла («Запустить полный внеочередной цикл всех воркеров») при начальной ширине окна не переносит текст на вторую строку (`white-space: nowrap`), из-за чего надпись вылезает далеко за левый и правый края медной кнопки (при изменении ширины окна даже на 1 мм текст помещается в одну строку и дефект пропадает).
2. **Асинхронная стабилизация начального `viewport` в Telegram WebView:** при холодном открытии Mini App финальные размеры `viewport` после `tg.ready()` и `tg.expand()` устанавливаются с небольшой задержкой, из-за чего первый кадр рендерится до события `viewportChanged`.

**Жесткие ограничения и правила безопасности:**
- **Сохранить текущую механику скролла и бесшовный стиль:** НЕ ломать `overflow-x: clip` на `html`/`body`, перекраску `#0e0e0f` (`HeaderColor`, `BackgroundColor`, `BottomBarColor`) и мобильный guard `isMobileTelegramPlatform` для `disableVerticalSwipes()`.
- **Запрет Emoji в клиентском WebApp UI:** во всех файлах `web/static/index.html`, `web/static/app.js` и `web/static/js/*.js` строго запрещены символы Emoji и пустые `<button></button>` (`tests/test_ui_theme.py` обязан проходить!).
- **НЕ менять** `version.json` вручную, **НЕ трогать** админ-панель (`/admin`), Telegram-бота (`bot/handlers.py`) и бизнес-логику воркеров.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`).
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Адаптивный перенос текста и защита от переполнения на всех кнопках (`web/static/styles.css`, `web/static/theme_concrete_copper.css`, `web/static/index.html`):**
   - Проверить стили кнопок `.btn`, `.btn-primary`, `.btn-secondary`, `.btn-full` (или аналогов) и конкретно кнопки запуска полного цикла воркеров в разделе «Настройки» (`web/static/index.html`).
   - Убедиться, что на узких экранах (`< 420px`, включая стандартную стартовую ширину окна Telegram Desktop и компактные смартфоны) ни одна полноширинная или карточная кнопка не имеет жесткого `white-space: nowrap` с фиксированной высотой, выталкивающего текст за пределы контейнера:
     - задать `max-width: 100%; box-sizing: border-box; white-space: normal; height: auto; min-height: 40px; line-height: 1.3; overflow-wrap: break-word;`;
     - для кнопок с иконкой (`display: inline-flex` / `display: flex`) задать `align-items: center; justify-content: center; gap: 8px; text-align: center;` и `svg, .btn-icon { flex-shrink: 0; }`, чтобы иконка оставалась слева от аккуратно перенесенного в 2 строки текста и никогда не отрывалась от кнопки.
   - Проверить все остальные карточки в «Настройках» и других вкладках на ширине `360px - 400px` на предмет аналогичного переполнения `nowrap`-кнопок и бейджей (`min-width: 0` у flex-элементов).

2. **Синхронизация начального `viewport` после `tg.ready()` и `tg.expand()` (`web/static/index.html`, `web/static/app.js`):**
   - В `web/static/app.js` при инициализации Telegram WebApp:
     - подписаться на `tg.onEvent("viewportChanged", syncViewportMetrics)` (в дополнение к `window.addEventListener("resize", syncViewportMetrics)`);
     - в `syncViewportMetrics` обновлять CSS-переменные `--tg-viewport-height` и `--tg-viewport-stable-height` (если доступны `tg.viewportHeight` / `tg.viewportStableHeight`);
     - сразу после `tg.ready()` и `tg.expand()` запланировать один отложенный пересчет раскладки (`requestAnimationFrame` + `setTimeout(..., 80)` с вызовом `syncViewportMetrics()`), чтобы интерфейс корректно адаптировался сразу при открытии без необходимости вручную тянуть край окна.

3. **Синхронный бамп версий ассетов:**
   - Обновить `ASSET_VERSION = "20261203_02"` в `web/static/app.js`, `web/static/index.html` и `core/version.py`.
   - Обновить `ASSET_CACHE_NAME = "prisonbot-assets-v66"` в `web/static/sw.js`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/static/styles.css` и `web/static/theme_concrete_copper.css` - разрешение переноса строк (`white-space: normal; height: auto; max-width: 100%`) для полноширинных/карточных кнопок и защита flex-иконок (`flex-shrink: 0`) на узкой ширине `< 420px`.
- `web/static/app.js` и `web/static/index.html` - подписка на `viewportChanged` + отложенный `syncViewportMetrics()` после `tg.expand()`, бамп `ASSET_VERSION = "20261203_02"`.
- `web/static/sw.js`, `core/version.py` - синхронное обновление `prisonbot-assets-v66` и `ASSET_VERSION = "20261203_02"`.
- `tests/test_ui_theme.py` - добавление регрессионных проверок на адаптивный перенос текста кнопок (`white-space: normal`) и подписку `viewportChanged`, плюс актуализация версий ассетов.
- Актуализация ожиданий `ASSET_VERSION` / SW cache в `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`, `tests/test_phase2d_frontend_modules.py`, `tests/test_pre_phase2_fixes.py`, `tests/test_web_endpoints.py`, `tests/test_post_launch_fixes.py`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Адаптивные кнопки без горизонтального вылета (`web/static/styles.css` / `web/static/theme_concrete_copper.css`)
```css
.btn,
button.btn-primary,
button.btn-secondary {
  max-width: 100%;
  box-sizing: border-box;
  white-space: normal;
  height: auto;
  min-height: 38px;
  line-height: 1.3;
  text-align: center;
  overflow-wrap: break-word;
}

.btn svg,
.btn .icon {
  flex-shrink: 0;
}
```
*Примечание:* перед применением проверить локальные стили кнопок в `web/static/styles.css` и `web/static/theme_concrete_copper.css`, чтобы компактные инлайн-кнопки в плотных строках таблиц/карточек не ломали верстку, а полноширинные кнопки (включая кнопку в «Настройках» «Запустить полный внеочередной цикл всех воркеров») гарантированно переносили длинный текст на 2 строки на ширине `360px - 410px`.

### 3.2. Синхронизация начального `viewport` (`web/static/app.js`)
```javascript
function syncTelegramViewport() {
  var tg = window.Telegram && window.Telegram.WebApp;
  var root = document.documentElement;
  if (!tg || !root) return;
  if (typeof tg.viewportHeight === "number" && tg.viewportHeight > 0) {
    root.style.setProperty("--tg-viewport-height", tg.viewportHeight + "px");
  }
  if (typeof tg.viewportStableHeight === "number" && tg.viewportStableHeight > 0) {
    root.style.setProperty("--tg-viewport-stable-height", tg.viewportStableHeight + "px");
  }
}
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Улучшена адаптация кнопок и начального размера интерфейса при открытии мини-приложения на узких экранах.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Регрессионные проверки в `tests/test_ui_theme.py`:**
   - Проверить наличие правил адаптивного переноса текста кнопок (`white-space: normal`, `max-width: 100%`) в CSS и отсутствие горизонтального переполнения у кнопки в «Настройках».
   - Проверить наличие `viewportChanged` / `syncTelegramViewport` в `web/static/app.js` при сохранении `overflow-x: clip` и мобильного guard `isMobileTelegramPlatform`.
   - Проверить отсутствие Emoji и пустых `<button></button>` в клиентских HTML/JS файлах.
2. **Проверка JS и версий ассетов:**
   - `node --check` для `web/static/app.js`, всех `web/static/js/*.js`, `web/static/sw.js` и `web/static/admin/admin.js` -> код `0`.
   - Тесты версий ассетов и SW кэша (`20261203_02` / `prisonbot-assets-v66`) проходят на 100%.
3. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит CSS кнопок в «Настройках» и инициализации `viewport` в `app.js`**:
  - Найти кнопку «Запустить полный внеочередной цикл всех воркеров» в `web/static/index.html` и все применяемые к ней правила в `web/static/styles.css` и `web/static/theme_concrete_copper.css`.
- [ ] **Шаг 2. Исправление переноса текста кнопок и синхронизации `viewport`**:
  - Обеспечить перенос текста на узкой ширине (`< 420px`) без выхода текста и иконки за пределы кнопки, сохранив `overflow-x: clip` и бесшовный стиль `#0e0e0f`.
  - Добавить `syncTelegramViewport()` + подписку на `viewportChanged` и отложенный пересчет после `tg.expand()` в `web/static/app.js`.
- [ ] **Шаг 3. Бамп ассетов, тесты и `RELEASE_NOTES.md`**:
  - Синхронно обновить `ASSET_VERSION = "20261203_02"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v66` (`sw.js`), не трогая `version.json`.
  - Обновить `tests/test_ui_theme.py`, ожидания версий ассетов в тестах и `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
- [ ] **Шаг 4. Финальная верификация и отчет**:
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести: внесенные CSS/JS правки для адаптации кнопок и `viewport`, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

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