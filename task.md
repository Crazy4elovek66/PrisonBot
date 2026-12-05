# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОКОНЧАТЕЛЬНОЕ УСТРАНЕНИЕ ПРОБЛЕМЫ ЗАМЕНЫ МЫСЛИ АДМИНА НА `BBBB...`, ВЕРИФИКАЦИЯ ЗАПИСИ СТАТУСА И АУДИТ ВСЕХ ТОЧЕК ИЗМЕНЕНИЯ `statusMessage`

Ты выступаешь в роли Senior Principal Backend Python & Security инженера (Python 3.10/3.11 / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Pytest).

Несмотря на предыдущие правки, у администратора (`Кодер`, `ID: 9000000000466709`, `TG: 437225657`) мысль в игре по-прежнему оказывается забитой строкой из 55 латинских букв `B` (`BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB`) - это подтверждается одновременно в игре и в `/admin` (причем у обычного пользователя `wick_mode` целевая мысль `Все по красоте и на автомате @obwak_bot` работает и совпадает корректно)[cite: 11, 12].

Дополнительно по текущему состоянию `/admin` зафиксированы два сопутствующих дефекта[cite: 11]:
1. **Рассинхрон часовых поясов:** в верхнем поле «Последнее восстановление» отображается `04.12, 19:24:18` (UTC), а в таблице в строке `Кодер` - `Прим.: 04.12, 22:24:18` (МСК, +3 часа)[cite: 11].
2. **Недостоверный счетчик шапки:** плашка показывает `Пользователей с измененными мыслями: 2 из 2 (вкл: 2, применено: 2)`, хотя `Кодер` помечен как `Исключен (Админ)` и его фактическая мысль в игре (`BBBB...`) не совпадает с целевой (`Самые шустрые уже кайфуют @obwak_bot`)[cite: 11].

Необходимо провести полный криминалистический аудит **всех** точек кода, БД, миграций и тестов, способных записывать `statusMessage` или хранить мусорную строку `BBBB...`, окончательно устранить первопричину, внедрить жесткую защиту на уровне `PlayerAPI.update_status_message` (запрет мусорных строк, пост-верификация фактического сохранения в игре и аудит-лог каждого вызова) и исправить счетчики/таймзоны в `/admin`.

**Жесткие ограничения и правила безопасности:**
- **Никаких догадок без проверки кода и контракта игры:** проверить **каждое** вхождение `set-status`, `update_status_message`, `statusMessage`, `status_guard_text`, `thoughts_custom_text` и `BBBB` по всему репозиторию, а также сверить точный контракт `POST /api/player/set-status` в `parsed_js/bundle.js`.
- **Абсолютная защита админа в фоне:** фоновый `StatusGuardWorker` ни при каких условиях не имеет права вызывать `update_status_message` для админского аккаунта (`is_account_admin` / `role == "superadmin"` / `owner_tg_id == ADMIN_TG_ID`).
- **Не ломать обычных пользователей:** трехуровневая логика мыслей для всех не-админских аккаунтов (как у `wick_mode`) должна продолжать работать без изменений[cite: 11].
- **Не трогать клиентский Mini App и `version.json`:** файлы `web/static/index.html`, `web/static/app.js`, `web/static/js/*`, `web/static/sw.js`, `core/version.py` и `version.json` в этой задаче не изменяются (из UI допускаются точечные правки только в `web/static/admin/admin.js`).
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания админ-панели, БД, кэша и внутренней архитектуры (обязательно проверить `test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях, текстах, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Полный криминалистический аудит источника `BBBB...` (55 символов)
- Проверить по всему репозиторию (`client/`, `workers/`, `web/`, `core/`, `bot/`, `scripts/`, `tests/`):
  1. Все места, где вызывается `/api/player/set-status` или `update_status_message(...)` - убедиться, что нет скрытых вызовов (в `routine_worker.py`, `onboarding.py`, `admin_routes.py`, `status_guard_worker.py`, `bot/handlers.py` и т.д.).
  2. Все места, где встречается строка из повторяющихся `B` (`"B" * 55`, `BBBB` и т.п.) - проверить, не мог ли какой-либо тест/скрипт/миграция или fallback записать ее в БД или отправить в живой API.
  3. Точный контракт `POST /api/player/set-status` в `parsed_js/bundle.js`: какие поля отправляются, что возвращает сервер игры при успехе и при ошибке (например, HTTP 200 с `{"success": false}` или усечением/подменой), и как именно `PlayerAPI.update_status_message` и `apply_admin_status_guard` обрабатывают этот ответ.
  4. Проверить логику `web/admin_routes.py` (`POST /api/v1/admin/status-guard/apply`, `PUT/POST /api/v1/admin/status-guard`, `GET /api/v1/admin/status-guard`):
     - не подставляется ли при ручном применении или сохранении старое значение из `status_guard_text` / `thoughts_custom_text` / другого поля;
     - почему на `04.12 22:24:18` выставилось `thoughts_last_applied_at` / `status_guard_last_enforced_at`, хотя в игре осталась строка `BBBB...`[cite: 11, 12];
     - проверить, не перезаписывает ли `StatusGuardWorker` статус админа на каком-либо обходном пути (например, при несовпадении `account_id`, `role`, `owner_tg_id` или при запуске через `apply_now` / `enforce_now`).

### 1.2. Жесткая защита на уровне `PlayerAPI.update_status_message` (`client/api/player.py`)
- Добавить встроенный валидатор **запрета мусорных/тестовых строк** (`_is_garbage_status_message(text)`):
  - строка длиной `>= 15` символов, состоящая из одного повторяющегося символа (например `BBBB...`, `AAAA...`, `1111...`, игнорируя пробелы), **строго отклоняется** с `ValueError("Refusing to write synthetic/garbage status message")` до отправки HTTP-запроса в игру.
- Добавить **структурированное аудит-логирование каждого вызова** `update_status_message(text, *, source="unknown", account_id=None)`:
  - в `logger.warning` / `logger.info` фиксировать `account_id`, `source` (например, `admin_manual_apply`, `status_guard_worker`, `api_route`), отправляемый `text`, HTTP-код и фактическое поле `statusMessage` / `success` из ответа сервера.
  - это позволит со 100% точностью видеть в логах VPS, отправлял ли бот запрос на смену мысли вообще, или мысль меняет внешний процесс/второй бот вне `PrisonBot`.
- Добавить **проверку результата ответа сервера** в `update_status_message`:
  - если сервер вернул `{"success": False}` или ошибку, метод обязан явно вернуть `success=False` / поднять исключение, чтобы вызывающий код не записывал ложную дату `thoughts_last_applied_at`.

### 1.3. Гарантированное поведение для админа: фон vs ручное «Применить сейчас»
- **Фоновый воркер (`workers/status_guard_worker.py`):**
  - усилить проверку `is_account_admin`: считать аккаунт админским, если **любое** из условий истинно: `account.role == "superadmin"`, `account.owner_tg_id == settings.ADMIN_TG_ID` (при `ADMIN_TG_ID > 0`), либо `is_account_admin(...) == True`;
  - для админского аккаунта фоновый цикл делает **строго 0 записей** (`update_status_message` никогда не вызывается) и выполняет только read-only чтение актуальной мысли.
- **Ручное применение из `/admin` (`POST /api/v1/admin/status-guard/apply` в `web/admin_routes.py`):**
  - принимать `target` из запроса (или из `status_guard_text` админа), проверять, что это не мусорная строка (`_is_garbage_status_message`), и отправлять `player_api.update_status_message(target, source="admin_manual_apply", account_id=admin_acc.id)`;
  - сразу после `POST /api/player/set-status` выполнять **пост-верификацию** через `player_api.get_status_message(force=True)`:
    - если `observed == target`: обновить `thoughts_last_seen_text`, `status_guard_last_observed`, `thoughts_last_checked_at`, `thoughts_last_applied_at`, `status_guard_last_enforced_at`, срез `StateHub` и вернуть `{"ok": True, "verified": True, "observed": observed, "target": target}`;
    - если `observed != target` (например, игра отклонила текст или вернула старое значение `BBBB...`): **НЕ обновлять** `thoughts_last_applied_at` / `status_guard_last_enforced_at`, записать фактическое `observed` в `thoughts_last_seen_text` / `status_guard_last_observed`, залогировать `WARNING` с сырым ответом `set-status` и вернуть понятную ошибку (`verified: False`, `detail: "Игра не сохранила новую мысль: ..."`), которую `/admin` покажет пользователю.
- **Идемпотентная очистка БД (`core/db/migrations.py`):**
  - добавить идемпотентную миграцию очистки `bot_configs`, которая удаляет любые синтетические мусорные значения (строки из `>= 15` одинаковых символов вроде `BBBB...`) из `status_guard_text` и `thoughts_custom_text` (заменяя на пустую строку / `None`), чтобы ни один аккаунт не мог «восстанавливать» мусор из БД.

### 1.4. Исправление таймзоны и счетчика в `/admin` (`web/admin_routes.py`, `web/static/admin/admin.js`)
- **Единый часовой пояс МСК:** привести поле `last_enforced_at` / `lastEnforcedAt` («Последнее восстановление» в шапке) к тому же формату МСК, что и `Прим.` в таблице пользователей (устранить расхождение `19:24:18` vs `22:24:18`)[cite: 11].
- **Корректный счетчик «Пользователей с измененными мыслями»:**
  - в `applied_count` («применено») считать только тех пользователей, у кого фактическая мысль в игре реально совпадает с целевой (или реально применена и не является `admin_exempt` с несовпадающей мыслью), а для исключенных админов не завышать счетчик `вкл` / `применено`[cite: 11].
- **Информативный отклик кнопки «Применить сейчас» в `web/static/admin/admin.js`:**
  - если сервер вернул `verified: false` или ошибку - отображать четкое сообщение с причиной и фактическим текстом из игры, после чего вызывать `loadStatusGuardSummary()`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `client/api/player.py` - валидатор `_is_garbage_status_message`, строгая проверка ответа `POST /api/player/set-status` и аудит-лог каждого вызова `update_status_message(text, source=..., account_id=...)`.
- `workers/status_guard_worker.py` - усиленная проверка `is_account_admin`, 0 записей в фоне для админа, передача `source="status_guard_worker"` и `account_id` в `update_status_message`, защита от записи мусорных строк.
- `web/admin_routes.py` - пост-верификация ручного `POST /api/v1/admin/status-guard/apply` через `get_status_message(force=True)`, запрет ложного обновления `last_enforced_at` при несовпадении, единая таймзона МСК и точный расчет счетчиков шапки.
- `core/db/migrations.py` (+ `core/db/engine.py` при необходимости) - идемпотентная миграция очистки мусорных строк (`>= 15` одинаковых символов) из `status_guard_text` и `thoughts_custom_text` в `bot_configs`.
- `web/static/admin/admin.js` - отображение результата пост-верификации при нажатии «Применить сейчас» и единое форматирование времени МСК.
- `tests/test_status_guard_worker.py` и `tests/test_admin_panel.py` - регрессионные тесты.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Защищенный контур записи `statusMessage`
```text
Любой вызов PlayerAPI.update_status_message(text, source=..., account_id=N)
  ├── 1. Санитизация HTML/переносов и проверка len <= 55
  ├── 2. Проверка _is_garbage_status_message(cleaned) (например "B" * 55) -> ValueError (0 сетевых запросов!)
  ├── 3. Логирование [STATUS_WRITE] account_id=N source=... text=...
  ├── 4. POST /api/player/set-status -> проверка HTTP 200 и response.success != False
  └── 5. В admin_manual_apply: контрольный GET get_status_message(force=True)
        ├── observed == target -> сохранить applied_at + observed в БД и StateHub (verified=True)
        └── observed != target -> НЕ трогать applied_at, сохранить реальный observed, вернуть ошибку в /admin
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Усилена проверка сохранения мысли профиля и уточнено отображение времени последнего обновления.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты в `tests/test_status_guard_worker.py` и `tests/test_admin_panel.py`:**
   - **Запрет мусорных строк:** вызов `PlayerAPI.update_status_message("B" * 55)` поднимает `ValueError` и совершает `0` HTTP-запросов.
   - **Пост-верификация `POST /api/v1/admin/status-guard/apply`:**
     - при успешном сохранении (`get_status_message(force=True)` вернул `target`) возвращается `verified=True`, обновляются `thoughts_last_seen_text`, `status_guard_last_observed`, `thoughts_last_applied_at` и `status_guard_last_enforced_at`;
     - при отклонении игрой (`get_status_message(force=True)` вернул прежние `BBBB...`) возвращается ошибка / `verified=False`, `thoughts_last_applied_at` НЕ обновляется на текущее время, а в `observed` фиксируется реальный текст из игры.
   - **Абсолютный запрет фоновой записи для админа:** `StatusGuardWorker.run_cycle()` при `is_account_admin=True` (как по `role="superadmin"`, так и по `owner_tg_id=ADMIN_TG_ID`) совершает `0` вызовов `update_status_message`, даже если в игре висит `BBBB...` и `status_guard_enabled=True`.
   - **Идемпотентная очистка БД:** миграция очищает `status_guard_text="B" * 55` и `thoughts_custom_text="B" * 55` в `bot_configs`, не затрагивая валидные фразы других пользователей (`Все по красоте и на автомате @obwak_bot`).
   - **Счетчики шапки и единый формат времени МСК:** проверка, что исключенный админ с несовпадающей мыслью не завышает счетчик `применено`, а время в шапке и таблице совпадает по часовому поясу.
   - **Нейтральность `RELEASE_NOTES.md`:** прогон `test_release_notes_neutral_and_admin_zero_emoji`.
2. **Проверка JS и полный регрессионный прогон на PostgreSQL 18.7:**
   - `node --check web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Криминалистический аудит всех точек записи `statusMessage` и происхождения `BBBB...`**:
  - Найти все вхождения `set-status`, `update_status_message`, `statusMessage`, `BBBB`, `"B" *` по всему репозиторию и сверить контракт `SET_STATUS` в `parsed_js/bundle.js`.
  - Явно зафиксировать в итоговом отчете, был ли в коде/миграциях/тестах источник `BBBB...` или ложной фиксации `applied_at`, и есть ли хоть одна точка, способная перезаписывать мысль админа в фоне.
- [ ] **Шаг 2. Реализация защитного контура, пост-верификации, миграции очистки и фиксов `/admin`**:
  - Обновить `client/api/player.py`, `workers/status_guard_worker.py`, `web/admin_routes.py`, `core/db/migrations.py` и `web/static/admin/admin.js`.
  - Не трогать клиентский Mini App (`web/static/index.html`, `app.js`, `js/*`, `sw.js`), `core/version.py` и `version.json`.
- [ ] **Шаг 3. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Добавить тесты в `tests/test_status_guard_worker.py` и `tests/test_admin_panel.py`, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
  - Прогнать `node --check web/static/admin/admin.js`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете указать: 1) результаты аудита (все найденные точки вызова `update_status_message` и источник проблемы с `BBBB...` / `applied_at`), 2) описание встроенных защит и аудит-лога, 3) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/admin/admin.js
python -m pytest -v tests/test_status_guard_worker.py tests/test_admin_panel.py tests/test_web_hardening.py
python -m pytest -q tests/
git status --short
```