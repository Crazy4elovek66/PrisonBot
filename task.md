# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: READ-ONLY АУДИТ РЕАЛЬНОГО ПОТРЕБЛЕНИЯ ПАМЯТИ (PSS/SWAP), НАСТРОЕК POSTGRESQL 18 И ПУЛА СОЕДИНЕНИЙ OBWAKBOT

Ты выступаешь в роли Senior Linux SRE / PostgreSQL DBA инженера (Ubuntu/Debian, PostgreSQL 18, SQLAlchemy 2.0, `/proc` memory accounting, SSH-диагностика).

**Контекст:**
- На боевом VPS-сервере (`ssh vps`, `1` vCPU, `~2` ГБ RAM, `2` ГБ Swap) работают `ObwakBot` (`prisonbot.service` + PostgreSQL 18), `autoclip_service` (Docker) и `crayfish_omni_hub` (Docker).
- В обычном мониторинге по `RSS` процессы PostgreSQL 18 суммарно показывают `~600-675` МБ при размере БД `prisonbot` всего `~71` МБ, а в Swap вытеснено `~350-370` МБ.
- В Linux суммирование `RSS` по нескольким процессам PostgreSQL дает двойной подсчет общей памяти (`shared_buffers`), поэтому перед принятием решения о тюнинге PostgreSQL или пула SQLAlchemy нужно измерить **реальное** потребление памяти (`PSS`, `Private_Dirty` и `Swap` по `/proc/<pid>/smaps_rollup`) и снять текущие настройки PostgreSQL 18 и пула подключений `ObwakBot`.

**Жесткие ограничения и правила безопасности:**
- **СТРОГО READ-ONLY РЕЖИМ:** категорически запрещено изменять `postgresql.conf`, перезапускать сервисы, редактировать файлы на VPS или в локальном репозитории, а также выполнять `git commit` и `git push`.
- **Маскирование секретов:** не выводить в отчет пароли, токены, содержимое `.env` и строки подключения `DATABASE_URL` с учетными данными.
- В итоговом отчете использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

Подключиться к серверу через `ssh vps` и проверить локальную кодовую базу `ObwakBot` (read-only), собрав точные данные по 4 направлениям:

### 1.1. Реальное потребление RAM (`PSS` + `Swap`) без двойного подсчета
- С помощью чтения `/proc/<pid>/smaps_rollup` (или `smem`, если установлен; если нет - через однострочник на `python3` / `awk` прямо на VPS) собрать таблицу реального потребления памяти с группировкой по сервисам/проектам:
  - `PostgreSQL 18` (все процессы `postgres`, раздельно показать сумму `RSS`, сумму `PSS`, сумму `Private_Dirty`/`USS` и сумму `Swap`);
  - `ObwakBot` (`prisonbot.service`);
  - `Конвейер клипов` (`autoclip_service`);
  - `Ракомани` (`crayfish_omni_hub`);
  - `Docker / containerd` (`dockerd`, `containerd`, `containerd-shim`);
  - `Nginx` и системные службы.
- Сравнить итоговую сумму `PSS` с выводом `free -m` и `/proc/meminfo` (`MemTotal`, `MemAvailable`, `SwapTotal`, `SwapFree`, `Shmem`, `AnonPages`, `Cached`), чтобы точно увидеть, кто именно занимает оперативную память и кто вытеснен в Swap.

### 1.2. Текущие настройки и статистика PostgreSQL 18 (read-only SQL)
- Подключиться к PostgreSQL 18 на VPS (`sudo -u postgres psql`) и снять:
  1. Ключевые параметры памяти и подключений: `shared_buffers`, `work_mem`, `maintenance_work_mem`, `effective_cache_size`, `max_connections`, `max_worker_processes`, `max_parallel_workers`, `wal_buffers`, `temp_buffers`, `autovacuum_max_workers`, а также путь к активному `config_file` и наличие переопределений в `pg_settings` (`source != 'default'`).
  2. Состояние подключений из `pg_stat_activity` (группировка по `datname`, `usename`, `state`: сколько `active`, сколько `idle`, сколько `idle in transaction`).
  3. Эффективность кэша (`blks_hit`, `blks_read`, cache hit ratio `%`) и размер БД `prisonbot` из `pg_stat_database`.

### 1.3. Настройки пула соединений SQLAlchemy в `ObwakBot`
- В локальном репозитории (`core/db/` / `core/config.py`) проверить, с какими параметрами создается движок SQLAlchemy (`create_async_engine` / `create_engine`):
  - `pool_size`, `max_overflow`, `pool_timeout`, `pool_recycle`, `pool_pre_ping`, класс пула (`AsyncAdaptedQueuePool` / `NullPool` и т.д.).
  - Проверить, нет ли дополнительных движков/пулов (например, для `APScheduler` или отдельных воркеров), которые держат свои постоянные соединения к PostgreSQL.

### 1.4. Вывод и оценка реального потенциала экономии RAM
- Дать четкий и честный вердикт по цифрам:
  1. Сколько **реальных** МБ RAM (`PSS` + `Swap`) сейчас ест PostgreSQL 18 (в сравнении с обманчивым суммарным `RSS`).
  2. Сколько примерно МБ RAM реально освободится, если поджать пул соединений (например, до `pool_size=4-5`, `max_overflow=5-10`) и/или параметры `postgresql.conf` - и есть ли вообще смысл трогать PostgreSQL прямо сейчас.
  3. Кто является главным реальным потребителем оперативной памяти на сервере (по `PSS + Swap`).

---

## 2. КОНФИГУРАЦИЯ

### Целевые источники (строго read-only)
- VPS: `ssh vps` (`instance303930.waicore.network`).
- Локальный код `ObwakBot`: `core/db/` и `core/config.py` (только чтение).
- Изменяемые файлы: отсутствуют.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
Read-Only диагностика памяти и PostgreSQL:
  ├── 1. VPS /proc/<pid>/smaps_rollup -> точный PSS, RSS, Private_Dirty и Swap по каждому проекту
  ├── 2. VPS /proc/meminfo & free -m -> сверка MemAvailable, Shmem, Swap
  ├── 3. VPS PostgreSQL 18 (psql) -> pg_settings (non-default + memory), pg_stat_activity, cache hit ratio
  ├── 4. Локальный код ObwakBot -> параметры пула SQLAlchemy (pool_size, max_overflow, recycle)
  └── 5. Итоговый отчет -> сравнение RSS vs PSS и честная оценка выгоды от тюнинга БД
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Проверка неизменности VPS:** убедиться, что `prisonbot.service`, `postgresql@18-main.service`, `nginx.service`, `autoclip_service` и `crayfish_omni_hub` работают в штатном режиме без перезапусков.
2. **Проверка локального репозитория:** `git status --short` не содержит новых или измененных файлов.
3. **Проверка безопасности:** в тексте отчета отсутствуют пароли, токены и секреты из `.env`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Снятие реальной памяти (`PSS` / `RSS` / `Swap`) на VPS через `ssh vps`**:
  - Выполнить read-only подсчет по `/proc/<pid>/smaps_rollup` с разбивкой по проектам (`PostgreSQL`, `ObwakBot`, `autoclip_service`, `crayfish_omni_hub`, `Docker/containerd`, `Nginx`, прочее) и сверкой с `free -m`.
- [ ] **Шаг 2. Аудит настроек PostgreSQL 18 на VPS и пула SQLAlchemy в коде `ObwakBot`**:
  - Снять активные параметры `postgresql.conf` / `pg_settings`, `pg_stat_activity` и cache hit ratio.
  - Найти и зафиксировать точные параметры пула соединений в `core/db/` и `core/config.py`.
- [ ] **Шаг 3. Формирование итогового отчета**:
  - Проверить целостность сервисов на VPS и чистоту `git status --short`.
  - Представить компактные таблицы (`RSS vs PSS vs Swap`, настройки PostgreSQL, параметры пула) и ясный инженерный вывод: стоит ли сейчас тюнить PostgreSQL и сколько реальных МБ RAM это даст.

### Справочный набор read-only команд

```bash
# 1. Реальная память (PSS/RSS/Swap) по ключевым сервисам на VPS
ssh vps 'python3 -c "
import os, glob
groups = {}
for p in glob.glob(\"/proc/[0-9]*\"):
    pid = os.path.basename(p)
    try:
        cmd = open(f\"{p}/cmdline\", \"rb\").read().replace(b\"\\x00\", b\" \").decode(errors=\"ignore\").strip()
        if not cmd: continue
        smaps = open(f\"{p}/smaps_rollup\").read()
    except Exception:
        continue
    vals = {}
    for line in smaps.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in (\"Rss:\", \"Pss:\", \"Private_Dirty:\", \"Swap:\", \"SwapPss:\"):
            vals[parts[0][:-1]] = int(parts[1])
    if \"postgres:\" in cmd or \"/usr/lib/postgresql\" in cmd: g = \"PostgreSQL 18\"
    elif \"/opt/prisonbot\" in cmd: g = \"ObwakBot\"
    elif \"uvicorn src.main:app\" in cmd: g = \"Rakomani (crayfish)\"
    elif \"python main.py\" in cmd: g = \"Autoclip (clips)\"
    elif \"dockerd\" in cmd or \"containerd\" in cmd or \"docker-proxy\" in cmd: g = \"Docker/containerd\"
    elif \"nginx\" in cmd: g = \"Nginx\"
    else: g = \"System/Other\"
    st = groups.setdefault(g, {\"cnt\": 0, \"Rss\": 0, \"Pss\": 0, \"Private_Dirty\": 0, \"Swap\": 0, \"SwapPss\": 0})
    st[\"cnt\"] += 1
    for k in (\"Rss\", \"Pss\", \"Private_Dirty\", \"Swap\", \"SwapPss\"):
        st[k] += vals.get(k, 0)
for g, st in sorted(groups.items(), key=lambda x: -x[1][\"Pss\"]):
    print(f\"{g:22} procs={st[\x27cnt\x27]:3} RSS={st[\x27Rss\x27]/1024:6.1f}M PSS={st[\x27Pss\x27]/1024:6.1f}M PrivDirty={st[\x27Private_Dirty\x27]/1024:6.1f}M Swap={st[\x27Swap\x27]/1024:6.1f}M SwapPss={st[\x27SwapPss\x27]/1024:6.1f}M\")
"'

# 2. Сводка памяти ОС и PostgreSQL 18 (read-only)
ssh vps 'free -m && grep -E "^(MemTotal|MemAvailable|Shmem|SwapTotal|SwapFree|Cached|AnonPages):" /proc/meminfo'
ssh vps 'sudo -u postgres psql -c "SELECT name, setting, unit, source FROM pg_settings WHERE name IN (\x27shared_buffers\x27,\x27work_mem\x27,\x27maintenance_work_mem\x27,\x27effective_cache_size\x27,\x27max_connections\x27,\x27max_worker_processes\x27,\x27max_parallel_workers\x27,\x27wal_buffers\x27,\x27autovacuum_max_workers\x27,\x27config_file\x27) ORDER BY name;" -c "SELECT datname, usename, state, count(*) FROM pg_stat_activity GROUP BY 1,2,3 ORDER BY 4 DESC;" -c "SELECT datname, blks_hit, blks_read, round(100.0 * blks_hit / NULLIF(blks_hit + blks_read, 0), 2) AS hit_pct FROM pg_stat_database WHERE datname = \x27prisonbot\x27;"'
```