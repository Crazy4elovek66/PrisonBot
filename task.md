# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ СХЕМЫ СЛОЕВ (Z-INDEX И STACKING CONTEXT) БОКОВОГО МЕНЮ И ОВЕРЛЕЯ В ОБОЛОЧКЕ «БЕТОН И МЕДЬ»

Ты выступаешь в роли Senior Frontend / CSS Architecture инженера (HTML5 / CSS Stacking Contexts / Vanilla JS) на проекте PrisonBot.

**Контекст проблемы:**
- После деплоя переключаемой дизайн-оболочки **«Бетон и Медь»** (`html[data-theme="concrete-copper"]`) обнаружен критический визуально-интерактивный баг при открытии бокового меню:
  1. Элемент `<div id="drawer-overlay" class="drawer-overlay open"></div>` накрывает **весь экран целиком**, включая само открытое боковое меню слева и верхнюю панель HUD.
  2. Из-за этого боковое меню размывается `backdrop-filter` и **полностью блокируются любые клики** по пунктам меню и кнопке переключения темы (`document.elementFromPoint(100, 300)` возвращает `<div id="drawer-overlay" class="drawer-overlay open"></div>`).
  3. Дополнительно в шапке бокового меню верхняя часть с двухцветным логотипом `PrisonBot` и наклонной печатью `.cc-header-stamp` визуально перекрывается/обрезается верхней панелью (видны преимущественно колючая проволока и список разделов ниже).
- При переключении на тему `stock` (`localStorage.setItem('prisonbot_ui_theme', 'stock')`) баг полностью исчезает - проблема гарантированно локализована в оболочке `web/static/theme_concrete_copper.css` (и/или в конфликте ее правил со структурой `web/static/index.html` и `web/static/styles.css`).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Основные цели
1. **Устранить перекрытие бокового меню оверлеем `#drawer-overlay`:**
   - при открытии бокового меню в теме `concrete-copper` размываться и затемняться должен **только основной контент справа от меню** (и при необходимости HUD под меню);
   - само боковое меню (шапка, список разделов, подвал с `#btn-theme-quick-toggle`) обязано быть **кристально четким, неразмытым и полностью кликабельным**;
   - клик по `#drawer-overlay` за пределами бокового меню должен штатно закрывать шторку.
2. **Устранить обрезку/перекрытие фирменной шапки бокового меню:**
   - двухцветное название `PrisonBot`, наклонная печать `.cc-header-stamp` и витая колючая проволока `.cc-barbed-wire` должны быть на 100% видны сверху и не уходить под верхний HUD ни на десктопе, ни на мобильных экранах (`360px - 430px`).
3. **Проверить и защитить всю вертикальную иерархию слоев системы:**
   - убедиться, что модальные окна (каталог боссов, выбор режимов, подтверждения, профили игроков, гардероб), выпадающие списки и тост-уведомления в теме `concrete-copper` всегда находятся **выше** HUD, `#drawer-overlay` и бокового меню и не перехватываются фоновыми псевдоэлементами (например, бетонной текстурой `body::before`).

### 1.2. Железные рамки сохранности
- **Стоковый `web/static/styles.css` НЕ менять** - режим `stock` должен остаться нетронутым 1-в-1.
- **Бэкенд, воркеры и логику `app.js` не ломать** - все `id`, обработчики кликов и переключение тем сохраняются без регрессий.
- **Все правила новой темы строго под `html[data-theme="concrete-copper"]`** (проверяется существующим автотестом в `tests/test_ui_theme.py`).
- **Никакого ручного деплоя на VPS** - только локальные правки + тесты, готовые к `git push`.

---

## 2. КОНФИГУРАЦИЯ

### 2.1. Затрагиваемые файлы
- `web/static/theme_concrete_copper.css` - диагностика и исправление `z-index`, `position`, `backdrop-filter`, `transform`/`filter`/`isolation` и `top`/`padding` шапки сайдбара.
- `web/static/index.html` - проверка вложенности `#drawer-overlay`, бокового меню и HUD (править только при обнаружении реального конфликта разметки, сохраняя совместимость со `stock`), обновление версии кэша CSS.
- `web/static/sw.js` - bump версии кэша ассетов (`prisonbot-assets-v44` или следующий актуальный номер после текущего в репозитории).
- `tests/test_ui_theme.py` (и при необходимости тесты версий статики) - добавление регрессионных проверок иерархии слоев `z-index` и отсутствия ловушек stacking context.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Диагностика первопричины (выполнить в первую очередь)
Проанализировать `web/static/styles.css`, `web/static/index.html` и `web/static/theme_concrete_copper.css` на предмет двух классических причин перекрытия:
1. **Конфликт явных значений `z-index`:**
   - проверить `z-index` у `#drawer-overlay` / `.drawer-overlay`, у бокового меню (`.sidebar` / `.drawer` / `#sidebar`), у верхнего HUD и у модальных окон в `styles.css` и в `theme_concrete_copper.css`.
2. **Ловушка нового Stacking Context в `theme_concrete_copper.css`:**
   - проверить, не вешает ли `theme_concrete_copper.css` свойства `transform`, `filter`, `backdrop-filter`, `isolation: isolate`, `contain`, `will-change` или `position: relative; z-index: ...` на `html`, `body`, `body::before`, `#app`, `.app-layout` или родительский контейнер сайдбара;
   - если псевдоэлемент текстуры бетона (`body::before` / `body::after`) имеет неверный `z-index` или `pointer-events` - гарантировать `pointer-events: none` и безопасное размещение текстуры (предпочтительно через `background-image` напрямую на `body` без создания лишнего stacking context, либо `z-index: 0` при явном корневом контексте, не запирающем `fixed`-детей).

### 3.2. Целевая схема слоев (`html[data-theme="concrete-copper"]`)
Привести все слои в теме `concrete-copper` к однозначной, непротиворечивой иерархии (сверив базовые числа со `styles.css`, чтобы все модалки и всплывающие окна из стока гарантированно оставались выше):

```text
Уровень 0: Фон и текстура бетона (background-image на body, pointer-events: none)
Уровень 1: Основной контент приложения (.main-content / секции)
Уровень 2: Верхний закрепленный HUD (topbar / header)          -> z-index: 100 (или базовый стоковый, но строго < overlay и < drawer)
Уровень 3: Затемняющий размывающий оверлей (#drawer-overlay)    -> position: fixed; inset: 0; z-index: 200; (при отсутствии .open -> pointer-events: none)
Уровень 4: Выдвижное боковое меню (sidebar / drawer)            -> position: fixed; top: 0; left: 0; bottom: 0; z-index: 210 (строго > #drawer-overlay И > HUD!)
Уровень 5: Модальные окна (.modal-overlay / .modal / диалоги)   -> z-index: 300+ (строго > drawer)
Уровень 6: Тосты / системные всплывающие уведомления (.toast)   -> z-index: 400+ (поверх всего)
```

*(Если в `web/static/styles.css` модальные окна или сайдбар используют более высокие базовые числа, например `1000` / `1050` / `1100`, - выстроить цепочку `HUD < #drawer-overlay < sidebar/drawer < modals < toasts` в том же диапазоне чисел, чтобы ни одна стоковая модалка не провалилась под сайдбар или оверлей.)*

### 3.3. Корректное отображение шапки бокового меню (`PrisonBot` + печать + проволока)
- Убедиться, что боковое меню в открытом состоянии (`concrete-copper`) начинается от `top: 0` (а не скрывается за верхним HUD), имеет `height: 100dvh` / `100vh` (с учетом `env(safe-area-inset-top)` для мобильного Telegram WebApp), `display: flex; flex-direction: column` и прокручивается только внутренняя навигация (`overflow-y: auto`), а шапка (`PrisonBot` + `.cc-header-stamp` + `.cc-barbed-wire`) и подвал с `#btn-theme-quick-toggle` всегда аккуратно видны и не обрезаются.
- Проверить поведение на десктопе (`>= 1024px`, если сайдбар там фиксированный или выдвижной) и на мобильной ширине (`360px - 430px`):
  - если на десктопе в стоке сайдбар закреплен слева постоянно, а `#drawer-overlay` используется только при открытии меню - убедиться, что в `concrete-copper` это поведение полностью согласовано и `#drawer-overlay` никогда не перекрывает клики по сайдбару.

---

## 4. ТЕСТИРОВАНИЕ

1. Расширить `tests/test_ui_theme.py` следующими проверками:
   - парсинг `z-index` ключевых слоев из `web/static/theme_concrete_copper.css` (и сопоставление с `web/static/styles.css`): проверка инварианта `z_index(drawer/sidebar) > z_index(drawer-overlay)` и `z_index(drawer/sidebar) > z_index(hud)`;
   - проверка, что в `theme_concrete_copper.css` нет правил `backdrop-filter`/`filter`/`transform` на `html`/`body`, ломающих `position: fixed` и stacking context дочерних элементов, а любые фоновые псевдоэлементы имеют `pointer-events: none`;
   - проверка сохранности изоляции всех селекторов под `html[data-theme="concrete-copper"]` и сохранности версий кэша `sw.js` / `index.html`.
2. Если в окружении доступен headless-браузер / Node-проверка DOM - дополнительно убедиться в отсутствии ошибок JS и корректности верстки.
3. Обязательный полный прогон:
   - `node --check web/static/app.js && node --check web/static/sw.js`
   - `python -m pytest tests/test_ui_theme.py tests/test_web_api.py -v`
   - `python -m pytest -q tests/` -> `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] 1. Проанализировать `web/static/styles.css`, `web/static/index.html` и `web/static/theme_concrete_copper.css`: найти точную причину, почему `#drawer-overlay.open` перекрывает боковое меню и обрезает верх шапки `PrisonBot`.
- [ ] 2. Исправить схему `z-index` и устранить любые конфликты stacking context в `web/static/theme_concrete_copper.css` (гарантировать `HUD < #drawer-overlay < sidebar/drawer < modals < toasts`, четкость и кликабельность открытого меню, а также полную видимость `PrisonBot`, `.cc-header-stamp` и `.cc-barbed-wire` на десктопе и мобильных `360-430px`).
- [ ] 3. Проверить, что стоковый `web/static/styles.css` не задет, а переключение `concrete-copper` <-> `stock` работает чисто и мгновенно.
- [ ] 4. Обновить версии статики (`index.html`, `sw.js`, `app.js` и тесты версий, если требуется по тестам проекта).
- [ ] 5. Добавить регрессионные тесты иерархии слоев в `tests/test_ui_theme.py`, прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`).
- [ ] 6. Очистить временные кэши, проверить `git status` и кратко отчитаться: какая именно строка/правило в CSS вызывали перекрытие `#drawer-overlay` поверх меню и обрезку шапки, и как это исправлено.

### Команды проверки
```bash
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest tests/test_ui_theme.py tests/test_web_api.py -v
python -m pytest -q tests/
git status
```