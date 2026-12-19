# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 5.1.1 - ПЕРЕНОС ЭНДПОИНТОВ БИЛЛИНГА АДМИНКИ НА РАБОЧИЙ ПРЕФИКС API

Ты выступаешь в роли Senior Full-Stack (Python / FastAPI / Vanilla JS) Engineer. Твоя задача - исправить конфликт маршрутизации на продакшен-VPS, где Nginx перехватывает путь `/api/admin/*` сторонним сервисом (`AutoClip Studio Restricted`, возвращая `401 Basic Auth`): перенести все эндпоинты управления подписками в `web/routers/admin_billing.py` и запросы в `web/static/admin/admin_billing.js` на тот же рабочий API-префикс, который используют остальные вкладки админ-панели, а также обновить cache-busting версию скрипта.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Устранение конфликта `/api/admin/*` на продакшене:**
  - На VPS запросы к `/api/admin/billing/*` перехватываются Nginx-локацией другого проекта (`401 Authorization Required`), из-за чего вкладка «Подписки» не получает данные (таблицы пустые) и каждые 5-10 секунд при автообновлении сбрасывает сессию и заново запрашивает `admin token`.
  - Все 6 эндпоинтов биллинга в админке должны использовать **строго тот же базовый API-префикс**, по которому уже успешно работают остальные вкладки админки (установить по факту из `web/routers/admin_routes.py` и `web/static/admin/admin.js`, например `/admin/api/...` или `/api/v1/admin/...`).
  - Полностью исключить использование префикса `/api/admin/billing` в роутере, JS-модуле и тестах.
- **Корректная работа авторизации и автообновления:**
  - Проверить, что `web/static/admin/admin_billing.js` отправляет запросы строго через ту же механику авторизации (заголовки/cookies/helper `adminFetch`), что и остальные вкладки в `web/static/admin/admin.js`, без ложных сбросов токена.
  - Обновить query-параметр версии (`?v=...`) у подключения `admin_billing.js` в `web/static/admin/index.html`, чтобы браузер гарантированно загрузил исправленный скрипт без старого кэша.
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js` (`1199 < 1200` строк), `web/routers/storefront.py`, `core/`, `services/`, `storage/` и `workers/`.
  - **Ноль эмодзи** во всех файлах `web/static/admin/`.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Файлы для предварительного анализа:
  - `web/routers/admin_routes.py` (выяснить канонический префикс всех рабочих маршрутов админки)
  - `web/static/admin/admin.js` (выяснить точные URL-пути и способ вызова `adminFetch`)
  - `web/app.py` (проверить `_apply_security_headers` и `is_admin_path`)
- Изменяемые файлы:
  - `web/routers/admin_billing.py` (замена `prefix="/api/admin/billing"` на `<CANONICAL_ADMIN_PREFIX>/billing`)
  - `web/static/admin/admin_billing.js` (замена всех `/api/admin/billing/...` на `<CANONICAL_ADMIN_PREFIX>/billing/...`)
  - `web/static/admin/index.html` (обновление cache-busting версии `?v=...` для `admin_billing.js`)
  - `web/app.py` (при необходимости очистить лишний `/api/admin` в `is_admin_path`, убедившись, что канонический префикс админки покрыт строгими security-заголовками)
  - `tests/test_billing_admin.py` (перевод тестовых запросов на новый префикс + регрессионная проверка отсутствия `/api/admin/billing`)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

1. **Определение канонического префикса:**
   - Открыть `web/routers/admin_routes.py` и `web/static/admin/admin.js`, найти точный префикс действующих эндпоинтов админки (например, `/admin/api` или `/api/v1/admin`).
   - Обозначим его как `<PREFIX>`.
2. **Обновление бэкенд-роутера (`web/routers/admin_billing.py`):**
   - Заменить префикс роутера на `<PREFIX>/billing`, сохранив все 6 маршрутов без изменения их контракта, схем Pydantic и логики:
     - `GET <PREFIX>/billing/overview`
     - `GET <PREFIX>/billing/subscriptions`
     - `GET <PREFIX>/billing/payments`
     - `POST <PREFIX>/billing/subscriptions/grant`
     - `POST <PREFIX>/billing/subscriptions/set-expiry`
     - `POST <PREFIX>/billing/subscriptions/revoke`
3. **Обновление фронтенда (`web/static/admin/admin_billing.js` и `web/static/admin/index.html`):**
   - В `web/static/admin/admin_billing.js` заменить все пути `/api/admin/billing/...` на `<PREFIX>/billing/...`.
   - Убедиться, что запросы на вкладке «Подписки» не дергаются до успешной авторизации в админке и используют общий helper из `admin.js`.
   - В `web/static/admin/index.html` обновить версионный суффикс у `<script src="...admin_billing.js?v=...">` (например, увеличить номер ревизии `..._02`).
4. **Проверка заголовков безопасности (`web/app.py`):**
   - Проверить, что `_apply_security_headers` корректно применяет строгие админ-заголовки к `<PREFIX>/billing/*`.

---

## 4. ТЕСТИРОВАНИЕ

1. **Синтаксис JS:**
   - `node --check web/static/app.js web/static/admin/*.js web/static/js/*.js` -> `exit code 0`.
2. **Обновление `tests/test_billing_admin.py`:**
   - Перевести все вызовы в тестах на `<PREFIX>/billing/*`.
   - Добавить явную проверку (static assertion), что в `web/routers/admin_billing.py` и `web/static/admin/admin_billing.js` **отсутствует** подстрока `"/api/admin/billing"`, а префикс совпадает с префиксом `web/routers/admin_routes.py`.
3. **Регрессии:**
   - Профильные тесты `tests/test_billing_admin.py`, `tests/test_billing.py`, `tests/test_admin_panel.py`, `tests/test_admin_observability.py`, `tests/test_versioning.py` (включая `test_release_notes_neutral_and_admin_zero_emoji`) и `tests/test_phase2d_frontend_modules.py` зеленые.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Сверить канонический префикс админ-API в `web/routers/admin_routes.py` и `web/static/admin/admin.js`.
- [ ] Перенести роутер `web/routers/admin_billing.py` на `<PREFIX>/billing` и обновить все запросы в `web/static/admin/admin_billing.js`.
- [ ] Обновить `?v=...` у `admin_billing.js` в `web/static/admin/index.html` и проверить `is_admin_path` в `web/app.py`.
- [ ] Обновить `tests/test_billing_admin.py` (новые URL + регрессионный тест против `/api/admin/billing`) и `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
node --check web/static/app.js web/static/admin/*.js web/static/js/*.js
python -m pytest tests/test_billing_admin.py tests/test_billing.py tests/test_admin_panel.py tests/test_admin_observability.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js`, `web/routers/storefront.py`, `core/`, `services/`, `storage/`, `workers/` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.