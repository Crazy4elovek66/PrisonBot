# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОПТИМИЗАЦИЯ POSTGRESQL 18 (ИНДЕКСЫ, SQL, ПУЛ) И ИСПРАВЛЕНИЕ СТАТУСА ПАУЗЫ В ВОРКЕРАХ И АДМИНКЕ

Ты выступаешь в роли Senior Principal Full-Stack & Database инженера (PostgreSQL 18 / SQLAlchemy 2.0 Async / asyncpg / Python 3.11 / FastAPI / APScheduler / Vanilla JS / Pytest).

**Контекст текущего состояния (`ObwakBot`, `v3.21.3`, PostgreSQL 18.7, 8 аккаунтов, `629 passed`):**
- В рамках единого релиза необходимо закрыть два взаимосвязанных блока:
  1. **Оптимизация БД (`P0` + `P1` по результатам read-only аудита PostgreSQL 18):**
     - Полная выгрузка `tracked_candidates` в память Python (`596 млн` строк через `seq_scan`) в `web/routers/social.py`, `core/db/social_repo.py` и `workers/friend_outreach_worker.py`.
     - N+1 запрос по `TrackedCandidate` внутри цикла в `workers/social_worker.py`.
     - Отсутствие 6 составных/частичных индексов (`notifications`, `boss_friend_damage_logs`, `player_snapshots`, `incoming_friend_requests`, `tracked_candidates`) и наличие 3 полных дубликатов индексов (`ix_player_snapshots_account_created`, `ix_action_logs_account_created`, `ix_tracked_candidates_user_id`), а также неиндексируемый `coalesce(...)` в `core/db/maintenance.py`.
     - Избыточный пул соединений PostgreSQL (`pool_size=10`, `max_overflow=20`), приводящий к ~19 процессам Postgres и росту Swap до `~675 МБ` на 2 ГБ VPS.
  2. **Исправление логики паузы и отображения статусов аккаунтов:**
     - Аккаунт на паузе (например, `#21`, статус `paused`) продолжает каждые 8 секунд отправлять `GET /api/boss/bootstrap` (и даже обновлять токен через `/api/auth/refresh`), и только *после* сетевого запроса `BossWorker` пишет `Планировщик на паузе. Пропуск боссов.`.
     - В админ-панели разъехались счетчики и статусы: в «Модули» показано `7 / 8`, в таблице «Пользователи и слоты» у аккаунта на паузе написано `active / Работает (21)`, а в «Система и Сервис» - `Аккаунты: 8/8` (при этом ранее в карточке проскакивало `0 / 9`).
     - В пользовательском UI возможен рассинхрон между главным тумблером (`БОТ: ВКЛ`) и бейджем слева вверху (`Пауза`) после переключения тумблера.

**Жесткие ограничения и принцип неприкосновенности логики:**
- **Нулевые регрессии бизнес-логики:** порядок отбора кандидатов, результаты аналитики, ответы API, правила очистки `maintenance.py` и рабочие интервалы активных воркеров должны остаться на 100% прежними.
- Все DDL-миграции обязаны быть строго идемпотентными (`CREATE INDEX IF NOT EXISTS`, `DROP INDEX IF EXISTS`) и безопасно отрабатывать при повторных стартах на PostgreSQL 18.
- При изменении JS в `web/static/` проверить актуальность `ASSET_VERSION` / `sw.js` согласно тестам.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать строго нейтральные пользовательские формулировки без технических терминов (`test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Оптимизация SQL-запросов, N+1 и пула соединений (`P0` + `P1`)
1. **`web/routers/social.py` (район строк 413-415 и 688-690):**
   - Убрать нефильтрованные выгрузки всей таблицы `select(TrackedCandidate)` в память Python.
   - Перенести фильтрацию (`WHERE`), проекцию нужных колонок и (где применимо) сортировку/`LIMIT` в SQL, сохранив на 100% прежний формат и состав ответов эндпоинтов.
2. **`workers/friend_outreach_worker.py` (район строк 476-480):**
   - Убрать неограниченный `select(TrackedCandidate).order_by(score DESC, last_seen_at DESC)` без `WHERE`/`LIMIT`.
   - Перенести фильтры отбора кандидатов в SQL-условия и использовать безопасный `LIMIT` с сохранением строго прежнего приоритета и охвата подходящих кандидатов.
3. **`core/db/social_repo.py` (район строк 405-409):**
   - В расчете аналитики конверсии ограничить выборку `.where(TrackedCandidate.user_id.in_(target_ids))` (при пустом `target_ids` сразу возвращать пустой словарь без запроса к БД).
4. **`workers/social_worker.py` (район строки 429):**
   - Убрать N+1 запрос `sa_select(TrackedCandidate).where(TrackedCandidate.user_id == f_uid)` внутри цикла `for r in req_list:`.
   - Заменить на один батч-запрос `WHERE TrackedCandidate.user_id.in_(req_user_ids)` до цикла с кэшированием в словарь `{user_id: cand}`.
5. **Составные и частичные индексы (`core/models.py` и `core/db/migrations.py`):**
   - Добавить 6 новых идемпотентных индексов:
     - `idx_notifications_acc_read_created` на `notifications (account_id, is_read, created_at DESC)`;
     - `idx_notifications_acc_created` на `notifications (account_id, created_at DESC)`;
     - `idx_boss_friend_damage_acc_updated` на `boss_friend_damage_logs (account_id, updated_at DESC)`;
     - `idx_player_snapshots_acc_id_raw_notnull` на `player_snapshots (account_id, id) WHERE raw_payload IS NOT NULL`;
     - `idx_incoming_friend_req_acc_status_id` на `incoming_friend_requests (account_id, status, id DESC)`;
     - `idx_tracked_candidates_obshak_pending` на `tracked_candidates (authority DESC, last_seen_at DESC, user_id) WHERE obshak_checked_at IS NULL OR obshak_type IS NULL OR obshak_type IN ('', 'unknown')`.
   - Удалить 3 точных дубликата из `core/models.py` и через `DROP INDEX IF EXISTS` в `core/db/migrations.py` (не трогая основные используемые индексы `idx_player_snapshots_acc_created`, `idx_action_logs_acc_created`, `uq_tracked_candidates_user_id`):
     - `ix_player_snapshots_account_created`;
     - `ix_action_logs_account_created`;
     - `ix_tracked_candidates_user_id`.
6. **`core/db/maintenance.py` (район строк 189-191):**
   - Заменить `func.coalesce(TrackedCandidate.last_seen_at, TrackedCandidate.first_seen_at) < cutoff` на индексируемое условие `or_(TrackedCandidate.last_seen_at < cutoff, and_(TrackedCandidate.last_seen_at.is_(None), TrackedCandidate.first_seen_at < cutoff))`.
7. **Пул соединений PostgreSQL (`core/db/engine.py`):**
   - Снизить дефолтные параметры пула для 2 ГБ VPS с `pool_size=10, max_overflow=20` до `pool_size=6, max_overflow=10` (сохранив возможность переопределения через переменные окружения, если они уже используются), чтобы не плодить лишние idle-процессы PostgreSQL и не раздувать Swap.

### 1.2. Исправление статуса паузы, запрет холостых запросов и синхронизация UI/админки
1. **Нулевой исходящий трафик на паузе (`workers/boss_worker.py`, `core/scheduler.py`):**
   - Найти точку, откуда для аккаунта на паузе (`is_paused == True`) каждые ~8 секунд улетает `GET /api/boss/bootstrap` (поллер боссов / `BossWorker.run` / `LiveStateHub` / `scheduler.py`).
   - Вынести проверку паузы планировщика (`is_paused` и `not force_manual`) **строго ДО** любых сетевых вызовов к игровому серверу (`get_boss_bootstrap`, `refresh` токена и т.д.). Аккаунт на паузе не должен дергать `GET /api/boss/bootstrap` в фоновом режиме и тратить запросы/токены впустую.
   - При этом ручные действия пользователя из WebApp (`force_manual=True`, ручной просмотр экрана) должны по-прежнему работать штатно.
2. **Единый статус `paused` в админ-панели (`web/admin_routes.py`, `core/admin_snapshot.py`, `web/static/admin/admin.js`):**
   - В таблице «Пользователи и слоты» (эндпоинт списка пользователей/слотов и рендер в `admin.js`) учитывать фактическое состояние паузы планировщика: если аккаунт на паузе, отображать статус **`paused`** и подпись **`На паузе`** (а не `active / Работает (21)`).
   - Унифицировать подсчет активных аккаунтов между карточкой «Аккаунты платформы» («Модули»), шапкой «Пользователи и слоты» (`Активные слоты`) и блоком «Система и Сервис» (`Аккаунты: X/Y`), чтобы везде показывалось согласованное число реально активных (не на паузе и не `pending_auth`) аккаунтов и исключались просадки в `0/N`.
3. **Синхронизация тумблера `БОТ: ВКЛ` и бейджа `Пауза` (`web/routers/system.py`, `web/static/app.js`, `web/static/js/live_sse.js`):**
   - Проверить жизненный цикл переключения главного тумблера (выключение -> включение) на бэкенде и фронтенде: убедиться, что обновление флага паузы в планировщике/БД, ответ API и пуш события в SSE (`status` / `system`) атомарно и однозначно синхронизируют и тумблер `БОТ: ВКЛ/ВЫКЛ`, и индикатор `Работает` / `Пауза` слева вверху, без залипания бейджа в `Пауза`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/models.py` - 6 новых индексов и удаление объявлений 3 дубликатов.
- `core/db/migrations.py` - идемпотентные `CREATE INDEX IF NOT EXISTS` и `DROP INDEX IF EXISTS`.
- `core/db/engine.py` - оптимальный пул соединений (`pool_size=6`, `max_overflow=10`).
- `core/db/maintenance.py` - индексируемое условие `or_(...)` вместо `coalesce(...)`.
- `core/db/social_repo.py` - фильтр `.in_(target_ids)` в аналитике конверсии.
- `web/routers/social.py` - перенос фильтрации/проекции/лимита `TrackedCandidate` в SQL.
- `workers/friend_outreach_worker.py` - SQL-фильтрация и безопасный `LIMIT` по `TrackedCandidate`.
- `workers/social_worker.py` - батч-запрос вместо N+1 по входящим заявкам.
- `workers/boss_worker.py`, `core/scheduler.py` - ранний выход по паузе до сетевых вызовов `bootstrap`.
- `web/admin_routes.py`, `web/routers/system.py`, `web/static/admin/admin.js`, `web/static/app.js`, `web/static/js/live_sse.js` - единый статус `paused` в админке, согласованные счетчики аккаунтов и синхронизация тумблера/бейджа паузы.
- `tests/test_db_optimization.py` (и/или тесты паузы) - регрессионные тесты.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. SQL-миграции индексов (`core/db/migrations.py`)
```sql
CREATE INDEX IF NOT EXISTS idx_notifications_acc_read_created
    ON notifications (account_id, is_read, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_notifications_acc_created
    ON notifications (account_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_boss_friend_damage_acc_updated
    ON boss_friend_damage_logs (account_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_player_snapshots_acc_id_raw_notnull
    ON player_snapshots (account_id, id)
    WHERE raw_payload IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_incoming_friend_req_acc_status_id
    ON incoming_friend_requests (account_id, status, id DESC);

CREATE INDEX IF NOT EXISTS idx_tracked_candidates_obshak_pending
    ON tracked_candidates (authority DESC, last_seen_at DESC, user_id)
    WHERE obshak_checked_at IS NULL OR obshak_type IS NULL OR obshak_type IN ('', 'unknown');

DROP INDEX IF EXISTS ix_player_snapshots_account_created;
DROP INDEX IF EXISTS ix_action_logs_account_created;
DROP INDEX IF EXISTS ix_tracked_candidates_user_id;
```

### 3.2. Ранний выход при паузе (`BossWorker` / поллер боссов)
```text
До:
  bootstrap = await api.get_boss_bootstrap()      # каждые 8с уходит в сеть + дергает /auth/refresh
  if scheduler.is_paused and not force_manual:
      logger.info("Планировщик на паузе. Пропуск боссов.")
      return

После:
  if scheduler.is_paused and not force_manual:
      logger.debug("Планировщик на паузе. Пропуск боссов без сетевых запросов.")
      return                                       # 0 HTTP-запросов к игре и 0 refresh токенов
  bootstrap = await api.get_boss_bootstrap()
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Ускорена работа списков игроков, уведомлений и истории активности, а также исправлено отображение статуса паузы и исключены лишние запросы при остановленном боте.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_db_optimization.py`):**
   - **Индексы и идемпотентность миграций:** после двойного запуска миграций в `pg_indexes` есть все 6 новых индексов, сохранены 3 основных индекса и удалены 3 дубликата.
   - **Оптимизация запросов и N+1:**
     - `SocialWorker` делает 1 батч-запрос `TrackedCandidate` на пачку входящих заявок (0 N+1).
     - Аналитика конверсии в `social_repo.py` фильтрует строго по `target_ids` и корректно отрабатывает пустой список.
     - `web/routers/social.py` и `workers/friend_outreach_worker.py` корректно фильтруют и сортируют кандидатов на уровне SQL.
     - `core/db/maintenance.py` корректно удаляет устаревшие записи как с `last_seen_at < cutoff`, так и с `last_seen_at IS NULL AND first_seen_at < cutoff`, не трогая свежие.
   - **Пауза и статусы:**
     - При `is_paused=True` и `force_manual=False` цикл `BossWorker` (и поллер боссов) не выполняет **ни одного** HTTP-вызова `get_boss_bootstrap`.
     - В ответах админских эндпоинтов для аккаунта на паузе возвращается статус `paused`, а счетчики активных аккаунтов согласованы между блоками «Модули», «Пользователи и слоты» и «Система и Сервис».
     - Переключение главного тумблера (выкл -> вкл) синхронно обновляет статус паузы без рассинхрона.
2. **Проверка синтаксиса JS (при изменении JS-файлов):**
   - `node --check web/static/app.js`
   - `node --check web/static/js/live_sse.js`
   - `node --check web/static/admin/admin.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Схема, индексы и пул соединений**:
  - Обновить `core/models.py`, `core/db/migrations.py` (6 новых индексов, удаление 3 дубликатов) и `core/db/engine.py` (`pool_size=6`, `max_overflow=10`).
- [ ] **Шаг 2. Оптимизация запросов и фикс N+1**:
  - Оптимизировать выборки `TrackedCandidate` в `web/routers/social.py`, `workers/friend_outreach_worker.py`, `core/db/social_repo.py`.
  - Убрать N+1 в `workers/social_worker.py` и переписать `coalesce(...)` в `core/db/maintenance.py`.
- [ ] **Шаг 3. Исправление логики паузы и статусов**:
  - Убрать фоновые сетевые вызовы `get_boss_bootstrap` у аккаунтов на паузе (`workers/boss_worker.py`, `core/scheduler.py`).
  - Исправить отображение `paused` в таблице «Пользователи и слоты», согласовать счетчики активных аккаунтов в админке и синхронизацию тумблера/бейджа паузы в UI.
- [ ] **Шаг 4. Релиз-ноты, тесты и отчет**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Написать `tests/test_db_optimization.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/js/live_sse.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_db_optimization.py tests/test_boss_worker.py tests/test_social_worker.py tests/test_friend_outreach.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```