# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ЭТАП 2 - НАБЛЮДАЕМОСТЬ АДМИН-ПАНЕЛИ `/prison/admin/` (LIVE TAIL ЛОГОВ ПО SSE, ТЕЛЕМЕТРИЯ VPS И КЭША, ДАШБОРД СТАТИСТИКИ С SVG-ГРАФИКАМИ И СЕРВИСНЫЕ ИНСТРУМЕНТЫ)

Ты выступаешь в роли Senior Principal Backend & Observability инженера (Python / AsyncIO / FastAPI / SQLAlchemy / SQLite / Vanilla JS / SVG / CSS3).

Этап 1 изолированной админ-панели управления (`web/admin_routes.py`, `web/static/admin/*`, `core/module_registry.py`, `HttpOnly` cookie-авторизация, `AdminAuditLog` и перенесенный `StatusGuard`) уже реализован и покрыт тестами.

Твоя задача - реализовать **Этап 2** развития пульта `/admin` (`/prison/admin/`): добавить встроенную наблюдаемость без сторонних тяжелых сервисов (без Prometheus/Grafana/ELK) - живую консоль логов `Live Tail` по SSE с маскированием секретов, телеметрию VPS/процесса/БД/кэша ассетов, аналитический дашборд с легкими inline SVG-графиками по `ActionLog` и `PlayerSnapshot`, а также сервисные инструменты обслуживания.

**Жесткие ограничения и правила безопасности:**
- **НЕ трогать** пользовательский интерфейс `/prison` (`web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`), включая боковое меню `#drawer` / `#sidebar`.
- **0 Unicode Emoji** в `web/static/admin/*` - использовать строго векторные inline SVG-иконки в палитре «Бетон и Медь».
- **Никаких внешних CDN-библиотек** (Chart.js с CDN и т.п.) - графики рисовать чистым inline SVG в `web/static/admin/admin.js`.
- **Нулевая утечка секретов в логах:** любой лог перед попаданием в кольцевой буфер и SSE обязан проходить санитизацию токенов, cookie, `initData` и хешей.
- **Кроссплатформенность без новых обязательных зависимостей:** телеметрия VPS должна корректно работать как на Linux VPS (Ubuntu), так и на Windows (где запускается `pytest`), не требуя обязательной установки `psutil` (использовать `psutil`, если установлен, иначе чистый stdlib fallback).
- **Конфиденциальность `RELEASE_NOTES.md`:** текст в `RELEASE_NOTES.md` и рекомендуемое commit-сообщение обязаны быть **полностью нейтральными** - **категорически запрещено** упоминать там админ-панель, пульт управления, куки, `StatusGuard`, логи или телеметрию (пользователи бота не должны видеть внутреннюю админ-инфраструктуру в истории обновлений).
- **НЕ редактировать** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SFTP-деплой на VPS.
- Во всех строках, коде, UI и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Живая консоль логов (`Live Tail` по SSE):**
   - Встроенный в память кольцевой буфер на `500` последних записей стандартного Python `logging` (минимальное потребление RAM - < 1 МБ).
   - Поддержка как снимка последних логов (`GET /api/v1/admin/logs`), так и непрерывного стрима в реальном времени по SSE (`GET /api/v1/admin/logs/stream`) с защитой от обрыва на Nginx (`X-Accel-Buffering: no`, `keepalive` каждые 15 сек).
   - В UI консоли: фильтры по уровню (`ALL`, `INFO`, `WARNING`, `ERROR`), поиск по подстроке / имени модуля, тумблер паузы автопрокрутки, кнопка «Очистить экран», кнопка «Скачать лог (.txt)», счетчик строк.
   - Подключение `EventSource` к `/logs/stream` должно открываться **только при активной вкладке «Логи»** и автоматически закрываться при переключении на другую вкладку или выходе из админки.

2. **Телеметрия VPS, SQLite и кэша ассетов (`GET /api/v1/admin/telemetry`):**
   - Отображение в реальном времени (обновление по кнопке и авто-опрос раз в 15-30 сек при открытой вкладке):
     - **Сервер и процесс:** аптайм процесса бота, загрузка CPU / Load Average (`1m / 5m / 15m`), RAM процесса (RSS МБ) и системная память (занято / всего МБ), свободное место на диске (ГБ и %).
     - **База данных SQLite:** суммарный размер `prison_bot.db` (+ `-wal` и `-shm` в МБ) и число строк в ключевых таблицах (`notifications`, `action_logs`, `player_snapshots`, `admin_audit_logs`, `friend_stats`, `tracked_candidates`).
     - **Кэш игровых ассетов:** данные `AssetCacheManager.get_stats(force=True)` - количество файлов, занятый объем (МБ / лимит МБ), свободное место диска[cite: 26].
     - **Сеть и подключения:** статус `server_health_monitor`, число активных SSE-клиентов в `LiveStateHub` и админской консоли логов.

3. **Аналитика и SVG-графики (`GET /api/v1/admin/stats?range=24h|7d`):**
   - **Статистика действий (`ActionLog`):**
     - сводка за период `24ч` / `7д`: всего действий, процент успешности, количество ошибок по классам (`4xx`, `429`, `5xx`);
     - таблица по `action_type` (всего, успешно, ошибок, `%` успеха, последняя активность);
     - временной ряд для столбчатого SVG-графика (почасовой за `24ч`, по дням/6-часовым бакетам за `7д`: успешные vs ошибки).
   - **Динамика ресурсов (`PlayerSnapshot`):**
     - карточки прироста (дельты) за `24ч` / `7д`: авторитет, папиросы, рубли, сахар, бумага, мыло;
     - линейный/area inline SVG-график выбранного ресурса (переключатель ресурса в UI) с аккуратными подписями осей и тултипом при наведении.

4. **Сервисные инструменты обслуживания (`POST /api/v1/admin/maintenance/*`):**
   - 4 защищенных сервисных действия (каждое требует модального подтверждения в UI и пишется в `AdminAuditLog`):
     1. **LRU-очистка кэша ассетов** (`/maintenance/prune-asset-cache`) - вызывает `AssetCacheManager.prune_lru_sync()` в `asyncio.to_thread` и возвращает число удаленных файлов и новый объем кэша[cite: 26].
     2. **Принудительный прогрев `LiveStateHub`** (`/maintenance/warmup-hub`) - запускает `controller.warmup_all()` в фоне[cite: 24].
     3. **Обновление игрового токена** (`/maintenance/refresh-game-token`) - инициирует безопасное обновление/проверку токена в `auth_provider` (в ответ возвращаются только статус и `access_exp`, **никогда** сам токен).
     4. **Очистка старых записей БД** (`/maintenance/prune-db`) - вызывает `prune_old_notifications` и `prune_old_records` и возвращает статистику очистки[cite: 24].

5. **Нейтральный `RELEASE_NOTES.md` (скрытие админ-апдейтов от пользователей):**
   - Заменить содержимое `RELEASE_NOTES.md` на полностью нейтральное описание с `<!-- bump: patch -->` без упоминания админки, логов, телеметрии или `StatusGuard`.

---

## 2. КОНФИГУРАЦИЯ

### Новые файлы
- `core/admin_logs.py` - кольцевой буфер логов, `AdminLogBufferHandler`, санитайзер секретов и async pub/sub для SSE.
- `core/admin_telemetry.py` - сборщик телеметрии VPS/процесса/БД/кэша ассетов и SQL-агрегатор аналитики по `ActionLog` и `PlayerSnapshot`.
- `tests/test_admin_observability.py` - автотесты буфера логов, маскирования секретов, SSE-стрима, телеметрии, статистики, сервисных кнопок и нейтральности `RELEASE_NOTES.md`.

### Изменяемые файлы
- `main.py` - установка `install_admin_log_handler()` на старте сервиса, фиксация времени старта процесса и передача `auth_provider` в `bot_context` (если еще не прокинут).
- `web/admin_routes.py` - добавление маршрутов `/telemetry`, `/stats`, `/logs`, `/logs/stream` и `/maintenance/*` под `Depends(require_admin)`.
- `web/static/admin/index.html` - добавление вкладок **«Аналитика»**, **«Система и Сервис»**, **«Логи (Live)»** (0 Unicode Emoji).
- `web/static/admin/admin.css` - стили консоли логов, карточек телеметрии, сервисных кнопок и inline SVG-графиков в палитре «Бетон и Медь».
- `web/static/admin/admin.js` - логика загрузки телеметрии и статистики, рендер SVG-графиков, управление `EventSource` для Live Tail и сервисные действия с подтверждением.
- `RELEASE_NOTES.md` - нейтральный текст релиза с меткой `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Кольцевой буфер логов и защита секретов (`core/admin_logs.py`)
1. **Санитайзер `sanitize_log_message(text: str) -> str`:**
   - Маскирует все чувствительные фрагменты перед сохранением в буфер и отправкой по SSE:
     - `Bearer <token>` -> `Bearer <REDACTED>`;
     - JWT-токены (`eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+`) -> `<REDACTED_JWT>`;
     - текущие значения `settings.WEB_ADMIN_TOKEN`, `settings.TG_BOT_TOKEN`, `settings.TG_API_HASH` (если непустые) -> `<REDACTED_SECRET>`;
     - параметры `hash=...`, `signature=...`, `tgWebAppData=...`, `initData=...`, `prisonbot_admin_session=...`, `"accessToken": "..."`, `"refreshToken": "..."` -> `<REDACTED>`.
2. **Класс `AdminLogBufferHandler(logging.Handler)`:**
   - Хранит `self._buffer: deque[dict] = deque(maxlen=500)` и счетчик `self._seq: int = 0`.
   - Каждая запись имеет компактную структуру:
     ```python
     {
         "seq": int,
         "ts": str,          # ISO UTC
         "level": str,       # INFO | WARNING | ERROR | CRITICAL | DEBUG
         "logger": str,      # имя логгера (например workers.boss_worker)
         "message": str,     # санитизированный текст (обрезка до 2000 симв.)
     }
     ```
   - Ведет реестр активных SSE-подписчиков `self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]` (очередь ограничена `maxsize=200`). При `emit()` потокобезопасно прокидывает запись подписчикам через `loop.call_soon_threadsafe(...)`; если очередь медленного клиента заполнена - выкидывает самый старый элемент и кладет новый, не допуская роста памяти.
   - Предоставляет методы:
     - `get_recent(level: str = "ALL", q: str = "", limit: int = 200) -> list[dict]`
     - `subscribe(loop) -> asyncio.Queue` / `unsubscribe(loop, q)`
     - `active_subscribers_count() -> int`
3. **Идемпотентная установка `install_admin_log_handler()`:**
   - Подключает синглтон `admin_log_buffer` к root logger один раз (проверка, чтобы при повторных вызовах или в тестах не появлялись дубликаты).

### 3.2. Телеметрия и SQL-аналитика (`core/admin_telemetry.py`)
1. **`collect_system_telemetry(db_engine, state_hub=None, asset_cache_manager=None) -> dict`:**
   - **Процесс и ОС:**
     - `uptime_seconds`: `int(time.monotonic() - _PROCESS_START_MONOTONIC)`.
     - Пробует использовать `psutil` (если установлен в окружении).
     - Если `psutil` отсутствует - чистый stdlib fallback:
       - Linux: парсинг `/proc/meminfo` (`MemTotal`, `MemAvailable`) и `/proc/self/status` (`VmRSS`), `os.getloadavg()`;
       - Windows / прочие ОС: безопасные значения (`None` для недоступных метрик, без исключений);
       - Диск: `shutil.disk_usage(project_root)` работает кроссплатформенно везде.
   - **SQLite (`db_engine`):**
     - Из URL `db_engine` извлекает путь к файлу БД (для `:memory:` возвращает `0.0 MB`), суммирует размер `.db`, `.db-wal`, `.db-shm`.
     - Одним легким проходом считает `COUNT(*)` для таблиц `Notification`, `ActionLog`, `PlayerSnapshot`, `AdminAuditLog`, `FriendStats`, `TrackedCandidate`[cite: 25].
   - **Кэш ассетов:** вызывает `await asset_cache_manager.get_stats(force=True)`[cite: 26].
   - **SSE и здоровье игры:**
     - `server_health_monitor.to_dict()`;
     - число подписчиков `LiveStateHub` (безопасное чтение `len(...)` внутренних подписок) и `admin_log_buffer.active_subscribers_count()`.
2. **`collect_admin_stats(db_engine, range_key: str = "24h", account_id: int = 1) -> dict`:**
   - Поддерживает `range_key in {"24h", "7d"}` (иначе `422`).
   - **Блок `actions` (по таблице `ActionLog` за окно `cutoff`)**:
     - `total`, `success`, `failed`, `success_rate_pct`;
     - `http_classes`: `{"2xx": int, "4xx": int, "429": int, "5xx": int, "other": int}`;
     - `by_action`: список топ-20 `action_type` с `total`, `success`, `failed`, `success_rate_pct`, `last_at`;
     - `series`: упорядоченные временные бакеты (`24` часовых слота для `24h`, `7` дневных слотов для `7d`, с нулями в пустых слотах) вида `{"label": "14:00", "ok": 12, "errors": 1}`.
   - **Блок `resources` (по таблице `PlayerSnapshot` за окно `cutoff`)**:
     - выбирает снимки в хронологическом порядке (если > 48 точек - равномерно прореживает до 48, обязательно сохраняя первую и последнюю точку);
     - считает `current`, `start` и `delta` для `authority`, `cigarettes`, `rubles`, `sugar`, `paper`, `soap`[cite: 25];
     - возвращает `series`: массив `[{"ts": iso, "authority": int, "cigarettes": int, "rubles": int, "sugar": int, "paper": int, "soap": int}]`.

### 3.3. Новые эндпоинты в `web/admin_routes.py`
Все маршруты строго защищены `Depends(require_admin)`:
- `GET /api/v1/admin/telemetry` - возвращает полный объект телеметрии VPS, БД, кэша ассетов и SSE.
- `GET /api/v1/admin/stats` (`range: str = Query("24h")`, `account_id: int = 1`) - возвращает аналитику `actions` и `resources`.
- `GET /api/v1/admin/logs` (`level: str = Query("ALL")`, `q: str = Query("")`, `limit: int = Query(200, ge=1, le=500)`) - возвращает последние записи из `admin_log_buffer`.
- `GET /api/v1/admin/logs/stream` (`level: str = Query("ALL")`, `q: str = Query("")`) - `StreamingResponse(..., media_type="text/event-stream")` с заголовками `Cache-Control: no-cache, no-transform`, `Connection: keep-alive`, `X-Accel-Buffering: no`. Сначала отправляет последние до 100 подходящих строк (событие `event: init`), далее в реальном времени шлет `event: log`, а при отсутствии событий 15 сек - `: keepalive\n\n`.
- `POST /api/v1/admin/maintenance/prune-asset-cache` - запускает `prune_lru_sync()`, возвращает `{"success": true, "removed": int, "stats": ...}`, пишет в `AdminAuditLog`[cite: 26].
- `POST /api/v1/admin/maintenance/warmup-hub` - запускает фоновый `controller.warmup_all()` (если контроллер доступен), пишет в `AdminAuditLog`[cite: 24].
- `POST /api/v1/admin/maintenance/refresh-game-token` - безопасно обновляет игровую сессию через `auth_provider` (с таймаутом и перехватом ошибок, без возврата самого токена!), пишет в `AdminAuditLog`.
- `POST /api/v1/admin/maintenance/prune-db` - вызывает `prune_old_notifications` и `prune_old_records`, возвращает результат очистки и пишет в `AdminAuditLog`[cite: 24].

### 3.4. Фронтенд админки (`web/static/admin/index.html`, `admin.css`, `admin.js`)
1. **Навигация вкладок:**
   - К существующим вкладкам («Модули», «Предохранители», «Мысль персонажа», «Журнал аудита») добавить 3 вкладки:
     - **«Аналитика»** (`#tab-stats`): переключатель периода `24ч` / `7д`, 4 KPI-карточки по `ActionLog` (`Всего`, `Успешность %`, `Ошибки 429`, `Ошибки 5xx`), столбчатый inline SVG-график активности по часам/дням, таблица статистики по типам действий, 6 карточек дельт ресурсов и линейный/area inline SVG-график выбранного ресурса (`Авторитет`, `Папиросы`, `Рубли`, `Сахар`, `Бумага`, `Мыло`).
     - **«Система и Сервис»** (`#tab-system`): карточки телеметрии (Аптайм, CPU/Load, RAM процесса/системы, Диск, SQLite БД + таблица счетчиков строк, Кэш ассетов, SSE-подключения) и блок из 4 сервисных кнопок с модальным подтверждением.
     - **«Логи (Live)»** (`#tab-logs`): темная моноширинная консоль, тулбар фильтров (`ALL` / `INFO` / `WARNING` / `ERROR`, строка поиска, чекбокс «Автоскролл», «Очистить», «Скачать .txt»), индикатор подключения SSE (`Подключено` / `Переподключение...`).
2. **Inline SVG-графики (без сторонних библиотек):**
   - Чистые функции `renderActionsBarChartSvg(series)` и `renderResourceAreaChartSvg(series, metricKey)` в `web/static/admin/admin.js`:
     - адаптивный `viewBox`, аккуратная сетка, цвета темы «Бетон и Медь» (медный/зеленый для успеха и роста, красный для ошибок), `<title>` на элементах для нативного тултипа, корректное пустое состояние («Недостаточно данных за выбранный период»), если бакетов/точек меньше 2.
3. **Управление жизненным циклом `EventSource`:**
   - `connectAdminLogStream()` вызывается при переходе на вкладку «Логи (Live)» (и при смене фильтра `level`), использует `${BASE_PREFIX}/api/v1/admin/logs/stream?...` (браузер автоматически передает `HttpOnly` cookie на том же домене).
   - При уходе на другую вкладку или нажатии «Выйти» `EventSource` гарантированно закрывается (`close()`).
   - Все строки логов вставляются безопасно через `textContent` (никакого `innerHTML` для текста логов - защита от XSS!).

### 3.5. Нейтральный `RELEASE_NOTES.md`
Перезаписать `RELEASE_NOTES.md` строго в следующем нейтральном виде (без упоминания админ-панели, логов, телеметрии и `StatusGuard`):
```markdown
<!-- bump: patch -->
Оптимизация работы планировщика, повышение стабильности фоновых модулей и внутренняя чистка раздела настроек.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_admin_observability.py` и прогнать весь регрессионный набор:

1. **Кольцевой буфер логов и санитизация секретов:**
   - Запись 600 строк в `AdminLogBufferHandler(maxlen=500)` сохраняет ровно 500 последних записей с монотонным `seq`.
   - Санитизатор гарантированно скрывает `Bearer abc...`, JWT `eyJ...`, `settings.WEB_ADMIN_TOKEN`, `initData=...`, `prisonbot_admin_session=...`, `hash=...`.
   - Фильтрация `get_recent(level="ERROR", q="boss")` возвращает только совпадающие записи.
2. **ACL и авторизация на новых эндпоинтах:**
   - Не-админ получает `403 Forbidden` на `/api/v1/admin/telemetry`, `/api/v1/admin/stats`, `/api/v1/admin/logs`, `/api/v1/admin/logs/stream` и всех `/api/v1/admin/maintenance/*`.
   - Админ (по `HttpOnly` cookie после `/auth/login` и по `X-Admin-Token`) получает `200 OK`.
3. **Телеметрия и аналитика:**
   - `GET /api/v1/admin/telemetry` возвращает валидную структуру `process`, `system`, `database`, `asset_cache`, `connections`, `maintenance` без ошибок на Windows/Linux.
   - `GET /api/v1/admin/stats?range=24h` и `?range=7d` на тестовой БД с `ActionLog` (200, 400, 429, 500) и `PlayerSnapshot` (2 снимка с ростом авторитета/папирос) корректно считают `success_rate_pct`, `http_classes["429"]`, `series` и `resources.deltas`.
   - Невалидный `range=999d` возвращает `422`.
4. **SSE логов и сервисные действия:**
   - `GET /api/v1/admin/logs` возвращает свежие записи логгера с замаскированными секретами.
   - Проверка генератора/заголовков `GET /api/v1/admin/logs/stream` (`text/event-stream`, `X-Accel-Buffering: no`, передача события `init` и нового `log`).
   - `POST /api/v1/admin/maintenance/prune-asset-cache` и `POST /api/v1/admin/maintenance/prune-db` возвращают `success: True` и создают записи в `AdminAuditLog`.
   - `POST /api/v1/admin/maintenance/refresh-game-token` не утекает сырой `access_token` в HTTP-ответ.
5. **UI, синтаксис и нейтральность `RELEASE_NOTES.md`:**
   - `node --check web/static/admin/admin.js`, `node --check web/static/app.js`, `node --check web/static/sw.js`.
   - 0 Unicode Emoji в `web/static/admin/index.html` и `web/static/admin/admin.js`.
   - `RELEASE_NOTES.md` содержит `<!-- bump: patch -->` и **не содержит** слов `админ`, `admin`, `statusguard`, `мысль`, `cookie`, `телеметр`, `лог`.
   - Пользовательские `web/static/index.html` и `#drawer` не изменены.
   - Полный прогон `python -m pytest -q tests/` - `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Кольцевой буфер логов и телеметрия/аналитика (`core/admin_logs.py`, `core/admin_telemetry.py`, `main.py`)**:
  - Реализовать `AdminLogBufferHandler` (ring buffer 500, санитайзер секретов, async pub/sub с ограниченными очередями) и подключить `install_admin_log_handler()` в `main.py`.
  - Реализовать `collect_system_telemetry(...)` (с кроссплатформенным stdlib fallback без жесткой зависимости от `psutil`) и `collect_admin_stats(...)` (агрегации по `ActionLog` и `PlayerSnapshot` за `24h` и `7d`).
- [ ] **Шаг 2. Эндпоинты наблюдаемости и сервисных действий (`web/admin_routes.py`)**:
  - Добавить `GET /api/v1/admin/telemetry`, `GET /api/v1/admin/stats`, `GET /api/v1/admin/logs`, `GET /api/v1/admin/logs/stream` (с `X-Accel-Buffering: no` и heartbeat) и 4 маршрута `POST /api/v1/admin/maintenance/*` с логированием в `AdminAuditLog`.
- [ ] **Шаг 3. Обновление фронтенда админки (`web/static/admin/index.html`, `admin.css`, `admin.js`)**:
  - Добавить вкладки **«Аналитика»**, **«Система и Сервис»**, **«Логи (Live)»** с inline SVG-графиками (без CDN), живой консолью логов (безопасный `textContent`, авто-подключение/отключение `EventSource`, скачивание `.txt`), карточками телеметрии и сервисными кнопками с модальным подтверждением.
  - Проверить 0 Unicode Emoji и корректную работу относительных URL при `/admin` и `/prison/admin/`.
- [ ] **Шаг 4. Нейтральный `RELEASE_NOTES.md`, тесты и финальная верификация (`RELEASE_NOTES.md`, `tests/test_admin_observability.py`)**:
  - Обновить `RELEASE_NOTES.md` строго нейтральным текстом с `<!-- bump: patch -->` (без упоминаний админ-панели).
  - Написать `tests/test_admin_observability.py`, прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`).
  - Удалить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести список новых эндпоинтов, результаты тестов и рекомендованное **нейтральное** русскоязычное commit-сообщение (без упоминания админ-панели).

### Команды верификации

```bash
node --check web/static/admin/admin.js
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_admin_observability.py tests/test_admin_panel.py tests/test_status_guard_worker.py
python -m pytest -q tests/
git status --short
```