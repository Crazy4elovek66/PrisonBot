# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ХОТФИКС CI СПРИНТА 3 - ИЗОЛЯЦИЯ RATE LIMITER ЗА NGINX И ПОЧИНКА XSS-ТЕСТА

Ты выступаешь в роли Senior Python Backend Engineer, Application Security Engineer и QA Automation Architect. Твоя задача - устранить две причины падения полного прогона `pytest` в GitHub Actions CI (`17 failed, 850 passed`) после Спринта 3: исправить формирование ключа бакета и межтестовую очистку нового `rate limiter` (16 падений с `429 Too Many Requests`), а также починить кроссплатформенную проверку экранирования XSS в `web/static/js/fitting_room.js` (1 падение `Missing _escFr`).

**ВАЖНЫЕ ОГРАНИЧЕНИЯ:**
- **НЕ ОТКЛЮЧАТЬ ЗАЩИТУ:** rate-limiting на `/api/v1/*` и защита DOM XSS должны остаться полностью рабочими в продакшене.
- **УЧЕТ NGINX НА ПРОДЕ:** в продакшене FastAPI работает за reverse-proxy Nginx (`127.0.0.1`). Нельзя допускать, чтобы все 32+ пользователя делили один общий бакет `127.0.0.1`.
- **ЧИСТОТА РЕПОЗИТОРИЯ:** не менять файлы в `storage/`, не ломать `RELEASE_NOTES.md`, все тесты должны стабильно проходить на высокой скорости выполнения (Linux CI).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### Проблемы из лога GitHub Actions CI
1. **16 падений с `HTTP 429` (`Слишком много запросов. Повторите через 16 сек.`):**
   - `tests/test_web_api.py` (14 тестов: `test_boss_presets_crud_and_run_api`, `test_config_auto_podogrev_send_and_routine_toggles_persistence`, `test_prisons_drain_endpoint`, `test_live_delta_and_sse_stream_with_query_token`, `test_new_dashboard_contracts_prisons_business_config_and_assets`, `test_friendship_accept_400_and_friends_audit_summary_cleanup`, `test_server_health_endpoints_and_state_maintenance_field`, `test_new_game_endpoints_and_workers_status`, `test_patch_config_boss_targets_normalizes_reorders_and_wakes_scheduler`, `test_monthly_state_and_claim_endpoints`, `test_energy_target_xor_mutex_and_master_drain`, `test_outreach_criteria_status_run_now_and_no_proprisonbot`, `test_prison_master_target_persists_and_invalidates_slice`, `test_friendship_accept_returns_friends_count_and_bumps_social_rev`).
   - `tests/test_web_endpoints.py::test_friends_audit_sort_conversion_and_raids_obshak_brigades_api`.
   - `tests/test_web_hardening.py::test_global_http_429_handler_on_fartovy_spin` (перехвачен локальным rate-limiter вместо проброса upstream `429` от игры).
   - **Корень проблемы:** на быстром Linux-раннере тесты пролетают быстрее, чем истекает 60-секундное окно rate-limiter'а, а глобальное состояние бакетов не сбрасывается между тестами. Кроме того, необходимо исключить риск разделения одного IP-бакета `127.0.0.1` между разными клиентами за Nginx в продакшене.
2. **1 падение в `tests/test_sprint3_security_telethon_and_slots.py::test_js_xss_escaping_in_fitting_wardrobe_onboarding`:**
   - Ошибка на Linux (`Node.js v20.20.2`): `AssertionError [ERR_ASSERTION]: Missing _escFr in web/static/js/fitting_room.js`.
   - **Корень проблемы:** хрупкое извлечение тела функции регулярным выражением `new RegExp("function ${fnName}\\([^)]*\\)\\s*\\{[\\s\\S]*?\\n\\}")`, зависящее от отступов, форматирования и переводов строк (`CRLF` vs `LF`), либо фактическое расхождение объявления `_escFr` в `web/static/js/fitting_room.js`.

### Ожидаемый бизнес-результат
- Зеленый CI (`0 failed`) на Linux при любой скорости выполнения тестов.
- Корректная изоляция лимитов rate-limiter по каждому реальному пользователю/IP за Nginx в продакшене без ложных `429` между соседями.

---

## 2. КОНФИГУРАЦИЯ

### Затрагиваемые файлы и модули
- **Rate limiter и middleware:** `web/auth.py`, `web/app.py`, `core/config.py`.
- **Тестовая изоляция:** `tests/conftest.py`, `tests/test_sprint3_security_telethon_and_slots.py`.
- **Фронтенд XSS-хелперы:** `web/static/js/fitting_room.js`, `web/static/js/wardrobe.js`, `web/static/js/onboarding.js`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Исправление ключа бакета и правил `rate limiter` (`web/auth.py`, `web/app.py`)
1. **Реальный клиентский IP за Nginx (исключить коллизию `127.0.0.1`):**
   - Проверить хелпер определения IP клиента в `web/auth.py` / `web/app.py`: если `request.client.host` является loopback/локальным прокси (`127.0.0.1`, `::1`), извлекать реальный IP из заголовка `X-Real-IP` или первого валидного адреса в `X-Forwarded-For` (единообразно с тем, как это уже сделано для `_AdminLoginRateLimiter`).
2. **Персонализированный ключ бакета по пользователю и контуру:**
   - Для авторизованных запросов `/api/v1/*` формировать ключ бакета с учетом идентичности пользователя, а не только IP:
     - если передан `X-Telegram-Init-Data` (или уже разрешен `principal` с `tg_id` / `account_id`) - ключом бакета должна быть пара `(bucket_group, user_identity)` (например, `tg:<tg_id>` или `acc:<account_id>`), чтобы несколько игроков за одним NAT/VPN или за Nginx не блокировали друг друга;
     - если запрос авторизован по валидному `X-Admin-Token` или админской cookie - использовать отдельный админский бакет с более высоким лимитом (или не смешивать его с обычным пользовательским лимитом), чтобы административная работа не мешала игрокам и не упиралась в низкий потолок при серии действий;
     - для неавторизованных маршрутов (онбординг/регистрация/демо) использовать реальный IP клиента + категорию маршрута (`onboarding`, `demo`, `api_write`).
3. **Явный метод сброса состояния (`reset()` / `clear()`):**
   - Добавить в класс rate-limiter'а публичный метод `clear()` (или `reset()`), очищающий все внутренние бакеты.
4. **Межтестовая изоляция в `tests/conftest.py`:**
   - Добавить `autouse=True` фикстуру (function-scoped), которая перед каждым тестом (и в `finally` после теста) очищает состояние API rate-limiter'а и `_AdminLoginRateLimiter`.
   - При этом тесты самого rate-limiter'а в `tests/test_sprint3_security_telethon_and_slots.py` должны продолжать полноценно тестировать срабатывание `429` + `Retry-After` внутри одного теста.

### 3.2. Исправление `test_js_xss_escaping_in_fitting_wardrobe_onboarding` и проверка `_escFr`
1. **Проверка фактического кода в `web/static/js/fitting_room.js`, `wardrobe.js`, `onboarding.js`:**
   - Проверить наличие, сигнатуру и реальное применение `_escFr` в `web/static/js/fitting_room.js` (а также `_escW` в `wardrobe.js` и `_obEscapeHtml` в `onboarding.js`) во всех 16 местах вставки в `innerHTML`. Если `_escFr` отсутствует, переименован или не применен - восстановить и применить.
2. **Кроссплатформенное извлечение функции в `tests/test_sprint3_security_telethon_and_slots.py`:**
   - Заменить хрупкую регулярку `new RegExp("function ${fnName}\\([^)]*\\)\\s*\\{[\\s\\S]*?\\n\\}")` на надежный парсер со сбалансированными фигурными скобками (нормализующий `\r\n` -> `\n` и корректно обрабатывающий функции с любым отступом внутри IIFE, однострочные функции и `const fn = ...`).
   - Убедиться, что тест одинаково стабильно проходит и на Windows (`CRLF`), и на Linux (`LF`).

---

## 4. ТЕСТИРОВАНИЕ

Добавить/обновить тесты в `tests/test_sprint3_security_telethon_and_slots.py`:
1. **Изоляция бакетов rate-limiter за Nginx:**
   - Два разных пользователя (разные `X-Real-IP` при `client.host == 127.0.0.1`, либо разные `tg_id`) не блокируют друг друга: исчерпание лимита пользователем A возвращает `429` для A, но запрос пользователя B проходит со статусом `200` (не `429`).
2. **Проверка `test_js_xss_escaping_in_fitting_wardrobe_onboarding`:**
   - Работает и при `LF`, и при `CRLF` (протестировать нормализацию переводов строк и отступов), подтверждая экранирование `<img src=x onerror="alert(1)"> & 'test'` во всех трех файлах.
3. **Проверка отсутствия межтестовой протечки `429`:**
   - Последовательный быстрый прогон `tests/test_web_api.py`, `tests/test_web_endpoints.py` и `tests/test_web_hardening.py` проходит с `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] Прочитать реализацию rate-limiter в `web/auth.py` и `web/app.py`, проверить определение IP за Nginx и ключи бакетов.
- [ ] Исправить формирование ключа бакета (`X-Real-IP`/`X-Forwarded-For` для loopback + разделение по пользователю и админу), добавить `clear()`/`reset()`.
- [ ] Добавить `autouse` фикстуру сброса rate-limiter'а в `tests/conftest.py`.
- [ ] Проверить `_escFr`, `_escW`, `_obEscapeHtml` в `web/static/js/fitting_room.js`, `wardrobe.js`, `onboarding.js` и переписать извлечение функций в `tests/test_sprint3_security_telethon_and_slots.py` на надежный разбор без зависимости от `CRLF`/`LF` и отступов.
- [ ] Добавить тест изоляции бакетов за Nginx в `tests/test_sprint3_security_telethon_and_slots.py`.
- [ ] Прогнать проверку синтаксиса Python/JS, все упавшие в CI файлы тестов подряд и полный прогон `pytest`, проверить `git status -s` и очистить кэши.

### Команды проверки
```bash
python -B -m compileall -q main.py bot client core telegram web workers scripts
node --check web/static/js/fitting_room.js web/static/js/wardrobe.js web/static/js/onboarding.js
python -m pytest -q tests/test_sprint3_security_telethon_and_slots.py tests/test_web_api.py tests/test_web_endpoints.py tests/test_web_hardening.py
python -m pytest -q tests/
git status -s
```