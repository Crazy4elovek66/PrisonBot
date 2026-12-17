# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СРОЧНОЕ РАССЛЕДОВАНИЕ И ИСПРАВЛЕНИЕ СБОЯ АВТОРИЗАЦИИ И ВЕЧНОЙ ЗАГРУЗКИ MINI APP У ПОЛЬЗОВАТЕЛЕЙ IOS И ANDROID

Ты выступаешь в роли Senior Full-Stack разработчика (Python / FastAPI / Vanilla JS / Telegram Mini Apps) и специалиста по отладке продакшен-инцидентов. Твоя задача - срочно найти точную корневую причину критического бага, из-за которого реальные пользователи внутри Telegram Mini App (как на Android, так и на iOS без VPN) видят вечную «Загрузка...» (`-- мс`), не могут управлять ботом и периодически получают модалку «Требуется авторизация / Код доступа...», и полностью устранить проблему на клиенте и сервере.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Критическая ситуация в продакшене:**
  1. Пользователь `HilbIi` (`@Markofffy`, TG `1729610144`, Android) после выкладки локального `telegram-web-app.js` и `telegram_init.js` почистил кэш Telegram, перезашел в Telegram, удалил бота и зашел заново - проблема **не исчезла**, он продолжает получать модалку «Требуется авторизация / Код доступа...», а `last_webapp_open_at` в БД не обновляется со вчерашнего вечера (`16.12 20:34`).
  2. Добавился второй пользователь (`.X. .X.`, **iPhone / iOS, Wi-Fi, без VPN**, приложение открыто штатно внутри Telegram - в шапке «ОБЩАК БОТ / мини-приложение»). Проблема длится уже около 5 дней:
     - На главном экране Mini App висит вечная «Загрузка...», пинг `-- мс`, все ресурсы `-` или `0`, настройки не применяются, бота невозможно отключить.
     - Периодически (в т.ч. на экране настроек) всплывает модалка «Требуется авторизация / Для входа откройте приложение внутри Telegram или введите код доступа».
  3. В логах Nginx ранее фиксировались массовые `401` (в `11:13`) и `403` (в `13:37`) на `/prison/api/v1/*` с iPhone-клиентов (`Mobile/15E148`).
- **Цель:**
  1. Провести полное расследование всей цепочки открытия и авторизации Mini App (от кнопки в Telegram-боте и роутинга FastAPI/статики до JS-инициализации, авто-перезагрузки версий и валидации `initData` в `web/auth.py`).
  2. Найти и устранить **все** реальные причины потери `initData`, отказов `401`/`403`, вечной «Загрузка...» и ошибочного показа модалки «Код доступа» пользователям внутри Telegram.
  3. Добавить безопасное (без утечки секретов) диагностическое логирование причин `401`/`403` на бэкенде, чтобы в дальнейшем любая проблема авторизации мгновенно диагностировалась по логам.
  4. Сохранить 100% безопасность (`HMAC-SHA256` проверка в `web/auth.py` не ослабляется), работу входа по коду доступа в обычном браузере и соблюсти жесткий бюджет строк `web/static/app.js` (`< 1200` строк).

---

## 2. КОНФИГУРАЦИЯ

- Затрагиваемые области для аудита и исправления:
  - Бот и точки входа Mini App: `bot/handlers.py`, `core/config.py`.
  - Бэкенд-авторизация и раздача статики/HTML: `web/app.py`, `web/auth.py`, `web/routers/accounts.py`.
  - Фронтенд инициализации, авторизации и автообновления: `web/static/index.html`, `web/static/js/telegram-web-app.js`, `web/static/js/telegram_init.js`, `web/static/app.js`, `web/static/js/profile_routine.js`, `web/static/js/onboarding.js`, `web/static/js/live_sse.js`.
- Обязательные ограничения:
  - Не менять порог `< 1200` строк для `web/static/app.js` в `tests/test_phase2d_frontend_modules.py` и `tests/test_versioning.py`.
  - Не ослаблять криптографическую валидацию подписи `initData` в `web/auth.py`.
  - Не логировать полные значения `initData`, `hash`, `access_token`, `refresh_token`, `WEB_ADMIN_TOKEN`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Обязательный чеклист расследования (проверить ВСЕ гипотезы в коде перед правкой)

1. **Потеря `#tgWebAppData=...` при автообновлении версии или редиректах:**
   - Проверить `web/static/js/profile_routine.js` (механизм с `searchParams.set("_v", ...)` и `_UI_UPDATE_RELOAD_GUARD_KEY`) и любые другие `window.location.replace` / `window.location.href` / `history.replaceState` во всем `web/static/`.
   - Проверить, сохраняется ли `window.location.hash` (`#tgWebAppData=...`) при перезагрузке страницы с параметром `_v`. Если хэш теряется или `Telegram.WebApp.initData` не восстанавливается после reload - это прямая причина потери авторизации на iOS и Android.
   - Проверить в `bot/handlers.py` и `web/app.py`, какой URL отдается в `WebAppInfo(url=...)` (есть ли завершающий слеш `/prison/` vs `/prison`, не происходит ли 301/307 редирект, сбрасывающий хэш или ломающий относительные пути `<script src="js/...">`).
2. **Загрузка и порядок инициализации скриптов (`index.html`, `telegram-web-app.js`, `telegram_init.js`, `app.js`):**
   - Проверить `web/static/index.html`: если страница открывается по `/prison` (без слеша) или `/prison/` или `/`, корректно ли резолвятся `<script src="js/telegram-web-app.js?v=...">` и `<script src="js/telegram_init.js?v=...">`?
   - Проверить в `web/static/index.html` и `web/static/app.js` раннее чтение `window.Telegram?.WebApp`: не кэшируется ли пустая переменная `tg` или пустой `initData` до инициализации?
   - Проверить совместимость `telegram_init.js`, `app.js`, `profile_routine.js` с iOS Safari WebView и старым Android WebView (нет ли синтаксических/рантайм ошибок, валящих загрузку до старта рендера, из-за чего экран зависает в «Загрузка...»).
   - Проверить, как `telegram_init.js` обрабатывает URL-кодирование `tgWebAppData` из `location.hash` и `sessionStorage["__telegram__initParams"]` (в Telegram WebApp `tgWebAppData` в хэше может быть закодирован, и `URLSearchParams.get()` декодирует один слой - проверить, совпадает ли итоговая строка с тем, что ожидает `web/auth.py`, и нет ли двойного/недостаточного декодирования!).
3. **Серверная проверка `initData` в `web/auth.py` (причины `401` и `403`):**
   - Проверить `resolve_auth_principal()`, `_verify_init_data_hmac_and_date()` и значение `max_age_sec` для `auth_date`.
   - Проверить, что происходит, когда:
     - пользователь открыл Mini App, свернул Telegram и вернулся спустя время (больше `max_age_sec`, например 1 час / 24 часа) - сервер начинает отдавать `401` на каждый запрос;
     - на телефоне пользователя время сбито вперед (проверить, не режет ли `web/auth.py` `auth_date` из будущего без допуска на рассинхрон часов);
     - в `localStorage` пользователя остался мусорный/старый `prison_admin_token` или `admin_token` - проверить приоритет в `web/auth.py`: не ломает ли невалидный `X-Admin-Token` валидный `X-Telegram-Init-Data`!
     - сервер возвращает `403` (как в логах Nginx в `13:37` на iPhone) - найти **все** места, где возвращается `403` (демо-доступ, подписка на канал, неактивный аккаунт, оферта, waitlist, rate limit и т.д.) и проверить, почему фронт при этом зависает в «Загрузка...» или показывает `auth-modal`.
4. **Все точки показа `auth-modal` и обработки `401`/`403` на фронтенде:**
   - Найти через поиск по `web/static/` **все** места, где открывается `auth-modal` (`Требуется авторизация`) или обрабатываются `401`/`403` (`app.js`, `onboarding.js`, `live_sse.js` и другие модули).
   - Выяснить, почему в `Screenshot_1` пользователь видел «Загрузка...» и `-- мс` без модалки, а в `Screenshot_3` - модалку «Код доступа».

### 3.2. Требуемые исправления (по итогам диагностики)

1. **Надежное сохранение и восстановление `initData` в `web/static/js/telegram_init.js`:**
   - При первом же исполнении `telegram_init.js` (до любых редиректов/перезагрузок) извлекать валидный `initData` из всех источников:
     1) `window.Telegram?.WebApp?.initData`
     2) `window.location.hash` (`tgWebAppData`)
     3) `window.location.search` (`tgWebAppData`, если прокинут в query)
     4) `sessionStorage["__telegram__initParams"]`
     5) собственный резервный ключ `sessionStorage["__obwak_tg_init_data"]`
   - Как только получен непустой `initData`, сохранять его в `sessionStorage["__obwak_tg_init_data"]` (в рамках текущей вкладки WebView), чтобы автоперезагрузка версии (`_v`) или навигация внутри SPA никогда не теряли `initData`.
   - Добавить хелпер `window.isTelegramMiniAppContext()`, определяющий, что приложение открыто внутри Telegram (наличие `window.Telegram?.WebApp?.platform` != `"unknown"`, `TelegramWebviewProxy`, `tgWebAppPlatform` в hash/sessionStorage или `Telegram-Android` / `Telegram` в среде), чтобы отличать пользователя Mini App от внешнего браузера.
2. **Безопасная перезагрузка версий в `web/static/js/profile_routine.js` (и других местах):**
   - Убедиться, что при перезагрузке с `_v` сохраняется `window.location.hash` (включая `#tgWebAppData=...`), а не сбрасывается.
3. **Корректный UX при `401`/`403` внутри Telegram (без тупика «Код доступа» и вечной «Загрузка...»):**
   - Если пользователь открыт внутри Telegram Mini App (`isTelegramMiniAppContext() === true`), но сервер вернул `401` (например, протух `auth_date` после долгого простоя в фоне или не прочитался `initData`), **не заводить его в тупик с полем «Код доступа»** (он не знает, что туда вводить). Вместо этого:
     - Показать понятное окно/экран внутри Telegram: «Сессия Telegram устарела или не удалось получить данные входа» с кнопкой «Обновить приложение» (вызывающей перезагрузку с сохранением/переинициализацией WebApp) и подсказкой закрыть и заново открыть Mini App через кнопку бота.
     - Поле «Код доступа» оставить доступным для входа из обычного браузера (либо скрыть под аккуратной ссылкой/кнопкой «Войти по коду доступа» для админа/веб-доступа).
   - Исключить вечное состояние «Загрузка...» / `-- мс`: если стартовые запросы (`/state`, `/live/profile` и т.д.) завершились ошибкой авторизации или сети, интерфейс обязан явно показать статус ошибки и кнопку повтора, а не зависать с прочерками.
4. **Серверные правки и диагностика в `web/auth.py` (и `web/app.py` при необходимости):**
   - Устранить все выявленные в п. 3.1 серверные баги (приоритет заголовков `X-Admin-Token` vs `X-Telegram-Init-Data`, допуск рассинхрона часов `auth_date`, корректный TTL `max_age_sec` для долгоживущих вкладок Mini App, корректный формат `401` vs `403`, редирект `/prison` -> `/prison/` без потери статики).
   - Добавить структурированное `WARNING`-логирование в `web/auth.py` при отказе авторизации (`401`/`403`): логировать `path`, `status`, `reason` (например, `missing_init_data`, `bad_hmac`, `expired_auth_date`, `future_auth_date`, `invalid_admin_token`, `account_not_found`, `account_status_blocked`), `tg_id` (если удалось распарсить), возраст `auth_date_age_sec` и `user_agent` (укороченный). **Строго запрещено логировать токены, подписи `hash` и сырой `initData`.**
5. **Обновление `RELEASE_NOTES.md`:**
   - Добавить краткое описание фикса с меткой `<!-- bump: patch -->` (если в текущей ветке еще не выпущен патч).

---

## 4. ТЕСТИРОВАНИЕ

Добавить/обновить автотесты в `tests/test_telegram_webapp_sdk_local.py` и `tests/test_web_auth.py` (или профильном тесте авторизации), проверяющие:

1. **Сохранение `initData`:**
   - Извлечение `initData` из `Telegram.WebApp.initData`, `location.hash`, `sessionStorage["__telegram__initParams"]` и восстановление из `sessionStorage["__obwak_tg_init_data"]` после перезагрузки без хэша.
   - Корректность URL-декодирования `tgWebAppData` (валидная строка после извлечения проходит `_verify_init_data_hmac_and_date` в Python).
   - Сохранение `location.hash` при `_v`-перезагрузке в `web/static/js/profile_routine.js`.
2. **Бэкенд `web/auth.py`:**
   - Валидный `X-Telegram-Init-Data` не ломается, если одновременно передан пустой или старый невалидный `X-Admin-Token` (если такой конфликт был найден).
   - Проверка `auth_date` (границы возраста и небольшой рассинхрон часов клиента вперед).
   - Логирование причины отказа `401`/`403` без утечки `hash`, `initData` и токенов.
3. **Интеграция и лимиты:**
   - Проверка синтаксиса всех измененных JS-файлов через `node --check`.
   - Строгое соблюдение `len(app.js) < 1200` строк (`test_phase2d_module_files_and_line_budget` и `test_index_and_version_no_store_cache_headers_and_stable_hash`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Провести полную диагностику всех 4 гипотез из раздела `3.1` в `bot/handlers.py`, `web/app.py`, `web/auth.py`, `web/static/index.html`, `web/static/js/telegram_init.js`, `web/static/app.js`, `web/static/js/profile_routine.js`, `web/static/js/onboarding.js`, `web/static/js/live_sse.js`.
- [ ] Четко зафиксировать в отчете найденную(ые) точную(ые) корневую(ые) причину(ы) с указанием `файл:строка`.
- [ ] Внести исправления на фронтенде (`telegram_init.js`, `profile_routine.js`, `index.html`, `app.js`, `onboarding.js`, `live_sse.js`) без превышения лимита `< 1200` строк в `web/static/app.js`.
- [ ] Внести исправления и безопасное логирование причин `401`/`403` в `web/auth.py` (и `web/app.py` / `bot/handlers.py`, если причина затрагивает их).
- [ ] Написать и прогнать регрессионные тесты (включая `node --check`, бюджет строк `app.js` и тесты авторизации):

```bash
node --check web/static/js/telegram-web-app.js web/static/js/telegram_init.js web/static/app.js web/static/js/profile_routine.js web/static/js/onboarding.js web/static/js/live_sse.js
python -m pytest tests/test_telegram_webapp_sdk_local.py tests/test_phase2d_frontend_modules.py tests/test_versioning.py -v
python -m pytest tests/ -k "auth or security or onboarding or static" -v
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`) и убедиться, что `storage/` не затронута.