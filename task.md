# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОФОРМЛЕНИЕ ПРИВЕТСТВЕННОГО ЭКРАНА TELEGRAM-БОТА (`/start`), ОТКЛЮЧЕНИЕ СТАРЫХ КОМАНД И БЕСШОВНАЯ ВИЗУАЛЬНАЯ ИНТЕГРАЦИЯ WEBAPP В СТИЛЕ «БЕТОН И МЕДЬ»

Ты выступаешь в роли Senior Principal Full-Stack & Frontend инженера (Python / Aiogram 3 / FastAPI / Telegram Mini Apps SDK / HTML5 / CSS3 / Vanilla JavaScript / Pytest).

Платформа **Общак Бот** (`ObwakBot`) готова к многопользовательскому запуску, и сейчас требуется привести в порядок пользовательскую «витрину» - как в самом чате Telegram-бота, так и в оформлении окна WebApp (Mini App):
1. **Чистый приветственный экран бота без старых команд (`bot/handlers.py`, `main.py`):**
   - Сейчас после `/start` бот показывает устаревшее техническое меню с командами (`/status`, `/logs`, `/run`, `/pause`, `/resume`) и 5 кнопками (`Статус`, `Запустить сейчас`, `Пауза`, `Логи`, `Открыть WebApp`), к тому же закрытое `AdminOnlyFilter`.
   - Необходимо полностью отключить устаревший командно-кнопочный функционал в чате бота и оставить аккуратное, понятное **приветственное сообщение для любого пользователя** с кратким и емким описанием возможностей **Общак Бот** и **единственной кнопкой** `Открыть Общак` (вместо `Открыть WebApp`).
2. **Бесшовное и стильное оформление окна Telegram WebApp (`web/static/index.html`, `web/static/app.js`, `web/static/theme_concrete_copper.css`, `web/static/styles.css`):**
   - Сейчас при открытии Mini App в Telegram сверху (шапка `ОБЩАК БОТ`) и снизу (полоса `@obwak_bot`) отображаются стандартные **синие поля Telegram** (`#17212b`), которые резко контрастируют с темной графитово-бетонной палитрой приложения «Бетон и Медь», а справа на десктопе торчит системный светлый скроллбар.
   - Необходимо перекрасить системные панели Telegram (верхнюю шапку, фон viewport и нижнюю панель) точно в базовый цвет темы через Telegram WebApp SDK (`setHeaderColor`, `setBackgroundColor`, `setBottomBarColor`), устранить синюю вспышку при загрузке, добавить бесшовную стыковку верхнего HUD, аккуратный темный скроллбар и поддержку `safe-area` на мобильных устройствах.

**Жесткие ограничения и правила безопасности:**
- **Многопользовательский доступ к `/start`:** команда `/start` должна отвечать **любому** пользователю Telegram (не только `ADMIN_TG_ID`), корректно экранируя `first_name` через `html.escape`, при этом реальная авторизация и лимит слотов по-прежнему контролируются внутри WebApp.
- **Сохранность уведомлений:** НЕ ломать `bot/notifier.py` - отправка игровых/сервисных уведомлений в Telegram должна продолжить работать в штатном режиме.
- **Запрет Emoji в клиентском WebApp UI:** во всех файлах `web/static/index.html`, `web/static/app.js` и `web/static/js/*.js` строго запрещены символы Emoji и пустые `<button></button>` (`tests/test_ui_theme.py` обязан проходить!). В тексте самого Telegram-сообщения в `bot/handlers.py` легкое и сдержанное оформление допустимо, но без перегруза.
- **НЕ менять** `version.json` вручную, **НЕ трогать** админ-панель (`/admin`) и бизнес-логику воркеров.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`).
- Во всех файлах, комментариях, текстах сообщений/UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Переработка Telegram-бота: только приветствие и кнопка «Открыть Общак» (`bot/handlers.py`, `main.py`):**
   - Полностью убрать/отключить из роутера бота обработчики устаревших команд `/status`, `/logs`, `/run`, `/pause`, `/resume` и соответствующие inline-кнопки/callback-обработчики (`status`, `run`, `pause`, `resume`, `logs`).
   - Снять ограничение `AdminOnlyFilter` с команды `/start` (если оно стоит на роутере - перенести или убрать, чтобы любой новый пользователь мог нажать «Старт» и открыть приложение).
   - Сформировать чистое, емкое и дружелюбное HTML-приветствие по `/start` (с обращением по имени `first_name` пользователя, если доступно), из которого за 3 секунды понятно, что это за продукт:
     - что бот автоматизирует рутину в игре «Тюряга» 24/7 даже в офлайне и служит удобным WebApp-клиентом;
     - краткий структурированный список ключевых возможностей:
       - **Боссы** - очередь, пресеты, рукопашка, докуп ключей и сбор наград;
       - **Ходки и мастера** - автослив энергии (день/ночь) и умные подогревы;
       - **Делюги и события** - бизнесы, туалетка, календарь, Меняла и авто-взаимодействия;
       - **Игры и Зарубы** - Катала, Покер, Фартовый и Колесо с защитой валют;
       - **Кореша и Примерочная** - фильтры заявок, тату, шмот, хаты и лента дропов;
     - понятный призыв к действию: открыть приложение кнопкой ниже.
   - Прикрепить к приветственному сообщению **единственную inline-кнопку**:
     - текст: `Открыть Общак` (строго без старого названия `Открыть WebApp`);
     - действие: `WebAppInfo(url=webapp_url)` (если `WEBAPP_URL` не настроен - безопасный fallback без падения).
   - При старте бота (`main.py` / `setup_bot_commands` в `bot/handlers.py`):
     - через `bot.set_my_commands(...)` оставить в меню команд Telegram только `/start` (`Запустить Общак Бот`), чтобы старые `/status`, `/logs`, `/run`, `/pause`, `/resume` исчезли из подсказок Telegram;
     - через `bot.set_chat_menu_button(...)` (если задан `WEBAPP_URL`) программно выставлять нижнюю нативную кнопку меню Telegram `MenuButtonWebApp(text="Открыть Общак", web_app=WebAppInfo(url=webapp_url))` (в `try/except`, чтобы не ломать запуск при сетевой ошибке).

2. **Бесшовное и стильное оформление Telegram WebApp (`web/static/index.html`, `web/static/app.js`, `web/static/theme_concrete_copper.css`, `web/static/styles.css`):**
   - Проверить точный базовый цвет фона темы «Бетон и Медь» в `web/static/theme_concrete_copper.css` (например, `#0e0d0c` / `#121110` - взять реальный hex из `--bg-base` / `body`).
   - **Устранение синих верхнего и нижнего полей Telegram (и на Desktop, и на Mobile):**
     - Добавить в `<head>` файла `web/static/index.html` сразу после подключения `telegram-web-app.js` компактный ранний синхронный `<script>` (выполняется до рендера DOM, исключая синюю вспышку), который:
       1. вызывает `tg.ready()` и `tg.expand()`;
       2. задает `tg.setHeaderColor(BG_HEX)` (красит верхнюю полосу `ОБЩАК БОТ` из синей в точный графитово-бетонный цвет приложения);
       3. задает `tg.setBackgroundColor(BG_HEX)` (красит фон подложки и overscroll);
       4. вызывает `if (typeof tg.setBottomBarColor === 'function') tg.setBottomBarColor(BG_HEX)` (красит нижнюю полосу `@obwak_bot` из синей в точный цвет приложения);
       5. вызывает `if (typeof tg.disableVerticalSwipes === 'function') tg.disableVerticalSwipes()` (убирает случайное смахивание Mini App при прокрутке вверх);
       6. на мобильных клиентах при поддержке `tg.requestFullscreen` и наличии `safeAreaInset` НЕ ломает верстку - проанализировать безопасное поведение (рекомендуется на старте использовать `expand()` + точное совпадение цветов `Header/Background/BottomBar`, так как в Telegram Desktop верхний и нижний бар являются нативной рамкой модального окна, а перекраска в единый `#hex` полностью «растворяет» синие границы и делает окно монолитным без наезда системных кнопок на HUD!).
     - Продублировать применение цветов в `web/static/app.js` при инициализации и в подписке `tg.onEvent('themeChanged', applyTelegramChromeColors)`, чтобы при смене системной темы Telegram синий цвет не возвращался.
     - Обновить `<meta name="theme-color" content="<EXACT_BG_HEX>">` и `viewport-fit=cover` в `web/static/index.html`.
   - **Визуальная полировка стыковки и скролла («Бетон и Медь»):**
     - В `web/static/theme_concrete_copper.css` / `web/static/styles.css`:
       - сделать верхний HUD (`header` / `.top-hud`) визуально слитым с перекрашенной шапкой Telegram: единый глубокий фоновый цвет без резкой верхней рамки, тонкая нижняя медная линия-разделитель с мягким свечением (`rgba(217, 119, 54, 0.22)`), аккуратный `backdrop-filter: blur(10px)` при прокрутке;
       - добавить учет `env(safe-area-inset-top)` / `var(--tg-content-safe-area-inset-top, 0px)` и `env(safe-area-inset-bottom)` / `var(--tg-safe-area-inset-bottom, 0px)` для идеального отступа снизу и сверху;
       - стилизовать полосу прокрутки (`::-webkit-scrollbar` и `scrollbar-width: thin; scrollbar-color`) в тон темного бетона с тонким медным/графитовым ползунком (4-6px), чтобы убрать грубый светло-серый системный скроллбар справа (как на скриншоте десктопного WebApp);
       - убрать `overscroll-behavior-y: none` / `background-color` на `html, body` с точным совпадением `BG_HEX`, чтобы при потягивании страницы не просвечивал синий или белый фон.
   - Синхронно обновить версии ассетов:
     - `ASSET_VERSION = "20261202_06"` в `web/static/app.js`, `web/static/index.html`, `core/version.py`;
     - `ASSET_CACHE_NAME = "prisonbot-assets-v64"` в `web/static/sw.js`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `bot/handlers.py` - замена `/start` на чистое приветственное сообщение для всех пользователей с одной кнопкой `Открыть Общак`, удаление/отключение старых команд (`/status`, `/logs`, `/run`, `/pause`, `/resume`) и их callback-кнопок, функция настройки `set_my_commands` и `MenuButtonWebApp`.
- `main.py` - вызов настройки команд и кнопки меню бота при запуске Telegram-бота (если еще не вызывается).
- `web/static/index.html` - ранний inline-скрипт синхронизации цветов Telegram WebApp (`setHeaderColor`, `setBackgroundColor`, `setBottomBarColor`, `disableVerticalSwipes`), `<meta name="theme-color">`, `viewport-fit=cover`, бамп `?v=20261202_06`.
- `web/static/app.js` - `applyTelegramChromeColors()` при инициализации и на `themeChanged`, бамп `ASSET_VERSION = "20261202_06"`.
- `web/static/theme_concrete_copper.css` и/или `web/static/styles.css` - бесшовная стыковка верхнего HUD, `safe-area` отступы, единый фон `html/body` и кастомный тонкий темный скроллбар.
- `web/static/sw.js`, `core/version.py` - синхронное обновление `prisonbot-assets-v64` и `ASSET_VERSION = "20261202_06"`.
- `tests/test_bot_handlers.py` - обновление тестов под новый многопользовательский `/start`, единственную кнопку `Открыть Общак` и отсутствие старых команд.
- Актуализация ожиданий `ASSET_VERSION` / SW cache в `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`, `tests/test_phase2d_frontend_modules.py`, `tests/test_pre_phase2_fixes.py`, `tests/test_ui_theme.py`, `tests/test_web_endpoints.py`, `tests/test_post_launch_fixes.py`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Шаблон приветственного сообщения по `/start` (`bot/handlers.py`)
```python
def build_welcome_text(first_name: Optional[str] = None) -> str:
    safe_name = html.escape((first_name or "").strip())
    greeting = f"<b>{safe_name}, привет! Это Общак Бот</b>" if safe_name else "<b>Привет! Это Общак Бот</b>"
    return (
        f"{greeting}\n\n"
        "Автоматизация и удобный WebApp-клиент для Тюряги - работает 24/7, даже когда ты не в сети.\n\n"
        "<b>Что умеет бот:</b>\n"
        "- <b>Боссы</b> - очередь, пресеты, рукопашка, докуп ключей и сбор наград\n"
        "- <b>Ходки и мастера</b> - автослив энергии (день/ночь) и умные подогревы\n"
        "- <b>Делюги и события</b> - бизнесы, туалетка, календарь, Меняла и авто-взаимодействия\n"
        "- <b>Игры и Зарубы</b> - Катала, Покер, Фартовый и Колесо с защитой валют\n"
        "- <b>Кореша и Примерочная</b> - фильтры заявок, тату, шмот, хаты и лента дропов\n\n"
        "Нажми кнопку ниже, чтобы открыть приложение."
    )


def build_welcome_keyboard(webapp_url: str) -> Optional[InlineKeyboardMarkup]:
    url = (webapp_url or "").strip()
    if not url:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Открыть Общак", web_app=WebAppInfo(url=url))]
        ]
    )
```

### 3.2. Бесшовная синхронизация Telegram WebApp Chrome (`index.html` + `app.js`)
```javascript
(function syncTelegramChrome() {
  var bgHex = "#111010"; // Подставить точный базовый hex из theme_concrete_copper.css!
  var tg = window.Telegram && window.Telegram.WebApp;
  if (!tg) return;
  try { tg.ready(); } catch (_) {}
  try { tg.expand(); } catch (_) {}
  try { if (typeof tg.setHeaderColor === "function") tg.setHeaderColor(bgHex); } catch (_) {}
  try { if (typeof tg.setBackgroundColor === "function") tg.setBackgroundColor(bgHex); } catch (_) {}
  try { if (typeof tg.setBottomBarColor === "function") tg.setBottomBarColor(bgHex); } catch (_) {}
  try { if (typeof tg.disableVerticalSwipes === "function") tg.disableVerticalSwipes(); } catch (_) {}
})();
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Обновлено приветственное меню бота и улучшено бесшовное оформление окна мини-приложения в фирменной темной палитре.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Тесты бота (`tests/test_bot_handlers.py`):**
   - Вызов `/start` от **обычного пользователя** (не `ADMIN_TG_ID`) -> бот успешно отвечает приветственным текстом с именем пользователя и **ровно одной кнопкой** `Открыть Общак` (`web_app.url == WEBAPP_URL`).
   - В тексте приветствия отсутствуют упоминания старых команд (`/status`, `/logs`, `/run`, `/pause`, `/resume`) и фраза `Открыть WebApp`.
   - Устаревшие команды (`/status`, `/logs`, `/run`, `/pause`, `/resume`) и callback-кнопки больше не зарегистрированы на роутере бота (не выполняют никаких действий).
   - Проверка `setup_bot_ui(bot, webapp_url)`: выставляет в `set_my_commands` только `/start` и настраивает `MenuButtonWebApp(text="Открыть Общак", ...)`.
2. **Тесты WebApp и темы (`tests/test_ui_theme.py`, `tests/test_phase2d_frontend_modules.py`, `tests/test_asset_cache.py`):**
   - Проверить, что в `web/static/index.html` и `web/static/app.js` присутствуют вызовы `setHeaderColor`, `setBackgroundColor`, `setBottomBarColor`, единый `<meta name="theme-color">` и `viewport-fit=cover`.
   - Проверить, что `tests/test_ui_theme.py` (запрет Emoji, пустых кнопок и консистентность палитры) проходит без ошибок.
   - `node --check` для `web/static/app.js`, всех `web/static/js/*.js`, `web/static/sw.js` и `web/static/admin/admin.js` -> код `0`.
3. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит `bot/handlers.py`, `bot/filters.py`, `main.py` и `web/static/theme_concrete_copper.css`**:
  - Выявить точный базовый hex-цвет фона темы «Бетон и Медь» и текущую структуру роутера бота.
- [ ] **Шаг 2. Переработка Telegram-бота (`bot/handlers.py`, `main.py`)**:
  - Отключить старые команды (`/status`, `/logs`, `/run`, `/pause`, `/resume`) и старые inline-кнопки.
  - Открыть `/start` для всех пользователей с чистым приветственным экраном и единственной кнопкой `Открыть Общак`.
  - Настроить `set_my_commands` (только `/start`) и `set_chat_menu_button` (`Открыть Общак`) при запуске бота.
- [ ] **Шаг 3. Бесшовное оформление WebApp и бамп ассетов (`web/static/*`, `core/version.py`)**:
  - Внедрить синхронную перекраску `Header`, `Background` и `BottomBar` Telegram в точный цвет темы «Бетон и Медь» + `disableVerticalSwipes()` + подписку на `themeChanged`.
  - Отполировать верхний HUD, `safe-area` и темный тонкий скроллбар (строго без Emoji в клиентском HTML/JS!).
  - Синхронно обновить `ASSET_VERSION = "20261202_06"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v64` (`sw.js`).
- [ ] **Шаг 4. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Обновить `tests/test_bot_handlers.py` и тесты версий ассетов, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести: итоговый текст `/start`, список отключенных старых команд, точный hex бесшовной интеграции Telegram Chrome, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_bot_handlers.py tests/test_ui_theme.py tests/test_asset_cache.py tests/test_phase2d_frontend_modules.py tests/test_web_endpoints.py
python -m pytest -q tests/
git status --short
```