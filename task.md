# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СИНХРОНИЗАЦИЯ ГЛОБАЛЬНОГО ВКЛЮЧЕНИЯ И ОТКЛЮЧЕНИЯ ЗАМЕНЫ/ПОДПИСЕЙ МЫСЛЕЙ МЕЖДУ `/admin`, ВОРКЕРОМ И WEBAPP

Ты выступаешь в роли Senior Principal Full-Stack инженера (Python / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / HTML5 / CSS3 / Vanilla JavaScript / Pytest).

После внедрения трехуровневой системы «Мыслей» обнаружена рассинхронизация управления: **тумблер на вкладке «Мысль персонажа (StatusGuard)» в `/admin` выключен (`вкл: 0`), но бот все равно продолжает менять мысли и подставлять подписи пользователям**. Необходимо провести аудит причины обхода выключателя и настроить строгую, сквозную синхронизацию состояния включения/отключения замены и подписей мыслей во всей системе:
1. **Единый глобальный рубильник (Single Source of Truth):** тумблер в `/admin` на вкладке «Мысль персонажа (StatusGuard)» должен быть главным глобальным выключателем автоматической замены мыслей и добавления подписей `@obwak_bot` для всех аккаунтов (как текущих, так и вновь авторизованных).
2. **Гарантированная тишина при выключении (`enabled = False`):** когда функция выключена в `/admin`, `StatusGuardWorker` не имеет права совершать ни одного вызова записи статуса в игре (`update_status_message`), а ручное сохранение мыслей пользователем через WebApp (`PATCH /api/v1/thoughts`) не должно принудительно дописывать подпись бота или подставлять рекламную фразу.
3. **Мгновенная реакция при включении/отключении без рестарта сервера:** переключение тумблера в `/admin` сразу меняет поведение воркера, API `/api/v1/state` и `/api/v1/thoughts`, а также корректно обновляет счетчик `вкл: X` и статусы в таблице пользователей на вкладке «Мысль персонажа».

**Жесткие ограничения и правила безопасности:**
- **Нулевая дополнительная нагрузка на игровое API:** переключение тумблера и открытие вкладки в `/admin` не должны инициировать лишних HTTP-запросов к игровому серверу (только работа с БД и in-memory кэшем).
- **Сохранность предыдущих фиксов WebApp и харденинга:** НЕ ломать корневой скролл (`overflow-x: clip`), адаптивные кнопки (`white-space: normal`), `isMobileTelegramPlatform`, `syncTelegramViewport()`, GPU-снег, окно пользовательского соглашения, `test_web_hardening.py` и остальные вкладки `/admin`.
- **Чистота клиентского UI и запрет Emoji:** в `web/static/index.html`, `web/static/app.js`, `web/static/js/*.js` строго запрещены Emoji, пустые `<button></button>` и любые админские/технические упоминания (`tests/test_ui_theme.py` обязан проходить!).
- **НЕ менять** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания админ-панели, БД и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Аудит причины обхода выключателя
- Проверить все точки, влияющие на работу мыслей:
  - `workers/status_guard_worker.py` (какие флаги проверяет `run_once` / цикл воркера перед чтением и записью статуса);
  - `core/scheduler.py` (как и при каких условиях запускается задача `acc_{acc_id}_status_guard`);
  - `web/admin_routes.py` (`GET/POST /api/v1/admin/status-guard` - в какое поле/таблицу и для каких аккаунтов пишется тумблер включения);
  - `web/routers/system.py` (`GET /api/v1/state`, `GET /api/v1/config`, `PATCH /api/v1/thoughts` - проверяется ли глобальный флаг перед сборкой `effective_preview` и применением подписи).
- Выявить и зафиксировать в отчете точную причину, почему при `вкл: 0` в `/admin` мысли продолжали меняться.

### 1.2. Единый источник истины для состояния `StatusGuard` (`core/models.py`, `core/ui_appearance.py` или `core/status_guard_settings.py`)
- Использовать существующую таблицу `global_settings` (`GlobalSetting`) для хранения глобального мастер-флага (например, ключ `"status_guard_global"` со значением `{"enabled": false}` и легким in-memory кэшем со сбросом при записи, по аналогии с `core/ui_appearance.py`).
- При отсутствии записи в `global_settings` безопасно инициализировать дефолт на основе текущего состояния БД (если у всех `BotConfig` `status_guard_enabled=False` -> `False`, иначе `True`).
- При переключении тумблера в `/admin` (`POST /api/v1/admin/status-guard`):
  - обновлять глобальный флаг в `global_settings` (и сбрасывать in-memory кэш);
  - синхронно обновлять `BotConfig.status_guard_enabled` для всех аккаунтов в БД, чтобы счетчик `вкл: N` и новые аккаунты всегда были на 100% согласованы с положением тумблера;
  - фиксировать действие в `AdminAuditLog`.
- При создании нового `BotConfig` для нового аккаунта выставлять `status_guard_enabled` равным текущему глобальному флагу.

### 1.3. Строгое соблюдение флага в воркере и API (`workers/status_guard_worker.py`, `web/routers/system.py`)
- **В `workers/status_guard_worker.py`:**
  - В самом начале обработки аккаунта проверять глобальный флаг `is_status_guard_enabled` **и** `cfg.status_guard_enabled`.
  - Если функция **выключена**:
    - категорически **запрещено** вызывать `update_status_message` (0 записей в игру, мысли и подписи не трогаются вообще);
    - при наличии свежего среза профиля в `StateHub` можно пассивно обновить `thoughts_last_seen_text` и `thoughts_last_checked_at` в БД без единого HTTP-запроса к игровому API, либо просто вернуть статус пропуска (`skipped: disabled`).
  - Если функция **включена**:
    - полностью работает трехуровневая система (Уровень 1 - Админ, Уровень 2 - Пользовательская подпись из пула, Уровень 3 - Полная фраза из пула) с защитой от дублирования, `cooldown` и `backoff`.
- **В `web/routers/system.py` (`GET /api/v1/state`, `GET /api/v1/config`, `PATCH /api/v1/thoughts`):**
  - В объект `thoughts` добавить поле `guard_enabled: bool` (текущее состояние глобального выключателя).
  - Когда `guard_enabled == False`:
    - `signature` отдается как `""`, `max_user_len` равен полным `55` символам, `effective_preview` отображает чистый пользовательский текст `custom_text` (без дописывания `| <подпись>` и без подстановки рекламной фразы);
    - `PATCH /api/v1/thoughts` сохраняет `thoughts_custom_text` (до `55` символов) и применяет в игре именно чистый текст пользователя (без подписи бота).
  - Когда `guard_enabled == True`:
    - возвращаются закрепленная `signature`, рассчитанный `max_user_len` (`32-35` для пользователей, `55` для админа) и `effective_preview` по правилам 3 уровней.

### 1.4. Синхронизация отображения в `/admin` и клиентском WebApp
- **В `/admin` (`web/admin_routes.py`, `web/static/admin/admin.js`, `web/static/admin/index.html`):**
  - В ответе `GET /api/v1/admin/status-guard` отдавать актуальное глобальное `enabled` и синхронизированный счетчик `enabled_accounts`.
  - В таблице `#sg-users-table` на вкладке «Мысль персонажа»: если глобальная замена выключена (`enabled == False`), отображать понятный нейтральный бейдж статуса (`Отключено`) вместо тревожного `Отличается`, а при включении - стандартные `Совпадает` / `Отличается` / `Ожидает`.
  - Проверить кнопку «Применить сейчас» в `/admin`: при выключенном тумблере либо предупреждать, что мониторинг выключен, либо четко отрабатывать только по явному нажатию администратора (не нарушая существующие тесты `test_admin_panel.py`).
- **В клиентском WebApp (`web/static/js/profile_routine.js`):**
  - В карточке `#thoughts-settings-card` учитывать `thoughts.guard_enabled`:
    - если `guard_enabled === false`: показывать лимит `55` символов, скрывать упоминание об обязательной подписи бота в подсказке и отображать в предпросмотре чистый текст пользователя;
    - если `guard_enabled === true`: отображать динамический лимит (`55 - подпись`) и живой предпросмотр с подписью/полной фразой.
- **Синхронный бамп ассетов (при изменении клиентского JS):**
  - Если затронут `web/static/js/profile_routine.js`, синхронно обновить `ASSET_VERSION = "20261204_03"` (`web/static/app.js`, `web/static/index.html`, `core/version.py`) и `ASSET_CACHE_NAME = "prisonbot-assets-v72"` (`web/static/sw.js`), не трогая `version.json`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/status_guard_settings.py` (или в `core/ui_appearance.py` / `workers/status_guard_worker.py`) - чтение/сохранение и in-memory кэширование глобального флага `status_guard_global` в таблице `global_settings`.
- `workers/status_guard_worker.py` - жесткая проверка `is_status_guard_enabled` + `cfg.status_guard_enabled` перед любыми изменениями статуса в игре.
- `web/admin_routes.py` - синхронное обновление `global_settings` и `BotConfig.status_guard_enabled` при переключении тумблера, актуализация `GET /api/v1/admin/status-guard` и поля статуса в `users`.
- `web/routers/system.py` - учет `guard_enabled` в объекте `thoughts` (`/api/v1/state`, `/api/v1/config`) и в `PATCH /api/v1/thoughts`.
- `web/static/admin/admin.js` (и при необходимости `web/static/admin/admin.css`) - отображение статуса `Отключено` в таблице при выключенном глобальном тумблере.
- `web/static/js/profile_routine.js` - адаптация лимита `55` и предпросмотра под `thoughts.guard_enabled`.
- `web/static/app.js`, `web/static/index.html`, `web/static/sw.js`, `core/version.py` - синхронное обновление `ASSET_VERSION = "20261204_03"` и `prisonbot-assets-v72`.
- Тесты: `tests/test_status_guard_worker.py`, `tests/test_admin_panel.py`, `tests/test_ui_theme.py` и тесты версий ассетов.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Матрица поведения системы
```text
+-----------------------------------+-----------------------------+--------------------------------------+
| Компонент                         | Тумблер в /admin = ВЫКЛ     | Тумблер в /admin = ВКЛ               |
+-----------------------------------+-----------------------------+--------------------------------------+
| StatusGuardWorker (фон)           | 0 записей в игру (skip)     | 3-уровневая синхронизация мыслей     |
| PATCH /api/v1/thoughts (клиент)   | Чистый текст до 55 символов | Уровень 2 (подпись) / Уровень 3      |
| GET /api/v1/state -> thoughts     | guard_enabled=false, max=55 | guard_enabled=true, max=32..35 (55*) |
| Новый авторизованный аккаунт      | status_guard_enabled=False  | status_guard_enabled=True            |
| /admin -> таблица пользователей   | Статус "Отключено"          | Статус "Совпадает" / "Отличается"    |
+-----------------------------------+-----------------------------+--------------------------------------+
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Улучшена синхронизация режима автоматического обновления мыслей профиля и корректное отображение доступного лимита символов в настройках.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Тесты воркера и API (`tests/test_status_guard_worker.py`):**
   - **Выключенный режим:** при `enabled=False` запуск `StatusGuardWorker` (как для обычного пользователя с пустыми/своими мыслями, так и для админа) совершает **0 вызовов** `update_status_message` и не меняет текст в игре.
   - **Включенный режим:** после переключения в `enabled=True` воркер немедленно применяет 3-уровневую логику (админская фраза / пользовательская подпись / полная фраза).
   - **`PATCH /api/v1/thoughts` при `enabled=False`:** сохраняет и отправляет чистый текст пользователя (до `55` символов) без добавления `@obwak_bot`, а в ответе `guard_enabled == False` и `max_user_len == 55`.
   - **`PATCH /api/v1/thoughts` при `enabled=True`:** применяет ограничение `max_user_len` (`32-35`) и добавляет закрепленную подпись.
2. **Тесты админ-панели (`tests/test_admin_panel.py`):**
   - Переключение тумблера через `POST /api/v1/admin/status-guard` (`enabled=False` -> `enabled=True` -> `enabled=False`) синхронно обновляет глобальную настройку, `BotConfig.status_guard_enabled` у всех аккаунтов и счетчик `enabled_accounts` в `GET /api/v1/admin/status-guard`.
   - Новый аккаунт, созданный при `enabled=False`, не получает принудительную замену мыслей до явного включения тумблера.
3. **Проверки JS, версий ассетов и полный регрессионный прогон на PostgreSQL 18.7:**
   - `node --check` для `web/static/app.js`, всех `web/static/js/*.js`, `web/static/sw.js` и `web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит причины обхода выключателя**:
  - Проверить `workers/status_guard_worker.py`, `core/scheduler.py`, `web/admin_routes.py` и `web/routers/system.py` и определить точную причину изменения мыслей при выключенном тумблере в `/admin`.
- [ ] **Шаг 2. Глобальный мастер-флаг и синхронизация бэкенда**:
  - Ввести глобальную настройку в `global_settings` с кэшем и синхронизацией с `BotConfig.status_guard_enabled` (включая новые аккаунты).
  - Обеспечить строгий запрет любых вызовов `update_status_message` в `StatusGuardWorker` при выключенном флаге.
  - Синхронизировать `GET /api/v1/state`, `GET /api/v1/config` и `PATCH /api/v1/thoughts` с флагом `guard_enabled` (чистые 55 символов при `False`, 3-уровневая система с подписями при `True`).
- [ ] **Шаг 3. Обновление `/admin`, клиентского WebApp и версий ассетов**:
  - Обновить `web/admin_routes.py` и `web/static/admin/admin.js` (корректные счетчики и статус `Отключено` в таблице при выключенном тумблере).
  - Обновить `web/static/js/profile_routine.js` для корректного лимита и предпросмотра при `guard_enabled=false`.
  - Синхронно обновить `ASSET_VERSION = "20261204_03"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v72` (`sw.js`), не трогая `version.json`.
- [ ] **Шаг 4. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Дополнить `tests/test_status_guard_worker.py` и `tests/test_admin_panel.py`, обновить ожидания `ASSET_VERSION` в тестах и `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете указать: точную причину, почему мысли менялись при выключенном тумблере, описание новой синхронизации, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_status_guard_worker.py tests/test_admin_panel.py tests/test_ui_theme.py tests/test_asset_cache.py tests/test_web_endpoints.py tests/test_web_hardening.py
python -m pytest -q tests/
git status --short
```