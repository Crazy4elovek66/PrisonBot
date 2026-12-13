# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСТРАНЕНИЕ ПРОПУСКОВ APSCHEDULER, СПАМА `/api/player/init`, ЛОЖНОЙ БЛОКИРОВКИ КЛЮЧЕЙ НА `SESSION ALREADY ACTIVE`, `REWARD_PENDING` В ЗАРУБАХ И ЗАЩИТА БОНУСА В ФАРТОВОМ

Ты выступаешь в роли Senior Principal Backend & Reliability инженера (Python 3.11 / FastAPI / APScheduler / SQLAlchemy 2.0 Async / PostgreSQL 18 / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `755 passed`, 22 активных аккаунта на VPS 1 vCPU / 2 ГБ RAM, релиз сразу в прод `<!-- bump: patch -->`):**
- По итогам утреннего диагностического слепка (`11:22 МСК 13.12.2026`, аптайм `12ч 53м`, успешность `99.5%`, `Bot RSS` стабилен на `379-389 МБ`) выявлены 5 конкретных дефектов надежности, которые нужно устранить до перехода к разработке новых бета-фич:
  1. **Лавина пропусков задач планировщика APScheduler (> 1 100 предупреждений за 2.5 часа `09:03-11:21 МСК`):** массовые `Run time of job ... was missed by 1-4s` из-за дефолтного `misfire_grace_time=1` при кратковременных задержках event loop на 1 vCPU (Swap вырос до `1009.5 МБ`, `470` задач).
  2. **Минутный спам `HTTP 429` на `POST /api/player/init` (`99` раз подряд с `09:02:55` до `10:42:55`):** ровно раз в минуту при проверке автодокупа ключей (`Автодокуп ключей (босс ID=3 Махно): пропуск - insufficient_funds (have=105, need=12, reserve=300)`) воркер дергает `/api/player/init` впустую и ловит `429 Too Many Requests`.
  3. **Ложное срабатывание суточного блок-листа автодокупа ключей на `Session already active` (`workers/boss/summon.py`):** в `10:45:07` на Акк `#18` при авто-призыве Лютого запрос `start-attack` словил `429`, повторился и получил `HTTP 400: Session already active` (бой уже создался), после чего в `10:46:25` сработал `daily_blocklist_circuit_breaker` и заблокировал автодокуп ключей для Лютого до конца дня с причиной `HTTP 400: Session already active`.
  4. **Падение `ZarubyWorker` на `{"error":"reward_pending"}` (`workers/zaruby_worker.py`):** в `11:20:45` воркер вызвал `POST /api/zaruba/start` при незабранной награде за предыдущую зарубу и получил `HTTP 400 {"error":"reward_pending"}`.
  5. **Шквал `429` / `open_all_bonus_boxes_first` и дубль уведомления в бонусной игре «Фартовый» (`workers/fartovy_worker.py`, `client/api/fartovy.py`):** в `10:10:38-10:10:49` при открытии бонусных ящиков (`/api/slots-game/bonus/open-box`) прилетело `5` ошибок `429`, `3` ошибки `400 open_all_bonus_boxes_first`, а аккаунт `#44` получил два одинаковых уведомления `Фартовый: активен бонус Козёл!`.

**Жесткие ограничения:**
- **Никаких прокси-модулей** и никакого ослабления проверок безопасности.
- **Многопользовательская изоляция:** все кэши, кулдауны `insufficient_funds`, блок-листы ключей и дедупликация уведомлений строго per-account (`account_id`).
- **Бережность к VPS (1 vCPU / 2 ГБ RAM):** не увеличивать число задач в APScheduler и не добавлять лишние HTTP-запросы к игровому серверу.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки (без технического жаргона, без слов с подстрокой «лог» и без длинного тире).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Настройка `misfire_grace_time` и `coalesce` в APScheduler (`core/scheduler.py`)
1. Проверить инициализацию `AsyncIOScheduler` и все вызовы `add_job` в `core/scheduler.py`:
   - Задать разумные `job_defaults`:
     ```python
     job_defaults = {
         "coalesce": True,
         "max_instances": 1,
         "misfire_grace_time": 30,
     }
     ```
   - Убедиться, что для интервальных фоновых задач (`LiveStateHub`, `Boss Worker`, `Boss Preset Scheduler`, `Fast Friend Requests Check`, `Background Profile & Obshak Enrichment`, `Status Guard Worker`, `Friend Outreach Worker`, `Prison Worker`, `Routine Worker`, `Social Worker`, `ModuleRegistry`) нигде не задается жесткий `misfire_grace_time=1`, который вызывает массовые пропуски тиков при паузе в `1-4` секунды.
   - Для cron-задач (`00:00 МСК`) также обеспечить `misfire_grace_time >= 120` и `coalesce=True`, чтобы ни одна суточная задача не терялась при кратковременной нагрузке.

### 1.2. Устранение минутного спама `POST /api/player/init` при `insufficient_funds` (`workers/boss/summon.py`, `client/api/boss.py`, `core/state_hub.py`)
1. Найти место в `workers/boss/summon.py` (и смежных хелперах автодокупа ключей), откуда раз в минуту вызывается `POST /api/player/init` перед проверкой `insufficient_funds` (`have=105, need=12, reserve=300`).
2. Оптимизировать получение баланса перед автодокупом:
   - Приоритетно использовать свежий срез профиля из `LiveStateHub["profile"]` (если он моложе `60-90` секунд) или уже загруженный в текущем тике `BossWorker` профиль, не делая лишний `POST /api/player/init` на каждый тик.
   - Если проверка автодокупа для пары `(account_id, boss_id)` завершилась отказом `insufficient_funds` - кэшировать этот отказ (per-account) на короткий TTL (например, `5` минут) либо до момента, пока баланс в `LiveStateHub["profile"]` не вырастет выше `reserve + need`, чтобы воркер не дергал `POST /api/player/init` каждую минуту впустую.
   - При этом если у игрока реально прибавились рубли (обновился `LiveStateHub["profile"]`), автодокуп должен сработать без задержки.

### 1.3. Исключение `Session already active` из суточного блок-листа автодокупа ключей (`workers/boss/summon.py`)
1. Проверить в `workers/boss/summon.py`, при каких ошибках срабатывает `daily_blocklist_circuit_breaker` (суточная блокировка докупки ключей для босса).
2. Гарантировать, что транзиентные ошибки гонки состояния - в частности `Session already active`, `HTTP 429 Too Many Requests`, сетевые таймауты и `PENDING_REWARD` - **НИКОГДА** не заносят босса в суточный `daily_blocklist_circuit_breaker`:
   - При получении `Session already active` на этапе `start-attack` или автодокупа ключей корректно завершать попытку призыва как «бой уже активен» (не пробовать следующего босса вслепую и не блокировать текущего босса до конца дня).
   - В суточный блок-лист заносить только реальные жесткие отказы покупки ключа (например, недоступность покупки ключа для данного босса/режима, постоянный отказ покупки при прочих валидных условиях).

### 1.4. Автосбор `reward_pending` в `ZarubyWorker` (`workers/zaruby_worker.py`, `client/api/zaruby.py`)
1. Проверить цикл `ZarubyWorker` (`workers/zaruby_worker.py`) и API-клиент (`client/api/zaruby.py`):
   - Перед вызовом `POST /api/zaruba/start` проверять ответ `GET /api/zaruba/state` на наличие незабранной награды (например, `rewardPending` / `canClaim` / завершенный раунд с несобранной наградой) и забирать ее штатным методом сбора награды.
   - Если `POST /api/zaruba/start` все равно вернул `HTTP 400` с `reward_pending` (в теле ответа `error == "reward_pending"` или `code == "reward_pending"`):
     - вызвать штатный метод сбора награды зарубы;
     - выполнить **ровно 1 повторную попытку** `start`;
     - при повторной ошибке аккуратно завершить тик без необработанного исключения и без зацикливания.

### 1.5. Пауза между ящиками и дедупликация уведомления бонуса в «Фартовом» (`workers/fartovy_worker.py`, `client/api/fartovy.py`)
1. Проверить обработку бонусной игры («Козёл» / открытие ящиков `/api/slots-game/bonus/open-box`) в `workers/fartovy_worker.py` и `client/api/fartovy.py`:
   - Добавить мягкую паузу (`0.6-1.0с`) между последовательными вызовами `/api/slots-game/bonus/open-box`, чтобы не провоцировать `HTTP 429 Too Many Requests`.
   - Корректно обрабатывать ответ `HTTP 400` с `error == "open_all_bonus_boxes_first"`: не спамить повторами, а дооткрыть оставшиеся закрытые ящики (или синхронизировать состояние бонуса из `/api/slots-game/info`) с безопасным лимитом итераций.
   - Добавить per-account дедупликацию уведомления `Фартовый: активен бонус Козёл!` (по идентификатору/состоянию активного бонусного раунда или TTL-окну), чтобы пользователь не получал два одинаковых уведомления в одну секунду.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/scheduler.py` - `job_defaults` (`coalesce=True`, `misfire_grace_time=30`, `max_instances=1`) и проверка отсутствия жесткого `misfire_grace_time=1`.
- `workers/boss/summon.py` (и при необходимости `client/api/boss.py`) - чтение баланса из `LiveStateHub["profile"]` + per-account TTL-кулдаун при `insufficient_funds`; исключение `Session already active` / `429` / `PENDING_REWARD` из `daily_blocklist_circuit_breaker` и штатный выход при `Session already active`.
- `workers/zaruby_worker.py` (и при необходимости `client/api/zaruby.py`) - предпроверка и автосбор награды при `reward_pending` с 1 повтором `start`.
- `workers/fartovy_worker.py` (и при необходимости `client/api/fartovy.py`) - пауза между `open-box`, обработка `open_all_bonus_boxes_first` и дедупликация уведомления о бонусной игре.
- `tests/` - регрессионные тесты по всем 5 пунктам.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
1. APScheduler:
   job_defaults = {"coalesce": True, "max_instances": 1, "misfire_grace_time": 30}
   -> кратковременная задержка 1-4с не вызывает пропуск тиков и спам предупреждений

2. Автодокуп ключей (insufficient_funds & Session already active):
   Проверка резерва -> LiveStateHub["profile"] (без ежеминутного POST /api/player/init)
   insufficient_funds -> per-account TTL 5 мин (сбрасывается при росте баланса)
   start-attack -> 400 "Session already active" -> НЕ заносить в daily_blocklist_circuit_breaker,
                   выйти из цикла призыва (бой уже идет)

3. ZarubyWorker (reward_pending):
   /api/zaruba/state -> если есть награда -> claim()
   /api/zaruba/start -> если 400 "reward_pending" -> claim() -> 1 повтор start()

4. FartovyWorker (бонус «Козёл»):
   open-box цикл -> пауза 0.6-1.0с между ящиками + обработка open_all_bonus_boxes_first
   Уведомление "активен бонус Козёл!" -> per-account дедупликация на активный раунд
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Повышена устойчивость расписания фоновых задач, устранены лишние запросы при проверке резерва рублей для автодокупа ключей, исправлена ложная блокировка боссов при уже активном бое, добавлен автоматический сбор награды в Зарубах и сглажена работа бонусной игры в Фартовом.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Тесты APScheduler (`tests/test_scheduler.py` или смежный файл):**
   - Проверить, что `AsyncIOScheduler` настроен с `coalesce=True`, `max_instances=1` и `misfire_grace_time >= 30`.
2. **Тесты автодокупа ключей и `Session already active` (`tests/test_boss_worker.py`):**
   - При `insufficient_funds` повторный тик в пределах TTL не делает лишний вызов `player/init`, а при росте баланса выше `reserve + need` автодокуп снова срабатывает.
   - При ошибке `HTTP 400: Session already active` босс НЕ попадает в `daily_blocklist_circuit_breaker` и цикл призыва корректно завершается без перехода к следующему боссу.
3. **Тесты `ZarubyWorker` и `FartovyWorker` (`tests/test_zaruby.py` / `tests/test_fartovy.py` или соответствующие тесты игр):**
   - При ответе `400 {"error":"reward_pending"}` на `/api/zaruba/start` воркер вызывает сбор награды и успешно повторяет `start` ровно 1 раз.
   - При повторном тике активного бонуса «Козёл» уведомление отправляется ровно 1 раз (без дубля), а между `open-box` выдерживается пауза.
4. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. APScheduler (`core/scheduler.py`)**:
  - Настроить `job_defaults` (`coalesce=True`, `max_instances=1`, `misfire_grace_time=30`) и проверить все `add_job` на отсутствие жесткого `misfire_grace_time=1`.
- [ ] **Шаг 2. Автодокуп ключей и `Session already active` (`workers/boss/summon.py`, `client/api/boss.py`)**:
  - Использовать свежий баланс из `LiveStateHub["profile"]` + per-account TTL-кулдаун при `insufficient_funds`, убрав минутный спам `POST /api/player/init`.
  - Исключить `Session already active`, `429` и `PENDING_REWARD` из `daily_blocklist_circuit_breaker` и корректно завершать призыв при активной сессии.
- [ ] **Шаг 3. `ZarubyWorker` и `FartovyWorker` (`workers/zaruby_worker.py`, `client/api/zaruby.py`, `workers/fartovy_worker.py`, `client/api/fartovy.py`)**:
  - Добавить предпроверку и добор `reward_pending` с 1 повтором старта в Зарубах.
  - Добавить паузу между `open-box`, обработку `open_all_bonus_boxes_first` и дедупликацию уведомления о бонусной игре в Фартовом.
- [ ] **Шаг 4. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить регрессионные тесты по всем 5 пунктам.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список всех изменений, результаты проверок и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_boss_worker.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```