# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: АУДИТ И ИСПРАВЛЕНИЕ ПОЛНОГО УДАЛЕНИЯ ПОЛЬЗОВАТЕЛЯ (СБРОС СЕССИЙ, КЭШЕЙ И ОБЯЗАТЕЛЬНАЯ ПОВТОРНАЯ АВТОРИЗАЦИЯ)

Ты выступаешь в роли Senior Principal Full-Stack & Security инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Telegram Mini Apps SDK / Pytest).

**Контекст проблемы (`ObwakBot`, PostgreSQL 18.7, `653 passed`):**
- При нажатии кнопки «Удалить» в админ-панели на втором (не-админском) пользователе и последующем открытии WebApp с этого аккаунта бот все равно прогружается и отображает обычный рабочий интерфейс вместо окна авторизации/онбординга.
- Требуется провести полный сквозной аудит цепочки удаления пользователя (`Backend -> DB -> In-Memory Runtime/StateHub/SSE -> Auth/Cookie/initData -> Frontend`) и исправить логику так, чтобы:
  1. Удаление пользователя полностью и бесследно стирало его аккаунт, сессии, рантайм и кэши (не затрагивая общую базу `tracked_candidates` и других пользователей).
  2. После удаления профиль пользователя ни при каких условиях не мог открыться в основном интерфейсе бота (никакого фоллбэка на аккаунт `#1`, никаких старых cookie/токенов/кэшей).
  3. При повторном открытии WebApp удаленный пользователь чисто и без ошибок попадал строго на экран оферты / авторизации (с возможностью заново пройти вход по номеру, QR или `initData`).

**Жесткие ограничения:**
- **Защита админа и других пользователей:** удаление аккаунта `id=1` (админа) должно оставаться запрещенным; удаление любого пользователя не должно влиять на работу остальных аккаунтов и общую таблицу `tracked_candidates`.
- **Нулевые регрессии:** не ломать существующую авторизацию админа, QR-вход, мобильный вход по номеру и ручной `initData`.
- **Чистота ресурсов:** при удалении аккаунта все его APScheduler-задачи, HTTP-клиенты, Telethon-клиенты онбординга, SSE-подписки и срезы в `StateHub` должны гарантированно освобождаться.
- При изменении JS проверить синтаксис через `node --check` и актуальность `ASSET_VERSION` / `sw.js`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать строго нейтральные пользовательские формулировки без технических терминов (`test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Сквозной аудит и исправление удаления аккаунта (`web/admin_routes.py`, `core/db/accounts_repo.py`, `core/lifecycle_manager.py`, `core/state_hub.py`, `core/onboarding.py`)
1. Проверить, что именно происходит при `DELETE /admin/accounts/{account_id}`:
   - Останавливаются и удаляются все задачи планировщика и воркеры аккаунта через `LifecycleManager`.
   - Закрывается `http_client` и удаляется запись из `RuntimeRegistry`.
   - Закрываются/отменяются все активные потоки онбординга (`TelegramOnboardingManager.cancel_phone_auth` / QR-сессии / временный буфер `received_contact`).
   - Полностью очищаются данные аккаунта из `StateHub` (`clear_account(account_id)`) и разрываются активные SSE-подписки этого аккаунта (с отправкой события разлогина/перезагрузки, если клиент онлайн).
   - Удаляются файлы сессий на диске (если для аккаунта создавались локальные файлы в `storage/`), чтобы новый аккаунт с тем же `tg_user_id` не мог случайно подхватить старую сессию.
   - В PostgreSQL 18 каскадно удаляются сам `Account` и все связанные с ним персональные таблицы (`BotConfig`, `AccountSession`, `Notification`, `ActionLog`, `PlayerSnapshot`, `BossFriendDamageLog`, `IncomingFriendRequest`, `FriendOutreachHistory` и др.).

### 1.2. Строгий гейт авторизации и защита от старых сессий/фоллбэков (`web/auth.py`, `web/deps.py`, `web/routers/accounts.py`, `web/routers/system.py`)
1. Найти точную причину, почему удаленный пользователь видел обычный интерфейс бота (проверить все возможные точки):
   - **Старые cookie / JWT / session-токены:** если запрос приходит со старой cookie, указывающей на удаленный `account_id`, бэкенд обязан немедленно отвергать ее (`401 Unauthorized` + `delete_cookie`) и **никогда** не подставлять вместо нее дефолтный `account_id=1`!
   - **Повторный вход через Telegram `initData`:** если пользователь с тем же `tg_user_id` открывает WebApp заново, проверка в `web/auth.py` / `web/routers/accounts.py` должна видеть, что аккаунта нет (или создавать чистую запись строго в `status="pending_auth"`, `offer_accepted_version=None`, без игровой и TG-сессий) и возвращать явный признак необходимости онбординга (`requires_onboarding=True`, `status="pending_auth"`).
   - **Защита рабочих API-эндпоинтов:** `GET /api/v1/state`, `GET /api/v1/profile` и другие рабочие эндпоинты для удаленного или `pending_auth` аккаунта не должны отдавать данные чужого аккаунта или кэшированный игровой профиль.

### 1.3. Фронтенд-гейт и очистка локального кэша (`web/static/app.js`, `web/static/js/onboarding.js`, `web/static/js/live_sse.js`)
1. Проверить логику инициализации в `web/static/app.js` и `web/static/js/onboarding.js`:
   - Если бэкенд вернул `401` / `account_deleted` / `pending_auth` / `requires_onboarding=True`:
     - Очистить локально закэшированное состояние аккаунта (`localStorage` / `sessionStorage` ключи профиля/конфига/сессии).
     - Остановить `EventSource` (SSE), чтобы не было бесконечных реконнектов с ошибками.
     - Скрыть основной интерфейс бота (HUD, вкладки, дашборд) и показать **строго экран оферты / авторизации** без ошибок и артефактов старого профиля.
   - Если пользователь был удален админом прямо в момент, когда у него был открыт WebApp, при получении события отключения/401 интерфейс должен корректно переключиться на экран авторизации.

---

## 2. КОНФИГУРАЦИЯ

### Проверяемые и изменяемые файлы
- `web/admin_routes.py` - эндпоинт удаления аккаунта.
- `core/db/accounts_repo.py` - каскадное удаление аккаунта и связанных записей в БД.
- `core/lifecycle_manager.py`, `core/runtime_registry.py`, `core/state_hub.py`, `core/onboarding.py` - полная очистка рантайма, `StateHub`, SSE и временных сессий.
- `web/auth.py`, `web/deps.py`, `web/routers/accounts.py`, `web/routers/system.py` - запрет фоллбэка на `#1`, инвалидация старых cookie, строгий гейт `pending_auth` при повторном открытии WebApp.
- `web/static/app.js`, `web/static/js/onboarding.js`, `web/static/js/live_sse.js` - очистка клиентского кэша, закрытие SSE и показ только экрана авторизации при удаленном/неавторизованном аккаунте.
- `tests/test_admin_delete_account.py` - расширение регрессионных тестов на полный цикл `delete -> re-open WebApp -> forced onboarding`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Полный цикл удаления и повторного входа
```text
Админ нажимает «Удалить» на пользователе #N (N != 1)
  ├── LifecycleManager.stop_account(N) -> стоп всех джоб APScheduler + закрытие http_client
  ├── TelegramOnboardingManager -> cancel + disconnect временных клиентов + очистка контакта
  ├── StateHub -> закрытие SSE-подписок аккаунта N + удаление всех срезов кэша
  ├── Удаление файлов сессии аккаунта N (если есть на диске)
  └── PostgreSQL 18 -> полное каскадное удаление Account #N и всех его персональных таблиц

Пользователь #N снова открывает WebApp:
  ├── Старая cookie с account_id=N -> 401 + очистка cookie (0 фоллбэка на #1!)
  ├── Новый initData с тем же tg_user_id -> чистый статус pending_auth (оферта не принята, сессий нет)
  └── Frontend -> очищает локальный кэш, скрывает основной UI, показывает только окно оферты/авторизации
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлено полное удаление профиля пользователя: после удаления все активные сессии сбрасываются, а при повторном открытии приложения требуется заново пройти вход без отображения старых данных.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Расширение регрессионных тестов (`tests/test_admin_delete_account.py`):**
   - **Полная очистка при удалении:** после `DELETE /admin/accounts/{id}` запись отсутствует в БД, рантайм и `StateHub` очищены, активные потоки онбординга закрыты.
   - **Старая сессия/cookie не работает:** запрос к `/api/v1/state` и `/api/v1/account/me` со старой cookie удаленного пользователя возвращает `401` (и **никогда** не возвращает данные аккаунта `#1`).
   - **Повторное открытие WebApp с тем же `tg_user_id`:** при входе по валидному `initData` после удаления пользователь получает статус `pending_auth` (без старых TG/Game-сессий и без принятой оферты) и обязан заново пройти авторизацию.
   - **Изоляция:** другие активные аккаунты и таблица `tracked_candidates` остаются нетронутыми.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/app.js`
   - `node --check web/static/js/onboarding.js`
   - `node --check web/static/js/live_sse.js`
   - `node --check web/static/sw.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика первопричины**:
  - Проследить весь путь от `DELETE /admin/accounts/{id}` до повторного открытия WebApp удаленным пользователем (`web/auth.py`, `web/deps.py`, `web/routers/accounts.py`, `web/static/app.js`, `web/static/js/onboarding.js`) и зафиксировать точную причину, почему открывался обычный интерфейс.
- [ ] **Шаг 2. Исправление бэкенда удаления и авторизации**:
  - Гарантировать полную очистку БД, рантайма, `StateHub`, SSE и сессий при удалении аккаунта.
  - Исключить любой фоллбэк на аккаунт `#1`, инвалидировать старые cookie и строго возвращать `pending_auth` / `requires_onboarding` при повторном входе.
- [ ] **Шаг 3. Исправление фронтенда**:
  - При получении `401` / `pending_auth` / `requires_onboarding` очищать локальный кэш, останавливать SSE, скрывать основной UI и показывать строго экран авторизации без ошибок.
- [ ] **Шаг 4. Релиз-ноты, тесты и финальный отчет**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Дополнить `tests/test_admin_delete_account.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете явно описать найденную первопричину, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/js/onboarding.js
node --check web/static/js/live_sse.js
node --check web/static/sw.js
python -m pytest -v tests/test_admin_delete_account.py tests/test_phone_onboarding.py tests/test_phase3a_multiuser_auth_and_slots.py tests/test_phase3d_onboarding_and_admin_accounts.py tests/test_phase3e_isolation_and_auth_fixes.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```