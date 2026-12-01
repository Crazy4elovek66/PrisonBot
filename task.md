# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ `proxy_headers` В UVICORN (ВОССТАНОВЛЕНИЕ ИКОНОК `/prison/static/`) И УСТРАНЕНИЕ 8-СЕКУНДНОГО ХОЛОСТОГО ЦИКЛА `BattleWatcher` В НОЧНОМ РЕЖИМЕ

Ты выступаешь в роли Senior Principal Backend & FastAPI архитектора (Python / AsyncIO / Uvicorn / FastAPI / Pytest).

Анализ свежего продакшн-лога (`prisonbot-logs-2026-12-01T00-11-00.txt`) и DevTools (`https://zvezdoed.space/prison/`) выявил две точные, независимые первопричины:

1. **Причина `404` на всех иконках `/static/assets/icons/...` (Uvicorn `proxy_headers=True` по умолчанию):**
   - В `main.py` объект `uvicorn.Config(...)` создается без параметра `proxy_headers=False`.
   - По умолчанию Uvicorn включает собственный `ProxyHeadersMiddleware` (`proxy_headers=True`, `forwarded_allow_ips="127.0.0.1"`), который запускается **до** FastAPI и при подключении Nginx (`127.0.0.1`) с заголовком `X-Forwarded-For` перезаписывает `request.client.host` на внешний IP клиента/Cloudflare (`188.114.96.3`).
   - Из-за этого внутри FastAPI проверка `_is_trusted_proxy_peer(request)` в `forwarded_prefix_middleware` (и `is_trusted_proxy_ip` в `get_client_ip()`) видит внешний IP вместо `127.0.0.1`, возвращает `False` и **пропускает переписывание `/static/` -> `/prison/static/` в `index.html`**.
2. **Причина лишних ~200 запросов в ночном режиме (холостой цикл `BattleWatcher` каждые 8 секунд):**
   - Оптимизации Фазы 1В на VPS уже заработали (`Boss Worker` перешел на 30с, `0` запросов тюрем внутри боя, `0` повторных `player/view`, `0` ошибок `429`).
   - Однако в `BossWorker.watch_active_battle_tick()` флаг `melee_ready = any(now_ts >= float(ts) for ts in self.melee_ready_at.values())` возвращается как `needs_action = True` **без проверки ночного режима (`is_night_mode_active`) и активности авто-рукопашки**.
   - Пока бот на ночной паузе, готовый удар не выполняется, `melee_ready` остается `True` бесконечно, и каждые `8` секунд `BattleWatcher` сбрасывает кэш `bootstrap`, запускает `BossWorker.run_cycle()` (который ничего не делает) и следом дергает полный `refresh_tier1()` (`5` тяжелых HTTP-запросов: `talent/status`, `business/all`, `boss/bootstrap`, `player/init`, `stew/status`).

**Жесткие ограничения и правила безопасности:**
- **НЕ ослаблять** защиту от спуфинга `X-Forwarded-Prefix` и `X-Forwarded-For` от внешних недоверенных IP - `TRUSTED_PROXIES` остается активным.
- **НЕ трогать** файлы фронтенда (`web/static/*`), `ASSET_VERSION`, `version.json` и изолированную админ-панель `/admin`.
- **НЕ ломать** немедленное отслеживание завершения боя (`HP <= 0`, `reward`, `defeat`) в ночном режиме - `BattleWatcher` по-прежнему обязан сразу запускать `run_cycle()` при победе/поражении босса.
- **НЕ выполнять** `git commit`, `git push` и SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский патч (`<!-- bump: patch -->`) без упоминания админ-панели и внутренней инфраструктуры.
- Во всех строках, коде, комментариях и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Восстановление 100% загрузки иконок и статики под `/prison/` на продакшне (`main.py`):**
   - Отключить перезапись `scope["client"]` внутри Uvicorn (`proxy_headers=False` в `uvicorn.Config` в `main.py`), чтобы FastAPI (`forwarded_prefix_middleware` и `web/auth.py:get_client_ip`) всегда видел настоящий TCP-адрес сокета (`127.0.0.1` от Nginx).
   - Убедиться, что HTTPS-определение для cookie в `web/admin_routes.py` сохраняется (там уже проверяется заголовок `X-Forwarded-Proto: https`).
2. **Устранение холостого 8-секундного цикла `BattleWatcher` в ночном режиме и при выключенной рукопашке (`workers/boss_worker.py`, `core/scheduler.py`):**
   - `watch_active_battle_tick()` должен возвращать `needs_action = True` по готовности рукопашки (`melee_ready`) **только если** бот активен, не в ночном сне и включена автоатака (`boss_auto_melee` или `auto_boss_enabled`).
   - В `_battle_watcher_loop()` вызывать `await self.refresh_tier1()` после `run_cycle()` **только если** есть активные SSE-подписчики (`state_hub.has_active_subscribers(account_id)`) И `run_cycle()` реально выполнил действие (`hits_performed`, `rewards_claimed`, `summoned_bosses` или `victories`), чтобы холостые прогоны никогда не порождали каскад из 5 лишних HTTP-запросов каждые 8 секунд.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `main.py` - явная передача `proxy_headers=False` в `uvicorn.Config(...)`.
- `workers/boss_worker.py` - проверка `is_worker_active(cfg)`, `not is_night_mode_active(cfg)` и флагов авто-рукопашки перед выставлением `needs_action = True` по `melee_ready` в `watch_active_battle_tick()`.
- `core/scheduler.py` - защита от холостого `refresh_tier1()` в `_battle_watcher_loop()` (запускать только при реальных действиях `run_cycle()` и наличии SSE-подписчиков).
- `RELEASE_NOTES.md` - краткая нейтральная заметка (`<!-- bump: patch -->`).
- `tests/test_web_api.py` и `tests/test_performance_phase1c.py` - регрессионные тесты на `proxy_headers=False` и на отсутствие 8-секундного спама `BattleWatcher` в ночном режиме.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Исправление `uvicorn.Config` в `main.py`
1. В `main.py` при создании `uvicorn.Config(...)` добавить `proxy_headers=False`:
   ```python
   web_config = uvicorn.Config(
       app=web_app,
       host=settings.WEB_HOST,
       port=settings.WEB_PORT,
       log_level="warning",
       loop="asyncio",
       proxy_headers=False,
       timeout_graceful_shutdown=5,
   )
   ```
2. Проверить в кодовой базе, что больше нигде `uvicorn.Config` / `uvicorn.run` не поднимает сервер без `proxy_headers=False`, и что `web/auth.py:get_client_ip()` и `web/app.py:_is_trusted_proxy_peer()` при подключении от `127.0.0.1` с `X-Forwarded-For: 188.114.96.3` и `X-Forwarded-Prefix: /prison`:
   - считают сокет доверенным прокси (`_is_trusted_proxy_peer(request) == True`);
   - корректно переписывают `src="/static/assets/icons/..."` -> `src="/prison/static/assets/icons/..."` в `GET /` и `API_BASE` в `GET /app.js`;
   - корректно извлекают реальный IP клиента `188.114.96.3` в `get_client_ip(request)`.

### 3.2. Исправление `watch_active_battle_tick()` в `workers/boss_worker.py`
1. В `BossWorker.watch_active_battle_tick()` внутри ветки `state in ("active", "in_progress")` (при `cur_hp > 0`):
   ```python
   now_ts = datetime.now(timezone.utc).timestamp()
   melee_ready = any(now_ts >= float(ts) for ts in self.melee_ready_at.values())
   can_auto_melee = True
   if melee_ready and self.db_engine is not None:
       try:
           cfg = await self._load_fresh_boss_config()
           if cfg is not None:
               can_auto_melee = (
                   is_worker_active(cfg)
                   and not is_night_mode_active(cfg)
                   and bool(
                       getattr(cfg, "boss_auto_melee", False)
                       or getattr(cfg, "auto_boss_enabled", False)
                   )
               )
       except Exception:
           can_auto_melee = True

   return {
       "active": True,
       "needs_action": bool(melee_ready and can_auto_melee),
       "current_hp": cur_hp,
       "max_hp": max_hp,
   }
   ```
2. Убедиться, что:
   - при `state in ("reward", "reward_processing", "defeat", "lost", "timeout", "failed")` или `cur_hp <= 0` по-прежнему возвращается `needs_action = True` даже во время ночного сна (победа и завершение боя обрабатываются мгновенно);
   - если `self.db_engine is None` (в изолированных unit-тестах без БД), `can_auto_melee` остается `True` (полная обратная совместимость со всеми существующими тестами).

### 3.3. Устранение холостого `refresh_tier1()` в `core/scheduler.py`
1. В `SchedulerController._battle_watcher_loop()`:
   ```python
   tick = await self.boss_worker.watch_active_battle_tick()
   if tick.get("needs_action"):
       if hasattr(self.boss_worker, "invalidate_bootstrap_cache"):
           self.boss_worker.invalidate_bootstrap_cache()
       cycle_res = await self.boss_worker.run_cycle()
       did_mutate = isinstance(cycle_res, dict) and bool(
           cycle_res.get("hits_performed")
           or cycle_res.get("rewards_claimed")
           or cycle_res.get("summoned_bosses")
           or cycle_res.get("victories")
       )
       if did_mutate and self.state_hub.has_active_subscribers(self.account_id):
           await self.refresh_tier1()
   elif not tick.get("active"):
       self.set_boss_fast_mode(False)
       break
   ```
2. При обычном живом бое:
   - `BattleWatcher` обновляет HP/урон/таймер в `StateHub` -> SSE на каждом тике (живой эфир на экране сохраняется на 100%);
   - в ночном режиме `BattleWatcher` делает только 1 легкий `GET /api/boss/bootstrap` раз в `8` сек (0 лишних `run_cycle()` и 0 лишних `refresh_tier1()` каждые 8 сек!);
   - при реальном ударе, победе или сборе награды `did_mutate == True`, и при открытой вкладке `refresh_tier1()` мгновенно обновляет интерфейс.

### 3.4. Обновление `RELEASE_NOTES.md`
- `ASSET_VERSION`, `web/static/*` и `version.json` не трогать.
- Обновить `RELEASE_NOTES.md`:
  ```markdown
  <!-- bump: patch -->
  Восстановлена загрузка иконок интерфейса за прокси-сервером и устранены лишние фоновые проверки во время ночной паузы в активном бою.
  ```

---

## 4. ТЕСТИРОВАНИЕ

Добавить регрессионные тесты и прогнать всю тестовую базу:

1. **Тест конфигурации Uvicorn и прокси-префикса (`tests/test_web_api.py`):**
   - Проверить (через AST/инспекцию `main.py`), что `uvicorn.Config` вызывается с `proxy_headers=False`.
   - Проверить `GET /` от `127.0.0.1` с одновременными заголовками `X-Forwarded-For: 188.114.96.3`, `X-Real-IP: 188.114.96.3`, `X-Forwarded-Proto: https`, `X-Forwarded-Prefix: /prison` -> все `/static/assets/icons/` переписаны в `/prison/static/assets/icons/` (`0` непереписанных ссылок) и `get_client_ip(request)` возвращает `188.114.96.3`.
2. **Тест `BattleWatcher` в ночном режиме и при выключенной рукопашке (`tests/test_performance_phase1c.py`):**
   - При активном бое (`HP > 0`), готовом ударе (`melee_ready_at` в прошлом) и активном ночном сне (`is_night_mode_active == True`): `watch_active_battle_tick()` возвращает `active=True`, **`needs_action=False`**.
   - При тех же условиях, но `HP == 0` или `state == "reward"`: `watch_active_battle_tick()` все равно возвращает **`needs_action=True`**.
   - При активном бое, дневном времени (`is_night_mode_active == False`), `auto_boss_enabled=True` и готовом ударе: `watch_active_battle_tick()` возвращает **`needs_action=True`**.
   - В `_battle_watcher_loop()` при `did_mutate == False` (например, `run_cycle()` вернул пустые `hits_performed`/`rewards_claimed`) `refresh_tier1()` **не вызывается**.
3. **Полный регрессионный прогон:**
   - `node --check web/static/app.js && node --check web/static/sw.js && node --check web/static/admin/admin.js`
   - `python -m pytest -q tests/` -> `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Фикс `proxy_headers=False` в `main.py`**:
  - Передать `proxy_headers=False` в `uvicorn.Config(...)` в `main.py`, чтобы Uvicorn не подменял `request.client.host` на внешний IP до проверки `TRUSTED_PROXIES` в FastAPI.
- [ ] **Шаг 2. Фикс ночного цикла `BattleWatcher` (`workers/boss_worker.py`, `core/scheduler.py`)**:
  - В `BossWorker.watch_active_battle_tick()` проверять `is_worker_active(cfg)`, `not is_night_mode_active(cfg)` и флаги авто-рукопашки перед выставлением `needs_action=True` по `melee_ready` (сохраняя немедленный `needs_action=True` при `HP <= 0` / `reward` / `defeat`).
  - В `SchedulerController._battle_watcher_loop()` вызывать `refresh_tier1()` только при реальных мутациях из `run_cycle()` и наличии SSE-подписчиков.
- [ ] **Шаг 3. Регрессионные тесты и `RELEASE_NOTES.md`**:
  - Дописать тесты в `tests/test_web_api.py` и `tests/test_performance_phase1c.py`, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая фронтенд, `ASSET_VERSION` и `version.json`.
- [ ] **Шаг 4. Верификация и очистка**:
  - Прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`), удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести подтверждение обоих фиксов, результаты тестов и рекомендованное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_web_api.py -k "forwarded_prefix or proxy_headers"
python -m pytest -v tests/test_performance_phase1c.py tests/test_boss_worker.py tests/test_security_phase1a.py
python -m pytest -q tests/
git status --short
```