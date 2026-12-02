# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЕДИНЫЙ ГЛОБАЛЬНЫЙ СПРАВОЧНИК ПРОПАРШЕННЫХ ИГРОКОВ (`tracked_candidates`) ДЛЯ МНОГОПОЛЬЗОВАТЕЛЬСКОЙ РАССЫЛКИ В ДРУЗЬЯ

Ты выступаешь в роли Senior Principal Database & Backend архитектора (Python / AsyncIO / SQLAlchemy 2.0 / PostgreSQL 18 / FastAPI / Pytest).

В **Общак Боте** (`ObwakBot`) уже накоплена база пропаршенных игроков с бригад, топов и фонового обогащения в таблице `tracked_candidates`, но сейчас она изолирована по `account_id`. Из-за этого каждый новый пользователь стартует с пустой базой кандидатов, а все подключенные аккаунты тратят лишние запросы на повторный парсинг одних и тех же профилей и раздувают БД дублями.

Необходимо перевести `tracked_candidates` в **единый глобальный уникальный справочник игроков** (уникальность по игровому ID игрока), сохранив при этом **строгую персональную изоляцию** списков друзей (`friend_stats`), отправленных заявок (`sent_friend_requests`) и истории рассылки (`friend_outreach_history`) по `account_id`, а также добавить защиту от одновременного «залпа» заявок несколькими аккаунтами по одному игроку и автоматическую очистку устаревших профилей старше 90 дней.

**Жесткие ограничения и правила безопасности:**
- **Сохранение накопленных данных без потерь:** идемпотентная миграция PostgreSQL 18 в `init_db()` обязана бережно перенести все уже существующие строки из `tracked_candidates` (дедуплицируя совпадения по игровому ID с сохранением наиболее свежей и полной записи).
- **Строгая изоляция личной истории рассылки:** `friend_stats`, `sent_friend_requests`, `incoming_friend_requests` и `friend_outreach_history` остаются строго привязанными к `account_id`. Пользователь никогда не должен отправлять заявку самому себе (`Account.game_user_id`), своим текущим друзьям или тем, кому именно он уже отправлял заявку.
- **Защита общей базы при удалении пользователя:** `delete_account_completely()` в `core/db/accounts_repo.py` обязан удалять только личную историю рассылки аккаунта и **никогда** не удалять записи из общего справочника `tracked_candidates`.
- **НЕ изменять** клиентский фронтенд (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json` вручную и изолированную админ-панель `/admin`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки без упоминания админ-панели, названий БД и внутренней архитектуры.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Глобальная модель и идемпотентная миграция `tracked_candidates` (`core/models.py`, `core/db/migrations.py`, `core/db/engine.py`):**
   - Проанализировать текущую схему `TrackedCandidate` в `core/models.py` (точные имена колонок: игровой ID игрока, ник, статы, тип общака, `score`, временные метки обогащения/обнаружения).
   - Перевести `TrackedCandidate` на глобальную модель:
     - убрать обязательную привязку к `account_id` (удалить колонку `account_id` и ее `ForeignKey` из `TrackedCandidate`, чтобы ни один запрос и ни одно каскадное удаление аккаунта не могли отфильтровать или стереть общий справочник);
     - обеспечить строгую уникальность по игровому ID игрока (`UNIQUE` ограничение / уникальный индекс на колонке игрового ID);
     - заменить старый индекс `idx_tracked_candidates_acc_obshak_seen` на глобальные индексы для быстрого отбора и обогащения: по `(obshak_type, last_seen_at)`, по `(score)` и по `(enriched_at)` / `(last_seen_at)`.
   - В `core/db/migrations.py` (`_migrate_tracked_candidates`) реализовать **идемпотентную миграцию для PostgreSQL 18**:
     - если в существующей таблице `tracked_candidates` еще присутствует колонка `account_id`:
       1. выполнить дедупликацию строк по игровому ID игрока (оставить одну самую свежую/полную строку - приоритет по `COALESCE(enriched_at, 0) DESC`, `COALESCE(last_seen_at, 0) DESC`, `COALESCE(score, 0) DESC`, `id DESC`);
       2. удалить старые индексы/ограничения, завязанные на `account_id`;
       3. удалить колонку `account_id` (`ALTER TABLE tracked_candidates DROP COLUMN IF EXISTS account_id`);
       4. создать `UNIQUE INDEX` на игровом ID игрока и новые глобальные индексы (`CREATE INDEX IF NOT EXISTS ...`).
     - повторный вызов `init_db()` обязан быть на 100% идемпотентным.

2. **Общее пополнение и дедупликация обогащения (`core/db/social_repo.py`, `workers/social_worker.py`, `workers/friend_outreach_worker.py`):**
   - Все операции записи/обновления кандидатов (`upsert` при парсинге бригад, топов, радара и фонового обогащения) выполняют атомарный PostgreSQL `INSERT ... ON CONFLICT (<game_id_col>) DO UPDATE SET ...`, обновляя поля профиля без затирания уже заполненных данных пустыми значениями (`COALESCE` / `CASE WHEN ...`).
   - Сохранить обратную совместимость сигнатур публичных функций репозитория (если передается `account_id` в upsert-метод - принимать его как опциональный параметр без ошибки).
   - **Общее обогащение (экономия запросов к игре):** при выборе кандидатов для фонового обогащения (`Background Profile & Obshak Enrichment`) брать профили из глобального `tracked_candidates`, которые еще не обогащались или обновлялись старше порога свежести (например, `>= 12` часов). Как только один аккаунт обогатил профиль игрока, остальные аккаунты сразу видят обновленные данные и не тратят повторные запросы.

3. **Персональный отбор целей и защита от «залпа» (`core/db/social_repo.py`, `workers/friend_outreach_worker.py`, `web/routers/*`):**
   - При подборе кандидатов для рассылки конкретного `account_id`:
     - источник - общий справочник `tracked_candidates`;
     - обязательные персональные исключения для этого `account_id`:
       1. собственный игровой ID аккаунта (`Account.game_user_id`), чтобы бот никогда не слал заявку сам себе;
       2. игроки из `friend_stats` данного `account_id` (текущие друзья);
       3. игроки из `sent_friend_requests` данного `account_id`;
       4. игроки из `friend_outreach_history` данного `account_id` (с учетом существующей логики повторных попыток / кулдаунов);
     - применяются персональные фильтры из `BotConfig` данного `account_id` (тип общака, пороги рейтинга/статов и др.).
   - **Защита от одновременного «залпа» несколькими аккаунтами:**
     - при выборке целей для рассылки забирать расширенное топ-окно подходящих кандидатов по рейтингу (`window_size = max(limit * 4, 60)` с `ORDER BY score DESC`), после чего перемешивать это окно (`random.shuffle`) и возвращать нужные `limit` записей.
     - это гарантирует, что все аккаунты берут сильных игроков из топа базы, но не бьют одновременно в одного и того же первого человека в списке.

4. **Автоматическая гигиена и защита при удалении аккаунта (`core/db/maintenance.py`, `core/db/accounts_repo.py`):**
   - В `core/db/maintenance.py:prune_old_records(...)` добавить параметр `stale_candidate_days: int = 90` и мягкую очистку совсем заброшенных записей в `tracked_candidates`, которые не встречались и не обновлялись дольше `90` дней (добавить счетчик удаленных кандидатов в возвращаемый словарь статистики).
   - В `core/db/accounts_repo.py:delete_account_completely()` убедиться, что `tracked_candidates` не затрагивается при удалении пользователя (удаляются только персональные таблицы с `account_id`).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `tests/test_global_tracked_candidates.py` - целевые тесты на единый справочник, дедупликацию миграции, общий доступ аккаунта `#2` к базе `#1`, персональные исключения (включая self-exclude), anti-stampede перемешивание, сохранность базы при удалении пользователя и 90-дневную очистку.

### Изменяемые файлы
- `core/models.py` - перевод `TrackedCandidate` на глобальную уникальную схему без `account_id`.
- `core/db/migrations.py` и `core/db/engine.py` - идемпотентная миграция `tracked_candidates` с дедупликацией существующих записей и глобальными индексами.
- `core/db/social_repo.py` - атомарный глобальный upsert, персональный отбор целей с исключениями по `account_id` и anti-stampede окном, общее обогащение с TTL свежести.
- `core/db/maintenance.py` - очистка заброшенных кандидатов старше 90 дней в `prune_old_records()`.
- `core/db/accounts_repo.py` - проверка, что `delete_account_completely()` не трогает глобальный `tracked_candidates`.
- `workers/friend_outreach_worker.py`, `workers/social_worker.py`, `web/routers/social.py` (и другие найденные точки вызова `TrackedCandidate`) - адаптация под глобальный справочник и корректное отображение доступного пула кандидатов в API.
- Затронутые существующие тесты (`tests/test_friend_outreach_worker.py`, `tests/test_social_worker.py`, `tests/test_daily_actions.py`, `tests/test_db_optimization.py`, `tests/test_admin_delete_account.py` и др., где создавались `TrackedCandidate(account_id=...)`) - актуализация под глобальную схему.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: minor -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Идемпотентная миграция `tracked_candidates` в PostgreSQL 18
```sql
-- Выполняется только если колонка account_id еще существует в tracked_candidates:
-- 1. Дедупликация по игровому ID (оставляем самую свежую и полную запись):
DELETE FROM tracked_candidates a
USING (
    SELECT id,
           ROW_NUMBER() OVER (
               PARTITION BY <game_id_col>
               ORDER BY COALESCE(enriched_at, 0) DESC,
                        COALESCE(last_seen_at, 0) DESC,
                        COALESCE(score, 0) DESC,
                        id DESC
           ) AS rn
    FROM tracked_candidates
) b
WHERE a.id = b.id AND b.rn > 1;

-- 2. Снятие старых ограничений/индексов с account_id и удаление колонки:
DROP INDEX IF EXISTS idx_tracked_candidates_acc_obshak_seen;
ALTER TABLE tracked_candidates DROP COLUMN IF EXISTS account_id;

-- 3. Глобальная уникальность и индексы:
CREATE UNIQUE INDEX IF NOT EXISTS uq_tracked_candidates_game_id ON tracked_candidates (<game_id_col>);
CREATE INDEX IF NOT EXISTS idx_tracked_candidates_obshak_seen ON tracked_candidates (obshak_type, last_seen_at);
CREATE INDEX IF NOT EXISTS ix_tracked_candidates_score ON tracked_candidates (score);
```
*(Точное имя колонки игрового ID и временных меток сверить по `core/models.py` перед написанием SQL.)*

### 3.2. Отбор кандидатов для `account_id` с защитой от «залпа»
1. Получить `self_game_user_id` текущего аккаунта из `accounts` (если задан).
2. Выбрать до `window_size = max(limit * 4, 60)` строк из глобального `tracked_candidates`, удовлетворяющих фильтрам `BotConfig` аккаунта и исключающих:
   - `<game_id_col> == self_game_user_id`;
   - `<game_id_col>` присутствует в `friend_stats` (`WHERE account_id = :aid`);
   - `<game_id_col>` присутствует в `sent_friend_requests` (`WHERE account_id = :aid`);
   - `<game_id_col>` присутствует в `friend_outreach_history` (`WHERE account_id = :aid`, с учетом действующих правил повторной отправки).
3. Отсортировать выборку по `score DESC`, перемешать полученное топ-окно в памяти (`random.shuffle`) и вернуть первые `limit` кандидатов.

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: minor -->
Добавлен единый обновляемый справочник игроков для ускоренного подбора и автоматической рассылки заявок в друзья с сохранением индивидуальной истории и фильтров каждого профиля.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_global_tracked_candidates.py` и прогнать полную регрессию на PostgreSQL 18.7:

1. **Идемпотентная миграция и дедупликация существующей таблицы:**
   - В изолированной схеме PostgreSQL создать старую таблицу `tracked_candidates` с колонкой `account_id` и вставить дубли одного игрового ID от `account_id=1` (более свежий/полный) и `account_id=2` (устаревший), плюс уникального игрока от `account_id=1`.
   - Запустить `init_db(eng)` -> дубль схлопнулся в одну наиболее свежую запись, колонка `account_id` удалена, уникальный индекс по игровому ID создан, повторный `init_db(eng)` проходит без ошибок.
2. **Общий доступ к базе и строгая персональная изоляция рассылки:**
   - Аккаунт `#1` добавляет/обогащает 10 игроков в `tracked_candidates`.
   - Новый аккаунт `#2` сразу видит этих кандидатов для рассылки.
   - Аккаунт `#1` отправляет заявку игроку `P1` (запись в `sent_friend_requests` / `friend_outreach_history` для `account_id=1`) -> для `#1` игрок `P1` исключается, а для `#2` игрок `P1` остается доступным!
   - Игрок, чей игровой ID совпадает с `Account(id=2).game_user_id`, автоматически исключается из выборки для `#2`.
   - Друзья из `friend_stats` аккаунта `#2` исключаются для `#2`, но не влияют на `#1`.
3. **Защита от «залпа» (перемешивание топ-окна) и общее обогащение:**
   - При наличии 40+ кандидатов многократные вызовы отбора возвращают сильных кандидатов из топ-окна в разном порядке (не строго детерминированно одну и ту же последовательность).
   - После того как `#1` обогатил профиль игрока `P5`, в выборке на обогащение для `#2` игрок `P5` больше не возвращается в пределах TTL свежести.
4. **Сохранность справочника при удалении пользователя и 90-дневная очистка:**
   - Вызов `delete_account_completely(2)` удаляет личную историю рассылки `#2`, но оставляет все записи в глобальном `tracked_candidates` нетронутыми.
   - Вызов `prune_old_records(eng, stale_candidate_days=90)` удаляет кандидатов старше 90 дней и сохраняет свежих.
5. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `node --check` по всем JS-файлам -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed` (все 487+ тестов зеленые), висячих схем `t_*` и таблиц в `public` не осталось.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит `TrackedCandidate` и перевод схемы/миграций на глобальную модель**:
  - Проанализировать все использования `TrackedCandidate` и `tracked_candidates` по проекту (`core/models.py`, `core/db/*`, `workers/*`, `web/*`, `tests/*`).
  - Обновить `core/models.py`, `core/db/migrations.py` и `core/db/engine.py` (дедупликация + удаление `account_id` + глобальные уникальные и поисковые индексы).
- [ ] **Шаг 2. Репозиторий рассылки, общее обогащение и 90-дневная гигиена**:
  - Обновить `core/db/social_repo.py`, `workers/social_worker.py`, `workers/friend_outreach_worker.py` и `web/routers/*` под глобальный `tracked_candidates` с персональными исключениями (включая `self_game_user_id`), anti-stampede перемешиванием топ-окна и общим TTL обогащения.
  - Добавить очистку устаревших кандидатов старше 90 дней в `core/db/maintenance.py:prune_old_records()` и убедиться, что `core/db/accounts_repo.py:delete_account_completely()` не трогает `tracked_candidates`.
- [ ] **Шаг 3. Тестирование, `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_global_tracked_candidates.py`, актуализировать затронутые существующие тесты и обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`), не трогая фронтенд (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json` и `/admin`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в отсутствии висячих схем `t_*` и временных файлов в `git status --short` (`git commit` и `git push` НЕ выполнять!).
  - В итоговом отчете привести: схему новой таблицы/индексов, перечень обновленных модулей, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение** (без упоминания админ-панели, БД и внутренней архитектуры).

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_global_tracked_candidates.py tests/test_friend_outreach_worker.py tests/test_social_worker.py tests/test_daily_actions.py tests/test_db_optimization.py tests/test_admin_delete_account.py
python -m pytest -q tests/
git status --short
```