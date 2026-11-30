# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СОЗДАНИЕ ЛОКАЛЬНОЙ РЕЗЕРВНОЙ КОПИИ ПРОЕКТА И ТОЧКИ ОТКАТА В GIT ПЕРЕД ФАЗОЙ 1

Ты выступаешь в роли Senior DevOps & Release инженера (Git / Python / SQLite / Windows & Linux CLI).

Перед стартом Фазы 1 (изменения в безопасности, шифровании токенов, сетевом слое и уведомлениях) необходимо создать надежную локальную точку отката проекта и зафиксировать текущее стабильное состояние кода в Git.

**Жесткие ограничения и правила безопасности:**
- **НЕ подключаться к VPS** (никаких SSH/SFTP операций, сервер не трогать).
- **НЕ изменять** исходный код приложения, `version.json`, `RELEASE_NOTES.md`, базы данных и конфигурацию проекта.
- **НЕ коммитить и НЕ пушить** изменения в ветку `main` (чтобы не запускать CI/CD деплой из `.github/workflows/deploy.yml`). Разрешена **только** публикация аннотированного Git-тега `pre-phase1-stable` (`git push origin pre-phase1-stable`), которая не триггерит деплой.
- **Категорически запрещено** сохранять резервную копию внутри отслеживаемого дерева Git или индексировать секретные файлы (`.env`, `.env_server`, `*.db`, `*.session*`, `new_admin_token.txt`) - папка бэкапа должна создаваться строго **за пределами репозитория** (`../PrisonBot_backups/`).
- Во всех файлах, логах и отчете использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Проверка чистоты исходного состояния репозитория:**
   - Убедиться, что рабочая ветка - `main`, зафиксировать текущий `HEAD` SHA, дату и сообщение последнего коммита.
   - Проверить `git status --short`: если в рабочем дереве есть незакоммиченные правки, сначала явно зафиксировать их список в отчете (и **не** сбрасывать/удалять пользовательские правки без разрешения; если дерево чистое - продолжать штатно).
2. **Полный локальный физический бэкап за пределами Git-репозитория:**
   - Создать изолированную папку бэкапа с меткой времени на один уровень выше корня проекта: `../PrisonBot_backups/pre_phase1_<YYYYMMDD_HHMMSS>/`.
   - Сохранить в нее консистентную копию локальной SQLite-базы (`storage/prison_bot.db`, а также `storage/prison.db` при наличии) строго через Python `sqlite3.Connection.backup()` (чтобы корректно захватить все транзакции из `-wal` без повреждения файла).
   - Скопировать локальные файлы конфигурации, сессий и справочников (при их наличии):
     - `.env`, `.env_server`, `new_admin_token.txt`;
     - `storage/user_session.session*` (все файлы Telethon-сессии);
     - `storage/runtime_version.json`, `version.json`;
     - `storage/bosses_catalog.json`, `storage/collections_catalog.json`, `storage/tattoo_clothing_cache.json`.
   - Сохранить полный офлайн-снимок кода и истории Git:
     - `repo_snapshot.bundle` (`git bundle create ... --all`);
     - `source_snapshot.zip` (`git archive --format=zip -o ... HEAD`).
   - Сформировать `BACKUP_MANIFEST.json` (список всех файлов бэкапа, размеры в байтах, `SHA-256` контрольные суммы, `HEAD` SHA, счетчики строк основных таблиц SQLite) и краткий `RESTORE_GUIDE.md` с точными командами восстановления.
3. **Фиксация точки отката в Git (локально и на `origin`):**
   - Создать локальную страховочную ветку `backup/pre-phase1-stable` на текущем `HEAD` (оставаясь на ветке `main`).
   - Создать аннотированный тег `pre-phase1-stable` (если такой тег уже существует - не перезатирать молча, а использовать суффикс даты `pre-phase1-stable-<YYYYMMDD>` и указать точное имя в отчете).
   - Отправить только этот тег в удаленный репозиторий `origin` (`git push origin <tag_name>`), не пуша ветку `main`.

---

## 2. КОНФИГУРАЦИЯ

### Входные пути (только чтение)
- Корень репозитория: текущая рабочая директория (`.` / `PrisonBot`).
- Локальные базы данных: `storage/prison_bot.db`, `storage/prison.db` (если существует).
- Локальные секреты и сессии: `.env`, `.env_server`, `new_admin_token.txt`, `storage/user_session.session*`.
- Локальные каталоги и метаданные: `version.json`, `storage/runtime_version.json`, `storage/bosses_catalog.json`, `storage/collections_catalog.json`, `storage/tattoo_clothing_cache.json`.

### Выходные артефакты (строго вне Git-репозитория)
- Каталог бэкапа: `../PrisonBot_backups/pre_phase1_<YYYYMMDD_HHMMSS>/`
  - `db/prison_bot.db` (и `db/prison.db`, если есть)
  - `secrets/.env`, `secrets/.env_server`, `secrets/new_admin_token.txt`, `secrets/user_session.session*` (только реально существующие файлы)
  - `catalogs/bosses_catalog.json`, `catalogs/collections_catalog.json`, `catalogs/tattoo_clothing_cache.json`, `catalogs/version.json`, `catalogs/runtime_version.json`
  - `git/repo_snapshot.bundle`
  - `git/source_snapshot.zip`
  - `BACKUP_MANIFEST.json`
  - `RESTORE_GUIDE.md`

### Выходные Git-ссылки
- Локальная ветка: `backup/pre-phase1-stable` (указывает на `HEAD`).
- Аннотированный тег (локально и на `origin`): `pre-phase1-stable`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Кроссплатформенный сбор локального бэкапа (Python)
Выполнить бэкап через Python (без создания постоянных скриптов внутри репозитория, чтобы `git status` остался абсолютно чистым):
1. Определить `repo_root = Path.cwd().resolve()` и `backup_root = repo_root.parent / "PrisonBot_backups" / f"pre_phase1_{timestamp}"`.
2. Для каждой локальной SQLite-базы (`storage/prison_bot.db`, `storage/prison.db`):
   - Открыть источник в read-only/shared режиме (`sqlite3.connect(str(src), timeout=15.0)`) и выполнить `src.backup(dst)` в `backup_root / "db" / src.name`.
   - Закрыть оба соединения.
   - Открыть созданную копию и выполнить `PRAGMA integrity_check;` (ожидается строго `ok`), а также собрать счетчики строк в ключевых таблицах (`accounts`, `sessions`, `bot_configs`, `player_snapshots`, `action_logs`, `notifications`, `boss_presets`, `friend_stats`, `admin_audit_logs`).
3. Скопировать существующие файлы конфигурации, сессий и каталогов через `shutil.copy2(...)` в подпапки `secrets/` и `catalogs/`.
   - **Не копировать** тяжелую папку `storage/asset_cache/` (18 000+ кэшируемых с CDN картинок - они легко восстанавливаются автоматически и не нужны в бэкапе).
4. Снять Git-архивы:
   ```bash
   git bundle create "<backup_root>/git/repo_snapshot.bundle" --all
   git archive --format=zip -o "<backup_root>/git/source_snapshot.zip" HEAD
   ```
5. Посчитать `SHA-256` и размер в байтах для каждого файла в `backup_root` и записать `BACKUP_MANIFEST.json`.
6. Записать `RESTORE_GUIDE.md` с точными командами отката кода (`git checkout pre-phase1-stable` или восстановление из `repo_snapshot.bundle`) и восстановления локальной БД/секретов.

### 3.2. Создание и публикация Git-точки отката
1. Проверить текущую ветку и статус:
   ```bash
   git branch --show-current
   git status --short
   git rev-parse HEAD
   ```
2. Создать локальную ветку-якорь (не переключаясь с `main`):
   ```bash
   git branch -f backup/pre-phase1-stable HEAD
   ```
3. Создать аннотированный тег и отправить только тег в `origin`:
   ```bash
   git tag -a pre-phase1-stable -m "Стабильная точка отката перед Фазой 1 (безопасность и сетевая оптимизация)"
   git push origin pre-phase1-stable
   ```
4. Убедиться, что ветка `main` не тронута, новых коммитов нет, и CI/CD деплой на VPS не запускался (так как `.github/workflows/deploy.yml` срабатывает только на `push` в ветку `main`).

---

## 4. ТЕСТИРОВАНИЕ

Проверить каждый созданный артефакт и чистоту репозитория:

1. **Целостность копии SQLite:**
   - `PRAGMA integrity_check;` на `backup_root/db/prison_bot.db` возвращает `ok`.
   - Счетчики строк в `backup_root/db/prison_bot.db` совпадают со счетчиками в `storage/prison_bot.db` (если локальная БД существует).
2. **Целостность Git-архивов:**
   - `git bundle verify "<backup_root>/git/repo_snapshot.bundle"` завершается с кодом `0` (`is okay`).
   - Проверка `zipfile.ZipFile("<backup_root>/git/source_snapshot.zip").testzip()` возвращает `None` (0 битых файлов).
3. **Проверка контрольных сумм:**
   - Все файлы из `BACKUP_MANIFEST.json` реально существуют на диске и их `SHA-256` совпадает с записанным в манифесте.
4. **Проверка Git-точки отката и отсутствия утечек:**
   - `git show --stat --no-patch pre-phase1-stable` показывает актуальный `HEAD`.
   - `git ls-remote --tags origin pre-phase1-stable` подтверждает наличие тега на GitHub.
   - `git status --short` не содержит никаких временных скриптов или бэкап-файлов внутри репозитория.
   - Контрольный прогон легких тестов целостности (`tests/test_versioning.py`, `tests/test_db_optimization.py`) подтверждает, что репозиторий не поврежден (`0 failed`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика текущего состояния Git и локальных файлов**:
  - Проверить `git branch --show-current`, `git status --short`, `git log -1 --oneline` и наличие локальных файлов (`storage/prison_bot.db`, `.env`, `storage/user_session.session*`).
- [ ] **Шаг 2. Создание локального физического бэкапа вне репозитория (`../PrisonBot_backups/pre_phase1_<timestamp>/`)**:
  - Выполнить консистентный `sqlite3.backup()` для локальных `.db` файлов, скопировать существующие `.env`/сессии/каталоги, создать `repo_snapshot.bundle` и `source_snapshot.zip`.
  - Сгенерировать `BACKUP_MANIFEST.json` (с `SHA-256` и счетчиками таблиц БД) и `RESTORE_GUIDE.md`.
- [ ] **Шаг 3. Фиксация точки отката в Git**:
  - Создать локальную ветку `backup/pre-phase1-stable` на текущем `HEAD`.
  - Создать аннотированный тег `pre-phase1-stable` и выполнить `git push origin pre-phase1-stable` (строго только тег, без пуша `main`!).
- [ ] **Шаг 4. Верификация целостности и итоговый отчет**:
  - Проверить `PRAGMA integrity_check`, `git bundle verify`, `testzip()`, `git ls-remote --tags origin pre-phase1-stable`, `git status --short` и контрольные тесты.
  - В итоговом отчете привести: полный путь к папке локального бэкапа, перечень сохраненных файлов с размерами, результат `integrity_check` и счетчики таблиц БД, подтверждение тега `pre-phase1-stable` на `origin` и подтверждение чистоты `git status`.

### Команды верификации

```bash
git status --short
git show --stat --no-patch pre-phase1-stable
git ls-remote --tags origin pre-phase1-stable
python -m pytest -q tests/test_versioning.py tests/test_db_optimization.py
```