# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 1Б - СЕТЕВАЯ ОПТИМИЗАЦИЯ (SINGLEFLIGHT, TOKEN BUCKET, СОБЫТИЙНЫЙ КЭШ, HTTP/2), УМНЫЙ ПРОГРЕВ ПО SSE, УСКОРЕНИЕ MIDDLEWARE И ЕДИНЫЙ ДИСПЕТЧЕР УВЕДОМЛЕНИЙ ДЛЯ ВСЕХ ВОРКЕРОВ

Ты выступаешь в роли Senior Principal Backend & Performance архитектора (Python / AsyncIO / FastAPI / HTTPX HTTP/2 / SQLAlchemy / Pytest).

Фаза 1А (безопасность, шифрование токенов, защита прокси ассетов и HTTP-заголовки) успешно внедрена и проверена. Теперь необходимо выполнить **Фазу 1Б**: снизить лишнюю сетевую нагрузку на игровой API на `75-85%`, полностью убрать всплески `429 Too Many Requests`, ускорить отклик веб-сервера и свести рассылку уведомлений всех 9 модулей к единому синхронному конвейеру `dispatch_notification()`.

**Жесткие ограничения и правила безопасности:**
- **НЕ изменять и НЕ замедлять** ни один игровой таймер воркеров (`BossWorker`, `PrisonWorker`, `RoutineWorker`, `SocialWorker`, `FriendOutreachWorker`, `PokerWorker`, `FartovyWorker`, `ZarubyWorker`, `StatusGuardWorker`) и **НЕ ухудшать** актуальность данных при открытой вкладке WebApp.
- **НЕ изменять** файлы фронтенда (`web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`, `web/static/sw.js`) и **НЕ поднимать** `ASSET_VERSION` - это чисто бэкенд-релиз, который должен пройти для открытых вкладок полностью тихо и бесшовно (проверка гибридной модели обновлений).
- **НЕ ломать** работу за reverse-proxy с префиксом `/prison` (`X-Forwarded-Prefix: /prison`) и сохранить 100% прохождение всех 419 существующих автотестов.
- **Вне скоупа текущей задачи:** расширенный мониторинг ресурсов VPS (`PrisonBot` vs `autoclip`) в админ-панели и миграция на PostgreSQL/Redis реализуются на следующих этапах.
- **Конфиденциальность `RELEASE_NOTES.md`**: строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминаний админ-панели, кук и внутренней инфраструктуры.
- **НЕ редактировать** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- Во всех строках, коде, комментариях и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Устранение дублирующихся запросов и залпов `429` (`client/http_client.py`):**
   - Внедрить **Singleflight (in-flight coalescing)** для одновременных одинаковых `GET`-запросов в `GameHttpClient`: если несколько корутин одновременно запрашивают один и тот же URL с теми же параметрами (например `/api/boss/bootstrap` или `/api/prisons/all`), в сеть уходит ровно 1 HTTP-запрос, а все ожидающие получают независимую копию ответа.
   - Внедрить мягкий **Token Bucket rate-smoother** (`rate=6.0 req/sec`, `burst=10.0`), чтобы выравнивать залпы (в продакшн-логе фиксировались пики до 23 req/sec с последующим `429`), не задерживая обычные одиночные запросы и не тормозя unit-тесты с `MockTransport`.
2. **Постоянный HTTP/2 пул для обновления токена (`client/auth_provider.py`):**
   - Устранить создание нового холодного HTTP/1.1 клиента на каждый вызов `POST /api/auth/refresh` (в логе зафиксирован `HTTP/1.1 200 OK` с лишним TCP+TLS handshake). Перевести `AuthProvider` на переиспользуемый `httpx.AsyncClient(http2=True, limits=...)` с корректным закрытием в `aclose()`.
3. **Разделение частых и редко меняющихся запросов в `get_live_boss()` и `BossWorker` (`web/routes.py`, `workers/boss_worker.py`):**
   - Сейчас каждый вызов `get_live_boss(force=True)` (каждые 20-40с) делает 7 запросов к игре (`bootstrap`, `weapons`, 3 категории `boss/list`, `prisons/all`, `clothing/inventory`), хотя 6 из 7 меняются только при конкретных игровых действиях.
   - Перевести `boss/list`, `boss/weapons`, `prisons/all` и `clothing/inventory` внутри `get_live_boss()` на **событийно-инвалидируемые подкэши** (TTL 5-10 мин + мгновенная инвалидация после удара, призыва, сбора награды, покупки ключа, ходки, покупки/экипировки в гардеробе или кольщика), оставляя `boss/bootstrap` всегда актуальным.
   - В `BossWorker` убрать лишний опрос `GET /api/boss/friend-damage` каждые 12с при неизменном HP босса в середине боя: запрашивать при изменении HP босса, при завершении боя, при ручном запросе или не чаще 1 раза в 45-60с при статичном HP.
4. **Умный прогрев интерфейса `LiveStateHub` только при открытой вкладке (`core/state_hub.py`, `core/scheduler.py`, `web/routes.py`):**
   - Пока в браузере открыта хотя бы одна активная SSE-вкладка (`state_hub.has_active_subscribers(account_id) == True`), фоновые обновления `Tier 1/2/3` работают в полном прежнем объеме без каких-либо ограничений.
   - Когда все вкладки браузера закрыты (`subscribers == 0`), периодические UI-прогревы `Tier 1/2/3` пропускают холостые HTTP-опросы к игре (все 9 игровых воркеров при этом продолжают работать по своим точным прежним таймерам 24/7!).
   - При первом подключении браузера к `/api/v1/live/stream` (переход `0 -> 1` подписчик) немедленно запускается мягкое фоновое обновление устаревших срезов, чтобы интерфейс был сразу свежим.
   - В `SocialWorker.check_incoming_friend_requests()` (интервал 30с): если `auto_friends` выключен И нет открытых SSE-подписчиков, выполнять запрос не чаще 1 раза в 10 минут (при включенном `auto_friends` ИЛИ открытой вкладке - каждые 30с как раньше).
5. **Ускорение `forwarded_prefix_middleware` и кэширование `index.html`/`app.js` (`web/app.py`):**
   - Убрать лишнее UTF-8 декодирование и 9 строковых `.replace()` на каждый JSON/HTML/JS ответ:
     - принимать `X-Forwarded-Prefix` только от доверенных прокси (`TRUSTED_PROXIES`, включая `127.0.0.1` и `testclient`);
     - на уровне `bytes` делать мгновенную проверку наличия `b"/api/v1"`, `b"/static/"`, `b"/static"` - если их нет (95% JSON-ответов), возвращать тело без единой аллокации и реплейса;
     - для тяжелых статических файлов (`/` `index.html` и `/app.js`) кэшировать готовый переписанный буфер в RAM по ключу `(prefix, req_path, mtime)`, чтобы 515 КБ `app.js` и 190 КБ `index.html` обрабатывались ровно 1 раз после деплоя.
6. **Единый синхронный диспетчер уведомлений для всех 9 воркеров + `Lock` в `StatusGuardWorker` (`bot/notifier.py`, `workers/*.py`, `main.py`, `web/app.py`):**
   - Пробросить `state_hub` во все 9 воркеров в `main.py` и `web/app.py`.
   - Перевести все оставшиеся прямые пары `DropParser.save_notification(...)` + `notifier.notify(...)` на единый `dispatch_notification(...)` в `routine_worker.py`, `prison_worker.py`, `social_worker.py`, `poker_worker.py`, `fartovy_worker.py`, `zaruby_worker.py`, `boss_worker.py` и `main.py` (события техработ `_on_maintenance_start` / `_on_maintenance_end` с параметром `force_tg=True`).
   - Добавить `self._lock = asyncio.Lock()` в `StatusGuardWorker` (`workers/status_guard_worker.py`), чтобы исключить наложение фонового тика и ручных действий `sync`/`apply`.
7. **Автоматическая очистка старой админ-cookie с `path="/"` (`web/admin_routes.py`):**
   - В `admin_login` и `admin_logout` (если вычисленный `cookie_path != "/"`) дополнительно вызывать `response.delete_cookie(key=ADMIN_SESSION_COOKIE_NAME, path="/")`, чтобы браузеры со старой пред-1А cookie автоматически мигрировали без ручной чистки DevTools и без `403 Forbidden: Admin privileges required`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `client/http_client.py` - Singleflight для `GET`-запросов + мягкий `TokenBucket` rate-smoother.
- `client/auth_provider.py` - переиспользуемый `HTTP/2` `httpx.AsyncClient` + метод `aclose()`.
- `core/state_hub.py` - методы `has_active_subscribers(account_id)`, `get_subscriber_count(account_id)`, callback при первом подписчике (`0 -> 1`).
- `core/scheduler.py` - SSE-aware gating для периодических `hub_tier1/2/3` (без изменения ручных вызовов `refresh_tier1/2/3` и `warmup_all`), аккуратное освобождение ресурсов.
- `web/routes.py` - событийно-инвалидируемые подкэши в `get_live_boss()` (`boss:list`, `boss:weapons`, `prisons:all`, `wardrobe:inventory`), привязка инвалидации ко всем мутациям, пробуждение срезов при первом SSE-подключении.
- `web/app.py` - байтовый fast-path и `(prefix, path, mtime)`-кэш в `forwarded_prefix_middleware`, кэширование `serve_index()` по `mtime`, закрытие `auth_provider.aclose()` при остановке.
- `web/admin_routes.py` - автоматическая очистка устаревшей cookie `path="/"` в `admin_login` и `admin_logout`.
- `bot/notifier.py` - поддержка `force_tg: bool = False` в `dispatch_notification()` для системных и защитных алертов (техработы, списание рублей в Катале и т.п.).
- `workers/boss_worker.py`, `workers/routine_worker.py`, `workers/prison_worker.py`, `workers/social_worker.py`, `workers/poker_worker.py`, `workers/fartovy_worker.py`, `workers/zaruby_worker.py`, `workers/status_guard_worker.py`, `main.py` - унификация уведомлений через `dispatch_notification()`, умное троттлинг-обновление `friend-damage` и `friend_requests_fast`, проброс `state_hub` во все воркеры, `asyncio.Lock` в `StatusGuardWorker`, закрытие `auth_provider.aclose()` в `main.py`.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.
- `tests/test_performance_phase1b.py` (новый) + точечное дополнение `tests/test_status_guard_worker.py`, `tests/test_admin_panel.py`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Singleflight и Token Bucket в `client/http_client.py`
1. **Внутренний `_AsyncTokenBucket`:**
   - Параметры: `rate_per_sec: float = 6.0`, `capacity: float = 10.0`.
   - Метод `async def acquire(self) -> None`: пополняет токены по `time.monotonic()`, при `tokens >= 1.0` сразу списывает 1 токен без `sleep`; при нехватке ждет `(1.0 - tokens) / rate_per_sec` (но не более `2.0` сек).
   - В `GameHttpClient.__init__(..., enable_rate_limiter: Optional[bool] = None, rate_per_sec: float = 6.0, burst_capacity: float = 10.0)`:
     - если `enable_rate_limiter is None`: включать автоматически для реального сетевого клиента (`custom_client is None`) и отключать при переданном `custom_client` (чтобы существующие мок-тесты не замедлялись, но новые тесты могли явно передать `enable_rate_limiter=True`).
   - Пропускать лимитер при `bypass_maintenance_gate=True`.
2. **In-flight Singleflight для `GET`-запросов:**
   - В `GameHttpClient.__init__`: `self._inflight_gets: Dict[str, asyncio.Future] = {}`.
   - Ключ коалесинга формируется только для `method.upper() == "GET"` и без `bypass_maintenance_gate` и без нестандартных per-request `headers` (кроме `Authorization` и `default_headers`):
     - `key = f"GET:{url}:{sorted_params}"` (если переданы `params` - детерминированно отсортировать `tuple` / `urlencode`).
   - Если `key` уже есть в `self._inflight_gets`:
     - ожидать `resp = await existing_future` и вернуть безопасный клон ответа `_clone_httpx_response(resp)` (новый `httpx.Response(status_code=resp.status_code, headers=resp.headers, content=resp.content, request=resp.request)`).
   - Если `key` нет:
     - создать `fut = loop.create_future()`, положить в `self._inflight_gets[key] = fut`;
     - выполнить фактический сетевой запрос;
     - в `try/except/finally`: выставить `fut.set_result(resp)` (или `fut.set_exception(exc)` - при этом предотвратить warning `Future exception was never retrieved` через `fut.exception()` если ожидающих не было) и **обязательно удалить `key` из `self._inflight_gets` в `finally`**!
   - Убедиться, что для `POST`/`PUT`/`PATCH`/`DELETE` Singleflight **никогда** не применяется.

### 3.2. Постоянный HTTP/2 клиент в `client/auth_provider.py`
1. В `AuthProvider.__init__`: добавить `self._http_client: Optional[httpx.AsyncClient] = None`.
2. В `_get_client()`:
   - если передан `self._custom_http` - возвращать его (без закрытия);
   - иначе лениво создавать и кэшировать `self._http_client = httpx.AsyncClient(base_url=settings.API_BASE_URL, http2=(importlib.util.find_spec("h2") is not None), headers=settings.default_headers, limits=httpx.Limits(max_keepalive_connections=4, max_connections=8, keepalive_expiry=60.0), timeout=httpx.Timeout(15.0, connect=4.0))`.
3. Не закрывать `self._http_client` после каждого вызова `_refresh_or_relogin_locked()`, а добавить `async def aclose(self) -> None` и вызывать его при завершении `main.py` и `lifespan` в `web/app.py`.

### 3.3. Событийные подкэши в `web/routes.py` и умный прогрев по SSE (`core/state_hub.py`, `core/scheduler.py`)
1. **Трекинг подписчиков в `core/state_hub.py`:**
   - Добавить `get_subscriber_count(self, account_id: int = 1) -> int` и `has_active_subscribers(self, account_id: int = 1) -> bool`.
   - Добавить опциональный callback `register_on_first_subscriber(cb)` - вызывается при переходе количества подписчиков аккаунта с `0` на `1`.
2. **SSE-aware периодические задачи в `core/scheduler.py`:**
   - Методы `refresh_tier1(force: bool = True)`, `refresh_tier2()`, `refresh_tier3()` сохранить с прежней сигнатурой и поведением (чтобы прямые вызовы, `warmup_all()` и ручной прогрев работали без сюрпризов).
   - Для периодических джоб `hub_tier1_{acc_id}`, `hub_tier2_{acc_id}`, `hub_tier3_{acc_id}` сделать обертки `refresh_tier1_periodic()`, `refresh_tier2_periodic()`, `refresh_tier3_periodic()`:
     - если `not self.state_hub.has_active_subscribers(self.account_id)`:
       - `Tier 2` и `Tier 3` пропускаются полностью (0 лишних запросов при закрытом браузере);
       - `Tier 1` пропускается полностью (боевые действия и так ведет `BossWorker` + `BattleWatcher` по своим прежним таймерам!).
     - если `has_active_subscribers(self.account_id) == True`: выполняется штатное обновление, но `refresh_tier1_periodic` вызывает `refresh_slice(..., force=True)` только для `profile`, `boss`, `state`, а `talents` с `force=False` (TTL 90с).
   - При переходе `0 -> 1` SSE-подписчик (открыли вкладку браузера): неблокирующе запускать `asyncio.create_task(controller.on_ui_client_connected())`, который обновляет только устаревшие срезы `Tier 1` (`force=False`, с защитой от повторов чаще раза в 5с).
3. **Разделение подкэшей в `get_live_boss()` (`web/routes.py`):**
   - Вынести 4 редко меняющихся подзапроса в отдельные ключи `_flight_cache` (или `_boss_subcache` с явной инвалидацией):
     - `boss_list:{account_id}` - TTL `300.0` сек (5 мин);
     - `boss_weapons:{account_id}` - TTL `300.0` сек (5 мин);
     - `prisons_all:{account_id}` - TTL `300.0` сек (5 мин);
     - `wardrobe_inv:{account_id}` - TTL `600.0` сек (10 мин).
   - `boss_api.get_bootstrap()` остается всегда свежим (под коротким `2.0` сек Singleflight-кэшем, либо без кэша при `force=True`).
   - Добавить функцию `invalidate_subcaches(account_id: int, *keys: str)` и вызывать ее при всех соответствующих мутациях:
     - `action_boss_start`, `action_boss_claim`, `action_boss_buy_key`, `boss_worker` после призыва/сбора/докупки -> сброс `boss_list`, `boss_weapons`, `wardrobe_inv` (для `claim`);
     - `action_boss_hit`, `boss_worker` после удара платным оружием -> сброс `boss_weapons`;
     - `action_prison_work`, `drain_prison_energy_endpoint`, `prison_worker` после ходок -> сброс `prisons_all`;
     - `action_wardrobe_buy`, `action_wardrobe_equip`, `action_kolsik_roll`, `action_buy_baul` -> сброс `wardrobe_inv`.
   - Также подписать `invalidate_subcaches` на `state_hub` (или вызывать внутри `notify_mutation` хука), чтобы фоновые воркеры и ручные эндпоинты сбрасывали подкэши одинаково.
4. **Троттлинг `friend-damage` в `workers/boss_worker.py` и `friend_requests_fast` в `workers/social_worker.py`:**
   - В `BossWorker`: запоминать `(last_session_id, last_hp, last_friend_dmg_mono)` - если бой активен, HP не изменилось и прошло `< 45.0` сек с прошлого опроса `/api/boss/friend-damage` -> пропускать лишний вызов `get_friend_damage()` (при изменении HP, завершении боя или сборе наград вызывать немедленно как раньше).
   - В `SocialWorker.check_incoming_friend_requests()`: если `not config.auto_friends` и `state_hub` не имеет активных SSE-подписчиков и с прошлой проверки прошло `< 600.0` сек -> возвращать `{"status": "idle_skip"}` без HTTP-запроса. При `config.auto_friends == True` или открытой вкладке WebApp проверка работает каждые 30с без изменений.

### 3.4. Быстрый `forwarded_prefix_middleware` и кэш `serve_index` (`web/app.py`)
1. В `forwarded_prefix_middleware`:
   - Проверять доверенность источника заголовка `X-Forwarded-Prefix` через `peer_ip in trusted_proxies` (использовать ту же логику `TRUSTED_PROXIES`, что в `web/auth.py` - `127.0.0.1`, `::1`, `testclient`).
   - Работать с `raw_body` напрямую в `bytes`:
     - Быстрая проверка: `if b"/api/v1" not in raw_body and b"/static/" not in raw_body and b'"/static"' not in raw_body and b"'/static'" not in raw_body and b"`/static`" not in raw_body:` -> сразу вернуть `Response` без декодирования и без замен!
   - Для статических файлов `/` (`index.html`) и `/app.js` (и `/static/app.js`): использовать in-memory кэш `_PREFIX_REWRITE_CACHE[(prefix, req_path)] = (mtime, rewritten_bytes)`, сбрасываемый автоматически при смене `mtime` файла.
2. В `serve_index()`: кэшировать результат подстановки `?v={v_tag}` по `max(mtimes)` в RAM, чтобы не перечитывать `index.html` с диска и не прогонять 3 `re.sub` на каждый запрос.

### 3.5. Единый синхронный диспетчер уведомлений и `Lock` в `StatusGuardWorker`
1. В `bot/notifier.py`:
   - В `dispatch_notification(...)` добавить параметр `force_tg: bool = False`: если `force_tg=True` и `notifier is not None` и `not already_sent_tg`, отправлять в Telegram независимо от категориального фильтра (для критических системных алертов: техработы игры, списание рублей в Катале).
2. В `main.py` и `web/app.py`:
   - Пробросить `state_hub=state_hub` в конструкторы `RoutineWorker`, `SocialWorker`, `PokerWorker`, `FartovyWorker`, `ZarubyWorker` (добавить опциональный параметр `state_hub: Optional[Any] = None` в `__init__` тех воркеров, где его еще нет, сохраняя полную обратную совместимость с тестами).
3. Перевести все оставшиеся вызовы `DropParser.save_notification` + `notifier.notify` на `dispatch_notification(...)` в:
   - `workers/routine_worker.py`
   - `workers/prison_worker.py`
   - `workers/social_worker.py`
   - `workers/poker_worker.py`
   - `workers/fartovy_worker.py`
   - `workers/zaruby_worker.py`
   - `workers/boss_worker.py` (довести оставшиеся 3 места до единообразия)
   - `main.py` (`_on_maintenance_start`, `_on_maintenance_end` с `force_tg=True`)
4. В `workers/status_guard_worker.py`:
   - Добавить `self._lock = asyncio.Lock()` и защитить им `run_cycle()` и методы ручной синхронизации/применения статуса.

### 3.6. Автоматическая очистка старой админ-cookie (`web/admin_routes.py`)
1. В `admin_login` и `admin_logout`:
   - Если `cookie_path != "/"`, дополнительно вызывать `response.delete_cookie(key=ADMIN_SESSION_COOKIE_NAME, path="/")` (и в `admin_logout` удалять оба пути: `cookie_path` и `"/"`), чтобы ни один браузер со старой cookie не попадал в `403`.

### 3.7. `RELEASE_NOTES.md` (без изменения `ASSET_VERSION`)
- Оставить `ASSET_VERSION = "20261130_05"` и `sw.js` без изменений (чистый бэкенд-релиз).
- Обновить `RELEASE_NOTES.md`:
  ```markdown
  <!-- bump: patch -->
  Оптимизирована сетевая работа бота (убраны дублирующиеся запросы и лишние всплески нагрузки, ускорено обновление сессий по HTTP/2), снижена фоновая нагрузка при закрытой вкладке и унифицирована одновременная доставка уведомлений для всех игровых модулей.
  ```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_performance_phase1b.py` и убедиться в 100% прохождении всей тестовой базы:

1. **Singleflight и Token Bucket (`GameHttpClient`):**
   - 5 параллельных `asyncio.gather(cli.get("/api/boss/bootstrap"), ...)` -> на транспорт уходит ровно **1** HTTP-запрос, все 5 вызовов получают валидный независимый ответ `200 OK`, а после завершения `len(cli._inflight_gets) == 0`.
   - 2 параллельных `POST` запроса НЕ коалесятся -> уходят оба запроса (`2` вызова транспорта).
   - При `enable_rate_limiter=True`, `rate_per_sec=20.0`, `burst_capacity=2.0`: первые 2 запроса проходят мгновенно, 3-й плавно выжидает пополнение токена без ошибки.
2. **HTTP/2 пул в `AuthProvider`:**
   - Два последовательных обращения к `auth_provider._get_client()` возвращают один и тот же экземпляр `httpx.AsyncClient` с `http2=True` (при наличии `h2`); `await auth_provider.aclose()` корректно его закрывает.
3. **Событийные подкэши в `get_live_boss()`:**
   - Два подряд вызова `get_live_boss(force=True)` вызывают `get_bootstrap()` 2 раза, а `get_all_bosses()`, `get_weapons()`, `get_all_prisons()`, `get_wardrobe_inventory()` - только **1** раз!
   - После вызова мутации (например `invalidate_subcaches` / `action_boss_claim` / `action_boss_buy_key`) следующий `get_live_boss(force=True)` снова запрашивает обновленные `boss_list`, `weapons` и `wardrobe_inv`.
4. **SSE-aware прогрев (`LiveStateHub` + `SchedulerController`):**
   - `state_hub.has_active_subscribers(1)` -> `False` до подписки, `True` после `subscribe(1)`, `False` после `unsubscribe(1, q)`.
   - `refresh_tier1_periodic()` / `refresh_tier2_periodic()` / `refresh_tier3_periodic()` при `0` подписчиках не делают сетевых вызовов; при наличии подписчика выполняют обновление.
   - При первом подписчике (`0 -> 1`) срабатывает callback пробуждения.
5. **Единый `dispatch_notification` во всех воркерах и `Lock` в `StatusGuardWorker`:**
   - Проверить вызов `dispatch_notification` (с одновременной записью в БД, SSE-пушем и Telegram) в ключевых воркерах (`routine_worker`, `prison_worker`, `social_worker`, `poker_worker`, `zaruby_worker`) и поддержку `force_tg=True` при выключенных категориальных флагах.
   - Проверить наличие и работу `asyncio.Lock` в `StatusGuardWorker`.
6. **Оптимизированный `forwarded_prefix_middleware` и очистка старой админ-cookie:**
   - `test_forwarded_prefix_proxy_rewriting` проходит без изменений; ответ JSON без `/api/v1` и `/static` проходит по fast-path; недоверенный peer IP не может подменить `X-Forwarded-Prefix`.
   - `POST /api/v1/admin/auth/login` при префиксе `/prison` отдает два заголовка `Set-Cookie`: установку новой cookie на `/prison/api/v1/admin` и очистку (`Max-Age=0`) старой cookie на `path="/"`.
7. **Полный регрессионный прогон:**
   - `node --check web/static/app.js && node --check web/static/sw.js && node --check web/static/admin/admin.js`
   - `python -m pytest -q tests/` -> `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Сетевой слой (`client/http_client.py`, `client/auth_provider.py`)**:
  - Реализовать Singleflight для `GET`-запросов (с очисткой `_inflight_gets` в `finally` и клонированием `httpx.Response`) и мягкий `_AsyncTokenBucket` (авто-включен при `custom_client is None`).
  - Перевести `AuthProvider` на переиспользуемый `HTTP/2` клиент с `aclose()` (подключить `aclose()` в `main.py` и `web/app.py`).
- [ ] **Шаг 2. Умный прогрев и событийные подкэши (`core/state_hub.py`, `core/scheduler.py`, `web/routes.py`, `workers/boss_worker.py`, `workers/social_worker.py`)**:
  - Добавить трекинг SSE-подписчиков и `on_first_subscriber` в `LiveStateHub`.
  - Ввести `refresh_tier1/2/3_periodic()` в `SchedulerController` (пропуск холостого UI-прогрева при `0` подписчиках, без изменения игровых таймеров воркеров).
  - Разделить `get_live_boss()` на свежий `bootstrap` + событийно-инвалидируемые подкэши (`boss_list`, `boss_weapons`, `prisons_all`, `wardrobe_inv`) с привязкой инвалидации ко всем мутациям.
  - Добавить троттлинг `friend-damage` при статичном HP в `BossWorker` и idle-троттлинг `check_incoming_friend_requests` при выключенном `auto_friends` и `0` подписчиках в `SocialWorker`.
- [ ] **Шаг 3. Ускорение `web/app.py` и фикс старой админ-cookie (`web/admin_routes.py`)**:
  - Оптимизировать `forwarded_prefix_middleware` (валидация `TRUSTED_PROXIES`, байтовый fast-path, RAM-кэш по `(prefix, path, mtime)`) и `serve_index()` (кэш по `mtime`).
  - Добавить удаление legacy cookie `path="/"` в `admin_login` и `admin_logout`.
- [ ] **Шаг 4. Унификация уведомлений и `Lock` в `StatusGuardWorker` (`bot/notifier.py`, `workers/*.py`, `main.py`)**:
  - Добавить `force_tg` в `dispatch_notification()`.
  - Пробросить `state_hub` во все 9 воркеров, перевести все оставшиеся уведомления (включая техработы в `main.py`) на `dispatch_notification()`.
  - Добавить `asyncio.Lock` в `StatusGuardWorker`.
- [ ] **Шаг 5. Тестирование, проверка чистоты и подготовка к `git push`**:
  - Написать `tests/test_performance_phase1b.py`, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, строго нейтральный текст), **не трогая** `ASSET_VERSION` и файлы фронтенда.
  - Прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`), очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести перечень оптимизаций по каждому из 7 пунктов, подтверждение нетронутости таймеров и фронтенда, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_performance_phase1b.py tests/test_audit_fixes.py tests/test_realtime_scheduler.py tests/test_state_hub.py tests/test_status_guard_worker.py tests/test_admin_panel.py tests/test_auth_provider.py
python -m pytest -q tests/
git status --short
```