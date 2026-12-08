# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ГЛУБОКИЙ READ-ONLY АУДИТ ПРОИЗВОДИТЕЛЬНОСТИ СИСТЕМЫ (ФРОНТЕНД, БЭКЕНД, БД, СЕТЬ И VPS)

Ты выступаешь в роли Senior Principal Full-Stack & Performance инженера (Python 3.10/3.11 / FastAPI / PostgreSQL 18 / Vanilla JS / CSS / Nginx / Linux).

**Контекст текущего состояния (`ObwakBot`, `v3.21.2`, 8 активных аккаунтов, 170 фоновых задач):**
- После оптимизации памяти VPS (удаление `crayfish_omni_hub` и лимит `600M` для `autoclip_service`) ресурсы сервера в норме (RAM `61.5%`, Swap `6%`, LA `0.2-0.33`).
- При этом субъективно ощущается замедление работы интерфейса (подтормаживание фронтенда, отзывчивости кликов или подгрузки данных).
- Необходимо провести **глубокий комплексный аудит** в строго **READ-ONLY** режиме, чтобы точно отделить сетевые задержки от реальных узких мест на фронтенде, бэкенде, в PostgreSQL 18 и в воркерах (включая `BossWorker`).
- По результатам этого аудита будет сформировано следующее ТЗ на оптимизацию `BossWorker` и устранение всех выявленных проблем.

**Жесткие ограничения:**
- **СТРОГО READ-ONLY:** не изменять ни один файл в репозитории, не трогать `version.json`, `RELEASE_NOTES.md`, не вносить правки на VPS и не перезапускать сервисы.
- Все команды на VPS (`ssh vps`) должны быть исключительно диагностическими (чтение метрик, логов, замеров `curl`, `EXPLAIN` / `pg_stat_*`).
- В отчете не выводить токены, пароли и секреты из `.env` или БД.
- Использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Аудит фронтенда (поиск причин подтормаживания UI)
1. Провести ревизию клиентского кода (`web/static/app.js`, `web/static/js/*.js`, `web/static/styles.css`, `web/static/theme_winter.css`, `web/static/js/seasonal_effects.js`):
   - **Сезонные эффекты (`seasonal_effects.js` / `theme_winter.css`):** проверить, как реализован падающий снег и зимняя тема (Canvas `requestAnimationFrame` 60 FPS, CSS-анимации, количество частиц, `backdrop-filter: blur`, тяжелые `box-shadow`), и оценить их влияние на CPU/GPU браузера (особенно на мобильных и при открытом окне).
   - **Частота перерисовок DOM и SSE (`live_sse.js`, `app.js`):** проверить, не перестраивается ли весь DOM вкладок целиком (`innerHTML = ...`) на каждый SSE-тик или каждые 1-5 секунд без проверки реального изменения данных (diff).
   - **Таймеры и утечки (`setInterval` / `setTimeout` / `requestAnimationFrame`):** найти все активные интервалы и анимационные циклы (таймеры отката, Примерочная `fitting_room.js`, пинг-поллинг, автообновление админки) - проверить, останавливаются ли они при переключении вкладок или сворачивании окна (`document.hidden`).
   - **Сетевые запросы с фронта:** проверить, нет ли дублирующихся запросов при открытии/переключении вкладок, тяжелых ответов JSON (> 200-500 КБ) или отсутствия сжатия `gzip` / кэширования статики и ассетов в Nginx.

### 1.2. Аудит бэкенда, Event Loop и воркеров
1. Проверить время отклика и нагрузку на `event loop` FastAPI (`web/app.py`, `web/routers/*.py`, `core/state_hub.py`, `core/scheduler.py`):
   - Найти потенциальные синхронные блокирующие операции внутри `async def` (синхронное чтение/запись диска, тяжелый `json.loads`/`json.dumps`, синхронные вызовы `psutil`/подпроцессов, долгие удержания `asyncio.Lock`).
   - Измерить реальное время ответа ключевых эндпоинтов локально на VPS (`http://127.0.0.1:8085/...`) и снаружи через Nginx (`https://zvezdoed.space/prison/...`): статика (`app.js`, `styles.css`), `/api/v1/ping`, `/api/v1/live/profile`, `/api/v1/live/boss`, `/api/v1/live/prisons`, `/api/v1/notifications`.
2. **Аудит частоты запросов к игровому серверу и `BossWorker` (`workers/boss_worker.py`, `core/scheduler.py`):**
   - Подсчитать по реальным логам VPS (`journalctl -u prisonbot.service`) фактическое количество исходящих HTTP-запросов в минуту к `oldprison-prod.luckygem.online` в разбивке по эндпоинтам (`/api/boss/bootstrap`, `/api/boss/list`, `/api/friendship/requests`, `/api/player/me`, `/api/interaction/perform` и др.).
   - Зафиксировать точную картину по `BossWorker`: сколько холостых запросов в минуту/час тратится на аккаунты с уже выбитым дневным лимитом боссов или без ключей, и где безопасно ввести кэширование/увеличенный интервал.

### 1.3. Аудит PostgreSQL 18 и VPS
1. Проверить состояние `PostgreSQL 18` на VPS (read-only):
   - Количество активных и `idle` подключений (`pg_stat_activity`), размеры топ-10 самых тяжелых таблиц и индексов (`pg_total_relation_size`).
   - Наличие `dead tuples` / раздувания таблиц (`pg_stat_user_tables`) и медленных запросов / последовательных сканирований (`seq_scan` vs `idx_scan`).
2. Проверить сетевые и системные метрики VPS:
   - RTT от VPS до `oldprison-prod.luckygem.online` (средний и p95 пинг).
   - Наличие `502`/`504`/таймаутов или медленных ответов (`upstream_response_time`) в логах Nginx.
   - Нагрузку на CPU/диск (`iostat` / `vmstat` / `ps`) во время работы 8 активных аккаунтов.

---

## 2. КОНФИГУРАЦИЯ

### Проверяемые области (строго read-only)
- Фронтенд: `web/static/app.js`, `web/static/js/*.js` (`seasonal_effects.js`, `live_sse.js`, `bosses_prisons.js`, `fitting_room.js`, `profile_routine.js`), `web/static/styles.css`, `web/static/theme_winter.css`, `web/static/admin/admin.js`.
- Бэкенд и воркеры: `web/routers/*.py`, `core/state_hub.py`, `core/scheduler.py`, `workers/boss_worker.py`, `workers/social_worker.py`, `workers/routine_worker.py`, `client/http_client.py`.
- Продакшен VPS (`ssh vps`): `nginx` конфиг `/etc/nginx/sites-available/zvezdoed.space` и `/etc/nginx/conf.d/gzip.conf`, логи `journalctl -u prisonbot.service`, статистика `PostgreSQL 18` (`prisonbot`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### Структура итогового отчета аудита
По результатам проверки сформировать структурированный отчет с конкретными цифрами (без общих предположений):
1. **Диагноз по фронтенду:** что именно грузит браузер (анимации/снег, перерисовки DOM, таймеры, размер ответов, кэш Nginx) - с указанием конкретных файлов и строк.
2. **Диагноз по сети и времени ответа API:** таблица замеров `TTFB` и `Total time` (локально `127.0.0.1:8085` vs `https://zvezdoed.space/prison/` vs RTT до игры).
3. **Диагноз по бэкенду, воркерам и `BossWorker`:** топ эндпоинтов по количеству запросов в минуту, доля холостых циклов `BossWorker`, наличие блокировок `event loop`.
4. **Диагноз по PostgreSQL 18:** топ таблиц по размеру, состояние индексов, `seq_scan` и пула соединений.
5. **Приоритизированный план исправлений (`P0` / `P1` / `P2`):** готовый список задач для следующего ТЗ (включая оптимизацию `BossWorker`).

---

## 4. ТЕСТИРОВАНИЕ

Изменения в код не вносятся, поэтому `pytest` запускать не требуется. Вместо этого верифицировать каждую гипотезу реальными замерами (`curl -w`, подсчет строк в `journalctl`, SQL-запросы `pg_stat_*`, инспекция кода).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Статический аудит фронтенда**:
  - Проверить `web/static/js/seasonal_effects.js`, `web/static/theme_winter.css`, `web/static/styles.css` (снег, `backdrop-filter`, анимации).
  - Проверить `web/static/js/live_sse.js`, `web/static/app.js`, `web/static/js/bosses_prisons.js`, `web/static/js/fitting_room.js` на лишние перерисовки DOM, частые интервалы и утечки `requestAnimationFrame`.
- [ ] **Шаг 2. Аудит сети, Nginx и времени ответа на VPS (`ssh vps`, read-only)**:
  - Замерить время ответа статики и API локально (`127.0.0.1:8085`) и через Nginx (`zvezdoed.space`), проверить `gzip.conf` и кэширование.
  - Замерить RTT от VPS до `https://oldprison-prod.luckygem.online/`.
- [ ] **Шаг 3. Аудит воркеров, `BossWorker` и Event Loop**:
  - Подсчитать по `journalctl -u prisonbot.service` за последние 10 минут распределение исходящих запросов к игре по URL и долю холостых циклов `BossWorker`.
  - Проверить `web/routers/*.py` и `workers/boss_worker.py` на синхронные блокировки и лишние запросы.
- [ ] **Шаг 4. Аудит PostgreSQL 18 (read-only)**:
  - Снять размеры таблиц, `n_dead_tup`, `seq_scan` / `idx_scan` и статистику подключений `pg_stat_activity`.
- [ ] **Шаг 5. Итоговый отчет**:
  - Представить четкий, сжатый отчет по разделам с реальными цифрами и готовым списком приоритетных оптимизаций (`P0`/`P1`/`P2`) для следующего ТЗ.

### Справочные команды read-only диагностики

```bash
# 1. Замер скорости отдачи статики и пинга через Nginx и локально
ssh vps 'curl -s -o /dev/null -w "local_root: ttfb=%{time_starttransfer}s total=%{time_total}s size=%{size_download}\n" [http://127.0.0.1:8085/](http://127.0.0.1:8085/)'
ssh vps 'curl -s -o /dev/null -w "nginx_root: ttfb=%{time_starttransfer}s total=%{time_total}s size=%{size_download}\n" [https://zvezdoed.space/prison/](https://zvezdoed.space/prison/)'
ssh vps 'curl -s -o /dev/null -w "game_rtt: connect=%{time_connect}s tls=%{time_appconnect}s ttfb=%{time_starttransfer}s\n" [https://oldprison-prod.luckygem.online/](https://oldprison-prod.luckygem.online/)'

# 2. Топ исходящих запросов к игре за последние 10 минут
ssh vps 'journalctl -u prisonbot.service --since "10 minutes ago" --no-pager | grep "HTTP Request:" | sed -E "s|.*HTTP Request: ([A-Z]+ https://[^? ]+).*|\1|" | sort | uniq -c | sort -rn | head -n 20'

# 3. Топ таблиц PostgreSQL по размеру и dead tuples
ssh vps 'sudo -u postgres psql -d prisonbot -c "SELECT relname, pg_size_pretty(pg_total_relation_size(relid)) AS total_size, n_live_tup, n_dead_tup, seq_scan, idx_scan FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC LIMIT 12;"'

# 4. Проверка подключений PostgreSQL и gzip-конфига Nginx
ssh vps 'sudo -u postgres psql -d prisonbot -c "SELECT state, count(*) FROM pg_stat_activity WHERE datname = \x27prisonbot\x27 GROUP BY state;"'
ssh vps 'cat /etc/nginx/conf.d/gzip.conf'
```