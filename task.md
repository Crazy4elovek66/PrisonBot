# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ПРОДУКТОВАЯ ОПТИМИЗАЦИЯ ХРАНЕНИЯ `PlayerSnapshot` (ДЕДУПЛИКАЦИЯ ПО ИЗМЕНЕНИЯМ, ОЧИСТКА ТЯЖЕЛЫХ BLOB, УМНЫЙ ДАУНСЭМПЛИНГ И `VACUUM` В SQLITE)

Ты выступаешь в роли Senior Principal Backend & Database инженера (Python / AsyncIO / SQLAlchemy / SQLite / FastAPI / APScheduler / Pytest).

Мониторинг живого VPS показал стремительный рост файла SQLite: за `10ч 14м` аптайма база `storage/prison_bot.db` выросла с `67.12 МБ` до `78.57 МБ` (`+11.45 МБ`)[cite: 10, 15]. Основной источник раздувания - таблица `PlayerSnapshot`, в которую за 10 часов добавилось `+1 929` строк (`14 667 -> 16 596`, более 3 записей в минуту, ~6 КБ на строку), тогда как `ActionLog` прибавил всего `196` строк (`13 300 -> 13 496`)[cite: 10, 15]. При этом в логах видно, что `LiveStateHub Tier 1` каждые `40` секунд вызывает `POST /api/player/init`[cite: 18].

**Ключевой продуктовый принцип задачи:**
**Категорически запрещено** решать проблему роста базы «тупым отключением записи» или потерей данных аналитики. Решение должно **сохранить и улучшить** качество продукта:
- каждое реальное изменение ресурсов или статов персонажа должно фиксироваться мгновенно и без потерь;
- графики и дельты за `24ч` и `7д` (а также статистика ошибок `ActionLog` за последние 7-14 дней) должны оставаться полностью точными и непрерывными;
- база должна перестать раздуваться за счет устранения избыточных дубликатов, тяжелых повторяющихся JSON-блобов в исторических строках и внедрения многоуровневой ретенции (даунсэмплинг вместо слепого удаления) + реального возврата места на диск (`WAL checkpoint` + `VACUUM`).

**Жесткие ограничения и правила безопасности:**
- **НЕ трогать** пользовательский WebApp (`/prison`: `web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`), включая боковое меню `#drawer` / `#sidebar`.
- **0 Unicode Emoji** в `web/static/admin/*`.
- **Сохранность критичных данных:** никакая очистка или оптимизация не имеет права затрагивать `accounts`, `session_data`, `bot_configs`, `boss_presets`, `friend_stats`, `tracked_candidates`, `admin_audit_logs`, `katala_guard_states`, `game_guard_states` и свежие (`<= 14` дней) записи `ActionLog`.
- **Конфиденциальность `RELEASE_NOTES.md`**: строго нейтральный текст с `<!-- bump: patch -->` без упоминания админ-панели, телеметрии, `PlayerSnapshot` или `VACUUM`.
- **НЕ редактировать** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SFTP-деплой на VPS.
- Во всех строках, коде, UI и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Аудит первопричин раздувания `PlayerSnapshot` и размера SQLite:**
   - Найти все точки записи в `PlayerSnapshot` по всему проекту (`core/database.py`, `core/live_state_hub.py`, `workers/routine_worker.py`, `web/routes.py` и др.).
   - Определить точный состав колонок `PlayerSnapshot` в `core/models.py` и выяснить, почему одна строка в среднем добавляет ~6 КБ в файл БД (вероятно, сохранение полного JSON-дампа `raw_data` / `raw_json` в каждую историческую строку и/или не сбрасываемый `-wal` файл).
   - Проверить всех потребителей `PlayerSnapshot` (включая `/api/v1/state` и `core/admin_telemetry.py`), чтобы убедиться, какие поля реально нужны на последней строке, а какие - на исторических.

2. **Событийная запись снимков с дедупликацией (Change-Data-Capture + Heartbeat):**
   - Перевести запись `PlayerSnapshot` на умную логику сравнения с последней сохраненной строкой для данного `account_id`:
     - **Если изменилось ХОТЯ БЫ ОДНО отслеживаемое игровое значение** (`level`, `authority`, `biceps`, `energy`, `max_energy`, `cigarettes`, `sugar`, `rubles`, `paper`, `soap`, `can_claim_toilet_paper` и прочие значимые поля модели) -> **немедленно создавать новую строку `PlayerSnapshot`**. Ни одно реальное изменение баланса или статов не теряется!
     - **Если все значения полностью идентичны последней строке:**
       - если с момента последней записи прошло **меньше `15` минут** -> **не плодить дубликат** в БД (при необходимости обновить `raw_data` in-place только на самой последней строке, если это требуется для `/api/v1/state`, либо вообще пропустить запись на диск);
       - если прошло **`>= 15` минут** -> записать легкую heartbeat-строку, чтобы временные графики ровно показывали плато и подтверждали непрерывную работу бота.

3. **Устранение тяжелых JSON-блобов в исторических строках `PlayerSnapshot`:**
   - Если `PlayerSnapshot` содержит тяжелое JSON-поле (`raw_data` / `raw_json` и т.п.):
     - на исторических строках (всех, кроме самой последней строки аккаунта) это поле **не нужно** ни одному графику и ни одному эндпоинту;
     - при вставке нового снимка автоматически обнулять (`NULL`) тяжелое JSON-поле у предыдущих строк аккаунта, оставляя его только на самой последней строке (если она используется как кэш-фоллбэк в `/api/v1/state`);
     - при очистке/обслуживании БД обнулять это поле у всех существующих исторических строк (кроме последней по каждому аккаунту) - это сохраняет 100% числовых данных всех 16 000+ снимков и при этом сокращает их вес в ~20-50 раз.

4. **Умная многоуровневая ретенция (даунсэмплинг вместо слепого удаления) и сохранность статистики ошибок:**
   - Модернизировать `prune_old_records()` в `core/database.py`:
     - **`PlayerSnapshot`:**
       - последние **`48` часов**: хранить **все** записи в полном разрешении (100% точность для графика `24ч` и детального разбора);
       - от **`48` часов до `30` дней**: выполнять **почасовой даунсэмплинг** - оставлять по 1 контрольному снимку на каждый час (последний снимок каждого часа + всегда сохранять самый последний снимок аккаунта), удаляя только лишние внутричасовые дубликаты. Графики за `7д` (и до `30д`) остаются идеально плавными и точными, занимая <= `720` строк в месяц вместо десятков тысяч;
       - старше **`30` дней**: удалять (или оставлять 1 снимок в сутки до 90 дней, если это легко и чисто ложится в SQL).
     - **`ActionLog`:**
       - гарантированно хранить минимум **`14` дней** (чтобы статистика ошибок и успешности за `24ч` и `7д` никогда не пропадала после очистки!), удаляя только записи старше `14` дней.
     - **`Notification`:**
       - сохранять штатную логику `prune_old_notifications` по сроку хранения.

5. **Реальное сжатие файла SQLite на диске (`WAL Checkpoint` + `VACUUM`):**
   - Добавить безопасную функцию `compact_database(engine)` в `core/database.py`, выполняющую `PRAGMA wal_checkpoint(TRUNCATE)` и `VACUUM` вне транзакции, с замером размера БД (`.db` + `-wal` + `-shm`) до и после операции.
   - Интегрировать `compact_database(engine)` в сервисный эндпоинт `POST /api/v1/admin/maintenance/prune-db` (`web/admin_routes.py`), чтобы кнопка «Очистить старые записи БД» возвращала реальный результат: сколько строк оптимизировано/удалено и сколько МБ физически освобождено на диске (`size_before_mb -> size_after_mb`, `freed_mb`), и обновляла отображение телеметрии в UI.
   - Проверить регулярное фоновое обслуживание БД в `core/scheduler.py`: убедиться, что мягкая ротация + `PRAGMA wal_checkpoint(TRUNCATE)` запускаются автоматически по расписанию (например, раз в сутки в ночное окно), не давая файлу бесконтрольно расти даже без ручных нажатий.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/models.py` - аудит колонок `PlayerSnapshot` и индексов (`account_id`, `created_at`).
- `core/database.py` - событийная запись `PlayerSnapshot` (CDC + heartbeat `15` мин + очистка `raw_data` у прошлых строк), умный даунсэмплинг `PlayerSnapshot` и безопасная ретенция `ActionLog` (`>= 14` дней) в `prune_old_records()`, функция `compact_database(engine)` (`wal_checkpoint(TRUNCATE)` + `VACUUM`).
- `core/live_state_hub.py` / `workers/routine_worker.py` / `web/routes.py` - перевод всех мест сохранения `PlayerSnapshot` на единую оптимизированную функцию (если есть дублирующие вставки мимо хелпера).
- `core/scheduler.py` - проверка/подключение регулярного ночного обслуживания БД (даунсэмплинг + `wal_checkpoint(TRUNCATE)` + `VACUUM` при необходимости).
- `web/admin_routes.py` - расширенный ответ `POST /api/v1/admin/maintenance/prune-db` с метриками до/после (`size_before_mb`, `size_after_mb`, `freed_mb`, счетчики даунсэмплинга и очистки) и записью в `AdminAuditLog`.
- `web/static/admin/admin.js` - отображение детального отчета после нажатия «Очистить старые записи БД» (сколько МБ освобождено и сколько строк свернуто/очищено) с немедленным обновлением блока телеметрии.
- `RELEASE_NOTES.md` - нейтральное описание патча (`<!-- bump: patch -->`).
- `tests/test_db_optimization.py` (новый) и/или дополнение `tests/test_admin_observability.py` - полное покрытие тестами.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Единый хелпер умной записи снимков (`core/database.py`)
Реализовать (или модернизировать существующий) `async def save_player_snapshot(engine, account_id: int, snapshot_data: dict, *, heartbeat_minutes: int = 15, force_insert: bool = False) -> tuple[PlayerSnapshot, bool]`:
1. Прочитать последний снимок аккаунта:
   ```python
   latest = (
       await session.execute(
           select(PlayerSnapshot)
           .where(PlayerSnapshot.account_id == account_id)
           .order_by(PlayerSnapshot.created_at.desc(), PlayerSnapshot.id.desc())
           .limit(1)
       )
   ).scalar_one_or_none()
   ```
2. Сравнить кортеж всех отслеживаемых игровых полей (`TRACKED_SNAPSHOT_FIELDS`: `level`, `authority`, `biceps`, `energy`, `max_energy`, `cigarettes`, `sugar`, `rubles`, `paper`, `soap`, `can_claim_toilet_paper` - сверить с реальными колонками `PlayerSnapshot` в `core/models.py`!).
3. Логика решения:
   - Если `latest is None` ИЛИ `force_insert` ИЛИ **любое отслеживаемое поле отличается** ИЛИ `(now_utc - latest.created_at) >= timedelta(minutes=heartbeat_minutes)`:
     - если у модели есть тяжелое JSON-поле (`raw_data` / `raw_json`), обнулить его у предыдущей последней строки `latest` (или у всех строк `id < new_id` аккаунта), чтобы тяжелый дамп хранился **только на самой свежей строке**;
     - выполнить `INSERT` новой строки `PlayerSnapshot` и вернуть `(new_row, True)`.
   - Иначе (значения 100% идентичны и прошло `< 15` минут):
     - **не создавать дубликат**! Если у `latest` присутствует тяжелое JSON-поле и в `snapshot_data` передан свежий JSON, допустимо обновить его только если реально изменилось что-то нужное для UI (или не трогать БД вообще, если `LiveStateHub` уже держит актуальный JSON в RAM);
     - вернуть `(latest, False)`.
4. Убедиться, что **все** места в проекте, создающие `PlayerSnapshot(...)`, переведены на этот единый хелпер (проверить `grep` по `PlayerSnapshot(` во всем репозитории).

### 3.2. Умный даунсэмплинг и очистка тяжелых полей (`core/database.py`)
Обновить `prune_old_records(engine, ...)` (сохранив обратную совместимость сигнатуры для существующих тестов!):
1. **Очистка тяжелых JSON-полей у исторических снимков** (если такое поле есть в `PlayerSnapshot`):
   - Для каждого `account_id` найти `max_id` (самую свежую строку) и выполнить `UPDATE player_snapshots SET raw_data = NULL WHERE account_id = :acc AND id < :max_id AND raw_data IS NOT NULL`.
   - Посчитать `snapshots_raw_cleared`.
2. **Почасовой даунсэмплинг `PlayerSnapshot` в окне `48h .. 30d`:**
   - Записи за последние `48` часов (`created_at >= now - 48h`) **не трогать** вообще.
   - Для записей с `now - 30d <= created_at < now - 48h`: сгруппировать по `(account_id, YYYY-MM-DD HH)` и оставить по **одной** (самой поздней по `created_at, id`) записи на каждый час; остальные внутричасовые избыточные строки удалить батчами.
   - Записи старше `30` дней (`created_at < now - 30d`, кроме самой свежей строки аккаунта, если аккаунт давно не обновлялся) - удалить.
   - Посчитать `snapshots_downsampled` и `snapshots_deleted_old`.
3. **Бережная очистка `ActionLog`:**
   - Параметр по умолчанию `action_log_retention_days: int = 14` (строго `>= 7`, чтобы `24ч` и `7д` аналитика в админке всегда оставалась нетронутой!).
   - Удалять только `ActionLog.created_at < now - timedelta(days=action_log_retention_days)`.
4. Возвращать структурированный словарь статистики очистки (совместимый с существующими вызовами).

### 3.3. Безопасное сжатие БД (`compact_database` в `core/database.py`)
1. Извлечь путь к файлу SQLite из `engine.url.database` (для `:memory:` или пустого пути возвращать `{"vacuum_performed": False, "reason": "in_memory", ...}`).
2. Реализовать хелпер `_measure_sqlite_files_mb(db_path) -> float`, суммирующий размер `.db`, `.db-wal`, `.db-shm` (в МБ, округление до 2 знаков).
3. Выполнить сжатие через `async with engine.connect() as conn`:
   - `await conn.execution_options(isolation_level="AUTOCOMMIT")`
   - `await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))`
   - `await conn.execute(text("VACUUM"))`
   - `await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))`
4. Обернуть `VACUUM` в `try/except`: если SQLite занята активной записью (`database is locked`), сделать до 2 коротких повторов с паузой `0.5s`, а при сохранении блокировки - не ронять эндпоинт, а вернуть `vacuum_performed: False` и `warning` (при этом `wal_checkpoint` и очистка строк уже будут выполнены).
5. Вернуть:
   ```python
   {
       "vacuum_performed": bool,
       "size_before_mb": float,
       "size_after_mb": float,
       "freed_mb": float,
   }
   ```

### 3.4. Интеграция в админку и планировщик (`web/admin_routes.py`, `web/static/admin/admin.js`, `core/scheduler.py`)
1. `POST /api/v1/admin/maintenance/prune-db`:
   - Запускает `prune_old_notifications`, `prune_old_records` и `compact_database(engine)`.
   - Пишет компактную сводку (`before_mb`, `after_mb`, `freed_mb`, удаленные/свернутые строки) в `AdminAuditLog`.
   - Возвращает понятный JSON с полями `success`, `pruned`, `compaction`.
2. `web/static/admin/admin.js`:
   - После успешного ответа `/maintenance/prune-db` показывает информативное уведомление, например: `Очистка БД выполнена: 78.57 -> 12.40 МБ (освобождено 66.17 МБ)` и сразу перезагружает телеметрию (`loadTelemetry()`), чтобы обновленный размер БД мгновенно отобразился на карточке.
3. `core/scheduler.py`:
   - Проверить существующую фоновую джобу очистки БД (если ее нет - добавить легкую суточную джобу, выполняющую `prune_old_notifications`, `prune_old_records` и `PRAGMA wal_checkpoint(TRUNCATE)`, а `VACUUM` - только если размер БД > `50 МБ` и ночью/в простой, чтобы база никогда больше не раздувалась сама по себе).

### 3.5. Нейтральный `RELEASE_NOTES.md`
Обновить `RELEASE_NOTES.md` строго нейтральным текстом с `<!-- bump: patch -->` (без упоминаний админки, логов, телеметрии, `PlayerSnapshot` и `VACUUM`):
```markdown
<!-- bump: patch -->
Оптимизировано локальное хранение истории состояния персонажа и автоматическое обслуживание базы данных.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_db_optimization.py` и дополнить существующие тесты:

1. **CDC-дедупликация и мгновенная фиксация изменений (`save_player_snapshot`):**
   - Первый вызов создает строку №1 (`inserted=True`).
   - Повторный вызов через `30` секунд с **теми же** значениями **не создает** дубликат (`inserted=False`, в таблице по-прежнему `1` строка).
   - Вызов через `10` секунд с измененным `cigarettes` (+50) или `authority` (+100) **немедленно создает** строку №2 (`inserted=True`, `2` строки в таблице - нулевая потеря данных!).
   - Вызов через `16` минут с теми же значениями создает heartbeat-строку №3 (`inserted=True`, `3` строки в таблице).
   - Если у `PlayerSnapshot` есть тяжелое JSON-поле (`raw_data`), после вставки новой строки у предыдущих строк оно очищено (`None`), а на самой последней - сохранено.
2. **Умный даунсэмплинг и сохранность `ActionLog` (`prune_old_records`):**
   - Подготовить в тестовой БД `PlayerSnapshot`:
     - 5 записей за последние 24 часа -> после очистки остаются **все 5**;
     - 6 записей возрастом 5 дней в пределах одного часа (`10:05`, `10:15`, ..., `10:55`) + 2 записи в другом часе (`11:10`, `11:40`) -> после очистки остаются ровно **2** записи (последняя за `10:xx` и последняя за `11:xx`);
     - 2 записи возрастом 45 дней -> удаляются.
   - Подготовить `ActionLog`:
     - 3 записи возрастом 1 день и 5 дней (включая ошибки) -> после очистки остаются **все 3** (`24h` и `7d` статистика полностью сохранена!);
     - 2 записи возрастом 20 дней -> удаляются.
   - Убедиться, что `accounts`, `bot_configs`, `friend_stats` и `admin_audit_logs` полностью нетронуты.
3. **Реальное сжатие файла SQLite (`compact_database` и `/api/v1/admin/maintenance/prune-db`):**
   - Заполнить временную файловую БД `tmp_path / "bloat.db"` большим числом старых записей (чтобы файл вырос минимум до `> 1 МБ`), вызвать `POST /api/v1/admin/maintenance/prune-db`.
   - Проверить, что `vacuum_performed is True`, `size_after_mb < size_before_mb`, `freed_mb > 0`, а в `AdminAuditLog` появилась запись о действии.
4. **Проверка синтаксиса, нейтральности и регрессий:**
   - `node --check web/static/admin/admin.js`, `node --check web/static/app.js`, `node --check web/static/sw.js`.
   - 0 Unicode Emoji в `web/static/admin/*`.
   - Пользовательский `/prison` (`web/static/index.html`, `web/static/app.js`, `#drawer`) не изменен.
   - `RELEASE_NOTES.md` содержит `<!-- bump: patch -->` и не содержит слов `админ`, `admin`, `телеметр`, `vacuum`, `playersnapshot`, `лог`.
   - Полный прогон `python -m pytest -q tests/` - `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит схемы и всех точек записи `PlayerSnapshot` (`core/models.py`, `core/database.py`, `core/live_state_hub.py`, `workers/`, `web/`)**:
  - Определить точные колонки `PlayerSnapshot` (включая наличие тяжелых JSON-полей) и найти все места, где создаются снимки.
  - Зафиксировать в итоговом отчете точную причину роста `+11.45 МБ` за 10 часов[cite: 10, 15].
- [ ] **Шаг 2. Реализация CDC-дедупликации, очистки исторических блобов, даунсэмплинга и `compact_database` (`core/database.py` и места вызова)**:
  - Внедрить `save_player_snapshot(...)` (мгновенная запись при любом изменении + heartbeat раз в `15` мин + очистка тяжелых JSON-полей у прошлых строк) и перевести на нее все точки записи.
  - Обновить `prune_old_records(...)` (полное разрешение `<= 48ч`, почасовой даунсэмплинг `48ч..30д`, удаление `> 30д`, хранение `ActionLog >= 14д`).
  - Реализовать `compact_database(engine)` (`PRAGMA wal_checkpoint(TRUNCATE)` + `VACUUM` с безопасной обработкой блокировок).
- [ ] **Шаг 3. Подключение к админ-эндпоинту, UI и планировщику (`web/admin_routes.py`, `web/static/admin/admin.js`, `core/scheduler.py`)**:
  - Обновить `POST /api/v1/admin/maintenance/prune-db` и уведомление в `web/static/admin/admin.js` (вывод `size_before_mb -> size_after_mb`, `freed_mb` и автообновление телеметрии).
  - Убедиться, что фоновая суточная очистка в планировщике использует новый даунсэмплинг и `wal_checkpoint(TRUNCATE)`.
- [ ] **Шаг 4. Тесты, нейтральный `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_db_optimization.py`, обновить `RELEASE_NOTES.md` строго нейтральным текстом с `<!-- bump: patch -->`.
  - Прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`), удалить `.pytest_cache` / `__pycache__`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете указать найденную первопричину роста базы, результаты сжатия на тесте, статус тестов и рекомендованное нейтральное commit-сообщение.

### Команды верификации

```bash
node --check web/static/admin/admin.js
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_db_optimization.py tests/test_admin_observability.py tests/test_admin_panel.py
python -m pytest -q tests/
git status --short
```