# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 1 - КРИТИЧЕСКАЯ СТАБИЛИЗАЦИЯ, УСТРАНЕНИЕ ГОНОК, ИЗОЛЯЦИЯ КЭШЕЙ И СЕТЕВОЙ RECOVERY

Ты выступаешь в роли Senior Python / AsyncIO Backend Engineer (FastAPI / SQLAlchemy / httpx / APScheduler / pytest). Твоя задача - реализовать Спринт 1 по итогам аудита `docs/production_readiness_audit.md`: устранить гонки трат валюты и ложные срабатывания `game_guard_*`, синхронизировать ручные и фоновые действия с боссами и сброс КД рукопашки, убрать холостые пробуждения `PrisonWorker`, закрыть кросс-аккаунтные утечки кэша/кулдаунов, добавить HTTP/2 recovery в `AuthProvider` и починить сломанный тест `test_boss_58_availability_locks_and_reasons`.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Контекст:** По результатам аудита `docs/production_readiness_audit.md` выявлены критические (`P0`) и высокие (`P1`) дефекты, которые вызывают ложные остановки модулей (`game_guard_fartovy: TRIPPED rubles 755->749`), ошибки «Удар еще на перезарядке», лишние запросы `429 Too Many Requests` из-за кросс-аккаунтного сброса кэша и холостых пробуждений `PrisonWorker`, а также обрывы HTTP/2 (`RECV_PING in state ConnectionState.CLOSED`) при обновлении токенов.
- **Цель Спринта 1:**
  1. Полностью исключить гонки списания рублей/валюты между фоновыми воркерами и ручными действиями в Mini App внутри одного аккаунта (`AUD-31-01`).
  2. Гарантировать мгновенный сброс КД ударов рукопашки при любом завершении боя / заборе награды и исключить гонку ручных атак по боссу с `BossWorker` / `BattleWatcher` (`AUD-31-02`, `AUD-31-03`).
  3. Убрать искусственный потолок сна `300.0` секунд в `PrisonWorker` и `reschedule_prison_in`, чтобы бот спал ровно до накопления нужной энергии (`AUD-31-04`).
  4. Обеспечить строгую multi-tenant изоляцию кэша `_flight_cache` в `web/deps.py`, 404-кулдаунов в `client/api/raids.py` и усилить защиту CDN-прокси в `web/routers/assets.py` (`AUD-34-01`, `AUD-34-02`, `AUD-34-03`).
  5. Добавить recovery от `httpx.LocalProtocolError` / `httpx.RemoteProtocolError` в `client/auth_provider.py` (и проверить идемпотентные пути в `client/http_client.py`) (`AUD-32-01`).
  6. Починить падающий тест `tests/test_web_api.py::test_boss_58_availability_locks_and_reasons` (`web/routers/bosses.py:401`) и закрыть все новые контракты автотестами.
- **Ограничения:**
  - Не менять логику фронтенда `web/static/app.js` (бюджет `< 1200` строк должен остаться зеленым).
  - Не затрагивать файлы в `storage/`.
  - Не ослаблять существующие проверки авторизации и `TenantScopedAPIRoute`.

---

## 2. КОНФИГУРАЦИЯ

- Новые переменные окружения в `.env` не обязательны; при необходимости допустимы безопасные константы по умолчанию в коде:
  - `PRISON_MAX_SLEEP_SEC = 7200.0` (максимальный сон `PrisonWorker` при ожидании регенерации энергии, вместо жестких `300.0`).
  - `BOSS_ACTION_LOCK_TIMEOUT_SEC = 5.0` (таймаут ожидания `boss_worker._cycle_lock` для ручных действий из Mini App).
- Затрагиваемые файлы:
  - `core/runtime_registry.py`
  - `workers/fartovy_worker.py`, `client/api/katala.py`, `workers/boss/summon.py`, `workers/routine_worker.py`, `web/routers/games.py`, `web/routers/bosses.py`
  - `workers/boss_worker.py`, `workers/boss/melee.py`, `workers/boss/rewards.py`
  - `workers/prison_worker.py`, `core/scheduler.py`
  - `web/deps.py`, `client/api/raids.py`, `web/routers/assets.py`
  - `client/auth_provider.py`, `client/http_client.py`
  - `RELEASE_NOTES.md` (метка `<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Единая блокировка трат валюты `currency_tx_lock` (`AUD-31-01`, `P0`)

1. В `AccountRuntime` (`core/runtime_registry.py`) добавить per-account поле:
   ```python
   currency_tx_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
   ```
   Также добавить вспомогательную функцию получения лока для аккаунта (например, `get_account_currency_lock(account_id: int) -> asyncio.Lock`), которая берет `runtime.currency_tx_lock` из `runtime_registry` (с безопасным fallback на per-account `asyncio.Lock` в словаре, если вызов происходит в изолированном юнит-тесте без полного `AccountRuntime`).
2. Обернуть в `async with get_account_currency_lock(account_id):` **весь критический участок** (чтение баланса до -> мутирующий запрос в игру -> чтение/проверка баланса после) во всех точках траты рублей/валюты и срабатывания гардов:
   - `workers/fartovy_worker.py` (цикл крутки Фартового с `rubles_before` / `rubles_after` и `trip_game_guard`);
   - `client/api/katala.py` (проверка баланса до/после игры в Каталу и `katala_guard`);
   - `workers/boss/summon.py` (автодокуп ключей босса за рубли/бумагу);
   - `workers/routine_worker.py` (операции, списывающие валюту, включая `roll_kolsik` / покупки);
   - `web/routers/bosses.py` (ручная покупка ключей / платного оружия, если тратит рубли);
   - `web/routers/games.py` (ручные запуски Фартового, Каталы, Колеса, Покера, если затрагивают рубли).
3. Проверить, чтобы нигде не было вложенного повторного захвата `currency_tx_lock` (исключить deadlock: если метод A вызывает метод B, блокировка должна браться на внешнем уровне или через явный флаг/неблокирующий хелпер).
4. **Важно:** во время удержания `currency_tx_lock` не держать открытую `AsyncSession` к БД на время HTTP-запросов.

### 3.2. Синхронизация боссов и железный сброс КД рукопашки (`AUD-31-02`, `AUD-31-03`, `P1`)

1. **Сброс КД рукопашки при любом завершении боя (`AUD-31-02`):**
   - Вынести в `workers/boss/melee.py` (и/или метод `BossWorker.on_boss_session_finished(session_id: Optional[str] = None)`) единую функцию очистки состояния рукопашки для аккаунта:
     - очищает все записи в `_MELEE_COOLDOWN_BY_ACCOUNT` для данного `account_id`;
     - вызывает `bw._reset_melee_fight_state(session_id)`.
   - Гарантированно вызывать эту очистку в **четырех** местах:
     1) при победе/завершении внутри `trigger_auto_melee` (`workers/boss/melee.py`);
     2) после успешного сбора награды в `_claim_pending_rewards` (`workers/boss/rewards.py`);
     3) после успешного ручного сбора награды в `action_boss_claim` (`web/routers/bosses.py`);
     4) в `BossWorker.run_cycle()` (`workers/boss_worker.py`), когда обнаружен переход из состояния «активный бой был» в `active_boss is None` (например, босса добил друг или бой завершился по таймауту).
2. **Защита ручных действий с боссом через `boss_worker._cycle_lock` (`AUD-31-03`):**
   - В `web/routers/bosses.py` для мутирующих эндпоинтов `action_boss_hit`, `action_boss_start`, `action_boss_claim`:
     - получать `boss_worker` текущего аккаунта из runtime/registry;
     - захватывать `boss_worker._cycle_lock` с таймаутом `BOSS_ACTION_LOCK_TIMEOUT_SEC` (через `asyncio.wait_for(lock.acquire(), timeout=...)` с обязательным `lock.release()` в `finally`).
     - если лок занят дольше таймаута (воркер прямо сейчас выполняет удар/забор награды), возвращать аккуратный HTTP `409 Conflict` с понятным текстом на русском (`"Босс сейчас обрабатывается фоновым модулем, повторите через пару секунд"`), не допуская параллельного удара и ошибки «Удар еще на перезарядке».
   - При наличии `boss_worker is None` (например, в изолированных API-тестах с моками) сохранять штатную работу без падения.

### 3.3. Снятие искусственного лимита сна 300с в `PrisonWorker` (`AUD-31-04`, `P2`)

1. В `workers/prison_worker.py` (около строк `688-699`) и `core/scheduler.py` (`reschedule_prison_in`, около строк `269-280`):
   - убрать жесткое обрезание `min(..., 300.0)` при планировании ожидания накопления энергии;
   - использовать верхнюю границу `PRISON_MAX_SLEEP_SEC = 7200.0` (2 часа), чтобы при расчете, например, `3600` секунд до следующего этапа воркер ставил таймер на `3600` секунд (с минимальным порогом, как и раньше, чтобы не крутиться в tight-loop), а не просыпался вхолостую каждые 5 минут.
2. Убедиться, что существующие триггеры досрочного пробуждения (`trigger_prison_now` / ручной запуск из Mini App / изменение настроек ходок) корректно перепланируют задачу и будят `PrisonWorker` немедленно, не дожидаясь длинного таймера.

### 3.4. Multi-Tenant изоляция кэша, 404-кулдаунов и защита CDN-прокси (`AUD-34-01`, `AUD-34-02`, `AUD-34-03`)

1. **`web/deps.py` (`AUD-34-01`, `P1`):**
   - В `_SingleFlightCache.invalidate(...)` запретить кросс-аккаунтную инвалидацию по умолчанию: добавить обязательный параметр `account_id: Optional[int] = None` (или требовать `account_id` для всех per-account доменов, таких как `boss`, `profile`, `prisons`, `social`, `state`, `menyala` и т.д.).
   - Найти **все** вызовы `_flight_cache.invalidate(...)` во всем проекте (`web/`, `workers/`, `core/`) и передать в них конкретный `account_id`, чтобы мутация в Аккаунте A сбрасывала ключи кэша только для Аккаунта A и никогда не затрагивала Аккаунт B.
   - При формировании ключей в `_SingleFlightCache` гарантировать единый детерминированный формат, по которому можно точно матчить `account_id` (например, `f"{domain}:{account_id}:..."` или явный префикс `acc:{account_id}:`).
2. **`client/api/raids.py` (`AUD-34-02`, `P2`):**
   - На строке ~61 (`_DUNGEON_ENDPOINT_COOLDOWNS`) заменить глобальный ключ `(0, endpoint_name)` на per-account ключ `(self.account_id, endpoint_name)` (получать `account_id` из клиента/инициализатора `RaidsAPI`).
   - Убедиться, что 404-кулдаун на эндпоинте рейда для одного аккаунта никак не блокирует этот эндпоинт для других аккаунтов.
3. **`web/routers/assets.py` (`AUD-34-03`, `P2`):**
   - В `_get_asset_client()` явно задать `follow_redirects=False`.
   - В `proxy_game_asset` усилить валидацию входного пути:
     - строгая проверка регулярным выражением (допустимы только безопасные относительные сегменты пути, без `..`, `\`, `://`, `#`, `?`, управляющих символов);
     - кодирование каждого сегмента пути через `urllib.parse.quote(segment, safe="")` перед сборкой итогового CDN URL;
     - если upstream CDN вернул `3xx` редирект, не следовать за ним автоматически и возвращать `404` / `502`.

### 3.5. HTTP/2 Recovery в `AuthProvider` и `GameHttpClient` (`AUD-32-01`, `P1`)

1. В `client/auth_provider.py` (`_get_client`, методы refresh и login):
   - добавить обработку `httpx.LocalProtocolError` и `httpx.RemoteProtocolError` (включая кейс `RECV_PING in state ConnectionState.CLOSED`): при возникновении протокольной ошибки закрывать и обнулять `self._http_client = None`, делать короткую паузу с джиттером (`0.2-0.5` с) и выполнять **1 безопасный повтор** запроса refresh/login на свежем клиенте.
2. В `client/http_client.py`:
   - проверить, что при `httpx.LocalProtocolError` / `httpx.RemoteProtocolError` на идемпотентных `GET`-запросах и auth-вызовах всегда происходит сброс/пересоздание клиента и ретрай (не ломая защиту `allow_retry_on_ambiguous=False` для неидемпотентных трат валюты - для них клиент тоже должен сбрасываться в `None`, чтобы следующий запрос шел по живому соединению, но сам опасный POST повторно не дублировался).

### 3.6. Исправление падающего теста `test_boss_58_availability_locks_and_reasons`

1. Проверить причину падения `tests/test_web_api.py::test_boss_58_availability_locks_and_reasons` (`AttributeError: 'coroutine' object has no attribute 'get'` в `web/routers/bosses.py:401` при работе с `weapon_stats`).
2. Определить, является ли это реальным багом в `web/routers/bosses.py:401` (отсутствует `await` перед async-функцией) или ошибкой мока в `tests/test_web_api.py` (`AsyncMock` вместо `MagicMock` / возврата dict), и корректно исправить первопричину.

---

## 4. ТЕСТИРОВАНИЕ

Создать новый тестовый файл `tests/test_sprint1_stability_and_isolation.py` (и/или дополнить профильные тесты), покрывающий все внедренные контракты:

1. **Гонка `currency_tx_lock` (`AUD-31-01`):**
   - Тест, моделирующий одновременный запуск `FartovyWorker` (крутка с проверкой `rubles_before` -> `rubles_after`) и параллельную покупку ключа (`buy_key`, списывающую 6 рублей) на одном аккаунте: благодаря `currency_tx_lock` операции выполняются строго последовательно, `game_guard_fartovy` **не срабатывает** (`OK`).
   - Тест, подтверждающий, что реальная неожиданная трата рублей внутри самой крутки Фартового по-прежнему триггерит `game_guard_fartovy`.
2. **Сброс КД рукопашки и блокировка босса (`AUD-31-02`, `AUD-31-03`):**
   - Тест: `_MELEE_COOLDOWN_BY_ACCOUNT` гарантированно очищается при вызове `_claim_pending_rewards` (`workers/boss/rewards.py`), `action_boss_claim` (`web/routers/bosses.py`) и при переходе `active_boss` в `None` в `BossWorker.run_cycle()`.
   - Тест: ручной вызов `action_boss_hit` ждет освобождения `boss_worker._cycle_lock` и возвращает `409 Conflict` при истечении таймаута, не отправляя параллельный удар в `boss_api.hit_boss`.
3. **Сон `PrisonWorker` (`AUD-31-04`):**
   - Тест: при времени восстановления энергии `1800` секунд `reschedule_prison_in` / `PrisonWorker` планирует сон на `~1800` секунд (а не обрезает до `300.0`), но ограничивает сверху `PRISON_MAX_SLEEP_SEC`.
4. **Изоляция кэша и рейдов + защита `assets.py` (`AUD-34-01`, `AUD-34-02`, `AUD-34-03`):**
   - Тест: `_flight_cache.invalidate("boss", "profile", account_id=1)` сбрасывает записи только аккаунта `1` и **не трогает** кэш аккаунта `2`.
   - Тест: 404 на эндпоинте в `RaidsAPI` для аккаунта `1` ставит cooldown только для `(1, endpoint)` и не блокирует аккаунт `2`.
   - Тест: `web/routers/assets.py` использует `follow_redirects=False` и отклоняет пути с `..`, `?`, `#`, `http://`.
5. **HTTP/2 recovery в `AuthProvider` (`AUD-32-01`):**
   - Тест: при первом `httpx.LocalProtocolError("Invalid input ConnectionInputs.RECV_PING in state ConnectionState.CLOSED")` во время `refresh` клиент `AuthProvider` закрывается/пересоздается и повторная попытка успешно возвращает свежий токен.
6. **Регрессия:**
   - `tests/test_web_api.py::test_boss_58_availability_locks_and_reasons` проходит.
   - Тесты бюджета `app.js` и безопасности проходят без регрессий.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Реализовать `currency_tx_lock` в `core/runtime_registry.py` и обернуть все критические участки трат валюты и проверки гардов (`fartovy_worker.py`, `katala.py`, `summon.py`, `routine_worker.py`, `web/routers/bosses.py`, `web/routers/games.py`).
- [ ] Реализовать централизованный сброс КД рукопашки (`workers/boss/melee.py`, `rewards.py`, `boss_worker.py`, `web/routers/bosses.py`) и защиту ручных boss-эндпоинтов через `boss_worker._cycle_lock` с таймаутом и `409 Conflict`.
- [ ] Снять потолок `300.0` секунд в `workers/prison_worker.py` и `core/scheduler.py` (`reschedule_prison_in`), заменив его на `PRISON_MAX_SLEEP_SEC`.
- [ ] Исправить кросс-аккаунтную инвалидацию в `web/deps.py` (обновить все вызовы `_flight_cache.invalidate`), изолировать 404-кулдаун в `client/api/raids.py` по `account_id` и усилить `web/routers/assets.py` (`follow_redirects=False` + строгая валидация пути).
- [ ] Добавить recovery от `LocalProtocolError` / `RemoteProtocolError` в `client/auth_provider.py` и проверить сброс клиента в `client/http_client.py`.
- [ ] Починить `tests/test_web_api.py::test_boss_58_availability_locks_and_reasons`.
- [ ] Написать автотесты в `tests/test_sprint1_stability_and_isolation.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
- [ ] Запустить целевые и регрессионные тесты и убедиться, что все проверки зеленые:

```bash
python -m pytest tests/test_sprint1_stability_and_isolation.py -v
python -m pytest tests/test_web_api.py::test_boss_58_availability_locks_and_reasons -v
python -m pytest tests/ -k "security or isolation or auth or guard" -q
python -m pytest tests/ -k "boss or prison or scheduler or cache or memory" -q
python -m pytest tests/test_phase2d_frontend_modules.py tests/test_versioning.py -q
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`) и убедиться через `git status`, что `storage/` не затронута.