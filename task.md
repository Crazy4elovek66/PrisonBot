# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 3А - ПОЛЬЗОВАТЕЛИ, ОТКРЫТАЯ САМОРЕГИСТРАЦИЯ С ЛИМИТОМ СЛОТОВ И ЛИСТОМ ОЖИДАНИЯ, СТРОГАЯ АВТОРИЗАЦИЯ И ИЗОЛЯЦИЯ ПО `account_id`

Ты выступаешь в роли Senior Principal Backend & Security архитектора (Python / AsyncIO / FastAPI / SQLAlchemy / Aiogram / Pytest).

Это первый этап **Фазы 3** (подготовка проекта к многопользовательскому запуску с открытой саморегистрацией, контролем нагрузки через лимит активных слотов, сбором реального спроса через лист ожидания и заделом под будущую платную приоритезацию / перекупку слотов).

После завершения Фазы 2 (`core/db/`, `core/runtime_registry.py`, `web/routers/`, `workers/boss/`, `core/drops/`, `web/static/js/`) необходимо внедрить многопользовательскую модель аккаунтов, систему слотов и листа ожидания, строгую tenant-изоляцию всех API и SSE-потоков по `account_id`, а также публичный вход `/start` в Telegram-боте для новых игроков, сохранив **100% обратной совместимости** с текущим основным аккаунтом администратора (`account_id = 1`), админ-панелью `/admin` и всеми `459` автотестами.

**Жесткие ограничения и правила безопасности:**
- **Zero Regression для владельца (`account_id = 1`) и `/admin`:** текущая работа основного аккаунта, вход по `X-Admin-Token`, вход админа по `X-Telegram-Init-Data`, `HttpOnly` cookie в `/admin` и все `AdminOnlyFilter` команды бота (`/status`, `/pause`, `/resume`, `/logs`, `/run`, `cb_*`) должны работать **1-в-1** как раньше.
- **Строгая межпользовательская изоляция (Zero Cross-Tenant Leaks):** обычный пользователь (не `superadmin`) ни при каких обстоятельствах не может читать или менять данные, конфиги, уведомления или SSE-поток чужого `account_id` (любая попытка подставить чужой `account_id` -> жесткий `403 Forbidden`), и не имеет доступа к `/admin`.
- **Безопасная миграция SQLite без пересоздания таблиц:** расширение таблицы `accounts` выполнять строго идемпотентным `ALTER TABLE ADD COLUMN` в `core/db/migrations.py` (для новых пользователей без привязанного телефона использовать уникальный плейсхолдер `phone = f"tg:{tg_id}"`, чтобы не ломать существующее ограничение `NOT NULL UNIQUE` в SQLite и PostgreSQL).
- **НЕ изменять** файлы фронтенда (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json` вручную и изолированную админ-панель `/admin`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели и внутренних архитектурных деталей.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Расширение модели `Account` и миграция (`core/models.py`, `core/db/migrations.py`, `core/config.py`):**
   - Добавить настройки платформы в `core/config.py`:
     - `REGISTRATION_MODE: str = "open"` (`"open"` | `"closed"` | `"invite_only"`);
     - `MAX_ACTIVE_USER_SLOTS: int = 10` (лимит активных пользовательских слотов; аккаунты с `role = "superadmin"` не расходуют пользовательские слоты);
     - `WAITLIST_ENABLED: bool = True`.
   - Расширить таблицу `accounts` (`core/models.py` + идемпотентная миграция `_migrate_accounts` в `core/db/migrations.py`, вызываемая из `init_db()`):
     - `owner_tg_id` (`BigInteger`, nullable=True, index=True) - Telegram ID владельца аккаунта;
     - `owner_username` (`String(100)`, nullable=True) - `@username` в Telegram;
     - `role` (`String(20)`, default=`"user"`, nullable=False) - `"superadmin"` | `"user"`;
     - `status` (`String(20)`, default=`"active"`, nullable=False) - `"pending_auth"` | `"active"` | `"waitlisted"` | `"paused"` | `"suspended"`;
     - `tier` (`String(20)`, default=`"free"`, nullable=False) - `"free"` | `"paid"` | `"vip"` | `"admin"`;
     - `priority_score` (`Integer`, default=`0`, nullable=False) - числовой приоритет слота/очереди (`free = 0`, `paid = 100`, `vip = 500`, `admin = 1000` - готовый фундамент для будущей платной приоритезации и перекупки слотов);
     - `proxy_url` (`Text`, nullable=True) - персональный прокси (хранится зашифрованным через `core.crypto.encrypt_secret`);
     - `session_name` (`String(120)`, nullable=True) - персональный путь/имя Telethon-сессии;
     - `expires_at` (`DateTime`, nullable=True) - опциональный срок действия платного доступа;
     - `waitlist_joined_at` (`DateTime`, nullable=True) - время попадания в лист ожидания;
     - `waitlist_notified_at` (`DateTime`, nullable=True) - время отправки уведомления об освобождении слота.

2. **Репозиторий аккаунтов, слотов и листа ожидания (`core/db/accounts_repo.py`):**
   - Реализовать чистый сервисный слой управления пользователями и слотами (с реэкспортом через `core/db/__init__.py` и `core/database.py`):
     - `ensure_primary_admin_account(...)` - привязывает `account_id = 1` к `settings.ADMIN_TG_ID` (если задан), гарантируя `role="superadmin"`, `status="active"`, `tier="admin"`, `priority_score=1000`;
     - `get_account_by_id(...)`, `get_account_by_tg_id(...)`, `list_accounts(...)`;
     - `get_slot_capacity_stats(...)` - возвращает точную сводку емкости: `max_active_slots`, `active_user_slots` (аккаунты `role != "superadmin"` со статусом `"active"` или `"pending_auth"`), `occupied_free_slots`, `occupied_paid_slots`, `free_slots_left`, `waitlist_count`, `total_registered_users`, `registration_mode`;
     - `register_or_get_telegram_user(...)` - идемпотентная открытая саморегистрация под `asyncio.Lock` (защита от гонки за последний слот):
       - если `tg_id == settings.ADMIN_TG_ID` (> 0) -> возвращает `superadmin`-аккаунт;
       - если пользователь уже зарегистрирован -> обновляет `owner_username` / `nickname` и возвращает текущий статус + актуальную `waitlist_position` (если `status == "waitlisted"`);
       - если `registration_mode == "closed"` -> возвращает статус `"closed"` без создания записи;
       - если `active_user_slots < max_active_slots` -> создает `Account` со статусом `"pending_auth"` (слот зарезервирован за пользователем до подключения игровой сессии в Фазе 3В), `phone=f"tg:{tg_id}"`, `role="user"`, `tier="free"`, `priority_score=0` и автоматически создает `BotConfig`;
       - если все слоты заняты (`active_user_slots >= max_active_slots`) и `WAITLIST_ENABLED=True` -> создает `Account` со статусом `"waitlisted"`, `waitlist_joined_at=utcnow()` (фиксируя 100% органического спроса игроков в БД!) и возвращает его точную позицию в очереди `waitlist_position`;
     - `get_waitlist_position(account_id, ...)` - рассчитывает 1-based позицию в очереди `status == "waitlisted"` с сортировкой `priority_score DESC, waitlist_joined_at ASC, id ASC`;
     - `promote_next_from_waitlist(...)` - если есть свободный слот, выбирает следующего кандидата с максимальным `priority_score` (при равенстве - кто раньше встал), переводит в `"pending_auth"` и фиксирует `waitlist_notified_at`;
     - `upgrade_account_tier_and_priority(...)` - обновляет `tier`, `priority_score`, `expires_at` (задел под будущую оплату/перекупку слота);
     - `update_account_status(...)` - безопасная смена статуса аккаунта (`active`, `paused`, `suspended`, `waitlisted`).

3. **Многопользовательская аутентификация и строгая tenant-изоляция (`web/auth.py`, `web/deps.py`, `web/routes.py`, `web/routers/accounts.py`, `web/routers/system.py`):**
   - Добавить `parse_telegram_init_data(init_data, bot_token, *, max_age_sec=None, now_ts=None) -> Optional[Dict[str, Any]]` (проверяет HMAC-SHA256 и свежесть `auth_date`, возвращает `user`-словарь для любого Telegram-пользователя), сохранив `validate_telegram_init_data(...)` на 100% обратно совместимой.
   - Ввести `AuthPrincipal` (`actor_type`, `is_superadmin`, `tg_id`, `account_id`, `account_status`, `role`, `tier`) и резолвер `resolve_auth_principal(...)`.
   - Привязать одноразовые SSE-тикеты (`issue_live_ticket`, `consume_live_ticket`, `consume_live_ticket_info`) к `(account_id, is_superadmin)`:
     - `POST /api/v1/live/ticket` выдает тикет строго на `account_id` текущего пользователя;
     - `GET /api/v1/live/stream` проверяет, что запрошенный `account_id` совпадает с `ticket.account_id` (если не `is_superadmin`), иначе возвращает `403 Forbidden`.
   - Обеспечить сквозную tenant-изоляцию всех 100+ маршрутов на `api_router` через кастомный `TenantScopedAPIRoute` (`web/deps.py` + `web/routes.py`) без изменения сигнатур эндпоинтов и без поломки прямых вызовов в тестах:
     - для обычного пользователя (`not is_superadmin`) со статусом `"active"`, `"pending_auth"` или `"paused"`:
       - если в query передан `account_id != principal.account_id` -> мгновенный `403 Forbidden` (`Cross-tenant account access denied`);
       - если `account_id` не передан в query -> автоматически подставляется `account_id={principal.account_id}` в `scope["query_string"]` до вызова хендлера, поэтому пользователь всегда получает только свои данные;
     - для пользователя со статусом `"waitlisted"`, `"suspended"` или незарегистрированного при обращении к игровым маршрутам `/api/v1/*` -> `403 Forbidden` с понятным кодом причины (`account_waitlisted` / `account_suspended` / `account_not_registered`);
     - для `superadmin` (`X-Admin-Token`, `tg_superadmin`, админ-cookie) сохраняется полный доступ к любому `account_id` (по умолчанию `1`).
   - Добавить новый роутер `web/routers/accounts.py` (подключен на `public_router`, авторизует любого валидного пользователя Telegram через `X-Telegram-Init-Data` или суперадмина через `X-Admin-Token`):
     - `GET /api/v1/account/me` - возвращает текущий профиль доступа пользователя (`registered`, `account_id`, `tg_id`, `role`, `status`, `tier`, `priority_score`, `waitlist_position`, `is_superadmin`, `slots`);
     - `POST /api/v1/account/register` - открытая саморегистрация из Telegram Mini App (резервирует свободный слот либо ставит в лист ожидания `waitlisted` и возвращает полную карточку статуса + `slots`).

4. **Публичный вход `/start` и уведомление о занятых слотах в Telegram-боте (`bot/handlers.py`, `main.py`):**
   - Сохранить существующий админский `router` с `AdminOnlyFilter()` без ослаблений (админ по `/start` по-прежнему видит свою панель управления и все админ-команды).
   - Добавить отдельный `public_bot_router = Router()` (регистрируется в `Dispatcher` в `main.py` **после** админского `router`), обрабатывающий `/start` для всех остальных пользователей:
     - вызывает `register_or_get_telegram_user(...)`;
     - если регистрация закрыта -> вежливый ответ о временном закрытии набора;
     - если выделен слот (`pending_auth` / `active`) -> приветствие с подтверждением свободного слота и кнопкой «Открыть панель» (если задан `WEBAPP_PUBLIC_URL`);
     - если все слоты заняты (`waitlisted`) -> понятное сообщение: «Все стартовые слоты сейчас заняты (`active/max`). Вы добавлены в лист ожидания на позицию `#N` - бот автоматически напишет вам, как только освободится место или мы расширим сервер!»;
     - если аккаунт заблокирован (`suspended`) -> нейтральное сообщение об ограничении доступа.

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `core/db/accounts_repo.py` - репозиторий аккаунтов, слотов, листа ожидания, промоушена и приоритетов.
- `web/routers/accounts.py` - маршруты `GET /api/v1/account/me` и `POST /api/v1/account/register`.
- `tests/test_phase3a_multiuser_auth_and_slots.py` - полный набор тестов на миграцию `accounts`, открытую саморегистрацию, лимит слотов, лист ожидания с приоритетами, кросс-тенантную изоляцию API и SSE, а также публичный `/start` бота.

### Изменяемые файлы
- `core/config.py` - параметры `REGISTRATION_MODE`, `MAX_ACTIVE_USER_SLOTS`, `WAITLIST_ENABLED`.
- `core/models.py` - многопользовательские колонки на модели `Account`.
- `core/db/migrations.py` - идемпотентная миграция `_migrate_accounts(conn)` (вызывается в `core/db/engine.py:init_db()`).
- `core/db/engine.py` - вызов `_migrate_accounts` внутри `init_db()`.
- `core/db/__init__.py` и `core/database.py` - реэкспорт функций из `core/db/accounts_repo.py`.
- `web/auth.py` - `AuthPrincipal`, `parse_telegram_init_data()`, `resolve_auth_principal()`, расширение `verify_admin()`, привязка `account_id` в `issue_live_ticket()` / `consume_live_ticket_info()` / `verify_live_stream_auth()`.
- `web/deps.py` - `TenantScopedAPIRoute` для автоматического скоупинга и защиты `account_id` на всех маршрутах `api_router`.
- `web/routers/system.py` - привязка тикета к `principal.account_id` в `create_live_stream_ticket()` и проверка `account_id` в `stream_live_state()`.
- `web/routers/__init__.py` и `web/routes.py` - подключение `TenantScopedAPIRoute` на `api_router`, подключение `web/routers/accounts.py` в `public_router`, реэкспорт новых символов.
- `bot/handlers.py` - `public_bot_router` с открытым `/start` (саморегистрация / слот / лист ожидания) без ослабления `AdminOnlyFilter`.
- `main.py` - вызов `ensure_primary_admin_account()` при старте и подключение `public_bot_router` в `Dispatcher` строго после админского `router`.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Идемпотентная миграция `accounts` (`core/db/migrations.py`)
1. Добавить `_migrate_accounts(conn)`:
   - через `PRAGMA table_info(accounts)` (для SQLite) проверять отсутствующие колонки и добавлять их через `ALTER TABLE accounts ADD COLUMN ...`:
     - `owner_tg_id BIGINT`
     - `owner_username VARCHAR(100)`
     - `role VARCHAR(20) DEFAULT 'user' NOT NULL`
     - `status VARCHAR(20) DEFAULT 'active' NOT NULL`
     - `tier VARCHAR(20) DEFAULT 'free' NOT NULL`
     - `priority_score INTEGER DEFAULT 0 NOT NULL`
     - `proxy_url TEXT`
     - `session_name VARCHAR(120)`
     - `expires_at DATETIME`
     - `waitlist_joined_at DATETIME`
     - `waitlist_notified_at DATETIME`
   - создать индекс `CREATE INDEX IF NOT EXISTS ix_accounts_owner_tg_id ON accounts (owner_tg_id)` и `CREATE INDEX IF NOT EXISTS ix_accounts_status_priority ON accounts (status, priority_score, waitlist_joined_at)`.
2. Обратить внимание на совместимость со старыми записями: существующий `account_id = 1` после миграции автоматически получает `status = 'active'` и при вызове `ensure_primary_admin_account()` получает `role = 'superadmin'`, `tier = 'admin'`, `priority_score = 1000`, `owner_tg_id = settings.ADMIN_TG_ID` (если `ADMIN_TG_ID > 0`).

### 3.2. Атомарная саморегистрация, слоты и приоритет листа ожидания (`core/db/accounts_repo.py`)
1. Использовать модульный `asyncio.Lock` (`_registration_lock`) внутри `register_or_get_telegram_user()` для исключения гонки, когда два новых игрока одновременно нажимают `/start` на последнем свободном слоте.
2. Формула занятых слотов:
   - пользовательскими считаются аккаунты `Account.role != "superadmin"` и `Account.status.in_(("active", "pending_auth"))`;
   - `occupied_paid_slots` - среди них те, у кого `tier in ("paid", "vip")`;
   - `occupied_free_slots` - среди них `tier == "free"`;
   - `free_slots_left = max(0, effective_max_slots - active_user_slots)`.
3. Формула позиции в листе ожидания `get_waitlist_position(account_id)`:
   - выборка всех `Account` с `status == "waitlisted"`, отсортированных по `Account.priority_score.desc(), Account.waitlist_joined_at.asc(), Account.id.asc()`;
   - возврат 1-based индекса целевого `account_id` (или `None`, если аккаунт не в листе ожидания).
4. Формула промоушена `promote_next_from_waitlist()`:
   - проверяет `free_slots_left > 0`;
   - берет первого из отсортированной очереди (`priority_score DESC, waitlist_joined_at ASC, id ASC`), ставит `status = "pending_auth"`, `waitlist_notified_at = datetime.utcnow()`, коммитит и возвращает его (в Фазе 3В планировщик/бот сможет автоматически слать ему уведомление в Telegram!).

### 3.3. Аутентификация и `TenantScopedAPIRoute` (`web/auth.py`, `web/deps.py`, `web/routes.py`)
1. В `web/auth.py`:
   - `parse_telegram_init_data(init_data, bot_token, *, max_age_sec=None, now_ts=None) -> Optional[Dict[str, Any]]`:
     - выполняет шаги 1-5 алгоритма Telegram WebApp (HMAC-SHA256 + `auth_date` в пределах `max_age_sec`, не из будущего `> now + 60`);
     - парсит `params["user"]` (JSON) и возвращает `{"user": user_dict, "user_id": int(user_dict["id"]), "auth_date": auth_date, "params": params}` (или `None`, если подпись/дата/user невалидны).
   - `validate_telegram_init_data(init_data, bot_token, admin_id, *, max_age_sec=None, now_ts=None) -> bool`:
     - полностью сохраняет старое поведение (вызывает проверку подписи + `auth_date` и при `admin_id > 0` проверяет `user_id == admin_id`).
   - `resolve_auth_principal(...)`:
     - 1) `X-Admin-Token` -> при `is_admin_token_allowed()` и совпадении с `settings.WEB_ADMIN_TOKEN` возвращает `AuthPrincipal(actor_type="admin_token", is_superadmin=True, account_id=1, role="superadmin", account_status="active", tier="admin")`.
     - 2) `X-Telegram-Init-Data` -> валидирует через `parse_telegram_init_data`:
       - если `settings.ADMIN_TG_ID > 0 and user_id == settings.ADMIN_TG_ID` -> `AuthPrincipal(actor_type="tg_superadmin", is_superadmin=True, tg_id=user_id, account_id=1, role="superadmin", account_status="active", tier="admin")`;
       - иначе ищет `Account` по `owner_tg_id == user_id` в БД (`bot_context.db_engine` или `get_engine()`):
         - если найден -> возвращает `AuthPrincipal(actor_type="tg_user", is_superadmin=(acc.role == "superadmin"), tg_id=user_id, account_id=acc.id, role=acc.role, account_status=acc.status, tier=acc.tier)`;
         - если не найден -> возвращает `AuthPrincipal(actor_type="tg_unregistered", is_superadmin=False, tg_id=user_id, account_id=None, role="guest", account_status="unregistered", tier="free")` (для `/account/me` и `/account/register`), но `verify_admin()` для защищенных маршрутов `api_router` отклоняет его с `403 Forbidden`!
   - `verify_admin(request: Request = None, ...)`:
     - сохраняет все прежние коды ошибок (`401` без заголовков или при неверном токене, `403` при невалидном `initData` или запрещенном дефолтном токене);
     - пропускает `is_superadmin=True` и обычных пользователей с `account_id is not None` и `account_status in ("active", "pending_auth", "paused")`;
     - отклоняет `waitlisted` (`403`, `detail="Forbidden: account_waitlisted"`), `suspended` (`403`, `detail="Forbidden: account_suspended"`) и незарегистрированных (`403`, `detail="Forbidden: Invalid Telegram WebApp signature or unauthorized user"`);
     - записывает `request.state.principal = principal` (если `request is not None`).
2. В `web/deps.py`:
   - `class TenantScopedAPIRoute(APIRoute)`:
     - в `get_route_handler()` оборачивает `original = super().get_route_handler()`;
     - если в запросе есть `X-Telegram-Init-Data` и нет валидного `X-Admin-Token`:
       - заранее определяет `principal` (кэшируя в `request.state.principal`, чтобы `verify_admin` не делал повторный запрос в БД);
       - если `principal` валиден и `not principal.is_superadmin` и `principal.account_id is not None`:
         - проверяет `request.query_params.get("account_id")`:
           - если передан и не равен `principal.account_id` -> возвращает `JSONResponse(status_code=403, content={"detail": "Forbidden: Cross-tenant account access denied"})`;
           - если не передан -> дописывает `account_id={principal.account_id}` в `request.scope["query_string"]` и сбрасывает кэш `request._query_params`, чтобы FastAPI автоматически передал `account_id = principal.account_id` в любой из 100+ обработчиков `web/routers/*`!
3. В `web/auth.py` + `web/routers/system.py` (SSE-изоляция):
   - `_LIVE_TICKETS: Dict[str, Tuple[float, int, bool]] = {}` (хранит `(exp_mono, account_id, is_superadmin)`).
   - `issue_live_ticket(ttl_sec: float = 60.0, *, account_id: int = 1, is_superadmin: bool = True) -> str`.
   - `consume_live_ticket_info(ticket: Optional[str]) -> Optional[Dict[str, Any]]` возвращает `{"account_id": acc_id, "is_superadmin": is_admin}` и удаляет тикет.
   - `consume_live_ticket(ticket: Optional[str]) -> bool` вызывает `consume_live_ticket_info(ticket) is not None` (100% обратная совместимость с `tests/test_security_phase1a.py`!).
   - `POST /api/v1/live/ticket`: берет `principal = getattr(request.state, "principal", None)` и вызывает `issue_live_ticket(ttl_sec=60.0, account_id=effective_acc_id, is_superadmin=is_sup)`.
   - `GET /api/v1/live/stream`: `verify_live_stream_auth` сохраняет `request.state.sse_ticket_info` / `request.state.principal`, и если подключился не-суперадмин с `account_id != allowed_account_id` -> `403 Forbidden`, а если `account_id` не передан в query -> подписывает стрим строго на `allowed_account_id`.

### 3.4. Публичный `/start` в Telegram-боте (`bot/handlers.py`, `main.py`)
- Вынести логику формирования текста ответа для обычного пользователя в чистую тестируемую функцию `format_public_start_reply(account, *, slots, waitlist_position=None, registration_closed=False) -> Tuple[str, Optional[InlineKeyboardMarkup]]`.
- Создать `public_bot_router = Router()` с `@public_bot_router.message(Command("start"))`:
  - админские сообщения перехватываются раньше на `router` (где стоит `AdminOnlyFilter()`), поэтому `public_bot_router` обрабатывает только остальных пользователей;
  - в `main.py` подключать `dp.include_router(bot_router)` первым и `dp.include_router(public_bot_router)` вторым.

### 3.5. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Подготовлена многопользовательская система аккаунтов с лимитом активных слотов, листом ожидания и строгим разграничением доступа между пользователями.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase3a_multiuser_auth_and_slots.py` и прогнать всю тестовую базу:

1. **Идемпотентная миграция `accounts` и `ensure_primary_admin_account`:**
   - На старой схеме `accounts` (без новых колонок) вызов `init_db(engine)` добавляет все 11 новых колонок без потери существующей записи `account_id=1`, повторный `init_db(engine)` проходит идемпотентно.
   - `ensure_primary_admin_account` переводит `account_id=1` в `role="superadmin"`, `tier="admin"`, `priority_score=1000`.
2. **Открытая саморегистрация, лимит слотов и лист ожидания с приоритетами:**
   - При `MAX_ACTIVE_USER_SLOTS = 2` и существующем `superadmin` (`account_id=1`):
     - Игрок A (`tg_id=1001`) регистрируется -> получает слот (`status="pending_auth"`, `active_user_slots=1`, `free_slots_left=1`).
     - Игрок B (`tg_id=1002`) регистрируется -> получает последний слот (`status="pending_auth"`, `active_user_slots=2`, `free_slots_left=0`).
     - Игрок C (`tg_id=1003`) и Игрок D (`tg_id=1004`) регистрируются -> оба попадают в `status="waitlisted"` с позициями `1` и `2` (`waitlist_count=2`, `total_registered_users=4`).
     - Повторный вызов `register_or_get_telegram_user(1003)` идемпотентен (не создает дубль, возвращает ту же позицию `1`).
     - Повышение приоритета Игрока D (`upgrade_account_tier_and_priority(acc_d.id, tier="paid", priority_score=100)`) поднимает Игрока D на позицию `1` перед Игроком C (`2`).
     - После перевода Игрока B в `"suspended"` вызов `promote_next_from_waitlist()` продвигает именно Игрока D (как более приоритетного!) в `"pending_auth"` и фиксирует `waitlist_notified_at`.
   - При `REGISTRATION_MODE = "closed"` новый игрок получает отказ без создания записи.
3. **API-эндпоинты `/api/v1/account/me` и `/api/v1/account/register`:**
   - Валидный `X-Telegram-Init-Data` нового пользователя -> `GET /api/v1/account/me` возвращает `registered=False` и актуальную сводку `slots`.
   - `POST /api/v1/account/register` выдает слот (или ставит в `waitlisted` при заполнении) и возвращает `account_id`, `status`, `waitlist_position`, `slots`.
4. **Строгая межпользовательская изоляция (`TenantScopedAPIRoute`) и SSE-тикеты:**
   - Обычный пользователь (`account_id=2`, `status="active"`) с валидным `X-Telegram-Init-Data`:
     - `GET /api/v1/config` (без `?account_id`) автоматически получает данные строго аккаунта `2` (а НЕ `1`!);
     - `GET /api/v1/config?account_id=1` (попытка чужого аккаунта) -> `403 Forbidden`!
     - `GET /api/v1/notifications?account_id=1` -> `403 Forbidden`!
     - `POST /api/v1/live/ticket` выдает тикет, привязанный к `account_id=2`; попытка открыть `GET /api/v1/live/stream?ticket=...&account_id=1` -> `403 Forbidden`!
     - Попытка доступа к `/admin/api/overview` -> `403 Forbidden`!
   - Пользователь в `waitlisted` или `suspended` при запросе `GET /api/v1/config` -> `403 Forbidden` (но `GET /api/v1/account/me` возвращает `200 OK` с его позицией в очереди!).
   - Суперадмин (`X-Admin-Token` или `ADMIN_TG_ID`) по-прежнему имеет доступ и к `account_id=1`, и к `account_id=2`.
5. **Публичный `/start` Telegram-бота:**
   - Проверка `format_public_start_reply` и хендлера `public_bot_router` для всех 4 сценариев (выдан слот, лист ожидания `#N`, регистрация закрыта, заблокирован) + проверка, что `AdminOnlyFilter` по-прежнему блокирует не-админа на админском `router`.
6. **Полный регрессионный прогон:**
   - `node --check web/static/app.js && for f in web/static/js/*.js; do node --check "$f"; done && node --check web/static/sw.js && node --check web/static/admin/admin.js`
   - `python -m pytest -q tests/` -> `0 failed` (все 459+ тестов зеленые, включая `test_security_phase1a.py`, `test_admin_panel.py`, `test_bot_handlers.py`, `test_phase2a_db_and_registry.py`, `test_phase2b_routers.py`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Схема БД, миграция и репозиторий аккаунтов/слотов**:
  - Добавить `REGISTRATION_MODE`, `MAX_ACTIVE_USER_SLOTS`, `WAITLIST_ENABLED` в `core/config.py`.
  - Расширить `Account` в `core/models.py` и добавить `_migrate_accounts(conn)` в `core/db/migrations.py` + вызов в `core/db/engine.py:init_db()`.
  - Создать `core/db/accounts_repo.py` и реэкспортировать функции в `core/db/__init__.py` и `core/database.py`.
- [ ] **Шаг 2. Многопользовательская авторизация, `TenantScopedAPIRoute` и роутер `/api/v1/account/*`**:
  - Обновить `web/auth.py` (`AuthPrincipal`, `parse_telegram_init_data`, `resolve_auth_principal`, `verify_admin`, привязка `account_id` в `issue_live_ticket`/`consume_live_ticket_info`/`verify_live_stream_auth`).
  - Реализовать `TenantScopedAPIRoute` в `web/deps.py` и подключить его на `api_router` в `web/routes.py`.
  - Обновить `create_live_stream_ticket` и `stream_live_state` в `web/routers/system.py` для жесткой привязки SSE к `account_id`.
  - Создать `web/routers/accounts.py` (`GET /api/v1/account/me`, `POST /api/v1/account/register`) и подключить в `web/routers/__init__.py` и `web/routes.py`.
- [ ] **Шаг 3. Публичный `/start` в Telegram-боте и инициализация в `main.py`**:
  - Добавить `public_bot_router` и `format_public_start_reply` в `bot/handlers.py` (не трогая `AdminOnlyFilter` на админском `router`).
  - В `main.py` вызвать `ensure_primary_admin_account` при запуске и подключить `public_bot_router` после `bot_router`.
- [ ] **Шаг 4. Тестирование, `RELEASE_NOTES.md` и проверка чистоты**:
  - Написать `tests/test_phase3a_multiuser_auth_and_slots.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая фронтенд (`web/static/*`), `ASSET_VERSION`, `sw.js`, `version.json` и `/admin`.
  - Прогнать `node --check`, целевой набор и полный `python -m pytest -q tests/` (`0 failed`).
  - Удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести сводку новых колонок `accounts`, список методов `accounts_repo.py`, проверку изоляции `TenantScopedAPIRoute` / SSE, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase3a_multiuser_auth_and_slots.py tests/test_security_phase1a.py tests/test_admin_panel.py tests/test_bot_handlers.py tests/test_phase2a_db_and_registry.py tests/test_phase2b_routers.py
python -m pytest -q tests/
git status --short
```