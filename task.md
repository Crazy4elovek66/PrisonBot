# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 2 - СЕТЕВОЙ ТРАНСПОРТ, PER-IP RATE LIMITER, ЕДИНЫЙ STATEHUB И ОПТИМИЗАЦИЯ ПАМЯТИ / ADMIN_SNAPSHOT

Ты выступаешь в роли Senior Python / AsyncIO / FastAPI Systems Architect. Твоя задача - реализовать Спринт 2 для «Общак Бот» (PrisonBot): устранить шторм HTTP `429` и дублирующие запросы к игровому API, изолировать мониторинг здоровья сервера по прокси и эндпоинтам, перевести воркеры на единый свежий срез игрока из `StateHub` с on-demand режимом для `live_t1..t3`, остановить рост памяти/Swap за счет ограничения неограниченных словарей и `cleanup_account_runtime`, а также ускорить `admin_snapshot.py` до стабильного выполнения без таймаутов `> 15` секунд.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Проблемы в продакшене, которые закрывает Спринт 2:**
  1. **Шторм HTTP `429` и лишние TLS/HTTP-сессии:** каждый аккаунт держит независимый пул/лимитер, из-за чего аккаунты на одном `proxy_url` (или direct IP) одновременно бьют в `/api/auth/login` и `/api/player/init`, ловят `429 Too Many Requests` и продолжают долбиться, не разделяя общий `Retry-After`.
  2. **Каскадные паузы от `ServerHealthMonitor`:** сбой одного прокси или одного конкретного эндпоинта может переводить в деградацию/паузу аккаунты на других здоровых прокси.
  3. **Дублирующие вызовы `/api/player/init` и фоновый поллинг впустую:** воркеры (`fartovy`, `prison`, `combo`, `boss`) и `live_t1..t3` независимо дергают игровое API, даже когда у пользователя закрыт Mini App и свежий срез уже есть в `StateHub`.
  4. **Рост RAM / Swap и таймауты `admin_snapshot.py`:** в процессе накапливаются неограниченные словари/кэши по аккаунтам (которые не очищаются при остановке/удалении рантайма), а сборка `admin_snapshot.py` делает тяжелые полные сканы/агрегации и уходит в таймаут `> 15` с, отдавая пустые секции.
- **Цель:**
  1. Внедрить общий HTTP-транспорт/координатор по `proxy_url` (ключ `"direct"` для прямого IP) с единым per-IP rate limiter и синхронной паузой по `429 Retry-After`.
  2. Изолировать `ServerHealthMonitor` по `(proxy_key, endpoint_group)`.
  3. Подключить воркеры (`fartovy`, `prison`, `combo`, `boss`) к единому свежему срезу игрока из `StateHub` и перевести `live_t1..t3` в режим on-demand (активен только при наличии открытого Mini App / активного SSE-подписчика).
  4. Ограничить размер unbounded-словарей (LRU / TTL / maxsize), реализовать `cleanup_account_runtime(account_id)` и перевести счетчики в `admin_snapshot.py` на быстрые O(1) структуры и индексированные запросы с бюджетом выполнения `< 2` с.
- **Жесткие ограничения:**
  - Не нарушать multi-tenant изоляцию: cookie, токены авторизации, `account_id`, кэши и состояния боев **строго изолированы** по `account_id` (общим на `proxy_url` является только транспортный пул/rate-limit/cooldown, но никогда не `CookieJar` и не пользовательские заголовки).
  - Не трогать `web/static/app.js` (бюджет `< 1200` строк) и каталог `storage/`.
  - Не откатывать контракты Спринта 1 (`currency_tx_lock`, сброс КД рукопашки между боями, `_cycle_lock`, изоляция 404-кулдауна и `_flight_cache`).
  - В `RELEASE_NOTES.md` строго запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Основные области аудита и изменений (уточнить точные пути в репозитории перед правкой):
  - Сетевой слой и прокси: `client/http_client.py` (или аналогичный транспортный клиент), `client/auth.py`, `client/rate_limiter.py` / `core/server_health.py` (где живет `ServerHealthMonitor`).
  - Координация состояния и воркеры: `core/state_hub.py` (или модуль `StateHub`), `workers/fartovy/`, `workers/prison/`, `workers/combo/`, `workers/boss/`, live-поллинг `live_t1..t3` (в `web/live_sync.py` / `web/routes.py` / `workers/`).
  - Память и жизненный цикл рантайма: `core/runtime_registry.py`, глобальные словари/кэши в `web/deps.py`, `workers/boss/melee.py`, `client/api/raids.py` и смежных модулях.
  - Админский слепок: `core/admin_snapshot.py` (или `web/admin_snapshot.py`).
  - Конфигурация: `core/config.py` (добавить настраиваемые дефолты с безопасными значениями без поломки существующих `.env`).
  - Тесты: `tests/test_sprint2_transport_statehub_memory.py` (новый профильный сьют).
  - Релизные заметки: `RELEASE_NOTES.md` (`<!-- bump: minor -->` или `<!-- bump: patch -->`, нейтральный пользовательский текст без запрещенных слов).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Общий HTTP-транспорт по `proxy_url`, per-IP Rate Limiter и единый `429 Retry-After`

1. **Изоляция сессии при общем транспорте:**
   - Нормализовать ключ прокси: `proxy_key = normalize_proxy_url(proxy_url) or "direct"`.
   - На каждый `proxy_key` завести единый координатор (`ProxyTransportCoordinator`):
     - общий `httpx.AsyncHTTPTransport` (connection pool с разумными `max_connections` / `max_keepalive_connections`, HTTP/2 с существующим recovery из Спринта 1), **при этом каждый `AccountRuntime` / `HttpClient` хранит собственный `CookieJar` и собственные auth-заголовки** (нулевой риск смешивания сессий между аккаунтами);
     - единый per-IP rate limiter (token bucket / sliding window + минимальный интервал между запросами на один IP) с отдельным sub-лимитом / очередью на тяжелые эндпоинты `/api/auth/login` и `/api/player/init`, чтобы аккаунты на одном IP не устраивали одновременный залп.
2. **Синхронный `429 Retry-After` на весь `proxy_key`:**
   - При получении HTTP `429` от игрового API любым аккаунтом на данном `proxy_key`:
     - извлечь `Retry-After` (секунды или HTTP-date; если заголовок отсутствует - применить экспоненциальный backoff с jitter, например `2 -> 4 -> 8 -> ...`, ограниченный верхним порогом `<= 60` с);
     - записать `cooldown_until = max(current_cooldown_until, now + wait_sec)` в координатор этого `proxy_key` (с учетом группы эндпоинтов или всего `proxy_key` при глобальном 429);
     - все остальные аккаунты на том же `proxy_key` перед отправкой следующего запроса ждут истечения `cooldown_until` (не отправляя бесполезные запросы, усиливающие бан).
   - Аккаунты на **другом** `proxy_key` не должны затрагиваться этим `429`.

### 3.2. Изоляция `ServerHealthMonitor` по прокси и группам эндпоинтов

1. Провести аудит `ServerHealthMonitor`:
   - Перевести хранение состояния здоровья и счетчиков ошибок с единого глобального уровня на ключ `(proxy_key, endpoint_group)` (где `endpoint_group` - нормализованная группа, например `auth`, `player_init`, `boss`, `prison`, `raids`, `combo`, `other`).
   - Ошибки `5xx` / timeout / connection error на `proxy_A` или в группе `raids` должны переводить в деградацию/backoff только `(proxy_A, endpoint_group)` (или `proxy_A` при сетевых ошибках транспорта), не останавливая работу аккаунтов на `proxy_B` и здоровых эндпоинтов.
   - Сохранить обратную совместимость публичного API `ServerHealthMonitor` (дефолтные аргументы `proxy_key="direct"`, `endpoint_group="default"`), чтобы не сломать существующие вызовы и тесты.

### 3.3. Единый `StateHub` для всех воркеров и on-demand `live_t1..t3`

1. **Единый свежий срез игрока в `StateHub`:**
   - В `StateHub` (per `account_id`) обеспечить хранение последнего валидного среза игрока (`player_snapshot`, `updated_at`, `source`) и метод `get_fresh_player_state(account_id, max_age_sec=..., fetcher=...)` с single-flight блокировкой (`asyncio.Lock` per `account_id`), чтобы при одновременном обращении нескольких воркеров выполнялся **ровно один** сетевой запрос `/api/player/init`, а остальные получали тот же результат.
   - При каждом успешном получении данных игрока любым модулем (SSE, API Mini App, `BossWorker`, `PrisonWorker`, `FartovyWorker`, `ComboWorker`) публиковать/обновлять срез в `StateHub`.
   - Подключить `fartovy`, `prison`, `combo` и `boss` к чтению свежего среза из `StateHub` перед тем, как делать собственный запрос `/api/player/init` (с адекватным `max_age_sec`, не нарушающим точность боевых действий и стражей безопасности).
2. **On-demand режим для `live_t1..t3`:**
   - Отслеживать количество активных UI/SSE-подписчиков на `account_id` (счетчик подключений + короткий grace-period, например `15-30` с после закрытия последней вкладки Mini App).
   - Пока у аккаунта `0` активных UI/SSE-подписчиков (Mini App закрыт), фоновые циклы `live_t1`, `live_t2`, `live_t3` **не должны** слать периодические запросы в игровое API (переходят в режим ожидания пробуждения по событию подключения подписчика `asyncio.Event`).
   - Как только пользователь открывает Mini App / подключается к SSE - `live_t1..t3` мгновенно пробуждаются и работают штатно.

### 3.4. Ограничение памяти (bounded-словари + `cleanup_account_runtime`) и O(1) `admin_snapshot.py`

1. **Ограничение unbounded-структур и очистка рантайма:**
   - Найти все глобальные `dict` / `defaultdict` / списки-буферы в `web/deps.py`, `core/runtime_registry.py`, `workers/`, `client/`, которые могут расти бесконечно по числу аккаунтов, ключей кэша или событий.
   - Перевести их на ограниченные структуры (TTL-очистка + `maxsize` с вытеснением самых старых записей / `collections.deque(maxlen=...)`).
   - Реализовать (или дополнить существующий) `cleanup_account_runtime(account_id)` в `core/runtime_registry.py`: при остановке/удалении аккаунта централизованно очищать связанные с ним записи во всех реестрах, кэшах (`_flight_cache`, `StateHub`, `_MELEE_COOLDOWN_BY_ACCOUNT`, `_DUNGEON_ENDPOINT_COOLDOWNS`, fallback-локи, подписчики SSE) и корректно закрывать его HTTP-клиент без закрытия общего `ProxyTransportCoordinator`, если им еще пользуются другие аккаунты.
2. **Ускорение `admin_snapshot.py` (без таймаутов `> 15` с):**
   - Проанализировать, какие именно запросы/секции в `admin_snapshot.py` вызывают задержку и таймауты.
   - Заменить тяжелые сканы в памяти / O(N) проходы по логам и истории на:
     - легкие in-memory O(1) счетчики (например, ring-buffer / скользящие счетчики `429`, ошибок, запросов, активных воркеров и SSE-клиентов, обновляемые на лету);
     - точечные SQL-запросы с жестким `LIMIT` / фильтрацией по индексированному `created_at` и индивидуальным `asyncio.wait_for(..., timeout=...)` на каждую секцию, чтобы медленная секция возвращала явный статус `timeout/degraded`, но не роняла и не опустошала весь слепок.
   - Целевое время генерации полного `admin_snapshot` - строго `< 2` с (и `< 0.5` с в тестовой среде).

---

## 4. ТЕСТИРОВАНИЕ

Создать профильный тест-файл `tests/test_sprint2_transport_statehub_memory.py`, покрывающий все 4 блока Спринта 2:

1. **Per-IP Rate Limiter и `429 Retry-After`:**
   - Два аккаунта на одном `proxy_url` разделяют общий координатор: `429 Retry-After` на аккаунте `1` ставит паузу и для аккаунта `2`, но **не влияет** на аккаунт `3` на другом `proxy_url`.
   - Изоляция сессий: два аккаунта на одном `proxy_url` отправляют строго свои независимые `Cookie` и auth-токены (утечка между аккаунтами невозможна).
2. **Изоляция `ServerHealthMonitor`:**
   - Серия `500`/таймаутов на `(proxy_A, "raids")` переводит в деградацию только этот ключ и не блокирует `(proxy_B, "raids")` и `(proxy_A, "boss")`.
3. **Единый `StateHub` и on-demand `live_t1..t3`:**
   - Параллельный вызов `get_fresh_player_state` от 4 воркеров (`fartovy`, `prison`, `combo`, `boss`) для одного `account_id` приводит ровно к **1** сетевому вызову `/api/player/init` (single-flight + reuse свежего среза).
   - При `0` активных UI/SSE-подписчиков циклы `live_t1..t3` не совершают фоновых запросов; при подключении подписчика мгновенно пробуждаются.
4. **Ограничение памяти, `cleanup_account_runtime` и скорость `admin_snapshot.py`:**
   - Bounded-кэши не превышают `maxsize` при записи тысяч ключей.
   - `cleanup_account_runtime(account_id)` удаляет записи аккаунта из всех структур и не затрагивает соседние аккаунты.
   - Сборка `admin_snapshot` отрабатывает быстро (все ключевые секции заполнены, при имитации медленной секции остальные секции возвращаются корректно без падения всего слепка).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Провести быстрый аудит актуальных файлов (`client/`, `core/`, `workers/`, `web/`) и зафиксировать точные пути модулей, задействованных в 4 блоках Спринта 2.
- [ ] Реализовать `ProxyTransportCoordinator` (общий транспорт по `proxy_url` со строго изолированными `CookieJar`/auth на аккаунт, per-IP rate limiter и синхронный `429 Retry-After`).
- [ ] Изолировать `ServerHealthMonitor` по `(proxy_key, endpoint_group)` с сохранением обратной совместимости API.
- [ ] Подключить `fartovy`, `prison`, `combo`, `boss` к единому свежему срезу игрока из `StateHub` (single-flight) и перевести `live_t1..t3` в on-demand режим по наличию активных UI/SSE-подписчиков.
- [ ] Ограничить unbounded-словари/кэши, реализовать `cleanup_account_runtime(account_id)` и перевести `admin_snapshot.py` на быстрые O(1) счетчики + защищенные по таймауту секции.
- [ ] Добавить профильные тесты в `tests/test_sprint2_transport_statehub_memory.py` и обновить `RELEASE_NOTES.md` (проверить отсутствие запрещенных слов тестом `test_release_notes_neutral_and_admin_zero_emoji`).
- [ ] Запустить профильные тесты, затем **полный прогон всего `tests/`** (обязательно, так как затронуты общие модули `core/`, `client/`, `workers/`, `web/`):

```bash
python -m pytest tests/test_sprint2_transport_statehub_memory.py -v
python -m pytest tests/test_sprint1_stability_and_isolation.py tests/test_admin_observability.py tests/test_admin_panel.py tests/test_phase2d_frontend_modules.py tests/test_versioning.py -v
python -m pytest -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`storage/` и `web/static/app.js` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.