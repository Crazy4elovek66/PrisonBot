# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСТРАНЕНИЕ ШТОРМА ОШИБОК `boss_melee_hit` (4XX/429) И ИСПРАВЛЕНИЕ СЧЕТЧИКОВ КЭША АССЕТОВ И `24Ч` МОДУЛЕЙ В АДМИН-ПАНЕЛИ

Ты выступаешь в роли Senior Principal Backend & Observability инженера (Python / AsyncIO / FastAPI / SQLAlchemy / SQLite / Vanilla JS / Pytest).

После запуска админ-панели (`/prison/admin/`) на боевом VPS аналитика и телеметрия сразу выявили одну критическую проблему в боевом воркере и два бага отображения в самой панели:
1. **Шторм ошибок `boss_melee_hit`**: за 24 часа выполнено `1 480` попыток рукопашного удара по боссу, из которых `1 273` завершились ошибкой (успешность всего `14%`), что породило почти все `4xx` ошибки (`1 274`) и спровоцировало `13` ошибок `429 Too Many Requests`[cite: 32]. Дополнительно зафиксировано `13` ошибок из `48` в `buy_boss_key`[cite: 32].
2. **Нулевой объем кэша ассетов в телеметрии**: на вкладке «Система и Сервис» отображается `Файлов в кэше: 18637`, но при этом `Объем кэша: 0 / 0 МБ`[cite: 33].
3. **Нулевые счетчики `24ч: 0 / 0` на всех карточках модулей**: на вкладке «Модули (9)» у всех 9 воркеров показывается `24ч: 0 / 0`, хотя в таблице `ActionLog` за те же 24 часа почти `2 000` записей (`boss_melee_hit`, `init_player`, `collect_podogrev`, `claim_boss_reward`, `boss_auto_summon`, `buy_boss_key`, `prison_work`, `auto_harknut`, `auto_upgradebiceps`, `accept_friend`, `auto_tossdroj`, `decline_friend`)[cite: 30, 32].

Твоя задача - найти точную первопричину шторма ошибок `boss_melee_hit` (и проверить `buy_boss_key`), внедрить надежную защиту от повторных ошибочных ударов/запросов на КД и при `429`, а также починить отображение объема кэша ассетов и 24-часовых счетчиков на карточках модулей.

**Жесткие ограничения и правила безопасности:**
- **НЕ трогать** пользовательский WebApp (`/prison`: `web/static/index.html`, `web/static/app.js`, `web/static/styles.css`, `web/static/theme_concrete_copper.css`), включая боковое меню `#drawer` / `#sidebar`.
- **0 Unicode Emoji** в `web/static/admin/*`.
- **Конфиденциальность `RELEASE_NOTES.md`**: текст в `RELEASE_NOTES.md` и рекомендуемое commit-сообщение обязаны быть **строго нейтральными** (упоминать только исправление рукопашных ударов по боссам и стабильность, **без каких-либо упоминаний** админ-панели, телеметрии, кэша ассетов или счетчиков модулей).
- **НЕ редактировать** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SFTP-деплой на VPS.
- Во всех строках, коде, UI и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Полное устранение шторма 4xx/429 ошибок в `boss_melee_hit` (и аудит `buy_boss_key`):**
   - Провести аудит `workers/boss_worker.py`, `client/api/boss.py`, `core/scheduler.py` (и при наличии локальной БД `storage/prison_bot.db` в read-only режиме посмотреть реальные `details` / `status_code` ошибок `boss_melee_hit` и `buy_boss_key`).
   - Устранить причину, по которой `BossWorker` и/или отложенный таймер `reschedule_boss_melee_in` многократно шлют рукопашные удары (`punchChest`, `kickBalls`, `pokeEyes`, `kneeEar`), когда сервер их отклоняет (`400` / `409` / `429` / `success: false`).
   - Гарантировать:
     - при отказе сервера по конкретному рукопашному удару (КД, лимит, недоступность оружия) этот удар **не повторяется** на ближайших 12-секундных тиках: воркер синхронизирует реальные КД через `/api/boss/weapons` (или парсит остаток КД из ответа) и ставит локальный per-weapon backoff (минимум `60-180` сек, если сервер не отдал точный таймер КД);
     - если босс уже повержен (`currentHp <= 0`), бой истек или сессия неактивна - цикл рукопашных ударов прерывается немедленно без попытки бить остальными 3 ударами;
     - при `429 Too Many Requests` цикл ударов немедленно прерывается и ставится общий backoff на `BossWorker` (не менее `60` сек), а `reschedule_boss_melee_in` никогда не планирует мгновенный ретрай (`1-2` сек) в бесконечном цикле;
     - не допустить повторной бомбардировки при `buy_boss_key` (если сервер вернул отказ по лимиту/балансу/недоступности - корректно блокировать повторные попытки в текущем цикле и до сброса суток).

2. **Точный объем кэша ассетов в телеметрии (`Система и Сервис`):**
   - Устранить расхождение имен полей между `AssetCacheManager.get_stats()` (`total_mb`, `max_mb`, `files_count`, `free_gb`), `core/admin_telemetry.py` и `web/static/admin/admin.js`[cite: 26, 33].
   - При наличии `18 637` файлов в кэше в UI должно отображаться реальное ненулевое значение объема и лимита (например, `Объем кэша: 142.4 / 512 МБ` вместо `0 / 0 МБ`)[cite: 33].

3. **Точные счетчики `24ч` на карточках всех 9 модулей (`Модули (9)`):**
   - Устранить причину отображения `24ч: 0 / 0` на карточках модулей при наличии почти `2 000` записей в `ActionLog` за последние 24 часа[cite: 30, 32].
   - Сопоставить все реальные `action_type` из `ActionLog` с соответствующими модулями в `core/module_registry.py`, проверить единый формат времени (`UTC` naive vs aware) в SQL-запросе и точное совпадение имен полей между JSON-ответом `/api/v1/admin/overview` и рендером в `web/static/admin/admin.js`.
   - Сделать отображение счетчика на карточке интуитивным: показывать число успешных и ошибочных действий за 24ч с понятной цветовой подсветкой (зеленый / красный при ошибках > 0) и `title`-подсказкой (например, `Успешно: 207 / Ошибок: 1273`).

---

## 2. КОНФИГУРАЦИЯ

### Файлы под анализ и доработку
- Боевая логика боссов и КД рукопашки: `workers/boss_worker.py`, `client/api/boss.py`, `core/scheduler.py`.
- Реестр модулей и агрегация `ActionLog`: `core/module_registry.py`, `core/admin_telemetry.py`, `core/asset_cache.py`.
- Роуты и фронтенд админки: `web/admin_routes.py`, `web/static/admin/admin.js`, `web/static/admin/admin.css`.
- Заметки релиза: `RELEASE_NOTES.md` (`<!-- bump: patch -->`, строго нейтральный текст).
- Автотесты: `tests/test_boss_worker.py`, `tests/test_admin_panel.py`, `tests/test_admin_observability.py`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Расследование и фикс шторма `boss_melee_hit` (`workers/boss_worker.py`, `client/api/boss.py`, `core/scheduler.py`)
1. **Диагностика первопричины:**
   - Изучить `trigger_auto_melee`, `run_cycle`, логику чтения `/api/boss/weapons`, кэширования оружия/сессии и планирования `on_melee_reschedule` (`reschedule_boss_melee_in`) в `workers/boss_worker.py` и `core/scheduler.py`.
   - Проверить все места, где вызывается `boss_melee_hit`:
     - почему `ActionLog` фиксирует `1 273` неуспешных `boss_melee_hit` (чаще всего: несоответствие формата КД от сервера, попытка ударить без актуального `get_weapons(force=True)` или при неверно распарсенном `cooldownRemaining`, повторный вызов через `BattleWatcher` / `reschedule_boss_melee_in` каждые 1-12 сек, либо удары по уже убитому боссу в момент ожидания `claim`).
   - Аналогично проверить `buy_boss_key`: почему `13` из `48` вызовов завершились ошибкой и не приводит ли это к лишним повторам[cite: 32].
2. **Надежный anti-spam предохранитель в `BossWorker`:**
   - Хранить в памяти `self._melee_reject_until: Dict[str, float]` (per-weapon monotonic timestamp до следующего разрешения удара) и `self._melee_rate_limit_until: float`.
   - Перед каждым рукопашным ударом проверять:
     1. бой реально активен (`active=True`, `currentHp > 0`, не истек по времени);
     2. не активен `self._melee_rate_limit_until`;
     3. по конкретному удару `weapon` не активен `self._melee_reject_until[weapon]` и серверный КД действительно истек (`<= 0`).
   - При получении ошибки от сервера на `boss_melee_hit`:
     - **HTTP `429`**: немедленно `break` из цикла ударов, выставить `self._melee_rate_limit_until = now + max(60.0, retry_after)`, не вызывать `reschedule_boss_melee_in` раньше окончания backoff.
     - **HTTP `400` / `404` / `409` или `success: False`**:
       - если в теле ответа указан «бой завершен / босс мертв / нет активного боя» -> немедленно прервать цикл рукопашки и проверить необходимость `claim`;
       - если отказ по КД или недоступности конкретного удара -> разово обновить актуальные КД через `/api/boss/weapons` (без кэша) и записать `self._melee_reject_until[weapon] = now + max(parsed_cd, 120.0)`, чтобы этот удар гарантированно не долбил сервер на каждом тике;
       - при планировании `on_melee_reschedule(min_cd)` учитывать `max(min_cd, remaining_reject_backoff)` и минимальный защитный порог `>= 5.0` сек, чтобы исключить бесконечную петлю ретраев раз в секунду.
   - При успешном ударе сбрасывать `self._melee_reject_until.pop(weapon, None)` и обновлять локальный таймер КД этого удара из ответа сервера.

### 3.2. Исправление `Объем кэша: 0 / 0 МБ` (`core/admin_telemetry.py`, `web/static/admin/admin.js`)
1. Проверить точный словарь, который возвращает `AssetCacheManager.get_stats(force=True)` в `core/asset_cache.py`:
   ```python
   {
       "files_count": int,
       "total_mb": float,
       "max_mb": int,
       "free_gb": float,
       "min_free_gb": float,
       "cache_dir": str,
       "nginx_accel_prefix": str,
   }
   ```
  [cite: 26]
2. Проверить, как `collect_system_telemetry()` в `core/admin_telemetry.py` упаковывает `asset_cache`, и какие ключи читает `renderTelemetry(...)` в `web/static/admin/admin.js`.
3. Убедиться, что:
   - `collect_system_telemetry()` корректно возвращает `files_count`, `total_mb`, `max_mb`, `free_gb` (и не подменяет их нулями из-за другого имени ключа или неверного пути `cache_dir`);
   - `web/static/admin/admin.js` читает ровно эти ключи (`ac.total_mb`, `ac.max_mb`, `ac.files_count`) и форматирует объем с точностью до `0.1-0.01 МБ`.

### 3.3. Исправление счетчиков `24ч: 0 / 0` на карточках модулей (`core/module_registry.py`, `web/static/admin/admin.js`)
1. Проверить все 3 звена цепочки счетчиков `24ч`:
   - **SQL-агрегация в `core/module_registry.py`**: проверить условие `ActionLog.created_at >= cutoff` (убедиться, что `cutoff` передается как `datetime.utcnow() - timedelta(hours=24)` в том же naive UTC формате, в котором SQLAlchemy сохраняет `ActionLog.created_at`, без сдвига или несовпадения типов строк в SQLite).
   - **Маппинг `action_type -> module_key`**: выверить все реальные `action_type`, встречающиеся в проекте (прогнав поиск `ActionLog(` по всей папке `workers/` и `web/`), и покрыть их полным списком в `ModuleRegistry`:
     - `routine`: `init_player`, `claim_toilet_paper`, `collect_business`, `update_beard`, `collect_podogrev`, `send_podogrev`, `kolsik`, `katala`, `monthly`, `auto_harknut`, `auto_upgradebiceps`, `auto_tossdroj`, `biceps`, `spit`, `yeast`, `baul`, `collection`;
     - `boss`: `boss_melee_hit`, `boss_auto_summon`, `claim_boss_reward`, `buy_boss_key`, `boss_`, `claim_boss`;
     - `prison`: `prison_work`, `master_work`, `prison_`, `master_`;
     - `social`: `accept_friend`, `decline_friend`, `remove_friend`, `friend_cleanup`, `gift`, `social_`;
     - `friend_outreach`: `friend_outreach`, `outreach_`, `send_friend_request`, `raid_scan`, `guild_scan`;
     - `poker`: `poker_`;
     - `fartovy`: `fartovy_`;
     - `zaruby`: `zaruby_`, `zaruba_`;
     - `status_guard`: `status_guard_enforce`, `status_guard_`.
   - **Сериализация и рендер в `web/static/admin/admin.js`**: проверить точные имена полей (`ok_24h` / `runs_24h` / `errors_24h`) в ответе `/api/v1/admin/overview` и в шаблоне карточки модуля `admin.js`. Отображать на карточке понятное соотношение `24ч: <успешно> / <ошибок>` с подсветкой ошибок красным при `errors_24h > 0` и `title="За 24ч: успешно X, ошибок Y"`.

### 3.4. Нейтральный `RELEASE_NOTES.md`
Обновить `RELEASE_NOTES.md` строго нейтральной формулировкой с `<!-- bump: patch -->` (без упоминания админки, логов, телеметрии, кэша и счетчиков модулей):
```markdown
<!-- bump: patch -->
Улучшена обработка откатов рукопашных ударов по боссам и защита от лишних повторных запросов при ограничениях сервера.
```

---

## 4. ТЕСТИРОВАНИЕ

Дополнить и прогнать тесты в `tests/`:

1. **Защита `BossWorker` от шторма `boss_melee_hit` (`tests/test_boss_worker.py`):**
   - Сервер возвращает `400` («удар на КД») на `punchChest` -> повторный тик `trigger_auto_melee()` / `run_cycle()` в пределах backoff **не отправляет** повторный `boss_melee_hit` для `punchChest`.
   - Сервер возвращает `429 Too Many Requests` на первый рукопашный удар -> цикл немедленно прерывается (оставшиеся 3 удара не отправляются), ставится rate-limit backoff, следующий тик пропускает удары до его окончания.
   - Сервер возвращает `400` («бой уже завершен / босс повержен») -> цикл немедленно прерывается без ударов по оставшемуся оружию.
   - `on_melee_reschedule` не вызывается с интервалом `<= 1s` после отказа сервера.
2. **Телеметрия кэша ассетов (`tests/test_admin_observability.py`):**
   - Создать временную директорию кэша с реальным непустым файлом (например, `128 КБ`), вызвать `GET /api/v1/admin/telemetry` и проверить, что `asset_cache["files_count"] == 1`, `asset_cache["total_mb"] > 0`, `asset_cache["max_mb"] > 0`, а JS-рендерер `web/static/admin/admin.js` (проверить через `node` или статически) читает именно эти ключи.
3. **Счетчики `24ч` в `ModuleRegistry` (`tests/test_admin_panel.py`):**
   - Добавить в тестовую БД записи `ActionLog` с реальными `action_type` (`boss_melee_hit` success/fail, `collect_podogrev`, `prison_work`, `accept_friend`, `status_guard_enforce`, `auto_harknut`).
   - Вызвать `GET /api/v1/admin/overview` и проверить, что для модулей `boss`, `routine`, `prison`, `social`, `status_guard` возвращаются точные ненулевые `runs_24h` / `errors_24h` (а не `0 / 0`).
4. **Регрессии, синтаксис и нейтральность:**
   - `node --check web/static/admin/admin.js`, `node --check web/static/app.js`, `node --check web/static/sw.js`.
   - 0 Unicode Emoji в `web/static/admin/*`, пользовательские `web/static/index.html` и `#drawer` не изменены.
   - `RELEASE_NOTES.md` содержит `<!-- bump: patch -->` и не содержит слов `админ`, `admin`, `телеметр`, `кэш`, `реестр`, `лог`, `statusguard`.
   - Полный `python -m pytest -q tests/` - `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика всех трех проблем (`workers/boss_worker.py`, `client/api/boss.py`, `core/admin_telemetry.py`, `core/module_registry.py`, `web/static/admin/admin.js`)**:
  - Найти точную причину массовых `4xx`/`429` на `boss_melee_hit` (и проверить `buy_boss_key`), расхождения ключей объема кэша ассетов (`0 / 0 МБ`) и нулевых счетчиков `24ч: 0 / 0` в карточках модулей.
- [ ] **Шаг 2. Фикс шторма рукопашных ударов (`workers/boss_worker.py`, `client/api/boss.py`, `core/scheduler.py`)**:
  - Устранить первопричину лишних ударов, добавить per-weapon reject backoff, немедленный выход на `429` и завершенном бое, безопасный минимальный интервал `reschedule_boss_melee_in`.
- [ ] **Шаг 3. Фикс телеметрии кэша и `24ч` счетчиков модулей (`core/admin_telemetry.py`, `core/module_registry.py`, `web/static/admin/admin.js`, `web/static/admin/admin.css`)**:
  - Согласовать ключи `asset_cache` (`total_mb` / `max_mb` / `files_count`) между бэкендом и фронтендом.
  - Починить SQL-выборку и полный маппинг `action_type` для всех 9 модулей в `ModuleRegistry`, а также отображение `24ч` в `admin.js`.
- [ ] **Шаг 4. Нейтральный `RELEASE_NOTES.md`, тесты и чистая верификация**:
  - Обновить `RELEASE_NOTES.md` строго нейтральным текстом с `<!-- bump: patch -->`.
  - Дополнить тесты в `tests/test_boss_worker.py`, `tests/test_admin_panel.py`, `tests/test_admin_observability.py`.
  - Прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`), удалить `.pytest_cache` / `__pycache__`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете подробно описать найденную первопричину 1 273 ошибок `boss_melee_hit`, причины багов `0 / 0 МБ` и `24ч: 0 / 0`, результаты тестов и рекомендованное **нейтральное** русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/admin/admin.js
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_boss_worker.py tests/test_admin_panel.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```