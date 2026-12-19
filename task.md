# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ ОПТ-2 - АНТИ-429, АНТИ-403 WAF, СТАБИЛЬНОСТЬ HTTP/2, PROXYPOOL И ОПТИМИЗАЦИЯ FARTOVYWORKER

Ты выступаешь в роли Senior Python / Asyncio / Network Systems Engineer. Твоя задача - устранить корневые причины сетевых сбоев, подтвержденные аудитом и живым слепком VPS (`384` из `407` ошибок `429` на `POST /api/player/init (proxy=direct)`, всплески HTML `403 Forbidden` от WAF, `httpx.LocalProtocolError` HTTP 500, залипание `ProxyPool` в `warming 0/8` и `RuntimeWarning` при shutdown) без добавления внешней инфраструктуры и без регрессий в игровой логике.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Устранение штормов `API 429 (proxy=direct)` и временных WAF-блокировок `403 Forbidden`:**
  - Убрать двойное троттлирование: запросы, уходящие через `ProxyPool`, не должны предварительно тратить квоту и ждать кулдаун `direct`-координатора (`client/http_client.py`).
  - Согласовать имена групп эндпоинтов между `classify_endpoint_group` и `_should_use_proxy_pool`, чтобы трафик `routine` / `social` реально маршрутизировался через `ProxyPool`.
  - Увеличить пул соединений `direct`-транспорта с `30` до `max_connections=100, max_keepalive_connections=40`.
  - Устранить эффект «громового стада» (Thundering Herd) при `429`: добавить случайный джиттер, корректный цикл ожидания и скоупинг кулдауна по группам эндпоинтов (`endpoint_cooldowns[grp]`), а также убрать дублирующий `sleep` перед `continue`.
  - Добавить мягкий backoff (15-30 с с джиттером) на HTML-ответы `403 Forbidden` (WAF-блок вида `<html>`), чтобы аккаунты не долбили WAF залпом.
- **Устранение штормов ретраев и защита валюты игроков:**
  - Убрать мультипликативные ретраи (9x-12x) в `client/api/social.py`, `client/api/raids.py`, `client/api/player.py` (передавать `max_retries=0` в обертках со своим циклом и не ретраить `AuthError`, `GameMaintenanceError`, `GameClientClosedError`).
  - Отключить автоматический повтор неидемпотентных мутирующих `POST`-запросов с тратой валюты (`allow_retry_on_ambiguous=False` по умолчанию для `GameHttpClient.post()` с явным `allow_retry_on_ambiguous=True` только для безопасных read-like POST вроде `/api/player/init`).
  - Исправить повтор после `401` в `GameHttpClient`, чтобы он проходил через штатную обработку `429`/`5xx` и `ServerHealthMonitor`.
- **Стабилизация `AuthProvider` и устранение `LocalProtocolError` (HTTP 500):**
  - Запретить вызов `proxy_coordinator.reset_transport()` для общего `proxy_key == "direct"` в `AuthProvider._post_with_h2_recovery` (главная причина обрыва HTTP/2 соединений у соседних аккаунтов).
  - Устранить гонку двойного обновления токена на `401` (`failed_token` в `refresh_or_relogin`).
  - Добавить RAM-кэш JWT (`_cached_access_token`, `_cached_access_exp`) с lock-free fast-path пока `access_exp - now > 300`, чтобы не дергать PostgreSQL на каждый HTTP-запрос.
  - Исправить утечку `_PROXY_COORDINATORS` (эвикция не-`direct` координаторов с вызовом `await coord.aclose()`).
- **Нормализация `ProxyPoolManager` и чистый shutdown:**
  - Убрать залипание медленных прокси и перегрузку цикла проверки: перейти с 240 одновременных задач и `asyncio.as_completed` (с ранним `break`, вызывающим `RuntimeWarning: coroutine '_wait_for_one' was never awaited`) на фиксированный пул воркеров (`asyncio.Queue`) или `asyncio.wait`.
  - Ужесточить порог деградации прокси (`degrade_limit = max(250.0, max_lat * 1.5)` / выгон по EWMA), выбирать прокси из top-K самых быстрых вместо слепого round-robin, увеличить кэширование списков фидов (или добавить `ETag`) до `1800-3600` с.
  - Исправить порядок `shutdown()`: сначала отмена и ожидание `_checker_task`, затем сохранение состояния в БД; хранить фоновые задачи `_evict_transport` в `set` с `add_done_callback`.
- **Снятие холостой нагрузки `FartovyWorker`:**
  - Убрать безусловный двойной `POST /api/player/init(force=True)` на каждом пустом 4-минутном тике `FartovyWorker` (`workers/fartovy_worker.py`) - запрашивать баланс рублей лениво только перед реальным действием (`spin()` / `open_bonus_box()`).
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js`, `web/routers/storefront.py`, `services/billing.py`, `core/db/billing_repo.py` и `web/routers/admin_billing.py`.
  - **Не ослаблять** лимит задержки прокси (`<= 150 ms` по конфигу) и сохранение состояния `ProxyPool` между рестартами.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Файлы для предварительного анализа:
  - `client/http_client.py` (`L249-L269`, `L372-L375`, `L460-L615`)
  - `client/proxy_coordinator.py` (`L44-L235`)
  - `client/auth_provider.py` (`L90-L165`)
  - `client/api/social.py`, `client/api/raids.py`, `client/api/player.py`, `client/api/boss.py`, `client/api/menyala.py`, `client/api/fartovy.py`, `client/api/poker.py`, `client/api/katala.py`, `client/api/wheel.py`
  - `core/proxy_pool.py` (`L420-L875`)
  - `workers/fartovy_worker.py` (`L24-L40`, `L258-L280`, `L425-L440`)
- Изменяемые и создаваемые файлы:
  - `client/http_client.py`
  - `client/proxy_coordinator.py`
  - `client/auth_provider.py`
  - `client/api/social.py`, `client/api/raids.py`, `client/api/player.py` (и при необходимости явные флаги `allow_retry_on_ambiguous` у других `client/api/*.py`)
  - `core/proxy_pool.py`
  - `workers/fartovy_worker.py`
  - `tests/test_network_resilience_opt2.py` (новый комплексный набор тестов на все исправления Спринта ОПТ-2)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. `client/http_client.py` и `client/proxy_coordinator.py`

1. **Убрать двойной `acquire(direct)` перед `ProxyPool`:**
   - В `GameHttpClient._execute_request` выполнять `await self.proxy_coordinator.acquire(...)` строго в ветке `if response is None:` (когда запрос реально идет через `self._get_client()`, а не через динамический прокси из `ProxyPool`).
   - Привести имена групп в `classify_endpoint_group` и `_should_use_proxy_pool` к единому словарю, чтобы `ProxyPool` реально принимал на себя фоновые запросы (`routine`, `social`, `raids` и т.д.).
2. **Расширить пул `direct` и починить `429` / HTML `403` WAF:**
   - В `ProxyTransportCoordinator` увеличить `httpx.Limits` для `direct` до `max_connections=100, max_keepalive_connections=40`.
   - В `wait_if_cooldown`: использовать цикл `while True:` до фактического окончания `until` (с ограничением разового шага сна) и добавлять случайный джиттер `+ random.uniform(0.15, 1.5)` для разрыва синхронных волн.
   - В `record_429`: применять кулдаун к `self.endpoint_cooldowns[grp]`, а глобальный `self.cooldown_until_ts` выставлять только при явном глобальном `Retry-After` (либо коротком капе, не замораживающем несвязанные группы).
   - В `_execute_request`: убрать дублирующий `sleep(min(wait_429, 3.0))` перед `continue`, так как `acquire()` на следующей итерации уже ждет кулдаун.
   - При ответе `403 Forbidden`, тело которого начинается с HTML (`<html` / `<!doctype`, признак WAF-блока, а не JSON-ошибки игры), фиксировать короткий кулдаун (`15-30` с с джиттером) на текущем транспорте/группе, не сбрасывая авторизацию и не устраивая бесконечный цикл ретраев.
3. **Защита от повтора траты валюты и корректный повтор после `401`:**
   - В `GameHttpClient.post()` сменить значение по умолчанию на `allow_retry_on_ambiguous: bool = False`.
   - Для безопасных идемпотентных `POST` (в частности `/api/player/init` в `client/api/player.py`) при необходимости явно передавать `allow_retry_on_ambiguous=True` (проверить существующие тесты `tests/test_http_client*.py`).
   - В ветке `401` в `_execute_request`: использовать флаг `auth_retried = False`, обновлять заголовок `Authorization` и делать `continue` в основном цикле `while True`, чтобы повторный ответ проходил через штатную обработку `429` / `5xx` и `ServerHealthMonitor`.
4. **Устранить утечку `_PROXY_COORDINATORS`:**
   - При достижении `_MAX_COORDINATORS` находить первый ключ `evict_key = next((k for k in _PROXY_COORDINATORS if k != "direct"), None)`, удалять его и безопасно закрывать `coord.aclose()` (в фоновой отслеживаемой задаче или `await`, если метод асинхронный).

### 3.2. `client/auth_provider.py`

1. **RAM-кэш JWT с lock-free fast-path:**
   - Добавить поля `self._cached_access_token: Optional[str] = None` и `self._cached_access_exp: float = 0.0`.
   - В `get_valid_token()`: если `self._cached_access_token` задан и `(self._cached_access_exp - time.time()) > 300`, возвращать токен сразу без `asyncio.Lock` и без запроса в PostgreSQL.
   - Обновлять кэш в `_save_session()` и при успешном чтении из БД; сбрасывать при явной инвалидации/закрытии.
2. **Устранить гонку двойного рефреша на `401`:**
   - Добавить опциональный параметр `failed_token: Optional[str] = None` в `refresh_or_relogin(self, force: bool = False, failed_token: Optional[str] = None)`.
   - В `_refresh_or_relogin_locked`: если `failed_token` передан и актуальный `access_token` уже отличается от `failed_token` и `(access_exp - now) > 60` -> сразу вернуть свежий `access_token` без повторного `/api/auth/refresh`.
   - Передавать `failed_token=token` из `GameHttpClient._execute_request` при `401`.
3. **Запретить сброс общего `direct`-транспорта:**
   - В `_post_with_h2_recovery`: вызывать `self.proxy_coordinator.reset_transport()` только если `self.proxy_coordinator.proxy_key != "direct"`.

### 3.3. `client/api/*.py` (устранение 9x-12x штормов ретраев)

1. В `client/api/social.py` (`L766-L787`, `L967-L1002`, `L1091-L1102`), `client/api/raids.py` (`L374-L410`) и `client/api/player.py` (`L406-L431`):
   - Передавать `max_retries=0` во внутренний вызов `http_client`, если метод сам реализует цикл повторных попыток.
   - В `social.py:L997-L1001` явно пробрасывать `(AuthError, GameMaintenanceError, GameClientClosedError)` без повторных попыток.

### 3.4. `core/proxy_pool.py`

1. **Оптимизация цикла проверки и отсутствие `RuntimeWarning`:**
   - Заменить массовое создание 240 задач + ранний `break` из `asyncio.as_completed(...)` на фиксированный пул воркеров поверх `asyncio.Queue` (например, `concurrency` из конфига) с корректным завершением и отменой всех незавершенных задач.
   - Поднять интервал повторного скачивания удаленных списков фидов до `1800-3600` с (или добавить поддержку `If-None-Match` / `ETag` при наличии).
2. **Качество отбора прокси и порядок `shutdown()`:**
   - Ужесточить `degrade_limit` (например, `max(250.0, max_lat * 1.5)` в привязке к настроенному `PROXY_POOL_MAX_LATENCY_MS`) и учитывать EWMA-задержку, чтобы медленные прокси не залипали в пуле.
   - В `acquire_proxy()`: выбирать из top-K самых быстрых живых прокси (например, `min(5, len(active))` по `ewma_latency_ms`) вместо равномерного round-robin по всем.
   - В `shutdown()`: сначала отменить и дождаться `_checker_task` (`try/except asyncio.CancelledError`), затем сохранить состояние пула в БД и закрыть транспорты.
   - Все фоновые задачи `_evict_transport` хранить в `self._bg_tasks: set[asyncio.Task]` с `task.add_done_callback(self._bg_tasks.discard)`.

### 3.5. `workers/fartovy_worker.py`

1. В `_run_cycle_locked()`:
   - Не вызывать `_fetch_rubles_safe(self.player_api)` (`init_player(force=True)`) в начале пустого тика.
   - Запрашивать `rubles_before` лениво только перед первым реальным `spin()` / `open_bonus_box()` в цикле.
   - Вызывать `rubles_after` в конце цикла только если в текущем тике реально было выполнено хотя бы одно действие (`spins_done > 0 or free_spins_done > 0 or bonuses_triggered > 0`).

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_network_resilience_opt2.py` и покрыть:

1. **Изоляция `ProxyPool` от `direct` и 429/WAF:**
   - Запрос, ушедший через `ProxyPool`, **не** вызывает `direct_coordinator.acquire()`.
   - `wait_if_cooldown` применяет джиттер и дожидается окончания кулдауна без синхронного пробуждения.
   - HTML-ответ `403 Forbidden` ставит мягкий backoff без сброса токена.
   - `GameHttpClient.post()` по умолчанию имеет `allow_retry_on_ambiguous=False` и не повторяет мутирующий запрос после `ReadTimeout`.
   - Повтор после `401` проходит через обработку `429`/`5xx` (не возвращает `429` в обход backoff).
2. **`AuthProvider` и `_PROXY_COORDINATORS`:**
   - Lock-free RAM-кэш `get_valid_token()` при валидном токене (`exp - now > 300`) делает `0` запросов к БД на повторных вызовах.
   - 5 параллельных `refresh_or_relogin(force=True, failed_token="old_jwt")` выполняют ровно `1` HTTP-запрос `/api/auth/refresh`.
   - `_post_with_h2_recovery` при `LocalProtocolError` **не** вызывает `reset_transport()` для `proxy_key == "direct"`.
   - При переполнении `_PROXY_COORDINATORS` вытесняется не-`direct` координатор, `"direct"` остается на месте, у вытесненного вызывается закрытие.
3. **Устранение 9x-12x ретраев и `FartovyWorker`:**
   - Обертки в `social.py` / `raids.py` передают `max_retries=0` и пробрасывают `AuthError` без повторов.
   - Пустой тик `FartovyWorker` (нет спинов и бонусов) делает `0` вызовов `init_player(force=True)`.
4. **`ProxyPoolManager`:**
   - `shutdown()` сначала останавливает `_checker_task`, затем сохраняет состояние в БД и не порождает `RuntimeWarning: coroutine was never awaited`.
   - `acquire_proxy()` отдает предпочтение быстрым прокси (top-K по EWMA), а медленные вытесняются по порогу деградации.
5. **Регрессии и полный прогон:**
   - Все существующие тесты `tests/test_http_client*.py`, `tests/test_proxy*.py`, `tests/test_auth*.py`, `tests/test_fartovy*.py`, `tests/test_versioning.py`, `tests/test_phase2d_frontend_modules.py` зеленые.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `client/http_client.py`, `client/proxy_coordinator.py`, `client/auth_provider.py`, `client/api/social.py`, `client/api/raids.py`, `client/api/player.py`, `core/proxy_pool.py` и `workers/fartovy_worker.py`.
- [ ] Исправить `client/http_client.py` и `client/proxy_coordinator.py` (перенос `acquire(direct)` в ветку `if response is None:`, пул `100/40`, джиттер и групповой скоуп `429`, HTML `403` WAF backoff, `allow_retry_on_ambiguous=False` для `post()`, `continue` после `401`, эвикция `_PROXY_COORDINATORS`).
- [ ] Исправить `client/auth_provider.py` (RAM-кэш JWT, `failed_token` в `refresh_or_relogin`, запрет `reset_transport()` для `direct`).
- [ ] Убрать мультипликативные ретраи в `client/api/social.py`, `client/api/raids.py`, `client/api/player.py` и пробросить критические исключения.
- [ ] Оптимизировать `core/proxy_pool.py` (фиксированный воркер-пул вместо 240 задач и `as_completed`, top-K выбор, строгий `degrade_limit` / EWMA, кэш фидов, корректный порядок `shutdown()` и трекинг `_evict_transport`).
- [ ] Перевести `_fetch_rubles_safe` в `workers/fartovy_worker.py` в ленивый режим (ноль `init_player(force=True)` на пустом тике).
- [ ] Написать `tests/test_network_resilience_opt2.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
python -m pytest tests/test_network_resilience_opt2.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js`, `web/routers/storefront.py`, `services/billing.py`, `core/db/billing_repo.py` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.