# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ПОПОЛНЕНИЕ ОБЩЕЙ БАЗЫ ИГРОКОВ ИЗ ДРУЗЕЙ ВСЕХ АККАУНТОВ, ИНТЕГРАЦИЯ АВТО-ВЗАИМОДЕЙСТВИЙ С ОБЩЕЙ БАЗОЙ (`authority ASC` ДЛЯ НЕГАТИВА) И ИСПРАВЛЕНИЕ ОТОБРАЖЕНИЯ ШМОТА ДЛЯ РТА В ПРИМЕРОЧНОЙ

Ты выступаешь в роли Senior Principal Full-Stack & Backend инженера (Python / AsyncIO / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Vanilla JavaScript / Canvas / Spine / Pytest).

Платформа **Общак Бот** (`ObwakBot`) работает в многопользовательском режиме на PostgreSQL 18 с единым глобальным справочником `tracked_candidates`. Необходимо реализовать три важных улучшения с полным соблюдением многопользовательской изоляции:
1. **Автоматический сбор друзей всех подключенных аккаунтов в общую базу `tracked_candidates`:** каждый подключенный пользователь автоматически пополняет глобальный справочник своими друзьями (с пагинацией, пакетным upsert и без затирания обогащенных полей), кратно ускоряя рост базы для всей платформы.
2. **Интеграция «Авто-взаимодействий (до лимита)» с общей базой `tracked_candidates` и умная сортировка для негативных действий:** модуль авто-взаимодействий (`Качать бицуху`, `Плевать в баланду`, `Кидать дрожжи`, `Наезд на терпилу` и др.) обязан использовать глобальную базу пропаршенных игроков, а для всех **негативных эффектов** (харчки в баланду, наезды, дрожжи) всегда идти строго **с конца по авторитету** (`authority ASC` - от самого слабого игрока к более сильному).
3. **Исправление отображения шмота и анимаций для рта в «Примерочной»:** сейчас вещи, надеваемые в рот (на примере предмета из комплекта **«Знай наших»** - босс Дюбель, пацанский режим), не отображаются на персонаже в примерочной.

**Источники истины (НИЧЕГО НЕ ВЫДУМЫВАТЬ):**
- На машине запущено оригинальное веб-приложение игры с `--remote-debugging-port=9222` - подключайся к нему через MCP Chrome DevTools для проверки реального рендера шмота/анимаций для рта (Z-index, координаты, формат спрайтов/анимаций, замена или наложение поверх `face.mouth`) и реальных полей ответа списка друзей/взаимодействий.
- Дополнительно проверяй `parsed_js/bundle.js`, `storage/tattoo_clothing_cache.json` и локальный слепок референсного бота `reference_archive/pro_prison_bot/` (включая `scratch/bot_renderer.js` и `reference_archive/pro_prison_bot/parsed_js/`).

**Жесткие ограничения и правила безопасности:**
- **Многопользовательская изоляция:** справочник `tracked_candidates` глобальный, но личные списки друзей (`friend_stats`), суточная история взаимодействий (`daily_interaction_targets`), настройки (`BotConfig`) и кэши (`StateHub`) остаются строго изолированными по `account_id`.
- **Защита от N+1 и лишней нагрузки на игровой сервер:** выгрузка друзей аккаунта в `tracked_candidates` должна выполняться пакетно (batch upsert в одной транзакции) с per-account cooldown на полный многостраничный обход и без блокировки event loop.
- **Запрет Emoji в клиентском UI:** во всех файлах `web/static/index.html` и `web/static/js/*.js` строго запрещены символы Emoji и пустые `<button></button>` (`tests/test_ui_theme.py` обязан проходить).
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- **НЕ менять** `version.json` вручную.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: minor -->`) без упоминания админ-панели, названий БД и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Пополнение глобальной базы `tracked_candidates` друзьями каждого подключенного аккаунта (`core/db/social_repo.py`, `workers/social_worker.py`, `workers/routine_worker.py`, `core/state_hub.py`, `web/routers/social.py`):**
   - Добавить пакетную функцию `bulk_upsert_tracked_candidates(players: List[Dict[str, Any]], source: str = "friends_harvest", engine: Optional[AsyncEngine] = None) -> int` в `core/db/social_repo.py`:
     - использует PostgreSQL `INSERT ... ON CONFLICT (user_id) DO UPDATE SET ...` одной пачкой (чанками по 200-500 записей) без N+1 запросов;
     - сохраняет и обновляет `nickname`, `authority` (обновлять актуальным положительным значением, не затирая существующий `authority > 0` нулем), `level` (вычислять по формуле из `authority`, если сервер не передал напрямую), `photo_url`, `damage` / `total_damage` (если есть), `obshak_type` (не затирая известный тип значением `"unknown"`), `source` (если новая запись) и `last_seen_at`;
     - отбрасывает некорректные `user_id <= 0`.
   - Подключить **пассивный и активный сбор друзей** с каждого активного аккаунта:
     - **Пассивный сбор:** каждый раз, когда любой аккаунт уже загружает своих друзей (`GET /api/friendship/profiles`, `GET /api/friendship/list` в `RoutineWorker`, `LiveStateHub` или `web/routers/social.py`), полученные профили друзей автоматически и безопасно сохраняются в общий `tracked_candidates`.
     - **Активный полный обход всех страниц друзей:** в `SocialWorker` (или отдельном шаге фонового цикла) для каждого активного аккаунта с per-account cooldown (например, раз в 6 часов в памяти/БД) выполнять полный постраничный обход `GET /api/friendship/profiles?page=0..N&pageSize=100` (с ограничением безопасности по числу страниц/паузой между страницами 0.3-0.5с) и пакетно выгружать всех друзей аккаунта в `tracked_candidates`.
     - Проверить, чтобы сам владелец аккаунта при необходимости корректно обрабатывался (при отборе целей в рассылку и взаимодействия `self_game_user_id` всегда исключается).

2. **Авто-взаимодействия (до лимита): работа по общей базе `tracked_candidates` + сортировка `authority ASC` для негативных эффектов (`core/models.py`, `core/db/migrations.py`, `core/db/social_repo.py`, `workers/routine_worker.py`, `client/api/social.py`):**
   - Добавить индекс `ix_tracked_candidates_authority` на `tracked_candidates(authority)` в `core/models.py` и идемпотентную миграцию `CREATE INDEX IF NOT EXISTS ix_tracked_candidates_authority ON tracked_candidates (authority)` в `core/db/migrations.py`.
   - Проанализировать текущую реализацию модуля «Авто-взаимодействия (до лимита)» в `workers/routine_worker.py` и `client/api/social.py` (все поддерживаемые действия: `Качать бицуху` / `biceps`, `Плевать в баланду` / `spit_balanda` / `spit`, `Кидать дрожжи` / `throw_yeast` / `yeast`, `Наезд на терпилу` / `stress_victim` / `harass` и др.):
     - классифицировать все действия на **негативные** (харчки в баланду, наезды/терпила, дрожжи) и **позитивные/нейтральные** (качать бицуху и др.);
     - реализовать в `core/db/social_repo.py` единую выборку целей из общей базы `select_interaction_targets_for_account(account_id, action_type, limit, negative=..., exclude_ids=..., engine=...)`:
       - всегда исключает самого игрока (`Account.game_user_id`) и игроков, с которыми данный `account_id` уже выполнил это действие сегодня (таблица `daily_interaction_targets` по `account_id` и `day_msk`);
       - для **негативных действий (`negative=True`)** дополнительно проверяет защиту друзей (не бить/не харкать в собственных друзей из `friend_stats` данного `account_id`, если по логике игры/бота негатив не должен лететь в друзей - сверить с текущей логикой в `routine_worker.py` и `bundle.js`, чтобы не сломать рабочие контракты!) и сортирует базу **строго от слабого к сильному по авторитету**:
         - приоритет 1: игроки с известным положительным авторитетом (`COALESCE(authority, 0) > 0`) строго по **`authority ASC, user_id ASC`** (сначала самые слабые по авторитету, затем постепенно сильнее);
         - приоритет 2 (только если пул с `authority > 0` исчерпан): игроки с `authority = 0 / NULL` (чтобы случайно не начинать негативные действия с неразобранного топ-игрока, у которого `authority` еще не был заполнен!).
       - если в `tracked_candidates` временно не хватает целей для закрытия суточного лимита - дополнять выборку живым пулом (`weekly-top` / `friend/top100` / `friendship/profiles`), сразу сохраняя найденных игроков в `tracked_candidates` и применяя ту же сортировку `authority ASC` для негатива.
   - Убедиться, что при наличии 100+ игроков в общей базе даже свежеподключенный второй аккаунт (без друзей) сразу закрывает все включенные авто-взаимодействия до суточного лимита за счет общей базы `tracked_candidates`.

3. **Исправление отображения шмота и анимаций для рта в «Примерочной» (`web/static/js/fitting_room.js`, `web/static/js/wardrobe.js`, `web/routers/wardrobe.py`, `core/asset_cache.py` при необходимости):**
   - Провести точную диагностику через MCP Chrome DevTools (`--remote-debugging-port=9222`), `storage/tattoo_clothing_cache.json`, `parsed_js/bundle.js` и `reference_archive/pro_prison_bot`:
     - найти предмет для рта из комплекта **«Знай наших»** (Дюбель, пацанский режим) и все остальные предметы для рта в `storage/tattoo_clothing_cache.json` и в живом API (`/api/clothing/by-zone` / `/api/player/init` / `/api/player/view`);
     - выяснить точную причину, почему шмот для рта не отображается в `web/static/js/fitting_room.js`:
       - в какой `zone` он хранится (`clothingZones` / `clothingFrontIds` / специальная зона рта);
       - какой формат ассета использует игра (статичный PNG/WebP, спрайтшит покадровой анимации, Spine-анимация, либо отдельный ключ `animUrl` / `mouthUrl`);
       - порядок слоев (Z-index) относительно `Base Body`, `face.mouth`, `beard`, других зон одежды и татуировок, а также скрывается ли стандартный `face.mouth` при надетой вещи во рот;
       - точные координаты/смещения и масштабирование (если отличаются от полноразмерного слоя).
   - Исправить бэкенд (`web/routers/wardrobe.py`) и рендерер примерочной (`web/static/js/fitting_room.js`, `web/static/js/wardrobe.js`) так, чтобы:
     - все вещи для рта (как статичные, так и анимированные, включая предмет из комплекта «Знай наших») гарантированно загружались, корректно накладывались в нужном слое на лице персонажа (вид спереди) и не терялись при надевании отдельного предмета или всего комплекта;
     - на виде со спины (`back`) предметы для рта корректно скрывались;
     - не возникало ошибок консоли, утечек `requestAnimationFrame` и поломок рендера остальных зон одежды, татуировок, лица, бороды и Spine-хат.
   - Синхронно обновить версии ассетов: `ASSET_VERSION = "20261202_05"` (`web/static/app.js`, `web/static/index.html`, `core/version.py`) и `ASSET_CACHE_NAME = "prisonbot-assets-v63"` (`web/static/sw.js`).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `tests/test_global_friends_and_interactions.py` - целевые тесты на массовый сбор друзей с нескольких аккаунтов в общий `tracked_candidates`, сохранность обогащенных данных при upsert, работу авто-взаимодействий по общей базе, строгую сортировку `authority ASC` для негативных действий (с приоритетом `authority > 0` над неизвестными `0`), изоляцию `daily_interaction_targets` по `account_id` и контракт данных/рендера шмота для рта.

### Изменяемые файлы
- `core/models.py`, `core/db/migrations.py` - индекс `ix_tracked_candidates_authority` на `tracked_candidates(authority)`.
- `core/db/social_repo.py`, `core/db/__init__.py`, `core/database.py` - `bulk_upsert_tracked_candidates(...)` и `select_interaction_targets_for_account(...)` с `authority ASC` для негативных действий.
- `workers/social_worker.py`, `workers/routine_worker.py`, `core/state_hub.py`, `web/routers/social.py` - пассивный и периодический многостраничный сбор друзей каждого аккаунта в `tracked_candidates` + перевод авто-взаимодействий на общую базу с `authority ASC` для негативных действий.
- `web/routers/wardrobe.py`, `web/static/js/fitting_room.js`, `web/static/js/wardrobe.js` (и `web/static/app.js`, `web/static/index.html`, `web/static/sw.js`, `core/version.py`) - исправление рендера/анимаций шмота для рта в примерочной и синхронный бамп ассетов (`20261202_05`, `prisonbot-assets-v63`).
- Актуализация ожиданий версий ассетов в `tests/test_ui_theme.py`, `tests/test_asset_cache.py`, `tests/test_improvements_v2.py`, `tests/test_pre_phase2_fixes.py`, `tests/test_web_endpoints.py`, `tests/test_phase2d_frontend_modules.py` и `tests/test_wardrobe_api.py`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: minor -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Диагностика через `--remote-debugging-port=9222` (обязательный первый шаг)
1. Через MCP DevTools (`9222`), `storage/tattoo_clothing_cache.json`, `parsed_js/bundle.js` и `reference_archive/pro_prison_bot`:
   - Найти точные записи комплекта **«Знай наших»** (и других предметов для рта) в кэше/игре, зафиксировать их `id`, `zone`, `imageUrl`, `animUrl`/анимационные метаданные и логику отрисовки в клиенте игры.
   - Проверить реальные поля `GET /api/friendship/profiles?page=0&pageSize=100` (точные ключи `userId`, `nickname`, `authority`, `level`, `photoUrl`, `obshak` / `vpiTier`).
   - Проверить ограничения игры для `POST /api/interaction/perform` (можно ли применять негативные действия к не-друзьям из глобальной базы, какие `actionType` существуют в игре).

### 3.2. Пакетное пополнение `tracked_candidates` из друзей
- В `core/db/social_repo.py:bulk_upsert_tracked_candidates(players, source="friends_harvest", engine=None)`:
  - дедуплицировать входной список по `user_id` в Python перед вставкой (чтобы `ON CONFLICT DO UPDATE` в PostgreSQL не упал с `CardinalityViolationError: ON CONFLICT DO UPDATE command cannot affect row a second time`!);
  - выполнять `pg_insert(TrackedCandidate).values(chunk).on_conflict_do_update(...)`:
    - `nickname`: обновлять, если новая строка непустая;
    - `authority`: обновлять через `CASE WHEN excluded.authority > 0 THEN excluded.authority ELSE tracked_candidates.authority END`;
    - `obshak_type`: не перезаписывать валидный тип на `"unknown"`;
    - `last_seen_at`: обновлять текущим временем;
  - при выгрузке друзей в `SocialWorker` соблюдать per-account cooldown (например, `6` часов) и лимит страниц (например, до `20` страниц по `100` друзей = до `2000` друзей за цикл с паузой `0.3с`), чтобы не словить `429`.

### 3.3. Выбор целей для авто-взаимодействий (`select_interaction_targets_for_account`)
```python
NEGATIVE_INTERACTION_TYPES = {
    "spit_balanda", "spit", "spit_soup",
    "throw_yeast", "yeast", "add_yeast",
    "stress_victim", "harass", "raid_victim", "terpila",
}
# (сверить точные строковые ключи action_type в client/api/social.py и workers/routine_worker.py!)
```
- SQL-сортировка для негативных действий:
  ```sql
  ORDER BY
      CASE WHEN COALESCE(authority, 0) > 0 THEN 0 ELSE 1 END ASC,
      COALESCE(authority, 0) ASC,
      user_id ASC
  ```
- Исключения для конкретного `account_id`:
  - `user_id != self_game_user_id`;
  - `user_id NOT IN (SELECT target_user_id FROM daily_interaction_targets WHERE account_id = :aid AND day_msk = :day_msk AND action_type = :act)`.

### 3.4. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: minor -->
Ускорено пополнение общего справочника игроков за счет списков друзей, авто-взаимодействия переведены на общую базу с приоритетом от слабых к сильным по авторитету для негативных действий, а также исправлено отображение вещей и анимаций для рта в примерочной.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_global_friends_and_interactions.py` и прогнать полную регрессию на PostgreSQL 18.7:

1. **Массовый сбор друзей в общий `tracked_candidates`:**
   - Вызвать `bulk_upsert_tracked_candidates` от аккаунта `#1` (с дублями внутри одного батча!) и затем от аккаунта `#2` (с пересекающимися и новыми друзьями) -> без `CardinalityViolationError`, все уникальные друзья сохранены, ранее обогащенный `obshak_type="vor"` и `authority=50000` не затираются нулями/`"unknown"`.
   - Проверить многостраничный сбор друзей в `SocialWorker` (2 страницы друзей у аккаунта `#1` + 1 страница у аккаунта `#2`) -> все игроки попадают в глобальный `tracked_candidates`, повторный тик в пределах cooldown не делает лишний полный обход.
2. **Авто-взаимодействия по общей базе и сортировка `authority ASC` для негативных действий:**
   - Положить в общий `tracked_candidates` игроков с `authority`: `50000`, `1200`, `350`, `0` (неизвестный), `8000`.
   - Запросить цели для негативного действия (`spit_balanda` / `throw_yeast` / `harass`) от нового аккаунта `#2` -> порядок строго `[350, 1200, 8000, 50000, 0]` (сначала самые слабые с известным `authority > 0`, неизвестный `0` в самом конце).
   - Исключение самого себя (`Account(id=2).game_user_id`) и уже обработанных сегодня целей из `daily_interaction_targets` работает строго изолированно для `account_id=2` (не мешая `account_id=1`).
   - В тесте `RoutineWorker` подтвердить, что при пустом списке друзей у аккаунта `#2` авто-взаимодействие успешно выполняется по целям из общего `tracked_candidates` в порядке возрастания авторитета.
3. **Отображение шмота/анимаций для рта в «Примерочной»:**
   - Проверить через unit/API тест (`tests/test_wardrobe_api.py` / `tests/test_global_friends_and_interactions.py`), что предмет для рта из комплекта «Знай наших» корректно отдается API со всеми нужными полями зоны/URL/анимации.
   - Проверить в Node VM (`tests/test_phase2d_frontend_modules.py` или `tests/test_global_friends_and_interactions.py`), что `fitting_room.js` корректно включает слой вещи для рта в список рендера для вида спереди (`front`) и скрывает его на виде со спины (`back`), без JS-исключений.
4. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `node --check` для `app.js`, всех 11 модулей `web/static/js/*.js` (включая `fitting_room.js` и `wardrobe.js`), `sw.js` и `admin/admin.js` -> код `0`.
   - `tests/test_ui_theme.py` (запрет Emoji и пустых кнопок) и `tests/test_phase2d_frontend_modules.py` -> `0 failed`.
   - Полный `python -m pytest -q tests/` -> `0 failed`, `0 errors`, висячих схем `t_*` и таблиц в `public` не осталось.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Инспекция живого приложения (`--remote-debugging-port=9222`), `bundle.js`, кэша и референса**:
  - Найти предмет для рта комплекта «Знай наших» и все mouth-предметы, выяснить точный механизм их рендера/анимации в игре.
  - Сверить поля `GET /api/friendship/profiles` и точные типы действий `POST /api/interaction/perform`.
- [ ] **Шаг 2. Сбор друзей всех аккаунтов в `tracked_candidates` и индекс `authority`**:
  - Добавить индекс `ix_tracked_candidates_authority` в `core/models.py` и `core/db/migrations.py`.
  - Реализовать `bulk_upsert_tracked_candidates()` в `core/db/social_repo.py` и подключить пассивный + периодический многостраничный сбор друзей в `workers/social_worker.py`, `workers/routine_worker.py`, `core/state_hub.py` / `web/routers/social.py`.
- [ ] **Шаг 3. Авто-взаимодействия по общей базе с сортировкой `authority ASC` для негатива**:
  - Реализовать `select_interaction_targets_for_account()` в `core/db/social_repo.py` и перевести авто-взаимодействия в `workers/routine_worker.py` на общую базу `tracked_candidates` (строго от слабого к сильному по `authority ASC` для всех негативных действий).
- [ ] **Шаг 4. Исправление рендера шмота/анимаций для рта в «Примерочной» и бамп ассетов**:
  - Исправить обработку и отрисовку вещей/анимаций для рта в `web/routers/wardrobe.py`, `web/static/js/fitting_room.js` и `web/static/js/wardrobe.js` (строго без Emoji!).
  - Синхронно обновить `ASSET_VERSION = "20261202_05"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v63` (`sw.js`).
- [ ] **Шаг 5. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_global_friends_and_interactions.py`, актуализировать затронутые тесты и обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`), не трогая `version.json`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в отсутствии висячих схем `t_*` и временных файлов в `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести: детали парса друзей в общую базу, подтверждение работы авто-взаимодействий с `authority ASC` для негатива, найденную первопричину и фикс рендера шмота для рта (с фактами из `9222`/`bundle.js`), результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_global_friends_and_interactions.py tests/test_global_tracked_candidates.py tests/test_routine_worker.py tests/test_social_worker.py tests/test_wardrobe_api.py tests/test_ui_theme.py tests/test_phase2d_frontend_modules.py
python -m pytest -q tests/
git status --short
```