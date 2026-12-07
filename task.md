# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СНИЖЕНИЕ НАГРУЗКИ И ЗАЩИТА ОТ `HTTP 429`/`500` НА 5+ АККАУНТАХ, ФИЛЬТР ШУМА `aiogram.dispatcher`, ДОЧИСТКА `accept_friend` (5000) И ИСПРАВЛЕНИЕ `open_all_bonus_boxes_first` / `collection/vparit`

Ты выступаешь в роли Senior Principal Backend & SRE инженера (Python 3.10/3.11 / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Asyncio / HTTPX / Pytest).

**Контекст текущего состояния (`ObwakBot`, `v3.19.1`, `605 passed`):**
- Платформа отработала `23ч 15м` в многопользовательском режиме уже на **5 активных аккаунтах** (`#1`, `#3`, `#5`, `#7`, `#12`, +2 в `pending_auth`), база игроков выросла до `6 631 / 6 631` (100% обогащения), общая успешность действий - `99.2%`, по боссам - `100.0%`, все 8 предохранителей в `OK`, спам `/api/sani/*` полностью устранен.
- По результатам аудита суточных логов и алертов второго бота выявлены 4 конкретные группы проблем, усиливающиеся с ростом числа аккаунтов:
  1. **Всплески `HTTP 429` и необработанный `HTTP 500`:**
     - Аккаунты `#3`, `#5` и `#7` одновременно запускают `Global Candidate Discovery` и в 3 параллельных потока сканируют бригады (`/api/guild/*/members` по 3-4 запроса/с с одного IP), а `GET /api/boss/bootstrap` уходит каждые 2-3с (местами парами в одну миллисекунду).
     - В итоге проскакивают `HTTP 429 Too Many Requests` на `/api/player/init`, `/api/sani/race/start` и `/api/slots-game/spin`, причем `POST /api/v1/fartovy/spin` (`web/routers/games.py:249` -> `client/api/fartovy.py:181`) падает с необработанным `HTTP 500` и traceback в `web.app`.
  2. **Шумные алерты `aiogram.dispatcher` в Telegram-наблюдателе:** 6 из 9 уведомлений за сутки - одиночные транзиентные обрывы long-polling (`Connection reset by peer`, `Bad Gateway`, `TelegramRetryAfter 5s` на `GetUpdates`), после которых бот сам восстанавливается за секунды.
  3. **Повторяющиеся ошибки `accept_friend` (лимит 5000 друзей) в `ActionLog`:** у аккаунта `#1` в `08:17`, `08:18`, `08:19` и `08:26` снова записались 4 ошибки `accept_friend` (`У этого игрока уже максимальное количество друзей (5000)`), значит один из путей автоприема все еще пишет ошибку в `ActionLog` и не ставит 24ч skip-кэш.
  4. **Два точечных бага из логов:**
     - `POST /api/slots-game/bonus/open-box` вернул `HTTP 400: {"success":false,"error":"open_all_bonus_boxes_first"}` (аккаунт `#3`, `14:37:52`).
     - `exchange_collection` 4 раза подряд упал с `HTTP 404 (/api/collection/vparit)` у аккаунта `#12` (`01:59`).

**Жесткие ограничения и правила безопасности:**
- **Ничего не сломать в базовой логике:** не менять логику автоочереди боссов (`boss_queue_cursor`), лимиты и антибан-защиту (`OutreachRateGuard`, fail-closed покупки ключей), логику локального таймера «Санок», `StatusGuard` и многопользовательскую изоляцию по `account_id`.
- **Не трогать клиентский Mini App и `version.json`:** файлы `web/static/*`, `core/version.py` и `version.json` в этой задаче не изменяются.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания БД, кэша, воркеров, админ-панели, логов и внутренней архитектуры (обязательно проверить `test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях, текстах, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Глобальная координация Discovery, дедупликация `boss/bootstrap` и чистая обработка `HTTP 429`
1. **Глобальный lock и rate-control для `Global Candidate Discovery` (`client/api/raids.py`, `workers/friend_outreach_worker.py`):**
   - Добавить глобальный `asyncio.Lock` (`_GLOBAL_DISCOVERY_LOCK`) и минимальный глобальный интервал между циклами сканирования бригад (например, `180-300` секунд на весь процесс), чтобы в любой момент времени бригады сканировал **строго один аккаунт**, а остальные тихо пропускали тик, если общий проход уже идет или только что завершился.
   - Это полностью уберет 3-5-кратное наложение `/api/guild/*/members` с одного IP при росте числа аккаунтов.
2. **Аудит и дедупликация частых `GET /api/boss/bootstrap` (`client/api/boss.py`, `workers/boss_worker.py`, `core/state_hub.py`):**
   - Найти источник дублирующих запросов `GET /api/boss/bootstrap` (в логах видны пары запросов в одну миллисекунду и опросы каждые 2-3с).
   - Внедрить per-account single-flight (`asyncio.Lock`) и короткое TTL-окно кэширования (например, `3-5` секунд для `force=False`) на `get_bootstrap`, чтобы параллельные вызовы от `BossWorker`, `LiveStateHub` и веб-роутеров шарили один актуальный ответ, не нарушая точность `force=True` при призыве/сборе наград.
3. **Единый обработчик `HTTP 429` в FastAPI (`web/app.py`, `web/routers/games.py`, `web/routers/profile.py`):**
   - Добавить в `web/app.py` глобальный `@app.exception_handler(httpx.HTTPStatusError)`:
     - если `exc.response.status_code == 429` -> возвращать клиенту корректный `JSONResponse(status_code=429, content={"detail": "Игровой сервер временно ограничил частоту запросов. Попробуйте через несколько секунд."})` с `WARNING`-логом (без `HTTP 500`, без traceback и без панического алерта `[HTTP 500]` в второго бота);
     - в `web/routers/profile.py` при `429` в `live profile gather` логировать на уровне `WARNING` (а не `ERROR`) и отдавать данные из кэша `StateHub`, если они есть.
   - Проверить `workers/sled_worker.py`: при `429` на `/api/sani/race/start` делать аккуратный backoff (перенос следующего запуска, без сброса опорной точки в спам).

### 1.2. Фильтрация одиночных транзиентных обрывов `aiogram.dispatcher` (`core/admin_observer.py`)
- В `core/admin_observer.py` (в обработчике перехвата логов `ERROR`) добавить умный фильтр для логгера `aiogram.dispatcher`:
  - одиночные сетевые сбои `GetUpdates` (`TelegramNetworkError`, `TelegramServerError`, `TelegramRetryAfter`, `Connection reset by peer`, `ServerDisconnectedError`, `Bad Gateway`) не отправлять мгновенно в Telegram;
  - вести счетчик таких ошибок в скользящем окне (например, `5` минут): отправлять алерт в второго бота **только если** сбоев накопилось `>= 3` за `5` минут (с последующим cooldown, как у остальных алертов);
  - все реальные ошибки (`aiogram.dispatcher` прочих типов, `web.app`, `apscheduler` и др.) продолжают доставляться без задержки.

### 1.3. Полное устранение записей `accept_friend` (лимит 5000) в `ActionLog` (`workers/social_worker.py`, `client/api/social.py`, `core/scheduler.py`)
- Провести аудит **всех** точек, откуда вызывается `accept_friend_request` (включая `Fast Friend Requests Check`, `SocialWorker.run_cycle` и `SocialAPI.accept_friend_request`):
  - найти, где именно `У этого игрока уже максимальное количество друзей (5000)` все еще попадает в `ActionLog` с `success=False` (у аккаунта `#1` в `08:17`, `08:18`, `08:19`, `08:26`);
  - гарантировать, что **во всех** путях вызова ответ о лимите `5000` друзей распознается до записи ошибки в `ActionLog`, отправитель помещается в per-account 24-часовой skip-кэш (и/или заявка аккуратно отклоняется, если так безопасно по логике), а в лог пишется тихий `INFO` - `0` записей об ошибке в `ActionLog`.

### 1.4. Исправление двух точечных багов: Фартовый (`open_all_bonus_boxes_first`) и обмен коллекций (`404 /api/collection/vparit`)
1. **Фартовый (`workers/fartovy_worker.py`, `client/api/fartovy.py`):**
   - Проверить логику бонусной игры (`bonus/open-box`) в `workers/fartovy_worker.py` и `parsed_js/bundle.js`: почему сервер вернул `HTTP 400: {"success":false,"error":"open_all_bonus_boxes_first"}` (например, попытка открыть сундук/вызвать завершение или повторный индекс уже открытой коробки).
   - Исправить обработку активной бонус-игры так, чтобы воркер корректно открывал все оставшиеся закрытые коробки по порядку, не передавал уже открытый индекс и при получении `open_all_bonus_boxes_first` корректно перечитывал состояние бонуса вместо записи шумного `WARNING`.
2. **Обмен коллекций (`client/api/collection.py` / `client/api/routine.py`, `workers/routine_worker.py`):**
   - Проверить в `parsed_js/bundle.js` и коде клиента актуальный эндпоинт и payload для обмена коллекций (почему `POST /api/collection/vparit` вернул `HTTP 404` 4 раза подряд у аккаунта `#12`).
   - Исправить URL/метод или условие вызова (например, если в игре эндпоинт переименован или требуется проверка готовности/доступности коллекции перед обменом), чтобы `exchange_collection` не падал с `HTTP 404`.

---

## 2. КОНФИГУРАЦИЯ

### Проверяемые и изменяемые файлы
- `client/api/raids.py`, `workers/friend_outreach_worker.py` - глобальный `_GLOBAL_DISCOVERY_LOCK` и общий минимальный интервал между проходами Discovery.
- `client/api/boss.py`, `workers/boss_worker.py` - per-account single-flight и короткое TTL-окно для `get_bootstrap` (`force=False`).
- `web/app.py`, `web/routers/profile.py`, `web/routers/games.py`, `workers/sled_worker.py` - глобальный обработчик `httpx.HTTPStatusError` (`429`), мягкий fallback на кэш при `429`, чистый backoff в `SledWorker`.
- `core/admin_observer.py` - скользящее окно (`>= 3` за `5` мин) для транзиентных сетевых ошибок `aiogram.dispatcher`.
- `client/api/social.py`, `workers/social_worker.py`, `core/scheduler.py` - устранение записи `accept_friend` (5000) в `ActionLog` во всех путях автоприема (включая `Fast Friend Requests Check`).
- `workers/fartovy_worker.py`, `client/api/fartovy.py` - исправление обработки `open_all_bonus_boxes_first`.
- `client/api/routine.py` / `client/api/collection.py`, `workers/routine_worker.py` - исправление `404 /api/collection/vparit`.
- `tests/` - регрессионные тесты по каждому из 4 пунктов.
- `RELEASE_NOTES.md` - нейтральная пользовательская заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Схема стабилизации под 5+ аккаунтов
```text
1. Discovery (raids.py / friend_outreach_worker.py):
   └── _GLOBAL_DISCOVERY_LOCK + global cooldown (180-300s) -> строго 1 аккаунт сканирует бригады в один момент

2. Boss bootstrap (client/api/boss.py):
   └── Per-account single-flight lock + short TTL (3-5s для force=False) -> 0 дублей в одну миллисекунду

3. HTTP 429 в Web API (web/app.py / profile.py / games.py):
   └── httpx.HTTPStatusError(429) -> JSON HTTP 429 + WARNING (0 ложных HTTP 500 и 0 панических алертов)

4. AdminObserver (core/admin_observer.py):
   └── aiogram.dispatcher transient GetUpdates errors -> алерт только при >= 3 сбоях за 5 мин

5. Social / Fartovy / Collections:
   ├── accept_friend (5000) -> 24ч skip-кэш во всех точках вызова (вкл. Fast Friend Requests Check), 0 ошибок в ActionLog
   ├── fartovy bonus/open-box -> корректный выбор неоткрытых коробок без open_all_bonus_boxes_first
   └── collection exchange -> актуальный контракт из bundle.js без 404 /api/collection/vparit
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Повышена устойчивость к временным ограничениям игрового сервера, уточнена обработка бонусных игр, обмена коллекций и заявок в друзья.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты по всем 4 блокам:**
   - **Discovery lock:** два параллельных вызова `run_discovery_pass` от разных аккаунтов (`account 1` и `account 3`) не сканируют бригады одновременно - второй пропускает цикл по глобальному lock/cooldown.
   - **`boss/bootstrap` single-flight:** два одновременных вызова `get_bootstrap(force=False)` для одного аккаунта делают ровно `1` HTTP-запрос.
   - **Глобальный обработчик `429` (`web/app.py`):** при выбросе `httpx.HTTPStatusError(429)` из `POST /api/v1/fartovy/spin` FastAPI возвращает статус `429` (не `500`) и понятный JSON `detail`.
   - **Фильтр `aiogram.dispatcher` (`tests/test_admin_observer.py`):** 1-2 одиночных `TelegramNetworkError` (`Connection reset by peer`) не шлют алерт в Telegram; 3-й сбой за 5 минут отправляет алерт.
   - **`accept_friend` (5000) в `Fast Friend Requests Check` и `SocialWorker`:** ошибка лимита `5000` друзей не создает записей об ошибке в `ActionLog` и не дергает того же отправителя повторно в течение 24ч.
   - **Фартовый (`open_all_bonus_boxes_first`) и обмен коллекций (`exchange_collection`):** регрессионные тесты на корректный обход бонусных коробок и актуальный контракт обмена коллекций.
   - Нейтральность `RELEASE_NOTES.md`: `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
2. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика по коду и `parsed_js/bundle.js`**:
  - Проверить места вызова `run_discovery_cycle`, `get_bootstrap`, `accept_friend_request` (вкл. `Fast Friend Requests Check`), `bonus/open-box` и `/api/collection/vparit` (сверить с `parsed_js/bundle.js`).
- [ ] **Шаг 2. Реализация всех 4 блоков исправлений**:
  - Внедрить `_GLOBAL_DISCOVERY_LOCK` + cooldown, single-flight/TTL для `get_bootstrap`, глобальный обработчик `HTTP 429` в `web/app.py` и мягкий `WARNING` в `profile.py`, фильтр шума `aiogram.dispatcher` в `admin_observer.py`, полную защиту `accept_friend` (5000) во всех точках вызова, фиксы `fartovy_worker.py` и обмена коллекций.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `web/static/*`, `core/version.py` и `version.json`.
- [ ] **Шаг 3. Регрессионные тесты и финальная верификация**:
  - Добавить регрессионные тесты по каждому из 4 блоков и прогнать целевые и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете структурированно указать: 1) причины и фиксы по каждому из 4 блоков (включая точную причину `open_all_bonus_boxes_first` и `404 /api/collection/vparit`), 2) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_raids_api.py tests/test_friend_outreach_worker.py tests/test_boss_worker.py tests/test_admin_observer.py tests/test_sled.py tests/test_web_hardening.py
python -m pytest -q tests/
git status --short
```