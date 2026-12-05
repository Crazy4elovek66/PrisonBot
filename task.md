# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: АВТОМАТИЧЕСКАЯ ОЧИСТКА НЕАВТОРИЗОВАННЫХ СЛОТОВ (`pending_auth`) ПО ТАЙМАУТУ (TTL 1 ЧАС)

Ты выступаешь в роли Senior Backend Python инженера (Python 3.10/3.11 / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / APScheduler / Pytest).

После появления первого внешнего пользователя (`#4`, `pending_auth` без привязанной игровой сессии) возникла практическая задача управления емкостью платформы: если человек открыл бота/Mini App, занял слот (`Account` со статусом `pending_auth`), но так и не привязал игровую сессию в течение заданного времени (по умолчанию **1 час**), его пустой слот должен автоматически и полностью удаляться из базы данных, освобождая место для других пользователей.

Необходимо реализовать безопасный механизм автоматической очистки просроченных `pending_auth` слотов:
1. В фоновом планировщике (`APScheduler`) с периодическим запуском (например, каждые 10 минут).
2. «По требованию» (on-demand) непосредственно в момент проверки свободных слотов при входе нового пользователя - чтобы просроченный пустой слот никогда не блокировал регистрацию нового реального пользователя.

**Жесткие ограничения и правила безопасности:**
- **Абсолютная защита авторизованных аккаунтов и админов:** ни при каких условиях не удалять аккаунты, у которых:
  - `has_valid_session(SessionData) == True` (есть `access_token`, `refresh_token` или `init_data`);
  - `status != "pending_auth"` (например `active`, `paused`, `blocked`, `banned`);
  - `role == "superadmin"` или `owner_tg_id == settings.ADMIN_TG_ID` (при `ADMIN_TG_ID > 0`);
  - аккаунт запущен в `AccountRuntimeRegistry`.
- **Чистое каскадное удаление без FK-ошибок в PostgreSQL 18:** переиспользовать (или вынести в общий хелпер в `core/db/accounts_repo.py`) проверенную логику полного удаления аккаунта из БД (как в `test_admin_delete_account.py` / `web/admin_routes.py`), включая `BotConfig`, `SessionData` и связанные записи, а также очистку `StateHub` / кэшей при необходимости.
- **Корректный повторный вход пользователя:** если удаленный по таймауту пользователь вернется позже и снова откроет бота/Mini App, система должна без ошибок создать для него новый слот `pending_auth` (при наличии свободного места) и провести его по штатному онбордингу.
- **Не трогать клиентский Mini App, `version.json` и бизнес-логику воркеров:** файлы `web/static/*`, `core/version.py` и `version.json` не изменяются; не менять логику `BossWorker`, `Discovery`, `Enrichment`, `OutreachRateGuard` и `StatusGuard`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания БД, кэша, слотов, админ-панели, воркеров и внутренней архитектуры (обязательно проверить `test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях, текстах, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Конфигурация таймаута (`core/config.py`)
- Добавить настройку `PENDING_AUTH_SLOT_TTL_SECONDS: int = 3600` (1 час по умолчанию, читается из `.env` / окружения; при значении `<= 0` автоочистка отключена).

### 1.2. Каноническая функция полной очистки просроченных `pending_auth` слотов (`core/db/accounts_repo.py`)
- Изучить существующую логику полного удаления аккаунта в `web/admin_routes.py` и `tests/test_admin_delete_account.py`, чтобы гарантировать отсутствие нарушений внешних ключей (`ForeignKeyViolationError`) в PostgreSQL 18.
- Реализовать в `core/db/accounts_repo.py` функцию `cleanup_stale_pending_auth_accounts(engine, *, ttl_seconds: int, admin_tg_id: int = 0, runtime_registry=None, now: datetime | None = None) -> list[dict]`:
  1. Если `ttl_seconds <= 0` - сразу вернуть `[]`.
  2. Выбрать все аккаунты со статусом `Account.status == "pending_auth"`.
  3. Для каждого кандидата проверить **все** защитные условия:
     - `account.role != "superadmin"`;
     - если `admin_tg_id > 0`, то `account.owner_tg_id != admin_tg_id`;
     - `has_valid_session(session_data) is False`;
     - если передан `runtime_registry`, аккаунт не активен в рантайме;
     - вычислить опорное время активности `ref_time = max(created_at, terms_accepted_at)` (если `terms_accepted_at` заполнено, иначе `created_at` - чтобы пользователь, который принял оферту на 55-й минуте, не был удален через 5 минут посреди авторизации);
     - удалить аккаунт **только** если `(now - ref_time).total_seconds() >= ttl_seconds` (с корректной нормализацией naive/aware UTC).
  4. Выполнить полное удаление аккаунта и всех зависимых таблиц в транзакции (как при админском удалении), очистить `state_hub.invalidate_account(acc_id)` при наличии, и залогировать `INFO` запись `[SLOT_CLEANUP] Removed stale pending_auth account_id=... tg_id=... username=... age_sec=...`.
  5. Вернуть список метаданных удаленных аккаунтов (`[{"id": ..., "owner_tg_id": ..., "username": ...}]`). Если удалять некого - не писать лишних логов.

### 1.3. Интеграция в фоновый планировщик и точку проверки свободных слотов
1. **Фоновая задача (`core/scheduler.py` / `web/app.py`):**
   - Зарегистрировать глобальную периодическую задачу (интервал `10` минут, `max_instances=1`, `coalesce=True`, `misfire_grace_time=120`), вызывающую `cleanup_stale_pending_auth_accounts(...)`.
   - Обернуть тело джобы в верхнеуровневый `try/except` с `logger.warning`, чтобы транзиентные сбои не вызывали спам traceback в `apscheduler.executors.default`.
2. **On-demand очистка при нехватке слотов (`web/auth.py` / `bot/handlers.py`):**
   - Найти место(а), где проверяется лимит свободных слотов (`MAX_ACCOUNTS` / `max_slots`) при первом входе нового пользователя.
   - Если свободных слотов не хватает - сначала однократно вызвать `cleanup_stale_pending_auth_accounts(...)`, после чего пересчитать занятые слоты и только при реальном отсутствии свободных мест отказывать в регистрации.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/config.py` - параметр `PENDING_AUTH_SLOT_TTL_SECONDS: int = 3600`.
- `core/db/accounts_repo.py` - функция `cleanup_stale_pending_auth_accounts(...)` и (при необходимости) переиспользуемый хелпер полного каскадного удаления аккаунта из БД.
- `core/scheduler.py` (или `web/app.py`) - регистрация глобальной периодической джобы очистки просроченных `pending_auth` слотов каждые 10 минут.
- `web/auth.py` (и `bot/handlers.py`, если там есть проверка лимита слотов) - on-demand вызов очистки перед отказом по лимиту слотов.
- `tests/test_admin_delete_account.py` и/или `tests/test_admin_panel.py` - регрессионные тесты на TTL-очистку и защиту авторизованных аккаунтов.
- `RELEASE_NOTES.md` - нейтральная пользовательская заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Алгоритм отбора и безопасного удаления
```text
Триггер 1: Глобальная джоба APScheduler (раз в 10 мин)
Триггер 2: On-demand при достижении лимита слотов новым пользователем
  │
  ▼
cleanup_stale_pending_auth_accounts(ttl_seconds=3600)
  ├── Выборка Account WHERE status == "pending_auth"
  ├── Фильтры безопасности (ОБЯЗАТЕЛЬНЫ ВСЕ):
  │     ├── role != "superadmin" И owner_tg_id != ADMIN_TG_ID
  │     ├── has_valid_session(SessionData) == False
  │     ├── не запущен в AccountRuntimeRegistry
  │     └── now - max(created_at, terms_accepted_at) >= ttl_seconds
  └── Каскадное удаление из PostgreSQL 18 + invalidate StateHub + INFO лог [SLOT_CLEANUP]
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Уточнен учет активных пользователей и добавлена автоматическая очистка незавершенных подключений.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_admin_delete_account.py` / `tests/test_admin_panel.py`):**
   - **Удаление просроченного `pending_auth` слота:** аккаунт `pending_auth` без сессии с `created_at = now - 65 мин` (включая кейс с принятым соглашением `terms_accepted_at = now - 61 мин`) полностью удаляется из `accounts`, `bot_configs` и зависимых таблиц без ошибок FK.
   - **Сохранение свежего `pending_auth` слота и учет `terms_accepted_at`:** аккаунт `pending_auth`, созданный 70 минут назад, но принявший оферту 10 минут назад (`terms_accepted_at = now - 10 мин`), **НЕ удаляется**.
   - **Жесткая защита авторизованных аккаунтов и админов:**
     - аккаунт с валидной `SessionData` (даже если его статус по ошибке `pending_auth` и возраст > 2 часов) **НЕ удаляется**;
     - аккаунт со статусом `active` / `paused` **НЕ удаляется**;
     - аккаунт с `role="superadmin"` или `owner_tg_id == ADMIN_TG_ID` **НЕ удаляется**.
   - **On-demand освобождение слота при регистрации:** при `max_slots` заполненных просроченным `pending_auth` аккаунтом вход нового пользователя автоматически очищает просроченный слот и успешно регистрирует нового пользователя.
   - **Повторный вход удаленного пользователя:** после удаления просроченного `pending_auth` аккаунта повторный вход того же `tg_id` корректно создает новый слот без конфликтов.
   - **Нейтральность `RELEASE_NOTES.md`:** прогон `test_release_notes_neutral_and_admin_zero_emoji`.
2. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -v tests/test_admin_delete_account.py tests/test_admin_panel.py tests/test_terms_and_dynamic_sync.py tests/test_phase3c_lifecycle_manager.py` -> `0 failed`, `0 errors`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Анализ удаления аккаунтов и проверки лимита слотов**:
  - Проверить текущую реализацию каскадного удаления аккаунта в `web/admin_routes.py` / `core/db/accounts_repo.py` и точки проверки свободных слотов в `web/auth.py` / `bot/handlers.py`.
- [ ] **Шаг 2. Реализация TTL-очистки и интеграция**:
  - Добавить `PENDING_AUTH_SLOT_TTL_SECONDS = 3600` в `core/config.py`.
  - Реализовать `cleanup_stale_pending_auth_accounts(...)` в `core/db/accounts_repo.py` со всеми защитами (админ, валидная сессия, `max(created_at, terms_accepted_at)`, рантайм, каскадное удаление в PostgreSQL 18).
  - Подключить периодическую джобу раз в 10 минут и on-demand вызов перед отказом по лимиту слотов.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `web/static/*`, `core/version.py` и `version.json`.
- [ ] **Шаг 3. Тесты и финальная верификация**:
  - Написать регрессионные тесты по всем кейсам из раздела `4`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете указать: 1) параметры и защитные фильтры автоочистки, 2) точки интеграции (фоновая джоба + on-demand при проверке слотов), 3) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_admin_delete_account.py tests/test_admin_panel.py tests/test_terms_and_dynamic_sync.py tests/test_phase3c_lifecycle_manager.py
python -m pytest -q tests/
git status --short
```