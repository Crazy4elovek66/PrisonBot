# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ПОЛНОЕ УДАЛЕНИЕ ПОЛЬЗОВАТЕЛЯ В АДМИН-ПАНЕЛИ (`/admin`) С ОСТАНОВКОЙ РАНТАЙМА, КАСКАДНОЙ ОЧИСТКОЙ БД И УДАЛЕНИЕМ ФАЙЛОВ СЕССИИ

Ты выступаешь в роли Senior Principal Full-Stack & Security инженера (Python / AsyncIO / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Vanilla JavaScript / Pytest).

В изолированной админ-панели `/admin` на вкладке «Пользователи и слоты» сейчас доступны действия `Пауза`, `Старт`, `Рестарт` и `Блок`. Для удобного тестирования повторного онбординга и модерации необходимо добавить кнопку **«Удалить»** с полным безопасным удалением пользователя: остановкой всех его задач на лету, удалением персональной Telethon-сессии с диска, каскадной очисткой всех его записей во всех таблицах PostgreSQL, освобождением слота и фиксацией действия в `AdminAuditLog`.

**Жесткие ограничения и правила безопасности:**
- **Жесткая защита суперадмина:** КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО удалять `account_id == 1` или любой аккаунт с `role == "superadmin"` - на бэкенде возвращать `HTTP 400`, а в таблице `/admin` кнопку «Удалить» для таких аккаунтов не отображать.
- **Защита от Path Traversal при удалении сессий:** удалять с диска только файлы сессий, чей разрешенный путь (`Path.resolve()`) строго лежит внутри `<PROJECT_ROOT>/storage/sessions/` и начинается с `acc_{account_id}` (никогда не трогать админскую `storage/user_session` и любые файлы вне `storage/sessions/`).
- **Изоляция данных аккаунта `#1` и других пользователей:** удаление `account_id = X` не должно затронуть ни одной строки других аккаунтов в PostgreSQL.
- **НЕ изменять** основной клиентский фронтенд (`web/static/index.html`, `web/static/app.js`, `web/static/js/*`, `web/static/sw.js`), `ASSET_VERSION`, `version.json` и логику игровых воркеров.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные формулировки без упоминания админ-панели, названий БД и внутренней архитектуры.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Репозиторий полного удаления аккаунта (`core/db/accounts_repo.py`):**
   - Добавить функцию `async def delete_account_completely(account_id: int, engine: Optional[AsyncEngine] = None) -> Dict[str, Any]`:
     - проверяет наличие записи в `accounts`; если не найдена - возвращает `{"deleted": False, "reason": "not_found"}`;
     - проверяет защиту: если `acc.id == 1` или `acc.role == "superadmin"` - выбрасывает `ValueError("Cannot delete superadmin account")`;
     - сохраняет сводку для аудита (`id`, `owner_tg_id`, `tg_username`, `nickname`, `status`, `session_name`) до удаления;
     - в одной транзакции PostgreSQL удаляет все записи `WHERE account_id = :account_id`:
       - из raw-таблиц `daily_resource_snapshots` и `monthly_tasks_schedule`;
       - из всех дочерних ORM-таблиц в `reversed(Base.metadata.sorted_tables)`, у которых есть колонка `account_id` (исключая `accounts`, чтобы избежать `ForeignKeyViolationError`);
       - удаляет саму запись из `accounts` (`WHERE id = :account_id`);
     - возвращает `{"deleted": True, "account_id": account_id, "snapshot": {...}, "deleted_rows": <int>}`.
   - Экспортировать `delete_account_completely` в `core/db/__init__.py` и `core/database.py`.

2. **Безопасная очистка файлов персональной сессии и памяти:**
   - Создать хелпер `remove_account_session_files(account_id: int, session_name: Optional[str]) -> List[str]`:
     - определяет базовый каталог `<PROJECT_ROOT>/storage/sessions`;
     - проверяет кандидаты путей (на базе `acc_{account_id}` и переданного `session_name`, если он валидно разрешается строго внутри `storage/sessions/`): `<base>`, `<base>.session`, `<base>.session-journal`, `<base>.session-wal`, `<base>.session-shm`;
     - удаляет существующие файлы и возвращает список имен удаленных файлов (без раскрытия полных системных путей в API-ответе).
   - Очистить per-account кэши в памяти:
     - отменить незавершенный onboarding flow через `telegram_onboarding_manager.cancel_flow(account_id)`;
     - остановить рантайм через `lifecycle_manager.stop_account(account_id)` (если `lifecycle_manager` активен);
     - очистить `_last_known_resources_by_account.pop(account_id, None)` в `core/db/snapshots_repo.py`;
     - очистить кэш состояния в `state_hub` для `account_id` (если есть метод очистки или внутренний словарь по `account_id`).

3. **Админ-эндпоинт (`web/admin_routes.py`):**
   - Добавить `DELETE /api/v1/admin/accounts/{account_id}` под защитой `require_admin`:
     - проверяет существование аккаунта (`404 Not Found`, если отсутствует);
     - проверяет `account_id != 1` и `acc.role != "superadmin"` (иначе `400 Bad Request` с понятным сообщением `"Нельзя удалить аккаунт суперадмина"`);
     - последовательно выполняет: `cancel_flow` -> `stop_account` -> `delete_account_completely` -> очистка кэшей памяти -> `remove_account_session_files`;
     - записывает событие в `AdminAuditLog`: `action="account_delete"`, `target=f"account:{account_id}"`, детали с `owner_tg_id`, `nickname`, `status_before`, `deleted_rows` (без токенов и секретов);
     - возвращает `{"success": True, "deleted_account_id": account_id, "deleted_rows": ..., "session_files_removed": len(...), "slots": <обновленная сводка слотов>}`.

4. **Кнопка «Удалить» с подтверждением в `/admin` (`web/static/admin/admin.js`, `web/static/admin/admin.css`):**
   - В таблице пользователей на вкладке «Пользователи и слоты»:
     - для всех аккаунтов, кроме `id === 1` и `role === "superadmin"`, добавить кнопку **«Удалить»** (визуально отделена/опасный стиль);
     - при клике показывать окно подтверждения (`confirm(...)` или встроенную модалку админки) с текстом:
       `Полностью удалить пользователя #<id> (<имя / @username>)? Будут безвозвратно удалены профиль, статистика, настройки и сессия. Слот освободится.`;
     - после подтверждения выполнять `DELETE /api/v1/admin/accounts/${id}`, обновлять таблицу аккаунтов, счетчик слотов и выводить статусное сообщение об успешном удалении.

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `tests/test_admin_delete_account.py` - целевые тесты полного удаления аккаунта, защиты суперадмина, каскадной очистки всех таблиц, удаления файлов сессии и повторной регистрации.

### Изменяемые файлы
- `core/db/accounts_repo.py`, `core/db/__init__.py`, `core/database.py` - `delete_account_completely()`.
- `core/db/snapshots_repo.py` - хелпер очистки `_last_known_resources_by_account` для удаленного `account_id`.
- `web/admin_routes.py` - `DELETE /api/v1/admin/accounts/{account_id}` и хелпер `remove_account_session_files()`.
- `web/static/admin/admin.js` и `web/static/admin/admin.css` - кнопка «Удалить» с подтверждением и обработчиком.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Порядок каскадного удаления в PostgreSQL (`delete_account_completely`)
```python
# Внутри async with get_session(engine) as session:
# 1. Загрузить Account(id=account_id). Если нет -> not_found.
# 2. Если acc.id == 1 or acc.role == "superadmin" -> raise ValueError(...)
# 3. Удалить из raw-таблиц:
#    DELETE FROM daily_resource_snapshots WHERE account_id = :aid
#    DELETE FROM monthly_tasks_schedule WHERE account_id = :aid
# 4. Пройти по reversed(Base.metadata.sorted_tables):
#    если tbl.name != "accounts" и "account_id" in tbl.c:
#        res = await session.execute(tbl.delete().where(tbl.c.account_id == account_id))
#        deleted_rows += int(res.rowcount or 0)
# 5. Удалить из accounts:
#    await session.execute(Account.__table__.delete().where(Account.id == account_id))
# 6. await session.commit()
```

### 3.2. Безопасное удаление файлов сессии (`remove_account_session_files`)
1. Вычислить `sessions_dir = (PROJECT_ROOT / "storage" / "sessions").resolve()`.
2. Сформировать базовый путь `default_base = (sessions_dir / f"acc_{account_id}").resolve()`.
3. Если передан `session_name`, вычислить `candidate = Path(session_name)` (относительно `PROJECT_ROOT`, если не абсолютный) -> `resolved = candidate.resolve()`. Принимать `resolved` ТОЛЬКО если `resolved.is_relative_to(sessions_dir)` и `resolved.name.startswith(f"acc_{account_id}")`.
4. Для каждого валидного базового пути проверить суффиксы `("", ".session", ".session-journal", ".session-wal", ".session-shm")` и удалить найденные файлы (`unlink(missing_ok=True)`).

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Улучшено управление профилями и корректное освобождение слотов при полном отключении аккаунта.
```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_admin_delete_account.py` и прогнать полную регрессию на PostgreSQL 18.7:

1. **Авторизация и защита суперадмина:**
   - Запрос `DELETE /api/v1/admin/accounts/2` без админ-токена (или с токеном обычного пользователя) -> `403 Forbidden`.
   - Запрос `DELETE /api/v1/admin/accounts/1` -> `400 Bad Request`, аккаунт `#1` остается в БД.
   - Запрос `DELETE /api/v1/admin/accounts/99` для аккаунта с `role="superadmin"` -> `400 Bad Request`.
   - Запрос `DELETE /api/v1/admin/accounts/99999` -> `404 Not Found`.
2. **Полный E2E цикл удаления пользователя (`account_id = 2`):**
   - Создать аккаунты `#1` и `#2`; для обоих заполнить данные в `sessions`, `bot_configs`, `player_snapshots`, `notifications`, `action_logs`, `katala_guard_state`, `daily_resource_snapshots`, `monthly_tasks_schedule`.
   - Создать тестовый файл сессии `acc_2.session` во временной директории `sessions` (подменив `PROJECT_ROOT` через `monkeypatch`) и файл-приманку `user_session.session` вне `sessions/`.
   - Выполнить `DELETE /api/v1/admin/accounts/2` (с моком `lifecycle_manager.stop_account` и `telegram_onboarding_manager.cancel_flow`):
     - ответ `200 OK`, `success: True`, `deleted_account_id == 2`, `session_files_removed >= 1`;
     - `stop_account(2)` и `cancel_flow(2)` вызваны;
     - в PostgreSQL не осталось ни одной строки для `account_id = 2` ни в `accounts`, ни в дочерних/raw таблицах;
     - все строки аккаунта `#1` полностью сохранились;
     - файл `acc_2.session` удален, а `user_session.session` не тронут;
     - в `AdminAuditLog` появилась запись с `action == "account_delete"` и `target == "account:2"`;
     - повторная регистрация того же `owner_tg_id` через `register_or_get_user_account` успешно создает новый чистый аккаунт.
3. **Защита от Path Traversal в `remove_account_session_files`:**
   - Передача `session_name="../user_session"` или `"/etc/passwd"` НЕ удаляет файл и возвращает пустой список.
4. **Проверка JS и полная регрессия:**
   - `node --check web/static/admin/admin.js` и все остальные JS-файлы -> код `0`.
   - `python -m pytest -q tests/` на PostgreSQL 18.7 -> `0 failed`, висячих схем `t_*` и таблиц в `public` не осталось.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Каскадное удаление в БД и очистка сессий/кэшей**:
  - Реализовать `delete_account_completely()` в `core/db/accounts_repo.py` (с защитой `id == 1` / `superadmin` и очисткой raw + ORM таблиц) и экспортировать в `core/db/__init__.py` / `core/database.py`.
  - Добавить очистку `_last_known_resources_by_account` в `core/db/snapshots_repo.py` и безопасный хелпер `remove_account_session_files()`.
- [ ] **Шаг 2. Админ-эндпоинт и UI кнопка «Удалить» в `/admin`**:
  - Добавить `DELETE /api/v1/admin/accounts/{account_id}` в `web/admin_routes.py` с остановкой рантайма, отменой onboarding-flow и записью в `AdminAuditLog`.
  - Добавить кнопку «Удалить» с подтверждением (скрытую для `id === 1` / `superadmin`) в `web/static/admin/admin.js` и `web/static/admin/admin.css`, не трогая основной клиентский фронтенд и `version.json`.
- [ ] **Шаг 3. Тестирование, `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_admin_delete_account.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`).
  - Удалить `__pycache__` и `.pytest_cache`, убедиться в отсутствии висячих схем `t_*` и временных файлов в `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести сводку реализованного каскада удаления, проверки безопасности, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение** (без упоминания админ-панели, БД и внутренней архитектуры).

### Команды верификации

```bash
node --check web/static/admin/admin.js
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
python -m pytest -v tests/test_admin_delete_account.py tests/test_phase3d_onboarding_and_admin_accounts.py tests/test_admin_panel.py
python -m pytest -q tests/
git status --short
```