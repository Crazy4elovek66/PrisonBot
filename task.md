# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 2Б - ДЕКОМПОЗИЦИЯ `web/routes.py` НА ДОМЕННЫЕ РОУТЕРЫ `web/routers/` И ПЕРЕВОД ЭНДПОИНТОВ НА `AccountRuntimeRegistry`

Ты выступаешь в роли Senior Principal Backend & FastAPI архитектора (Python / AsyncIO / FastAPI / SQLAlchemy / Pytest).

Это второй этап **Фазы 2** (подготовка кодовой базы к многопользовательской платформе на 100-1000 аккаунтов). После успешного разделения `core/database.py` и внедрения `AccountRuntimeRegistry` (Фаза 2А) необходимо разбить крупнейший бэкенд-монолит `web/routes.py` (8427 строк, 103 HTTP-маршрута, 44 вспомогательные функции) на тематические модули `web/deps.py` и `web/routers/*`, переведя маршруты с глобального `bot_context` и хардкодов `account_id = 1` на многоаккаунтный резолвер `get_runtime(account_id)`.

**Жесткие ограничения и правила безопасности:**
- **Zero Breaking Changes для HTTP API и UI:** абсолютно все 103 URL-маршрута (`/api/v1/...`), HTTP-методы, коды ответов, структуры JSON, заголовки (`Cache-Control`, `X-Asset-Cache`, `X-Accel-Redirect`, `Retry-After`) и права доступа (`verify_admin`, `verify_live_stream_auth`) должны остаться **100% идентичными**.
- **100% обратная совместимость импортов и `monkeypatch` в тестах:** `web/routes.py` остается тонким фасадом (< 250 строк), который собирает `api_router` / `public_router` и реэкспортирует все символы, используемые в `web/app.py`, `web/admin_routes.py`, `core/scheduler.py`, `workers/boss_worker.py` и в тестах (включая корректную работу `monkeypatch.setattr(web.routes, ...)` для `_get_asset_client`, `get_asset_cache_manager`, `_fetch_asset_from_cdn`, `_ASSET_CACHE_MANAGER`).
- **НЕ изменять** игровые таймеры, бизнес-логику воркеров, файлы фронтенда (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json` вручную и изолированную админ-панель `/admin`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели и внутренних архитектурных деталей.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Выделение общего слоя зависимостей `web/deps.py`:**
   - Вынести общую инфраструктуру маршрутов из `web/routes.py` в `web/deps.py`:
     - многоаккаунтный резолвер `get_runtime(account_id: int = 1) -> AccountRuntime` поверх `core.runtime_registry.get_account_runtime(account_id, fallback_default=True)` (при `account_id=1` возвращает тот же объект `bot_context`, а при `account_id=N` - изолированный рантайм аккаунта `N` без смешивания данных);
     - `_SingleFlightCache`, `_flight_cache`, `invalidate_subcaches`, `_on_hub_invalidation`;
     - `_get_hub(account_id: int = 1)`, `_hub_source_tag(account_id: int = 1)`, `_schedule_hub_refresh`, `_log_action`, `_finalize_resource_deltas`, `_get_game_http_client`, `_update_game_resources_hub`;
     - разделяемые кэши/константы: `_last_live_player_data`, `_last_live_biz_data`, `_ping_probe_lock`, `ALLOWED_WEAPONS`, `ALLOWED_ROUTINE_TARGETS`.

2. **Разбиение 103 маршрутов `web/routes.py` на 9 логических доменных роутеров в `web/routers/`:**
   - `web/routers/assets.py` - прокси игровых ассетов, локальные иконки, negative-кэш, per-IP rate-limiter, `proxy_game_asset`, `batch_game_assets`, `get_asset_cache_stats`, `serve_direct_cached_asset`, `close_asset_client`.
   - `web/routers/system.py` - `/ping`, `/state`, `/version`, `/config` (`GET`, `PATCH`), `/actions/run-now`, `/server-health`, `/server-health/check`, `/workers/status`, `/live/delta`, `/live/ticket`, `/live/stream`, `refresh_hub_slice`, `_parse_client_versions`, `StatusGuardUpdatePayload`, `StatusGuardApplyPayload`.
   - `web/routers/notifications.py` - `/notifications` (`GET`, `DELETE`), `/notifications/read-all`.
   - `web/routers/profile.py` - `/live/profile`, `/catalogs`, `/talents`, `/actions/talents/upgrade`, `/collections`, `/live/collections`, `/actions/collections/exchange`, `/bauls`, `/actions/bauls/buy`, `/actions/routine/collect`, `/actions/business/upgrade`, `/monthly/state`, `/monthly/claim`, `/daily/toilet-paper`, `/daily/podogrev-send`, `/daily/katala-status`, `/daily/katala-guard/reset`, `/daily/katala-play`, `/daily/monthly-claim`, `/actions/kolsik/roll`, `_build_character_layers`.
   - `web/routers/bosses.py` - `/bosses/catalog`, `/live/boss`, `/boss/presets` (`GET`, `POST`, `PATCH`, `DELETE`, `/run`, `/stop`), `/actions/boss/buy-key`, `/actions/boss/hit`, `/actions/boss/start`, `/actions/boss/claim`, `/boss/friend-damage` и `/actions/boss/friend-damage`, `/boss/buffs`, `/actions/boss/buffs/activate`, `_enrich_boss_mode_rewards`, `TIME_MSK_REGEX`.
   - `web/routers/prisons.py` - `/live/prisons`, `/prisons/drain`, `/actions/prison/work`, `/actions/master/work`, `/actions/master/drain`, `PrisonDrainRequest`, `MasterDrainRequest`.
   - `web/routers/wardrobe.py` - `/wardrobe/overview`, `/actions/wardrobe/equip`, `/actions/wardrobe/buy`, `/wardrobe/room-render/{room_id}`, `_classify_wardrobe_source`, `_is_blind_kolsik`, `parse_set_description`, `_extract_item_bonuses`, `_build_wardrobe_sets`, `_calc_wardrobe_summary`, `_zone_matches_expected`, константы `SET_TIER_STAT_MAP`, `SET_TIER_STAT_PATTERNS`, `_SPINE_ROOM_IDS`, `_SPINE_ALT_ROOT_IDS`, `_BUNDLE_ROOM_IDS`, `_EFFECT_ROOM_IDS`.
   - `web/routers/games.py` - `/poker/*` (`state`, `play`, `box/open`), `/fartovy/*` (`state`, `spin`, `chest/open`), `/wheel/*` (`state`, `spin`, `case/open`), `/zaruby/*` (`state`, `start`, `claim`), `/menyala/*` (`state`, `promo/claim`, `exchange`).
   - `web/routers/social.py` - `/friendship/requests`, `/actions/friendship/*` (`accept`, `decline`, `send`, `send-batch`), `/friends/*` (`summary`, `stats`, `audit`, `whitelist`, `cleanup/preview`, `cleanup/run`), `/news`, `/news/media/{media_id}`, `/raids*` (все 11 маршрутов рейдов/радара/сканеров), `/outreach/*` (`status`, `criteria`, `run-now`), `_raids_api`, `_sync_social_request_decision`, `_get_current_friends_count`, `_handle_friendship_decision`, `_build_outreach_status_payload`, `_sync_friends_stats_to_db`.

3. **Устранение хардкодов `account_id = 1` и перевод на `get_runtime(account_id)`:**
   - Заменить обращения к глобальному `bot_context` внутри доменных роутеров на `rt = get_runtime(account_id)` (при сохранении `account_id: int = 1` по умолчанию в параметрах эндпоинтов для 100% совместимости текущего клиента).
   - Убрать все оставшиеся захардкоженные `1` в логике маршрутов:
     - `get_catalogs(account_id: int = 1)` - заменить `hub.get_slice(1, ...)`, `hub.get_domain_state(1, ...)`, `hub.set_domain_data(1, ...)` на `account_id`;
     - `get_wardrobe_overview(account_id: int = 1)` - заменить `_last_live_player_data.get(1)`, `PlayerSnapshot.account_id == 1`, `_last_live_player_data[1] = init_data` и ключ `_flight_cache` `"wardrobe_overview"` на `f"wardrobe_overview:{account_id}"` (сохранив инвалидацию по префиксу `"wardrobe_overview"`);
     - `get_workers_status(account_id: int = 1)` - заменить `hub.get_domains_telemetry(1)` на `account_id`;
     - `get_talents(account_id: int = 1)` и остальные эндпоинты без параметра `account_id` - добавить опциональный `account_id: int = 1` (с сохранением вызова без аргументов, как в `refresh_hub_slice`).

4. **Обновление классификатора доменов версионирования (`core/version.py`):**
   - В `core/version.py:_file_domain()` добавить распознавание `web/deps.py` и `web/routers/` как домена `"web_backend"` наряду с `web/routes.py`, `web/app.py`, `web/auth.py`.

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `web/deps.py` - общий слой зависимостей, `get_runtime(account_id)`, `_SingleFlightCache`, `_flight_cache`, `invalidate_subcaches`, `_get_hub`, `_hub_source_tag`, `_schedule_hub_refresh`, `_log_action`, `_last_live_player_data`, `_last_live_biz_data`.
- `web/routers/__init__.py` - регистрация всех доменных роутеров (`register_routers(api_router, public_router)`).
- `web/routers/assets.py` - CDN-прокси, локальные иконки, negative cache и rate limiter.
- `web/routers/system.py` - системные маршруты, конфиг, SSE `/live/stream`, `/live/delta`, `/live/ticket` и `refresh_hub_slice`.
- `web/routers/notifications.py` - маршруты уведомлений.
- `web/routers/profile.py` - профиль, каталоги, таланты, коллекции, баулы, рутина, бизнесы, дейлики и месячные делюги.
- `web/routers/bosses.py` - боссы, пресеты, баффы, удары, призыв, сбор наград, докуп ключей.
- `web/routers/prisons.py` - ходки, слив энергии и мастера.
- `web/routers/wardrobe.py` - гардероб, Примерочная, рендер хат.
- `web/routers/games.py` - мини-игры (Покер, Фартовый, Колесо, Зарубы, Меняла).
- `web/routers/social.py` - кореша, заявки, аудит, новости, рейды, радар и рассылка.
- `tests/test_phase2b_routers.py` - тесты полноты маршрутов, обратной совместимости фасада `web/routes.py`, многоаккаунтной изоляции `get_runtime(account_id)` и работы `core/version.py`.

### Изменяемые файлы
- `web/routes.py` - компактный фасад (< 250 строк), создающий `public_router` и `api_router`, подключающий `web/routers/*` и реэкспортирующий все публичные и используемые приватные символы.
- `core/version.py` - включение `web/deps.py` и `web/routers/` в домен `"web_backend"`.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Схема сборки роутеров без дублирования префиксов (`web/routes.py` + `web/routers/*`)
1. В `web/routes.py` создаются корневые роутеры точно так же, как сейчас:
   ```python
   public_router = APIRouter(prefix="/api/v1")
   api_router = APIRouter(prefix="/api/v1", dependencies=[Depends(verify_admin)])
   ```
2. Каждый доменный модуль `web/routers/<domain>.py` объявляет локальный `router = APIRouter()` (без префикса `/api/v1` и без повторных зависимостей, чтобы не дублировать `verify_admin`).
   - Для публичных маршрутов (`GET/HEAD /assets/proxy` в `assets.py`, `GET /news/media/{media_id}` в `social.py`, `GET /live/stream` с `dependencies=[Depends(verify_live_stream_auth)]` в `system.py`) в соответствующем модуле объявляется отдельный `public_subrouter = APIRouter()`.
3. В `web/routers/__init__.py` функция `include_all_routers(api_router, public_router)` подключает все 9 `router` в `api_router` и все `public_subrouter` в `public_router`.
4. **Инвариант полноты маршрутов:** множество `(method, path)` на `app.routes` ДО и ПОСЛЕ рефакторинга должно совпадать **1-в-1** (ни одного потерянного, переименованного или дублирующегося маршрута!).

### 3.2. Совместимость `monkeypatch.setattr(web.routes, ...)` в существующих тестах
Существующие тесты патчат модульные атрибуты напрямую на `web.routes`:
- `tests/test_asset_cache.py`: `routes_mod.get_asset_cache_manager`, `routes_mod._fetch_asset_from_cdn`, `routes_mod._ASSET_CACHE_MANAGER`;
- `tests/test_security_phase1a.py` и `tests/test_web_api.py`: `web.routes._get_asset_client`;
- `tests/test_web_api.py`, `tests/test_web_endpoints.py`, `tests/test_social_worker.py`, `tests/test_performance_phase1b.py`, `web/admin_routes.py`, `workers/boss_worker.py`: `_flight_cache`, `invalidate_subcaches`, `_get_hub`, `bot_context`, `ASSET_CACHE_DIR`, `_ASSET_LRU_CACHE`, `_lru_get`, `_lru_set`, `_ASSET_NEGATIVE_CACHE`, `_AssetProxyRateLimiter`, `asset_proxy_rate_limiter`, `_SingleFlightCache`, `refresh_hub_slice`, `_enrich_boss_mode_rewards`, `_is_blind_kolsik`, `_build_wardrobe_sets`, `_calc_wardrobe_summary`, `parse_set_description`, `_build_character_layers`, `get_live_boss`, `get_friends_stats`, `get_friends_summary`, `get_app_version`, `proxy_game_asset`, `close_asset_client`, `serve_direct_cached_asset`.

**Правило реализации совместимости:**
1. В `web/routers/assets.py` для 4 мокаемых символов (`get_asset_cache_manager`, `_ASSET_CACHE_MANAGER`, `_fetch_asset_from_cdn`, `_get_asset_client`) сделать легкие резолверы (например `_resolve_routes_override("get_asset_cache_manager", get_asset_cache_manager)`), которые проверяют `sys.modules.get("web.routes")` и, если атрибут был переопределен на `web.routes` (отличается от исходного объекта), используют переопределенное значение!
2. Все разделяемые изменяемые структуры (`_flight_cache`, `_ASSET_LRU_CACHE`, `_ASSET_NEGATIVE_CACHE`, `asset_proxy_rate_limiter`, `_last_live_player_data`, `_last_live_biz_data`, `bot_context`) должны быть **одними и теми же экземплярами объектов (`is`)** в `web/deps.py`, `web/routers/*` и `web/routes.py`.
3. В `web/deps.py`:
   ```python
   def get_runtime(account_id: int = 1) -> AccountRuntime:
       return get_account_runtime(account_id, fallback_default=True)
   ```
   При `account_id == 1` это гарантированно возвращает `bot_context`, а при регистрации второго аккаунта (`runtime_registry.register(2, rt2)`) любой эндпоинт с `account_id=2` автоматически работает с `rt2.player_api`, `rt2.boss_api`, `rt2.db_engine`, `rt2.boss_worker` и т.д. без пересечения с аккаунтом `1`.

### 3.3. Отсутствие циклических импортов
- Граф зависимостей строго однонаправленный:
  - `web/deps.py` -> `core.runtime_registry`, `core.state_hub`, `core.database`, `core.models`, `bot.handlers` (`bot_context`)
  - `web/routers/*.py` -> `web/deps.py`, `core.*`, `client.*`, `workers.*`
  - `web/routers/system.py:refresh_hub_slice` -> импортирует хендлеры нужных роутеров лениво или напрямую из `web.routers.{profile,bosses,prisons,social,wardrobe}` (без обратного импорта `system.py` из них!)
  - `web/routers/__init__.py` -> импортирует все 9 роутеров
  - `web/routes.py` -> импортирует `web/deps.py` и `web/routers/*`, регистрирует роутеры и реэкспортирует фасад.

### 3.4. Обновление `core/version.py` и `RELEASE_NOTES.md`
1. В `core/version.py:_file_domain()`:
   ```python
   if low in ("web/routes.py", "web/app.py", "web/auth.py", "web/deps.py") or low.startswith("web/routers/"):
       return "web_backend"
   ```
2. Обновить `RELEASE_NOTES.md` (без изменения `ASSET_VERSION`, `sw.js` и фронтенда):
   ```markdown
   <!-- bump: patch -->
   Проведена модульная реструктуризация серверного API по игровым разделам и улучшена изоляция данных аккаунтов без изменения интерфейса и игровых таймеров.
   ```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase2b_routers.py` и прогнать весь тестовый набор:

1. **Инвариант полноты и уникальности маршрутов:**
   - На собранном `create_app()` присутствуют все ключевые маршруты всех 9 доменов (`/api/v1/assets/proxy`, `/api/v1/ping`, `/api/v1/state`, `/api/v1/config`, `/api/v1/notifications`, `/api/v1/live/profile`, `/api/v1/live/boss`, `/api/v1/live/prisons`, `/api/v1/wardrobe/overview`, `/api/v1/poker/state`, `/api/v1/raids/players`, `/api/v1/friends/summary`, `/api/v1/live/stream`, `/api/v1/news/media/{media_id}` и др.), отсутствуют дубликаты `(method, path)` и общее число HTTP-маршрутов под `/api/v1` совпадает с эталонным (не меньше 103).
   - Проверить, что публичные маршруты (`/api/v1/assets/proxy`, `/api/v1/news/media/{media_id}`, `/api/v1/live/stream`) сохранили прежнюю политику авторизации, а защищенные по-прежнему требуют `verify_admin`.
2. **Обратная совместимость фасада `web/routes.py`:**
   - Размер `web/routes.py` < 250 строк.
   - Все критичные символы (`api_router`, `public_router`, `bot_context`, `_flight_cache`, `invalidate_subcaches`, `_get_hub`, `refresh_hub_slice`, `proxy_game_asset`, `serve_direct_cached_asset`, `close_asset_client`, `ASSET_CACHE_DIR`, `_ASSET_LRU_CACHE`, `_ASSET_NEGATIVE_CACHE`, `asset_proxy_rate_limiter`, `_enrich_boss_mode_rewards`, `_build_character_layers`, `_build_wardrobe_sets`, `parse_set_description`, `get_live_boss`, `get_friends_stats`, `get_friends_summary`) импортируются из `web.routes` и идентичны (`is`) объектам в `web/deps.py` / `web/routers/*`.
3. **Многопользовательская изоляция через `get_runtime(account_id)`:**
   - Зарегистрировать в `runtime_registry` временный `AccountRuntime(account_id=2)` со своим мок-`player_api` / `boss_api` и отдельным `tmp_path` движком БД.
   - Проверить, что вызовы маршрутов с `account_id=2` (например `GET /api/v1/live/profile?account_id=2`, `GET /api/v1/wardrobe/overview?account_id=2`, `GET /api/v1/catalogs?account_id=2`) используют именно рантайм и кэши аккаунта `2` (`_last_live_player_data[2]`, `wardrobe_overview:2`), не затрагивая данные `account_id=1`. Обязательно очистить `runtime_registry.unregister(2)` в `finally`.
4. **Классификатор `core/version.py`:**
   - `_file_domain("web/deps.py") == "web_backend"` и `_file_domain("web/routers/bosses.py") == "web_backend"`.
5. **Полный регрессионный прогон:**
   - `node --check web/static/app.js && node --check web/static/sw.js && node --check web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed` (все 446+ тестов зеленые, включая `test_asset_cache.py`, `test_security_phase1a.py`, `test_web_api.py`, `test_web_endpoints.py`, `test_wardrobe_api.py`, `test_raids_api.py`, `test_versioning.py`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Снятие контрольного снимка маршрутов и создание `web/deps.py`**:
  - Зафиксировать точный список всех `(methods, path)` на `app.routes` до рефакторинга (чтобы в конце сверить 1-в-1).
  - Создать `web/deps.py` с `get_runtime(account_id)`, `_SingleFlightCache`, `_flight_cache`, `invalidate_subcaches`, `_on_hub_invalidation`, `_get_hub`, `_hub_source_tag`, `_schedule_hub_refresh`, `_log_action`, `_finalize_resource_deltas`, `_get_game_http_client`, `_update_game_resources_hub`, `_last_live_player_data`, `_last_live_biz_data`, `_ping_probe_lock`.
- [ ] **Шаг 2. Перенос маршрутов и хелперов в 9 модулей `web/routers/`**:
  - Создать `web/routers/assets.py` (с поддержкой `monkeypatch` через `web.routes`), `system.py`, `notifications.py`, `profile.py`, `bosses.py`, `prisons.py`, `wardrobe.py`, `games.py`, `social.py` и `web/routers/__init__.py`.
  - Перевести обращения внутри роутеров с глобального `bot_context` на `get_runtime(account_id)` и устранить хардкоды `1` в `get_catalogs`, `get_wardrobe_overview`, `get_workers_status`.
- [ ] **Шаг 3. Сборка компактного фасада `web/routes.py` и обновление `core/version.py`**:
  - Заменить монолит `web/routes.py` на тонкий фасад (< 250 строк) со всеми реэкспортами и подключением роутеров.
  - Обновить `_file_domain()` в `core/version.py` для `web/deps.py` и `web/routers/`.
- [ ] **Шаг 4. Тестирование, `RELEASE_NOTES.md` и проверка чистоты**:
  - Написать `tests/test_phase2b_routers.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая фронтенд, `ASSET_VERSION`, `sw.js` и `version.json`.
  - Прогнать `node --check`, целевые наборы (`test_phase2b_routers.py`, `test_asset_cache.py`, `test_security_phase1a.py`, `test_wardrobe_api.py`, `test_raids_api.py`, `test_web_api.py`, `test_web_endpoints.py`, `test_versioning.py`) и полный `python -m pytest -q tests/` (`0 failed`).
  - Удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести таблицу новых модулей `web/deps.py` и `web/routers/*.py` с числом строк и маршрутов (до/после), подтверждение 1-в-1 совпадения всех маршрутов, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase2b_routers.py tests/test_asset_cache.py tests/test_security_phase1a.py tests/test_wardrobe_api.py tests/test_raids_api.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```