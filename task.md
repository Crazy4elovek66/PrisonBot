# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ВЫНОС GETTELEGRAMINITDATA В ОТДЕЛЬНЫЙ МОДУЛЬ ДЛЯ СОБЛЮДЕНИЯ ЛИМИТА СТРОК APP.JS

Ты выступаешь в роли Senior Full-Stack разработчика (Python / FastAPI / Vanilla JS). Твоя задача - исправить падение CI-тестов по бюджету строк в `web/static/app.js` (1230 строк при лимите `< 1200`), вынеся хелпер `getTelegramInitData()` в отдельный модуль `web/static/js/telegram_init.js` без ослабления лимитов в тестах и без изменения логики авторизации.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Проблема:** После добавления `getTelegramInitData()` в `web/static/app.js` размер файла вырос до 1230 строк. В CI упали 2 теста из 878, контролирующие бюджет строк:
  - `tests/test_phase2d_frontend_modules.py::test_phase2d_module_files_and_line_budget` (`assert app_lines < 1200`)
  - `tests/test_versioning.py::test_index_and_version_no_store_cache_headers_and_stable_hash` (`assert len(app_js_lines) < 1200`)
- **Цель:**
  1. Вынести `getTelegramInitData()` из `web/static/app.js` в отдельный модуль `web/static/js/telegram_init.js`.
  2. Вернуть количество строк в `web/static/app.js` строго ниже `1200` (без изменения порогов в существующих тестах и без минификации кода в одну строку).
  3. Сохранить полную работоспособность локального `telegram-web-app.js` и резервного чтения `initData` во всех модулях (`app.js`, `live_sse.js`, `onboarding.js`).

---

## 2. КОНФИГУРАЦИЯ

- Новые переменные окружения не требуются.
- Новый JS-модуль: `web/static/js/telegram_init.js`.
- Подключение в `web/static/index.html` с тем же префиксом пути и параметром версионирования (`?v=...`), что и у `js/telegram-web-app.js` и других локальных модулей (проверить совместимость с `core/version.py` и `scripts/bump_version.py`, если они сканируют `web/static/js/`).
- Пороги `< 1200` в `tests/test_phase2d_frontend_modules.py` и `tests/test_versioning.py` **не менять**.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Создание модуля `web/static/js/telegram_init.js`

1. Создать файл `web/static/js/telegram_init.js` и перенести в него функцию `getTelegramInitData()` из `web/static/app.js` с экспортом в `window`:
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

### 3.2. Подключение в `web/static/index.html`

1. В `web/static/index.html` подключить `js/telegram_init.js` сразу после `js/telegram-web-app.js` и строго до `app.js`, `live_sse.js` и `onboarding.js`:
   ```html
   <script src="js/telegram-web-app.js?v=20261207_03"></script>
   <script src="js/telegram_init.js?v=20261207_03"></script>
   ```
   (использовать актуальное значение `?v=...`, которое сейчас стоит у `js/telegram-web-app.js` в `web/static/index.html`).

### 3.3. Очистка `web/static/app.js`

1. Удалить определение `function getTelegramInitData()` и строку `window.getTelegramInitData = getTelegramInitData;` из `web/static/app.js`.
2. В `getAuthHeaders()` и `apiFetch()` в `web/static/app.js` оставить вызов через безопасный fallback на `window.getTelegramInitData`:
   ```javascript
   const tgInitData = typeof window.getTelegramInitData === "function" ? window.getTelegramInitData() : (tg?.initData || "");
   ```
   и в `apiFetch()`:
   ```javascript
   const hasTgInit = Boolean(typeof window.getTelegramInitData === "function" ? window.getTelegramInitData() : (window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData));
   ```
3. Проверить, что общее число строк `web/static/app.js` стало строго меньше `1200`.
4. Проверить `web/static/js/live_sse.js` и `web/static/js/onboarding.js` - они уже вызывают `window.getTelegramInitData()`, дополнительных правок там не требуется (убедиться, что ничего не сломалось).

---

## 4. ТЕСТИРОВАНИЕ

1. Обновить `tests/test_telegram_webapp_sdk_local.py`:
   - Проверять существование `web/static/js/telegram_init.js`, объявление `function getTelegramInitData()` и экспорт `window.getTelegramInitData = getTelegramInitData` в `telegram_init.js`.
   - Проверять в `web/static/index.html` порядок загрузки скриптов: `telegram-web-app.js` -> `telegram_init.js` -> `app.js`.
   - Runtime-тест fallback-цепочки `getTelegramInitData()` в `node` запускать против `web/static/js/telegram_init.js`.
   - Проверять синтаксис `web/static/js/telegram_init.js` и `web/static/app.js` через `node --check`.
2. Убедиться, что оба ранее упавших CI-теста проходят без изменения их исходного кода:
   - `tests/test_phase2d_frontend_modules.py::test_phase2d_module_files_and_line_budget`
   - `tests/test_versioning.py::test_index_and_version_no_store_cache_headers_and_stable_hash`

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Создать `web/static/js/telegram_init.js` с функцией `getTelegramInitData()` и экспортом `window.getTelegramInitData`.
- [ ] Подключить `js/telegram_init.js` в `web/static/index.html` сразу после `js/telegram-web-app.js` и до `app.js`.
- [ ] Удалить определение `getTelegramInitData()` из `web/static/app.js` и убедиться, что файл содержит `< 1200` строк.
- [ ] Обновить `tests/test_telegram_webapp_sdk_local.py` под новый модуль `web/static/js/telegram_init.js`.
- [ ] Проверить синтаксис `node --check` для `web/static/js/telegram_init.js`, `web/static/app.js`, `web/static/js/live_sse.js`, `web/static/js/onboarding.js`.
- [ ] Запустить тесты и убедиться, что все проверки проходят:

```bash
python -m pytest tests/test_telegram_webapp_sdk_local.py tests/test_phase2d_frontend_modules.py tests/test_versioning.py -v
```