# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: КОНТРОЛЬНЫЙ READ-ONLY СРЕЗ VPS ПОСЛЕ ОЗДОРОВЛЕНИЯ PRISONBOT (СРАВНЕНИЕ «ДО / ПОСЛЕ» ПО 429/400, RAM, ПИНГУ, HTTP/2 И БЕЗОПАСНОСТИ)

Ты выступаешь в роли Principal DevOps / SRE / Security аудитора на проекте PrisonBot.

**Контекст проверки:**
- Комплексный релиз оздоровления (единый `core/catalog_cache.py`, `HTTP/2` + EWMA-пинг + rate-limiter в `GameHttpClient`, `db_engine=get_engine()` в `main.py`, разделение кэшей тюрем/мастеров, закрытие админ-токена и `/docs`, SSE-тикеты, graceful shutdown, WAL-бэкап в `deploy.yml`, оптимизация Nginx `http2` + `upstream keepalive 16`) успешно доставлен на VPS `178.17.60.16:/opt/prisonbot` через GitHub Actions CI/CD.
- Владелец уже субъективно отмечает заметный рост отзывчивости веб-интерфейса (и хочет проверить по живым замерам, это реальный прирост от `HTTP/2` + `keepalive` + снятия блокировок event loop и шторма `429`/`400`, или самовнушение).
- **СТРОГО READ-ONLY РЕЖИМ:** в рамках этого среза **ЗАПРЕЩЕНО** изменять любые файлы в локальном репозитории и на VPS, перезапускать `prisonbot.service` или `nginx`, менять БД или оставлять временные скрипты. Все проверки выполнять одноразовыми read-only командами.

Твоя задача - снять свежий контрольный срез живого прода на VPS `178.17.60.16`, сравнить ключевые показатели с базовым аудитом от `2026-11-28` в формате наглядной таблицы **«Было -> Стало»** и подтвердить, что все критичные проблемы закрыты без регрессий.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Контроль статуса релиза, логов и остановки шторма `429` / `400`
- Определить текущий коммит (`git rev-parse --short HEAD` в `/opt/prisonbot`), PID, аптайм и статус `prisonbot.service`, а также точное время старта текущего процесса (`ActiveEnterTimestamp`).
- Проанализировать `journalctl -u prisonbot.service` **строго с момента старта нового процесса** (и отдельно сравнить с окном последних 30-60 минут):
  - количество `HTTP 429 Too Many Requests` (было `14 132` за 24ч, ~`588/ч`) и какие именно эндпоинты, если `429` вообще встречались;
  - количество `HTTP 400` на `/api/interaction/perform` (было `3 986` за 24ч);
  - количество `HTTP 400` на `/api/podogrev/send` (было `102` за 24ч);
  - количество `HTTP 400` на `/api/player/business/collect` (было `100` за 24ч);
  - количество `Traceback`, `ERROR`, `5xx` и падений `TypeError` на `/assets/*` (было `19` за 24ч);
  - проверить, исчез ли залповый опрос `masters/{1..16}/enter` в `Tier 2` (подтвердить по логам `journalctl`).

### 1.2. Замер реальной отзывчивости веба, пинга и транспорта (проверка ощущений владельца)
- Выполнить серию живых замеров (по 5-8 запросов) с разбивкой по фазам (`curl -w` / `httpx`):
  1. `127.0.0.1:8085/api/v1/ping`: фактический JSON-ответ (`game_ping_ms`, `game_ping_last_ms`, `game_ping_age_sec`) и время отклика локального Uvicorn (подтвердить отсутствие `random` и реальный пинг ~`40-60 мс`);
  2. `https://zvezdoed.space/prison/api/v1/ping` (холодный и прогретый keep-alive): подтвердить протокол `HTTP/2`, TTFB и общее время ответа;
  3. `https://zvezdoed.space/prison/` и `https://zvezdoed.space/prison/static/app.js`: подтвердить `HTTP/2`, `Content-Encoding: gzip`, актуальную версию ассетов `20261128_01` / `prisonbot-assets-v38`, размер передачи и TTFB;
  4. Проверить в `/opt/prisonbot/venv`, что `h2` установлен и `GameHttpClient` работает по `HTTP/2` с `oldprison-prod.luckygem.online`.

### 1.3. Память (RAM), диск, SQLite и качество нового WAL-бэкапа
- Замерить текущие ресурсы `prisonbot.service` и хоста:
  - `RSS` процесса в МБ (было **`304.1 МБ`** из `380 МБ` - зафиксировать реальную экономию после `core/catalog_cache.py`);
  - `CPU%`, `Swap`, свободное место на `/` (`df -h`), размер `/opt/prisonbot/*` (`du -sh`), подтвердить отсутствие удаленного `/opt/prisonbot/storage/asset_cache` и сохранность активного `/var/cache/prisonbot/assets` (`HIT-NGINX`).
- Проверить SQLite `/opt/prisonbot/storage/prison_bot.db` (строго `SELECT` / `PRAGMA`):
  - размер `.db` и `-wal`, `PRAGMA quick_check;`, `PRAGMA journal_mode;`;
  - наличие новых индексов (`idx_player_snapshots_acc_created`, `idx_action_logs_acc_created`, `idx_tracked_candidates_acc_obshak_seen`);
  - число записей в `daily_interaction_targets` (было `0`), `player_snapshots`, `action_logs`, `tracked_candidates` и актуальный `obshak_coverage` (подтвердить `401/401`);
  - проверить самый свежий бэкап в `/opt/prisonbot/backups/prison_bot_*.db`: выполнить `PRAGMA integrity_check;` и сравнить его `MAX(action_logs.created_at)` с временем создания файла бэкапа (подтвердить, что потеря 48 минут из `-wal` устранена!).

### 1.4. Живая проверка безопасности на боевом домене и VPS
- Выполнить безопасные HTTP-проверки на `https://zvezdoed.space/prison/...` (не выводя в отчет реальные секреты/токены!):
  - `GET /prison/docs` и `GET /prison/openapi.json` -> должны отдавать `404`;
  - `GET /prison/api/v1/live/profile` без токена -> `401`;
  - `POST /prison/api/v1/assets/batch` без токена -> `401`;
  - `GET /prison/api/v1/live/stream?ticket=invalid_audit_check` -> `401`;
  - `GET /prison/assets/PrisonV3/HUD/Energy.webp` (или любой валидный ассет) -> не `500` (`TypeError` устранен).
- Проверить свежие строки `/var/log/nginx/access.log` (после старта нового релиза): убедиться, что в запросах к `/prison/api/v1/live/stream` больше **нет** `?token=`, а используется `?ticket=...`.
- Проверить права доступа на VPS: `/opt/prisonbot/.env` (`0600`), `/opt/prisonbot/storage` (`0700`), `/opt/prisonbot/storage/prison_bot.db*` (`0600`), и статус соседних контейнеров (`crayfish_omni_hub`, `autoclip_service`).

---

## 2. КОНФИГУРАЦИЯ

### 2.1. Объекты инспекции (только чтение)
- **VPS `178.17.60.16:/opt/prisonbot`:**
  - `systemctl status prisonbot.service`, `journalctl -u prisonbot.service`
  - `/opt/prisonbot/storage/prison_bot.db` и последний файл в `/opt/prisonbot/backups/`
  - `/var/cache/prisonbot/assets`
  - `/var/log/nginx/access.log` (только свежие строки после релиза)
  - `docker ps` (статус соседних контейнеров)
- **Внешние/локальные эндпоинты:**
  - `http://127.0.0.1:8085/api/v1/ping`
  - `https://zvezdoed.space/prison/...`

### 2.2. Жесткие ограничения
- **НЕ изменять** и **НЕ создавать** файлы в репозитории и на VPS.
- **НЕ перезапускать** `prisonbot.service`, `nginx` и контейнеры.
- **НЕ выводить** в отчет реальные значения `WEB_ADMIN_TOKEN`, JWT, `initData` или содержимое `.env`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Формат итогового отчета среза
Сформируй компактный, максимально фактологический отчет (прямо в чат, без создания лишних файлов) из 4 блоков:
1. **Сводная таблица «Было (2026-11-28 аудит) -> Стало (после релиза)»**:
   - `HTTP 429` (темп в час / всего с рестарта);
   - `HTTP 400` (`interaction/perform`, `podogrev/send`, `business/collect`);
   - `Traceback` / `TypeError` на `/assets/*`;
   - `RSS RAM` (`МБ`) и запас до `MemoryHigh=380M`;
   - `Диск /` и объем `/opt/prisonbot/storage` + `/var/cache/prisonbot/assets`;
   - `HUD game_ping_ms` и `HTTPS /prison/api/v1/ping` (холодный / прогретый, протокол `HTTP/2`);
   - `TTFB` и сжатие главной страницы / `app.js`;
   - `Безопасность` (`/docs`, `/assets/batch`, `?token=` в логах, права `prison_bot.db`, длина `WEB_ADMIN_TOKEN`);
   - `Бэкап SQLite` (`integrity_check` + лаг относительно времени бэкапа);
   - `daily_interaction_targets`, индексы БД и `obshak_coverage`.
2. **Объяснение по отзывчивости веб-интерфейса:** на основе реальных замеров (TTFB, HTTP/2, keep-alive, отсутствие блокировок event loop и спама) дать четкий вердикт, насколько ускорился отклик на самом деле.
3. **Найденные остаточные шероховатости (если есть):** любые новые предупреждения, ошибки или мелочи из свежих логов `journalctl` после старта нового PID.
4. **Вердикт:** готов ли контур к спокойной автономной работе 24/7, или требуется точечная донастройка.

---

## 4. ТЕСТИРОВАНИЕ

В рамках read-only проверки убедиться в чистоте локального рабочего дерева и актуальности локального прогона (без модификации файлов):
- проверить `git status` локально и на VPS (убедиться, что оба чистые и совпадают по `HEAD` коммиту);
- подтвердить, что `new_admin_token.txt` (если еще не удален пользователем) игнорируется Git и не отслеживается.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] 1. Подключиться к VPS `178.17.60.16` (read-only), снять коммит `HEAD`, PID, аптайм `prisonbot.service`, `RSS`/`CPU`/`df -h`/`du -sh` и статус соседних контейнеров (`docker ps`).
- [ ] 2. Проанализировать `journalctl -u prisonbot.service` строго с момента запуска текущего PID: посчитать `429`, `interaction/perform 400`, `podogrev 400`, `business 400`, `5xx`, `Traceback`, `TypeError` и проверить отсутствие залпа `masters/*/enter`.
- [ ] 3. Выполнить живые замеры `curl` / `httpx` для `127.0.0.1:8085/api/v1/ping`, `https://zvezdoed.space/prison/api/v1/ping`, `/` и `static/app.js` (протокол HTTP/2, TTFB, gzip, версия `20261128_01`), а также проверить наличие `h2` в `venv`.
- [ ] 4. Проверить SQLite (`PRAGMA quick_check`, новые индексы, `daily_interaction_targets`, `obshak_coverage`), проверить свежий бэкап в `/opt/prisonbot/backups/` (`integrity_check` + свежесть последней записи).
- [ ] 5. Выполнить живые проверки безопасности (`/docs` -> `404`, `/live/profile` и `/assets/batch` без токена -> `401`, `/live/stream?ticket=invalid` -> `401`, `/assets/...` без `500`, отсутствие `?token=` в свежем `access.log`, права `0600`/`0700` на БД и `storage/`).
- [ ] 6. Убедиться, что `git status` чист локально и на VPS, и выдать структурированный отчет «Было -> Стало».

### Команды проверки
```bash
git status
git rev-parse --short HEAD
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -q tests/test_audit_fixes.py tests/test_ci_workflow.py
```