# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 2.2 - МОДУЛЬ PROXYPOOL (ГИБРИДНЫЙ ПУЛ ПРОКСИ) И БЛОК УПРАВЛЕНИЯ В АДМИН-ПАНЕЛИ

Ты выступаешь в роли Senior Python / AsyncIO / FastAPI Systems Architect & Full-Stack Engineer. Твоя задача - спроектировать и реализовать на продакшен-уровне модуль `ProxyPool` для разгрузки прямого IP сервера от фоновых запросов к игровому API, интегрировать его в существующий `ProxyTransportCoordinator` и `HttpClient`, а также добавить в админ-панель отдельный блок управления `ProxyPool` с двумя зависимыми тумблерами и полностью обратимым жизненным циклом (вкл -> выкл -> повторное вкл без перезапуска сервиса и с нулевой фоновой нагрузкой в выключенном состоянии).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Контекст текущей архитектуры (по результатам аудита репозитория):**
  - В проекте уже реализован `client/proxy_coordinator.py` (`ProxyTransportCoordinator`) с общим `httpx.AsyncHTTPTransport` по `proxy_key`, per-group `consecutive_429_by_group` и строгой изоляцией `CookieJar` и auth-заголовков на каждый аккаунт.
  - В `requirements.txt` установлен `httpx[http2]==0.28.1` без `socksio`, поэтому транспорт из коробки поддерживает `http://` прокси с HTTPS `CONNECT`-туннелированием и полной проверкой TLS-сертификата (`verify=True`).
  - Глобальные переключатели и настройки хранятся в БД через `core/feature_flags.py` / `core/db/config_repo.py`.
  - В проекте действует строгий автотест `tests/test_admin_observability.py::test_release_notes_neutral_and_admin_zero_emoji` (запрещены эмодзи в UI админки и запрещенные слова в `RELEASE_NOTES.md`).
- **Бизнес-требования:**
  1. **Нейминг:** модуль, классы, API и блок в админ-панели называются строго `ProxyPool` (без упоминания «FreeProxyPool» в названиях классов, эндпоинтов и интерфейса).
  2. **Два зависимых тумблера в админ-панели:**
     - **Тумблер 1 (`checker_enabled`) - Парсинг и проверка прокси:** отвечает за загрузку списков, проверку живости/пинга и поддержание «теплого» пула. Может быть включен самостоятельно (при выключенном редиректе), чтобы предварительно прогреть пул и проверить его качество без влияния на боевой трафик.
     - **Тумблер 2 (`redirect_enabled`) - Редирект фонового трафика:** включает маршрутизацию фоновых запросов через `ProxyPool`. **Жесткий инвариант (на бэкенде и в UI):** включить `redirect_enabled` при выключенном `checker_enabled` невозможно; при выключении `checker_enabled` тумблер `redirect_enabled` автоматически выключается.
  3. **Чистый обратимый жизненный цикл (Start / Stop / Restart):**
     - При выключении `checker_enabled` фоновая задача проверки корректно останавливается, все динамические транспорты пула закрываются, и модуль переходит в полностью пассивное состояние (**0 фоновых задач, 0 таймеров, 0 сетевых запросов, 0 нагрузки на CPU/RAM**).
     - При повторном включении `checker_enabled` (сколько угодно раз подряд, без рестарта `prisonbot.service`) модуль штатно запускает новую фоновую задачу, пересоздает события остановки и начинает прогрев пула с чистого листа.
     - Состояние обоих тумблеров сохраняется в БД (по умолчанию оба `False`), чтобы переживать штатный деплой/рестарт сервиса.
  4. **Сохранение «живого» отклика UI и безопасности сессий:**
     - Интерактивные действия пользователя (открытый Mini App / активный SSE, ручные удары по боссам, покупки, игры, auth/refresh) **всегда** идут через `direct` (или статический `account.proxy_url`), чтобы не было задержек.
     - Через `ProxyPool` при включенном `redirect_enabled` идут только фоновые запросы (фоновый `/api/player/init` при `0` активных UI-подписчиков, `raids` discovery/enrichment, фоновые циклы рутины/социалки).
     - Любой сбой прокси из пула (таймаут, разрыв, `407`/`429`/`5xx`) мгновенно отправляет этот прокси в карантин и выполняет прозрачный `fail-open` повтор через `direct` без потери действия.
     - Строгий `verify=True` для TLS на всех проверках и запросах через прокси.
- **Жесткие ограничения:**
  - Не добавлять новые тяжелые зависимости в `requirements.txt` (работать через штатный `httpx` + `http://` CONNECT-туннели для HTTPS).
  - Не трогать `web/static/app.js` (бюджет `< 1200` строк) и каталог `storage/`.
  - **Ноль эмодзи** в новых элементах админ-панели (HTML/JS/CSS) и в отдаваемых админских текстах.
  - В `RELEASE_NOTES.md` строго запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Новые файлы:
  - `core/proxy_pool.py` (`ProxyPoolManager`, `ProxyEntry`, глобальный синглтон `proxy_pool_manager`)
  - `tests/test_sprint2_2_proxy_pool.py` (полный набор юнит- и API-тестов)
- Изменяемые файлы (уточнить точные пути админских роутеров и шаблонов в `web/` перед правкой):
  - `core/config.py` (параметры `PROXY_POOL_SOURCES`, `PROXY_POOL_COUNTRIES`, `PROXY_POOL_TARGET_SIZE`, `PROXY_POOL_MAX_LATENCY_MS`, `PROXY_POOL_CHECK_INTERVAL_SEC`, `PROXY_POOL_CHECK_CONCURRENCY`, `PROXY_POOL_CANDIDATE_SAMPLE`, `PROXY_POOL_QUARANTINE_SEC`)
  - `core/feature_flags.py` / `core/db/config_repo.py` (персистентное хранение `proxy_pool_checker_enabled` и `proxy_pool_redirect_enabled`, дефолт `False`)
  - `client/proxy_coordinator.py` (метод `evict_proxy(proxy_url)` для чистого закрытия и удаления динамических транспортов пула без затрагивания `direct` и статических прокси аккаунтов)
  - `client/http_client.py` (гибридная маршрутизация фоновых запросов через `proxy_pool_manager` + мгновенный `fail-open` fallback в `direct`)
  - `main.py` (инициализация состояния из БД при старте + graceful `await proxy_pool_manager.stop_checker()` при остановке)
  - `core/admin_snapshot.py` (компактная строка статуса `ProxyPool` в диагностическом слепке)
  - Админский роутер и фронтенд админ-панели в `web/` (эндпоинты `/api/admin/proxy-pool/*` и UI-карточка `ProxyPool` без эмодзи)
  - `RELEASE_NOTES.md` (`<!-- bump: minor -->` или `<!-- bump: patch -->`, нейтральный пользовательский текст без запрещенных слов)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Модуль `core/proxy_pool.py` (`ProxyPoolManager`)

1. **Источники и легковесный парсинг:**
   - По умолчанию тянуть компактные страновые `data.txt` из `proxifly/free-proxy-list` по странам из `PROXY_POOL_COUNTRIES` (дефолт `("DE", "NL", "FI")`):
     - основной URL: `https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/countries/{cc}/data.txt`
     - резервный URL: `https://cdn.jsdelivr.net/gh/proxifly/free-proxy-list@main/proxies/countries/{cc}/data.txt`
   - Также поддерживать опциональный список статических/кастомных URL через `PROXY_POOL_SOURCES` (чтобы в будущем можно было подключить любые платные/приватные прокси-списки без смены архитектуры).
   - Фильтровать строки строго по схеме `http://host:port` (валидный IPv4/host и порт `1..65535`), игнорируя `socks4://`/`socks5://` (т.к. `socksio` не установлен) и мусорные строки.
2. **Экономный чекер с ранней остановкой (Low CPU/RAM):**
   - Из собранного списка исключать адреса, находящиеся в карантине (`_quarantine: Dict[str, float]` с TTL `PROXY_POOL_QUARANTINE_SEC=1800` и ограниченным размером `maxsize=1000`).
   - Брать случайную выборку не более `PROXY_POOL_CANDIDATE_SAMPLE=40` кандидатов за цикл (а не проверять тысячи IP).
   - Проверять кандидатов асинхронно с `asyncio.Semaphore(PROXY_POOL_CHECK_CONCURRENCY=8)` через `httpx.AsyncClient(proxy=candidate_url, verify=True, timeout=httpx.Timeout(1.5))` легким HTTPS `HEAD`/`GET` запросом к игровому хосту (или настраиваемому `probe_url`), измеряя latency.
   - Принимать прокси только если TLS-рукопожатие прошло успешно (`verify=True`), ответ получен (не `407`/`502`/`503`/`504`) и `latency_ms <= PROXY_POOL_MAX_LATENCY_MS` (дефолт `800` мс).
   - **Early stop:** как только в активном пуле набрано `PROXY_POOL_TARGET_SIZE` (дефолт `8`) живых быстрых прокси - прерывать проверку оставшихся кандидатов текущего цикла.
   - Если пул уже полон, в очередном цикле сначала быстро перепроверять текущие живые прокси и добирать только выбывшие слоты.
3. **Строгий обратимый жизненный цикл (`_lifecycle_lock = asyncio.Lock()`):**
   - Внутри `ProxyPoolManager`:
     - `checker_enabled: bool = False`
     - `redirect_enabled: bool = False`
     - `_stop_event: Optional[asyncio.Event] = None`
     - `_checker_task: Optional[asyncio.Task] = None`
   - `async def configure(self, *, checker_enabled: bool, redirect_enabled: bool) -> dict`:
     - Если `redirect_enabled and not checker_enabled`: выбросить `ValueError("Нельзя включить редирект при выключенной проверке прокси")` (API отдает `HTTP 400`).
     - Под `async with self._lifecycle_lock`:
       - Если `checker_enabled` переходит `False -> True`:
         - установить `self.checker_enabled = True`, `self.redirect_enabled = bool(redirect_enabled)`;
         - создать новый `self._stop_event = asyncio.Event()` и запустить `self._checker_task = asyncio.create_task(self._checker_loop(), name="proxy_pool_checker")`.
       - Если `checker_enabled` остается `True` и меняется только `redirect_enabled`:
         - атомарно обновить `self.redirect_enabled = bool(redirect_enabled)` (не перезапуская чекер и не сбрасывая прогретый пул).
       - Если `checker_enabled` переходит `True -> False`:
         - немедленно выставить `self.redirect_enabled = False`, `self.checker_enabled = False`;
         - если `self._stop_event`: вызвать `self._stop_event.set()`;
         - если `self._checker_task` активна: отменить (`cancel()`), дождаться завершения через `asyncio.wait_for(..., timeout=3.0)` (перехватывая `CancelledError` / `TimeoutError`), обнулить `self._checker_task = None`, `self._stop_event = None`;
         - закрыть и выгрузить все динамические транспорты пула через `proxy_coordinator_registry.evict_proxy(...)` и очистить список активных прокси в памяти (счетчики статистики можно сохранить или сбросить по выбору, но в памяти не должно оставаться ни сокетов, ни висящих задач).
   - Убедиться, что многократное переключение `ON -> OFF -> ON -> OFF -> ON` работает безупречно без утечки задач и без состояния «невозможно включить обратно».
4. **Выбор прокси и карантин:**
   - `acquire_proxy() -> Optional[str]`: возвращает `None`, если `not (self.checker_enabled and self.redirect_enabled)` или пул пуст. Иначе выбирает живой прокси (round-robin / least-latency среди топ-живых).
   - `report_success(proxy_url, latency_ms)` / `report_failure(proxy_url, reason)`: обновляет метрики; при ошибке немедленно удаляет прокси из активного пула, помещает в `_quarantine` на `PROXY_POOL_QUARANTINE_SEC` и вызывает `evict_proxy(proxy_url)`.

### 3.2. Гибридная маршрутизация в `client/http_client.py` и `client/proxy_coordinator.py`

1. **Очистка динамических транспортов в `client/proxy_coordinator.py`:**
   - Добавить метод `async def evict_proxy(proxy_url: str) -> None` в реестр координаторов: закрывает `httpx.AsyncHTTPTransport` и удаляет запись из реестра **только** если `proxy_key != "direct"`.
2. **Безопасная маршрутизация в `client/http_client.py`:**
   - Если у аккаунта задан собственный статический `self.proxy_url` - всегда использовать его (не подменять на `ProxyPool`).
   - Использовать `proxy_pool_manager.acquire_proxy()` **только** когда одновременно выполнены все условия:
     - `proxy_pool_manager.is_redirect_active()` (`checker_enabled and redirect_enabled` и есть живые прокси);
     - запрос относится к фоновой категории (например, `endpoint_group in ("player_init", "raids")` или фоновый цикл при `not state_hub.has_active_subscribers(self.account_id)`);
     - запрос **не** относится к `auth` (`/api/auth/*`), **не** помечен как интерактивный/ручной (`direct_only=True`) и не идет от активного открытого Mini App (`has_active_subscribers == False`).
   - **Мгновенный `fail-open` fallback:**
     - При отправке через динамический прокси использовать отдельный `httpx.AsyncClient` поверх общего транспорта этого прокси из `ProxyTransportCoordinator` (со строго изолированным `CookieJar` аккаунта и `verify=True`, жестким таймаутом `connect=2.5s, read=4.0s`).
     - Если запрос через динамический прокси завершился сетевой ошибкой, таймаутом, `HTTP 407/429/502/503/504`:
       - вызвать `proxy_pool_manager.report_failure(dynamic_proxy, reason=...)` и увеличить счетчик `fallback_to_direct_total`;
       - немедленно выполнить этот же запрос напрямую через `direct` в рамках текущего вызова (без задержки и без проброса сбоя пользователю).

### 3.3. Интеграция в админ-панель и `admin_snapshot.py`

1. **Бэкенд API админки (защищено существующей admin-авторизацией и CSRF/ACL):**
   - `GET /api/admin/proxy-pool/status`:
     - возвращает JSON: `checker_enabled`, `redirect_enabled`, `state` (`"off" | "warming" | "ready" | "active"`), `active_count`, `target_size`, `quarantined_count`, `avg_latency_ms`, `last_check_at`, `last_check_duration_ms`, `next_check_in_sec`, `routed_requests_total`, `fallback_to_direct_total`, `proxy_429_total`, `countries`, `proxies` (список активных: `proxy`, `country`, `latency_ms`, `ok_count`, `fail_count`).
   - `POST /api/admin/proxy-pool/config`:
     - принимает `{"checker_enabled": bool, "redirect_enabled": bool}`;
     - валидирует инвариант (`redirect_enabled=True` при `checker_enabled=False` -> `HTTP 400`);
     - сохраняет оба флага в БД (`config_repo` / `feature_flags`) и применяет в `proxy_pool_manager.configure(...)`;
     - возвращает актуальный status JSON.
   - `POST /api/admin/proxy-pool/refresh`:
     - если `not checker_enabled` -> `HTTP 400`;
     - запускает внеочередной цикл проверки пула (неблокирующий или с защитой от параллельного запуска) и возвращает обновленный status JSON.
2. **UI-блок `ProxyPool` в админ-панели (СТРОГО БЕЗ ЭМОДЗИ):**
   - Добавить отдельную карточку **«ProxyPool»** в стиле существующих блоков админки.
   - Внутри карточки:
     - Индикатор состояния (`ВЫКЛЮЧЕН` / `ПРОГРЕВ` / `ГОТОВ` / `АКТИВЕН`).
     - **Тумблер 1:** «Сбор и проверка прокси» (`checker_enabled`) с подписью, что при выключении фоновая проверка полностью останавливается.
     - **Тумблер 2:** «Редирект фонового трафика» (`redirect_enabled`) - визуально и через атрибут `disabled` заблокирован, пока Тумблер 1 выключен; при выключении Тумблера 1 автоматически сбрасывается в `OFF`.
     - Кнопка «Проверить пул сейчас» (активна только когда Тумблер 1 включен).
     - Компактная сводка метрик: живые прокси (`N / target`), средний пинг (`ms`), карантин, редиректы / fallback в direct, время последней проверки.
     - Компактная таблица/список активных прокси (адрес, страна, пинг, успешные запросы) - отображается, если пул не пуст.
   - Убедиться, что при клике по тумблерам состояние обновляется атомарно с сервера, и повторное включение после выключения всегда работает с первого клика.
3. **Строка в `core/admin_snapshot.py`:**
   - В `memory_diagnostics` или секции системы добавить краткую строку `ProxyPool: state=..., checker=..., redirect=..., active=N/M, routed=..., fallback=...`.

---

## 4. ТЕСТИРОВАНИЕ

Создать профильный тест-файл `tests/test_sprint2_2_proxy_pool.py`, покрывающий все критические сценарии:

1. **Инвариант двух тумблеров и обратимость цикла (Start -> Stop -> Start):**
   - Попытка включить `redirect_enabled=True` при `checker_enabled=False` отклоняется (`ValueError` / `HTTP 400`).
   - Включение `checker_enabled=True` запускает ровно 1 фоновую задачу; выключение `checker_enabled=False` автоматически выключает `redirect_enabled`, отменяет задачу (`_checker_task is None`), очищает пул и вызывает `evict_proxy` для динамических транспортов.
   - Повторное включение `checker_enabled=True` после выключения (`ON -> OFF -> ON -> OFF -> ON`) снова успешно запускает чекер и наполняет пул без ошибок.
2. **Парсинг и фильтрация `proxifly` формата:**
   - Парсер принимает только валидные `http://ip:port`, отбрасывает `socks4://`, `socks5://` и битые строки, соблюдает лимит выборки и раннюю остановку при достижении `target_size`.
   - Медленные прокси (`> max_latency_ms`) и упавшие прокси попадают в карантин и не берутся повторно.
3. **Гибридная маршрутизация и `fail-open` fallback:**
   - При активном UI/SSE-подписчике или для `/api/auth/*` запросы идут строго через `direct` даже при `redirect_enabled=True`.
   - Фоновый запрос при `redirect_enabled=True` идет через `ProxyPool`; при сбое/таймауте прокси он уходит в карантин, а запрос прозрачно завершается успехом через `direct` (`fallback_to_direct_total += 1`).
   - Аккаунт со статическим `account.proxy_url` никогда не переводится на `ProxyPool`.
4. **API админ-панели и персистентность:**
   - `GET /api/admin/proxy-pool/status` и `POST /api/admin/proxy-pool/config` требуют admin-авторизацию, корректно сохраняют флаги в БД и восстанавливают их при перезапуске `ProxyPoolManager`.
5. **Обязательные регрессионные проверки:**
   - `tests/test_admin_observability.py` (включая `test_release_notes_neutral_and_admin_zero_emoji` - 0 эмодзи в админке, 0 запрещенных слов в `RELEASE_NOTES.md`), `tests/test_admin_panel.py`, `tests/test_phase2d_frontend_modules.py`, `tests/test_versioning.py` и полный прогон `tests/`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить существующие админские роутеры/шаблоны в `web/`, `core/feature_flags.py`, `core/db/config_repo.py`, `client/proxy_coordinator.py` и `client/http_client.py`.
- [ ] Реализовать `core/proxy_pool.py` (`ProxyPoolManager`) с обратимым жизненным циклом, карантином, ранней остановкой чекера, `verify=True` и строгим инвариантом двух тумблеров.
- [ ] Добавить `evict_proxy()` в `client/proxy_coordinator.py` и гибридную маршрутизацию + `fail-open` fallback в `client/http_client.py`.
- [ ] Подключить персистентность флагов (`checker_enabled`, `redirect_enabled`) и graceful start/stop в `main.py`, а также строку статуса в `core/admin_snapshot.py`.
- [ ] Добавить админские эндпоинты `/api/admin/proxy-pool/*` и UI-блок `ProxyPool` в админ-панель (строго без эмодзи, с блокировкой тумблера `redirect` при выключенном `checker`).
- [ ] Написать профильные тесты `tests/test_sprint2_2_proxy_pool.py` и обновить `RELEASE_NOTES.md` без запрещенных слов.
- [ ] Запустить профильные, админские и полный прогон тестов:

```bash
node --check web/static/app.js web/static/js/*.js
python -m pytest tests/test_sprint2_2_proxy_pool.py tests/test_admin_observability.py tests/test_admin_panel.py tests/test_phase2d_frontend_modules.py tests/test_versioning.py -v
python -m pytest -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`storage/` и `web/static/app.js` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.