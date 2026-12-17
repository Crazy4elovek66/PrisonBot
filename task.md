# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЛОКАЛЬНЫЙ TELEGRAM WEBAPP SDK И РЕЗЕРВНОЕ ЧТЕНИЕ INITDATA

Ты выступаешь в роли Senior Full-Stack разработчика (Python / FastAPI / Vanilla JS / Telegram Mini Apps). Твоя задача - устранить зависимость Mini App «Общак Бот» от внешнего CDN `https://telegram.org/js/telegram-web-app.js` и добавить надежное резервное извлечение `initData` на клиенте, не ослабляя серверную валидацию авторизации.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Проблема:** В `web/static/index.html` (строка 15) Telegram WebApp SDK подключается с внешнего домена `https://telegram.org/js/telegram-web-app.js`. У части пользователей с VPN или ограничениями мобильных операторов (например, t2) загрузка скрипта с `telegram.org` блокируется или зависает. В результате `window.Telegram.WebApp.initData` остается пустым, запросы к API уходят без заголовка `X-Telegram-Init-Data`, сервер возвращает `401`, а клиент в `web/static/app.js` открывает модалку «Требуется авторизация / Код доступа».
- **Цель:**
  1. Разместить официальный `telegram-web-app.js` локально в статике проекта (`web/static/js/telegram-web-app.js`) и отдавать его напрямую с нашего сервера `zvezdoed.space` без блокирующих обращений к `telegram.org`.
  2. Добавить на фронтенде единый хелпер `getTelegramInitData()` с резервным чтением `tgWebAppData` из `window.location.hash` и `sessionStorage`, чтобы `initData` не терялся при особенностях Android/iOS WebView.
  3. Сохранить 100% обратную совместимость: вход по коду доступа в обычном браузере должен продолжать работать, а серверная HMAC-SHA256 проверка в `web/auth.py` не должна ослабляться.

---

## 2. КОНФИГУРАЦИЯ

- Новые переменные окружения в `.env` не требуются.
- Локальный файл SDK: `web/static/js/telegram-web-app.js` (скачать актуальную официальную версию с `https://telegram.org/js/telegram-web-app.js`).
- Подключение в `web/static/index.html` должно использовать точно такой же префикс пути и механизм версионирования/cache-busting (например, `?v=...` или шаблонный плейсхолдер), который уже применяется для остальных локальных скриптов в `web/static/index.html` (проверить перед правкой).
- Серверные настройки CSP / Nginx (если есть в репозитории) не должны блокировать загрузку локального `web/static/js/telegram-web-app.js`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Локальный хостинг `telegram-web-app.js`

1. Скачать официальный скрипт `https://telegram.org/js/telegram-web-app.js` и сохранить его в `web/static/js/telegram-web-app.js`.
   - Проверить, что файл скачался полностью (не HTML-заглушка и не пустой файл), содержит инициализацию `window.Telegram` и `WebApp`.
2. В `web/static/index.html` заменить внешнее подключение:
   ```html
   <script src="[https://telegram.org/js/telegram-web-app.js](https://telegram.org/js/telegram-web-app.js)"></script>
   ```
   на локальное подключение `web/static/js/telegram-web-app.js` (с тем же префиксом пути и параметром версии, как у соседних `<script>` тегов в `web/static/index.html`), расположив его строго до `app.js` и всех остальных модулей, использующих `window.Telegram.WebApp`.
   - Не оставлять синхронный `<script src="https://telegram.org/js/telegram-web-app.js">`, так как при блокировке домена он подвешивает загрузку всего WebView.

### 3.2. Единый хелпер `getTelegramInitData()` на фронтенде

1. В `web/static/app.js` (до `getAuthHeaders()`) реализовать и экспортировать в `window` функцию `getTelegramInitData()`:
   ```javascript
   function getTelegramInitData() {
     try {
       const direct = window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData;
       if (typeof direct === "string" && direct.trim().length > 0) {
         return direct.trim();
       }
     } catch (_) {}

     try {
       const hash = String(window.location.hash || "").replace(/^#/, "");
       if (hash) {
         const params = new URLSearchParams(hash);
         const fromHash = params.get("tgWebAppData");
         if (fromHash && fromHash.trim().length > 0) {
           return fromHash.trim();
         }
       }
     } catch (_) {}

     try {
       const raw = window.sessionStorage && window.sessionStorage.getItem("__telegram__initParams");
       if (raw) {
         const parsed = JSON.parse(raw);
         if (parsed && typeof parsed.tgWebAppData === "string" && parsed.tgWebAppData.trim().length > 0) {
           return parsed.tgWebAppData.trim();
         }
       }
     } catch (_) {}

     return "";
   }
   window.getTelegramInitData = getTelegramInitData;
   ```
2. Обновить использование `initData` в следующих файлах, чтобы везде использовался `getTelegramInitData()` (с безопасным fallback на `window.Telegram?.WebApp?.initData`, если файл грузится изолированно):
   - `web/static/app.js`:
     - в `getAuthHeaders()` заменить `const tgInitData = tg?.initData;` на `const tgInitData = getTelegramInitData();`
     - в `apiFetch()` заменить `const hasTgInit = Boolean(window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData);` на `const hasTgInit = Boolean(getTelegramInitData());`
   - `web/static/js/live_sse.js`:
     - в `buildStreamUrl()` заменить проверку `hasTgInit` на `Boolean(typeof window.getTelegramInitData === "function" ? window.getTelegramInitData() : (window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData))`
   - `web/static/js/onboarding.js`:
     - в местах чтения `window.Telegram.WebApp.initData` (строки ~22 и ~1025 - сверить актуальные номера строк) использовать `typeof window.getTelegramInitData === "function" ? window.getTelegramInitData() : (window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp.initData : "")`.

### 3.3. Ограничения и безопасность

- **Не менять** логику валидации HMAC-SHA256, проверки `auth_date` и прав доступа в `web/auth.py`.
- **Не менять** логику модалки `auth-modal` при реальном отсутствии `initData` (вход из обычного браузера по коду доступа должен работать как раньше).
- Если в проекте используется `scripts/bump_version.py` или централизованное обновление `?v=` статики, убедиться, что новая строка `<script>` в `web/static/index.html` корректно с ним совместима.

---

## 4. ТЕСТИРОВАНИЕ

Создать новый тест-файл `tests/test_telegram_webapp_sdk_local.py` (либо дополнить профильный тестовый модуль в `tests/`), покрывающий следующие проверки:

1. **Наличие и валидность локального SDK:**
   - Файл `web/static/js/telegram-web-app.js` существует, имеет размер > 10 КБ и содержит маркеры официального Telegram WebApp SDK (`Telegram`, `WebApp`, `tgWebAppData`).
2. **Подключение в `web/static/index.html`:**
   - В `web/static/index.html` отсутствует внешняя ссылка `https://telegram.org/js/telegram-web-app.js`.
   - В `web/static/index.html` присутствует локальное подключение `telegram-web-app.js`, и оно стоит в документе раньше подключения `app.js`.
3. **Наличие и использование `getTelegramInitData()`:**
   - В `web/static/app.js` объявлена `function getTelegramInitData()` и присваивание `window.getTelegramInitData = getTelegramInitData`.
   - В `web/static/app.js` (`getAuthHeaders`, `apiFetch`), `web/static/js/live_sse.js` (`buildStreamUrl`) и `web/static/js/onboarding.js` используется `getTelegramInitData`.
4. **Проверка синтаксиса JS (если доступен `node`):**
   - Проверить через `node --check` файлы `web/static/app.js`, `web/static/js/live_sse.js`, `web/static/js/onboarding.js`, `web/static/js/telegram-web-app.js`.
5. **Регрессия авторизации:**
   - Запустить существующие тесты авторизации и фронтенда/безопасности в `tests/`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Проверить в `web/static/index.html` текущую схему путей и версионирования (`?v=`) для локальных JS-файлов в `web/static/js/`.
- [ ] Скачать актуальный официальный `https://telegram.org/js/telegram-web-app.js` в `web/static/js/telegram-web-app.js` и проверить его содержимое.
- [ ] Заменить внешнее подключение `https://telegram.org/js/telegram-web-app.js` в `web/static/index.html` на локальный `telegram-web-app.js` с сохранением порядка загрузки до `app.js`.
- [ ] Добавить `getTelegramInitData()` в `web/static/app.js` и подключить ее в `getAuthHeaders()`, `apiFetch()`, `web/static/js/live_sse.js` и `web/static/js/onboarding.js`.
- [ ] Проверить JS-синтаксис измененных файлов (если в окружении установлен `node`).
- [ ] Написать тесты в `tests/test_telegram_webapp_sdk_local.py`.
- [ ] Запустить тесты и убедиться, что все проверки проходят без регрессий:

```bash
pytest tests/test_telegram_webapp_sdk_local.py -v
pytest tests/ -k "auth or security or static or web" -v
```