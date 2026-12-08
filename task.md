# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОПТИМИЗАЦИЯ `BossWorker` (ТОЛЬКО `daily_limit_reached`), ОБРАБОТКА `HTTP 429` И УСКОРЕНИЕ ФРОНТЕНДА

Ты выступаешь в роли Senior Principal Full-Stack инженера (Python 3.10/3.11 / FastAPI / APScheduler / SQLAlchemy 2.0 / PostgreSQL 18 / Vanilla JS / CSS / Pytest).

**Контекст текущего состояния (`ObwakBot`, `v3.21.2`, 8 активных аккаунтов, `626 passed`):**
- По результатам глубокого аудита выявлены три точечных узких места:
  1. **Холостые запросы `BossWorker` при исчерпанном дневном лимите (`daily_limit_reached`):** аккаунты, у которых все выбранные боссы уже выбили дневной лимит (`7/7`, `3/3`, `2/2`), продолжают каждую минуту отправлять 4 запроса `GET /api/boss/list?categoryId=1..4` (за 10 минут на 8 аккаунтах уходит `~65 req/min` только на `bootstrap` + `boss/list`).
  2. **Ошибка `HTTP 429 Too Many Requests` в `RoutineWorker`:**
     ```text
     [НОВАЯ ОШИБКА] workers.routine_worker
     Ошибка при сборе подогревов: Client error '429 Too Many Requests' for url '[https://oldprison-prod.luckygem.online/api/podogrev/collect/all](https://oldprison-prod.luckygem.online/api/podogrev/collect/all)'
     ```
     Кратковременный `429` от игрового сервера пробивается в `ERROR`-алерт Telegram вместо мягкого backoff-ретрая и логирования на уровне `WARNING`.
  3. **Просадка FPS и лишняя нагрузка на фронтенде:** тяжелые `backdrop-filter: blur(8-10px)` на постоянно видимой шапке и карточках в мобильном WebView, лишние перезаписи `innerHTML` в `bosses_prisons.js`, фоновый `requestAnimationFrame` в `fitting_room.js` при скрытой вкладке, лишний вызов `loadUnifiedRaidsPlayers()` при неактивной вкладке рейдов и синхронное чтение `index.html` с диска на каждый запрос в `web/app.py`.

**Жесткие ограничения и принцип неприкосновенности логики:**
- **НЕЛЬЗЯ замедлять систему искусственно:** запрещено смещать или растягивать рабочие интервалы воркеров (`BOSS_IDLE_INTERVAL_SEC`, `BOSS_FAST_INTERVAL_SEC`, `ROUTINE_INTERVAL`, и т.д.) ради снижения нагрузки за счет уменьшения активности бота. Все модули должны работать так же оперативно и точно, как раньше.
- **СТРОГОЕ правило для `BossWorker`:** оптимизация пропуска `GET /api/boss/list` применяется **ИСКЛЮЧИТЕЛЬНО** к боссам/очередям, у которых подтвержден **`daily_limit_reached`** на текущие сутки МСК. **КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО** кэшировать или пропускать проверку боссов, у которых не хватает ключей (`auto_buy_disabled` / `missing_keys`): ключ может появиться в любой момент (игрок открыл баул, получил награду, купил ключ вручную), и бот обязан увидеть его и призвать босса без задержки.
- При изменении JS/CSS в `web/static/` проверить и при необходимости синхронизировать версию кэша статики (`ASSET_VERSION` / `sw.js`) согласно существующим тестам фронтенда. Файл `version.json` НЕ изменять!
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` и рекомендованном commit-сообщении использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без технических терминов (`test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Точечная оптимизация `BossWorker` (только `daily_limit_reached`)
1. В `workers/boss_worker.py` (и при необходимости `workers/boss/summon.py`) вести легковесный in-memory кэш исчерпания дневного лимита для каждого аккаунта:
   - Фиксировать факт, что **все** включенные/доступные боссы в текущей конфигурации/очереди аккаунта (с учетом активного пресета) уперлись строго в **`daily_limit_reached`** в текущие сутки МСК (`today_msk = YYYY-MM-DD`).
   - Если хотя бы один босс в очереди пропущен по **любой другой причине** (не хватает ключей / `auto_buy_disabled`, временный кулдаун, ошибка и т.д.) - кэш `all_daily_limits_reached` **НЕ выставляется**, и `BossWorker` продолжает штатно проверять `get_boss_list` на каждом цикле, чтобы мгновенно подхватить появившийся ключ.
   - Когда `all_daily_limits_reached == True` для текущего `today_msk` и текущей сигнатуры конфига/пресета:
     - `BossWorker` **все равно** выполняет штатную проверку активного боя (`bootstrap`), чтобы не пропустить бой, запущенный игроком вручную в игре (и штатно отрабатывать рукопашку/добивание/сбор награды);
     - но если активного боя и незабранной награды нет - **пропускает 4 запроса `GET /api/boss/list?categoryId=1..4`** до сброса кэша.
   - **Обязательные триггеры мгновенного сброса кэша:**
     - наступление новых суток по МСК (`00:00 MSK`, смена `today_msk`);
     - изменение настроек боссов (`PATCH /api/v1/config`) или переключение/активация пресета боссов;
     - ручной запуск проверки (`force_manual=True`) или ручной призыв/сбор награды босса.
2. Интервалы планировщика `APScheduler` для `BossWorker` не растягивать и не ломать.

### 1.2. Штатная обработка `HTTP 429 Too Many Requests`
1. Проверить обработку `HTTP 429` в `client/http_client.py`, `core/server_health.py` и `workers/routine_worker.py`:
   - В `client/http_client.py`: при получении `HTTP 429` от игрового сервера выполнять аккуратный однократный (или до 2 попыток) асинхронный retry с паузой (учитывать заголовок `Retry-After`, ограниченный безопасным потолком `1.0-3.0` сек, либо короткий backoff `1.0-2.0` сек + jitter) без блокировки `event loop`.
   - В `core/server_health.py`: включить `HTTP 429` в `is_transient_upstream_error` (не ломая существующую логику `ServerHealthMonitor` и `RateLimit`/circuit breaker там, где `429` обрабатывается отдельно, например в `FriendOutreachWorker`), чтобы разовые `429` через `log_upstream_exception` логировались на уровне `WARNING`, а не `ERROR`.
   - В `workers/routine_worker.py`: перевести обработчик ошибок сбора подогревов (`/api/podogrev/collect/all`) и соседних сетевых вызовов на `log_upstream_exception`, чтобы кратковременный `429` не слал ложные `ERROR`-алерты в Telegram.

### 1.3. Ускорение фронтенда и кэширование HTML
1. **Снижение GPU-нагрузки (`web/static/styles.css`, `web/static/theme_winter.css`):**
   - Облегчить или убрать `backdrop-filter: blur(...)` на постоянно видимом `.hud-header` и на мобильных экранах (`@media (max-width: 768px)`), заменив его на плотный полупрозрачный фон с сохранением полной визуальной целостности зимней и базовой тем.
2. **Точечный DOM-diff и защита от лишних запросов (`web/static/js/bosses_prisons.js`, `web/static/js/live_sse.js`):**
   - В `bosses_prisons.js` (`renderPrisonsData`, `renderBuffs` и аналогичных списках карточек) перед перезаписью `el.innerHTML = html` сравнивать с предыдущим рендером (например, через `el.dataset.renderSig` или `if (el.innerHTML !== html)`), чтобы не перестраивать DOM впустую на каждом SSE-событии.
   - В `live_sse.js`: вызывать `loadUnifiedRaidsPlayers()` при событиях `outreach` / `active_players` только если секция рейдов реально активна (например, `#sec-raids` имеет класс `.active`), а не просто существует в DOM.
3. **Остановка холостого `requestAnimationFrame` (`web/static/js/fitting_room.js`):**
   - При `document.hidden === true` полностью останавливать планирование `requestAnimationFrame(renderFrame)` (не вызывать `requestAnimationFrame` внутри `if (document.hidden)`), а при возврате на вкладку (`visibilitychange`, когда `!document.hidden` и модалка Примерочной открыта) штатно возобновлять рендер.
4. **Кэширование `index.html` в памяти (`web/app.py`):**
   - В `web/app.py` кэшировать прочитанный `index.html` (и `admin/index.html`, если тоже читается с диска) в памяти по `(path, mtime)` вместо синхронного `read_text()` на каждый HTTP-запрос.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `workers/boss_worker.py` (и при необходимости `workers/boss/summon.py`, роутеры конфигурации/боссов для сброса кэша при изменении настроек) - кэширование `all_daily_limits_reached` строго по `daily_limit_reached` на текущие сутки МСК.
- `client/http_client.py` - мягкий короткий backoff-ретрай при `HTTP 429`.
- `core/server_health.py` и `workers/routine_worker.py` - классификация транзиентного `HTTP 429` и логирование через `log_upstream_exception` (`WARNING` вместо `ERROR`).
- `web/app.py` - in-memory кэш `index.html` / `admin/index.html` с проверкой `mtime`.
- `web/static/styles.css`, `web/static/theme_winter.css` - оптимизация `backdrop-filter` на `.hud-header` и мобильных экранах.
- `web/static/js/bosses_prisons.js`, `web/static/js/live_sse.js`, `web/static/js/fitting_room.js` - DOM-diff, проверка активной вкладки для рейдов, честная пауза `rAF` при `document.hidden`.
- `web/static/sw.js` / `ASSET_VERSION` (если требуется тестами при изменении статики).
- `tests/` - регрессионные тесты на все пункты.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Кэш `daily_limit_reached` в `BossWorker`
```text
BossWorker.run(force_manual=False):
  ├── 1. GET /api/boss/bootstrap (всегда: ловит ручные бои, добивание, сбор наград)
  ├── 2. Если есть активный бой или незабранная награда -> штатная обработка боя/награды
  └── 3. Перед авто-призывом:
        ├── Вычисляем (today_msk, config_signature)
        ├── Если НЕ force_manual AND кэш[account_id] == (today_msk, config_signature, all_daily_limit=True):
        │     └── Пропускаем 4x GET /api/boss/list (лог DEBUG), выходим из цикла
        └── Иначе:
              ├── Выполняем штатный GET /api/boss/list и оценку очереди боссов
              ├── Если очередь непустая И КАЖДЫЙ кандидат пропущен строго с reason == "daily_limit_reached":
              │     └── Сохраняем кэш (today_msk, config_signature, all_daily_limit=True)
              └── Если есть хотя бы 1 пропуск по ключам (auto_buy_disabled / missing_keys) или иной причине:
                    └── Кэш НЕ сохраняем (удаляем старый), чтобы мгновенно подхватить новые ключи
```

### 3.2. Обработка `HTTP 429`
```text
GameHttpClient._execute_request():
  └── При status_code == 429:
        ├── Если attempt < max_429_retries (1-2):
        │     └── await asyncio.sleep(min(retry_after_or_backoff, 3.0)) -> повтор запроса
        └── Если 429 сохраняется -> пробрасываем HTTPStatusError
              └── core/server_health.is_transient_upstream_error(exc) == True
                    └── workers/routine_worker.py -> log_upstream_exception -> WARNING (без ERROR-алерта)
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Ускорена работа интерфейса на мобильных устройствах, снижена лишняя нагрузка при достижении суточных лимитов боссов и улучшена устойчивость к временным ограничениям сервера игры.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (например, `tests/test_perf_and_boss_daily_cache.py`):**
   - **`BossWorker` (`daily_limit_reached`):**
     - Если все настроенные боссы в очереди уперлись в `daily_limit_reached`, первый цикл запрашивает `get_boss_list`, а второй цикл в те же сутки МСК пропускает `get_boss_list` (но по-прежнему вызывает `bootstrap`).
     - Если хотя бы один босс пропущен из-за нехватки ключей (`auto_buy_disabled`), `get_boss_list` **НЕ кэшируется** и вызывается повторно на следующем цикле.
     - При смене суток МСК, изменении конфига/пресета или `force_manual=True` кэш сбрасывается и `get_boss_list` вызывается снова.
   - **`HTTP 429` в `http_client` и `RoutineWorker`:**
     - При первом ответе `429` и втором `200` `GameHttpClient` успешно завершает запрос после короткой паузы.
     - При устойчивом `429` на `/api/podogrev/collect/all` `RoutineWorker` логирует `WARNING` (0 записей `ERROR`) и не падает.
   - **Кэш HTML в `web/app.py`:**
     - Повторный запрос к `/` отдает HTML из памяти без повторного чтения файла, а при изменении `mtime` обновляет кэш.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/app.js`
   - `node --check web/static/js/bosses_prisons.js`
   - `node --check web/static/js/live_sse.js`
   - `node --check web/static/js/fitting_room.js`
   - `node --check web/static/sw.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Оптимизация `BossWorker`**:
  - Реализовать кэш `all_daily_limits_reached` строго для `daily_limit_reached` (с проверкой `today_msk` + `config_signature` и запретом кэширования при нехватке ключей / `auto_buy_disabled`).
  - Добавить инвалидацию кэша при `force_manual=True`, ручном призыве и изменении конфига/пресета.
- [ ] **Шаг 2. Обработка `HTTP 429`**:
  - Добавить аккуратный backoff-ретрай на `429` в `client/http_client.py`.
  - Добавить `429` в `is_transient_upstream_error` (`core/server_health.py`) и перевести обработку ошибок подогревов и сетевых вызовов в `workers/routine_worker.py` на `log_upstream_exception`.
- [ ] **Шаг 3. Ускорение фронтенда и `web/app.py`**:
  - Облегчить `backdrop-filter` на `.hud-header` и мобильных экранах в `web/static/styles.css` и `web/static/theme_winter.css`.
  - Добавить DOM-diff в `web/static/js/bosses_prisons.js`, проверку активности `#sec-raids` в `web/static/js/live_sse.js` и честную остановку `rAF` при `document.hidden` в `web/static/js/fitting_room.js`.
  - Добавить mtime-кэширование `index.html` (и `admin/index.html`) в `web/app.py`.
  - Проверить актуальность `ASSET_VERSION` / `sw.js`, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
- [ ] **Шаг 4. Тесты и отчет**:
  - Написать и прогнать новые тесты, проверить JS через `node --check` и выполнить полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/js/bosses_prisons.js
node --check web/static/js/live_sse.js
node --check web/static/js/fitting_room.js
node --check web/static/sw.js
python -m pytest -v tests/test_perf_and_boss_daily_cache.py tests/test_boss_worker.py tests/test_routine_worker.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```