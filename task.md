# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСТАНОВКА POSTGRESQL 18 И БЕЗОПАСНЫЙ ПЕРЕНОС БОЕВОЙ БАЗЫ ДАННЫХ `PRISONBOT` НА VPS С АВТОСВЕРКОЙ И ОТКАТОМ

Ты выступаешь в роли Senior DevOps / SRE & PostgreSQL инженера (Ubuntu Linux / systemd / PostgreSQL 18 / Python AsyncIO / SSH).

Код Фазы 3Б уже прошел GitHub Actions и выкачен на боевой VPS в `/opt/prisonbot` (включая скрипты `/opt/prisonbot/scripts/setup_postgres_vps.sh` и `/opt/prisonbot/scripts/migrate_sqlite_to_postgres.py`).

Необходимо подключиться к боевому VPS по SSH (используя данные из отдельного локального файла с доступом к серверу, который предоставил пользователь в рабочей папке), установить и экономно настроить **PostgreSQL 18**, безопасно перенести все данные из `/opt/prisonbot/storage/prison_bot.db` в PostgreSQL с 100% сверкой числа строк по каждой таблице, переключить `/opt/prisonbot/.env` на новую БД, убедиться в штатной работе `prisonbot.service` и проверить создание резервной копии через `pg_dump`.

**Жесткие ограничения и правила безопасности:**
- **Строгая конфиденциальность секретов:** КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО выводить в итоговый отчет, консоль или логи IP-адрес сервера, пароль `root`, сгенерированный пароль PostgreSQL, полную строку `DB_URL` с паролем, а также любые токены/ключи из `/opt/prisonbot/.env`. В отчете указывать только маскированный вид (`postgresql+asyncpg://prisonbot:***@127.0.0.1:5432/prisonbot`).
- **Только серверная миграция (Zero Repo Changes):** НЕ изменять локальные файлы репозитория на ноутбуке, НЕ трогать `RELEASE_NOTES.md`, `version.json`, НЕ выполнять `git commit` и `git push`, и НЕ добавлять локальный файл с SSH-доступами в Git.
- **Изоляция соседних сервисов VPS:** НЕ перезапускать, НЕ останавливать и НЕ менять конфигурации `nginx`, системного фаервола и других сервисов/проектов на сервере. Работать строго в рамках `postgresql`, `/opt/prisonbot` и `prisonbot.service`.
- **PostgreSQL только на `localhost`:** убедиться, что PostgreSQL слушает строго `127.0.0.1:5432` (никакого внешнего доступа `0.0.0.0` / `*`).
- **Принцип безопасного отката (Fail-Safe Rollback):** перед любыми изменениями создать резервные копии `/opt/prisonbot/.env` и `/opt/prisonbot/storage/prison_bot.db`. При любой ошибке на этапе переноса, сверки `COUNT(*)` или проверки здоровья сервиса - немедленно восстановить старый `.env`, запустить `prisonbot.service` на прежней базе и сообщить точную причину.
- Во всех командах, комментариях и итоговом отчете использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Предварительный аудит VPS (Read-Only Pre-Flight):**
   - Найти локальный файл с SSH-доступом (`root`, IP, пароль), проверить, что он не отслеживается Git (`git status --short`), и подключиться к VPS (например, через Python `paramiko` или установленный SSH-клиент без интерактивного зависания).
   - Проверить состояние VPS до изменений:
     - версия ОС (`/etc/os-release`), свободное место на диске (`df -h /`) и свободная оперативная память (`free -m`);
     - статус `prisonbot.service` (`systemctl is-active prisonbot.service`), наличие `/opt/prisonbot/storage/prison_bot.db` и установленного `asyncpg` в `/opt/prisonbot/venv`;
     - наличие и содержимое скриптов `/opt/prisonbot/scripts/setup_postgres_vps.sh` и `/opt/prisonbot/scripts/migrate_sqlite_to_postgres.py`;
     - текущий `DB_URL` в `/opt/prisonbot/.env` (без вывода секретов): если сервис уже переключен на `postgresql+asyncpg://` и работает без ошибок - остановиться и сообщить об этом без повторной миграции.

2. **Полный бэкап до начала работ:**
   - Сохранить резервную копию `/opt/prisonbot/.env` в `/opt/prisonbot/backups/env_pre_pg_<YYYYMMDD_HHMMSS>.bak` с правами `chmod 600`.
   - Снять консистентную резервную копию SQLite через `sqlite3.backup()` в `/opt/prisonbot/backups/prison_bot_pre_pg_<YYYYMMDD_HHMMSS>.db`.

3. **Установка и настройка PostgreSQL 18 на VPS:**
   - Если PostgreSQL 18 еще не установлен - выполнить `/opt/prisonbot/scripts/setup_postgres_vps.sh` (предварительно проверив, что скрипт совместим с текущей версией ОС на VPS и выставляет `listen_addresses = 'localhost'` и экономные лимиты RAM `shared_buffers = 128MB`, `work_mem = 4MB`, `max_connections = 60`).
   - Проверить, что служба `postgresql` активна, слушает только `127.0.0.1:5432`, а `/opt/prisonbot/venv/bin/python` успешно подключается через `asyncpg` и получает версию `PostgreSQL 18.x`.

4. **Перенос данных без потерь (короткое окно обслуживания ~15-30 сек):**
   - Остановить `prisonbot.service`, чтобы исключить новые записи в SQLite во время копирования.
   - Снять финальный «холодный» снимок SQLite через `sqlite3.backup()` (корректно сливает `-wal`) в `/opt/prisonbot/backups/prison_bot_final_sqlite_<YYYYMMDD_HHMMSS>.db`.
   - Выполнить перенос всех таблиц:
     `/opt/prisonbot/venv/bin/python /opt/prisonbot/scripts/migrate_sqlite_to_postgres.py --sqlite <final_db> --postgres "$NEW_DB_URL" --truncate-target`
   - Выполнить независимую проверку совпадения числа строк по каждой таблице:
     `/opt/prisonbot/venv/bin/python /opt/prisonbot/scripts/migrate_sqlite_to_postgres.py --sqlite <final_db> --postgres "$NEW_DB_URL" --verify-only`
   - Убедиться, что код возврата `0` и расхождений `0` по всем таблицам (особенно `accounts`, `sessions`, `bot_configs`, `player_snapshots`, `notifications`, `boss_presets`, `friend_stats`, `tracked_candidates`, `daily_resource_snapshots`, `monthly_tasks_schedule`).

5. **Переключение `.env`, запуск `prisonbot.service` и проверка резервного копирования:**
   - Атомарно обновить строку `DB_URL=...` в `/opt/prisonbot/.env` (не затрагивая остальные переменные, сохранить права `chmod 600 /opt/prisonbot/.env`).
   - Запустить `prisonbot.service` и дождаться прогрева.
   - Провести 5-ступенчатую проверку здоровья сервиса (systemd, HTTP `/`, `/api/v1/version`, телеметрия размера БД и счетчиков таблиц, чистый `journalctl` без ошибок и без SQLite-fallback).
   - Проверить совместимость с автоматическими бэкапами GitHub Actions (`deploy.yml`): выполнить тестовый `pg_dump` (с тем же механизмом, что прописан в `.github/workflows/deploy.yml`) в `/opt/prisonbot/backups/prisonbot_post_migrate_<YYYYMMDD_HHMMSS>.sql.gz` и убедиться, что архив непустой и валидный (`gzip -t`).
   - Оставить исходный файл `/opt/prisonbot/storage/prison_bot.db` нетронутым (или переименованным в `/opt/prisonbot/backups/...`) как холодный страховочный резерв.

---

## 2. КОНФИГУРАЦИЯ

### Целевые пути на VPS (боевой сервер)
- Рабочий каталог проекта: `/opt/prisonbot`
- Виртуальное окружение Python: `/opt/prisonbot/venv`
- Файл конфигурации: `/opt/prisonbot/.env` (права `600`, меняется только `DB_URL`)
- Каталог резервных копий: `/opt/prisonbot/backups/`
- Исходная база SQLite: `/opt/prisonbot/storage/prison_bot.db`
- Скрипты миграции на VPS:
  - `/opt/prisonbot/scripts/setup_postgres_vps.sh`
  - `/opt/prisonbot/scripts/migrate_sqlite_to_postgres.py`
- Системные службы:
  - `postgresql` (PostgreSQL 18, порт `127.0.0.1:5432`)
  - `prisonbot.service` (веб-сервер на `127.0.0.1:8085`)

### Локальная рабочая станция (Windows)
- Только чтение локального файла с SSH-доступами пользователя (без изменений в репозитории и без коммитов).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Способ подключения к VPS
1. Проверить наличие `paramiko` в локальном Python (или установить локально при отсутствии, не меняя `requirements.txt` проекта).
2. Выполнять удаленные команды через SSH-сессию с жесткими таймаутами, передавая секретные значения (`NEW_DB_URL`) только через переменные окружения / временный файл с правами `600` внутри удаленной сессии (и удалять временные файлы сразу после завершения).

### 3.2. Проверка и запуск `setup_postgres_vps.sh`
1. Прочитать `/opt/prisonbot/scripts/setup_postgres_vps.sh` на VPS перед запуском.
2. Проверить, что после его выполнения:
   - в `/etc/postgresql/18/main/conf.d/99-prisonbot.conf` задано `listen_addresses = 'localhost'` и экономные параметры памяти (`shared_buffers = 128MB`, `work_mem = 4MB`, `max_connections = 60`, `effective_cache_size = 384MB`);
   - `ss -tulpn | grep 5432` показывает прослушивание строго на `127.0.0.1:5432` (и/или `[::1]:5432`), а НЕ `0.0.0.0:5432`;
   - пользователь `prisonbot` имеет полные права на базу `prisonbot` и схему `public` (в PostgreSQL 15+ права `CREATE` на `public` по умолчанию ограничены, поэтому убедиться, что `ALTER DATABASE prisonbot OWNER TO prisonbot;` и `GRANT ALL ON SCHEMA public TO prisonbot;` выполнены!).

### 3.3. Совместимость `deploy.yml` с `pg_dump`
1. Сверить блок бэкапа в `.github/workflows/deploy.yml` с реальным форматом `DB_URL` в `/opt/prisonbot/.env`:
   - Убедиться, что при следующем `git push` команда `pg_dump` в `deploy.yml` отработает под `root` без запроса пароля и без ошибки (например, если `DB_URL` имеет префикс `postgresql+asyncpg://`, а `pg_dump` требует `postgresql://` - проверить, как `deploy.yml` разбирает `DB_URL`! Если в `deploy.yml` обнаружится несовместимость формата `postgresql+asyncpg://` для `pg_dump` - обязательно зафиксировать это в отчете, чтобы исправить следующим точечным коммитом).

### 3.4. Безопасный алгоритм переключения и автоотката
```bash
# Псевдоалгоритм на VPS:
# 1. Backup .env -> /opt/prisonbot/backups/env_pre_pg_<TS>.bak (chmod 600)
# 2. Backup SQLite -> /opt/prisonbot/backups/prison_bot_pre_pg_<TS>.db
# 3. Install & verify PostgreSQL 18 + asyncpg connectivity
# 4. systemctl stop prisonbot.service
# 5. Final cold SQLite backup -> /opt/prisonbot/backups/prison_bot_final_sqlite_<TS>.db
# 6. migrate_sqlite_to_postgres.py --truncate-target
# 7. migrate_sqlite_to_postgres.py --verify-only  (при ошибке -> start prisonbot.service на старом .env и выход!)
# 8. Атомарно заменить DB_URL в /opt/prisonbot/.env (chmod 600)
# 9. systemctl start prisonbot.service
# 10. Health-check (systemd + HTTP 8085 + /api/v1/version + телеметрия БД + journalctl 60-90с без ERROR)
#     При любом сбое -> cp env_pre_pg_<TS>.bak /opt/prisonbot/.env && systemctl restart prisonbot.service
```

---

## 4. ТЕСТИРОВАНИЕ

После переключения на PostgreSQL 18 выполнить и зафиксировать в отчете результаты всех проверок на VPS (без вывода паролей и IP):

1. **Проверка PostgreSQL 18 и сетевой изоляции:**
   - `psql` / `asyncpg` возвращает версию `PostgreSQL 18.x`.
   - `ss -tulpn | grep 5432` подтверждает привязку строго к `127.0.0.1` / `::1`.
   - `free -m` и `df -h /` показывают достаточный запас RAM и диска.
2. **Проверка полноты переноса данных:**
   - `--verify-only` вернул код `0` и `100%` совпадение `COUNT(*)` по всем таблицам между SQLite и PostgreSQL 18.
   - `accounts` содержит `account_id = 1` с ролью `superadmin`, а `pg_get_serial_sequence` синхронизирован (`last_value >= MAX(id)`).
3. **Проверка живой работы `prisonbot.service` (наблюдение 30-45 секунд после старта):**
   - `systemctl is-active prisonbot.service` == `active`.
   - `GET http://127.0.0.1:8085/` -> `HTTP 200`.
   - `GET http://127.0.0.1:8085/api/v1/version` -> валидный JSON с текущей версией.
   - `GET http://127.0.0.1:8085/admin/api/overview` (с токеном из `.env`) -> `db.size_mb > 0` и ненулевые счетчики строк.
   - В `journalctl -u prisonbot.service --since "<время старта>" --no-pager` отсутствуют `ERROR`, `Traceback`, `DataError`, `IntegrityError`, `UndefinedTableError` и предупреждения о legacy SQLite; воркеры и `LiveStateHub` выполнили первичный прогрев и штатные циклы.
4. **Проверка резервного копирования PostgreSQL:**
   - Создан тестовый архив `/opt/prisonbot/backups/prisonbot_post_migrate_<TS>.sql.gz`, размер > `1 КБ`, `gzip -t` вернул код `0`.
5. **Проверка чистоты локального репозитория:**
   - `git status --short` на ноутбуке не содержит измененных отслеживаемых файлов.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Pre-Flight диагностика VPS и проверка скриптов**:
  - Подключиться к VPS по SSH с использованием локального файла доступа, проверить ОС, RAM, диск, статус `prisonbot.service`, `asyncpg` и прочитать `/opt/prisonbot/scripts/setup_postgres_vps.sh` и `/opt/prisonbot/scripts/migrate_sqlite_to_postgres.py`.
- [ ] **Шаг 2. Резервное копирование и установка PostgreSQL 18**:
  - Сохранить бэкапы `/opt/prisonbot/.env` и `/opt/prisonbot/storage/prison_bot.db` в `/opt/prisonbot/backups/`.
  - Запустить `setup_postgres_vps.sh`, проверить `postgresql` (`18.x`), `127.0.0.1:5432`, права пользователя `prisonbot` на БД/схему `public` и тестовый коннект из `/opt/prisonbot/venv/bin/python` через `asyncpg`.
- [ ] **Шаг 3. Остановка бота, перенос данных и 100% сверка**:
  - Остановить `prisonbot.service`, снять финальный консистентный снимок SQLite (`sqlite3.backup()`).
  - Выполнить `migrate_sqlite_to_postgres.py --truncate-target` и контрольную сверку `--verify-only` (код `0`, `0` расхождений).
- [ ] **Шаг 4. Переключение `.env`, запуск сервиса, проверка логов и `pg_dump`**:
  - Обновить только `DB_URL` в `/opt/prisonbot/.env` (`chmod 600`), запустить `prisonbot.service`, провести полный health-check (systemd, HTTP, API, телеметрия БД, 30-45с логов `journalctl` без ошибок; при любом сбое - немедленный автооткат на бэкап `.env`).
  - Проверить создание и целостность `pg_dump`-бэкапа и сверить совместимость с блоком бэкапа в `.github/workflows/deploy.yml`.
- [ ] **Шаг 5. Итоговый отчет без секретов**:
  - Убедиться, что на ноутбуке `git status --short` чистый (ничего не коммитить и не пушить).
  - Выдать подробный отчет: версия PostgreSQL 18 на VPS, таблица перенесенных строк (`SQLite` vs `PostgreSQL`), время простоя при переключении, потребление RAM до/после, статус `prisonbot.service` и логов, результат проверки `pg_dump` и наличие/отсутствие нюансов с `deploy.yml` (строго без IP, паролей и токенов!).

### Контрольные проверки на VPS (выполняются агентом по SSH)

```bash
systemctl is-active postgresql
systemctl is-active prisonbot.service
ss -tulpn | grep 5432
free -m
df -h /
gzip -t /opt/prisonbot/backups/prisonbot_post_migrate_*.sql.gz
journalctl -u prisonbot.service -n 80 --no-pager
```