# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ `ReferenceError: escapeHtml` В ТАБЛИЦЕ `/admin` И ПОЛНОЕ ИСКЛЮЧЕНИЕ АДМИНА ИЗ АВТОЗАМЕНЫ МЫСЛЕЙ

Ты выступаешь в роли Senior Principal Full-Stack инженера (Python / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Vanilla JavaScript / Pytest).

Необходимо выполнить два точечных исправления для системы «Мыслей» (`StatusGuard`) и админ-панели `/admin`:
1. **Исправить ошибку рендера таблицы пользователей в `/admin` (`ReferenceError: escapeHtml is not defined`):** на вкладке «Мысль персонажа» в `web/static/admin/admin.js` внутри `renderStatusGuardUsersTable` вызывается несуществующая функция `escapeHtml`, из-за чего бейдж показывает `Авторизовано: 2`, а сама таблица падает до отрисовки и остается на заглушке `Нет авторизованных пользователей`.
2. **Полностью исключить аккаунт администратора из автоматической замены мыслей:** даже когда глобальный рубильник `StatusGuard` в `/admin` **включен**, воркер `StatusGuardWorker` не должен ни при каких обстоятельствах перезаписывать мысли администратора (роль `admin`/`superadmin` или `owner_tg_id == 437225657`).

**Жесткие ограничения и правила безопасности:**
- **Клиентский Mini App НЕ трогать** (если нет необходимости менять клиентский JS/CSS - `web/static/index.html`, `web/static/app.js`, `web/static/js/*.js`, `web/static/sw.js`, `core/version.py` и `version.json` не изменять).
- **Нулевая дополнительная нагрузка на игровое API:** никаких лишних HTTP-запросов к игре.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания админ-панели, БД и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Исправление `ReferenceError: escapeHtml is not defined` в `web/static/admin/admin.js`
- Проверить в `web/static/admin/admin.js`, какой хелпер экранирования HTML уже существует в файле (например, `esc`, `escHtml` и т.п.), либо определить надежную функцию `escapeHtml(value)` в верхней области видимости `admin.js`:
  ```javascript
  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }
  ```
- Проверить весь `web/static/admin/admin.js` на наличие других неопределенных функций в `renderStatusGuardUsersTable` и `renderStatusGuard`.
- Добавить автоматический smoke-тест (через `node`), проверяющий, что `renderStatusGuardUsersTable` без ошибок рендерит массив пользователей (включая `null`-поля и спецсимволы `<script>`) и не бросает `ReferenceError`.

### 1.2. Полное исключение администратора из автозамены мыслей (`core/config.py`, `workers/status_guard_worker.py`, `web/admin_routes.py`, `web/routers/system.py`)
- **Надежное определение администратора (`core/config.py`, `workers/status_guard_worker.py`):**
  - В `core/config.py` добавить константу защищенных Telegram ID администратора, например:
    ```python
    STATUS_GUARD_EXEMPT_TG_IDS: tuple[int, ...] = (437225657,)
    ```
  - В `is_account_admin(account)` проверять:
    - `account.role` в `{"admin", "superadmin"}`, ИЛИ
    - `account.owner_tg_id == settings.ADMIN_TG_ID` (если `ADMIN_TG_ID` задан), ИЛИ
    - `account.owner_tg_id in STATUS_GUARD_EXEMPT_TG_IDS` (`437225657`).
- **Поведение `StatusGuardWorker` для аккаунта администратора:**
  - Когда глобальный рубильник `StatusGuard` **включен**, для любого аккаунта, проходящего проверку `is_account_admin(account) == True`:
    - воркер **НИКОГДА не вызывает** `update_status_message` (0 записей в игру - мысли администратора никогда не перетираются и не заменяются);
    - при наличии свежего среза профиля в `StateHub` (без лишних HTTP-запросов) воркер может пассивно обновить `thoughts_last_seen_text` и `thoughts_last_checked_at` в БД, чтобы в таблице `/admin` отображалась актуальная мысль админа из игры, после чего возвращает `{"status": "skipped", "reason": "admin_exempt"}`.
- **Поведение WebApp API (`web/routers/system.py`) и `/admin` (`web/admin_routes.py`, `web/static/admin/admin.js`):**
  - В `GET /api/v1/state`, `GET /api/v1/config` и `PATCH /api/v1/thoughts`: для администратора по-прежнему доступны все `55` символов без добавления пользовательских подписей, при этом `PATCH /api/v1/thoughts` отправляет в игру чистый текст, который админ сам ввел (если админ захотел поменять мысль вручную через настройки).
  - В `GET /api/v1/admin/status-guard` и таблице `#sg-users-table` в `/admin`:
    - для аккаунта администратора передавать признак `is_admin: true` (и `exempt: true`);
    - в столбце статуса/целевой мысли таблицы отображать аккуратный бейдж **`Исключен (Админ)`** (не помечать как `Отличается`), а в столбце «Актуальная мысль в игре» показывать текущую мысль админа из игры (если известна).

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/static/admin/admin.js` (и при необходимости `web/static/admin/admin.css`) - определение/исправление `escapeHtml` и отображение бейджа `Исключен (Админ)` в `renderStatusGuardUsersTable`.
- `core/config.py` - константа `STATUS_GUARD_EXEMPT_TG_IDS = (437225657,)`.
- `workers/status_guard_worker.py` - проверка `STATUS_GUARD_EXEMPT_TG_IDS` в `is_account_admin` и жесткий пропуск `update_status_message` (`admin_exempt`) для админского аккаунта даже при включенном рубильнике.
- `web/admin_routes.py` - пометка `exempt: true` для админского аккаунта в `GET /api/v1/admin/status-guard`.
- `tests/test_status_guard_worker.py`, `tests/test_admin_panel.py` - тесты на исключение админа (`437225657` и `role="admin"`) при включенном рубильнике и проверка рендера `renderStatusGuardUsersTable` без `ReferenceError`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Уточнены правила исключений для фоновой синхронизации мыслей профиля и исправлено отображение сводной таблицы статусов.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Тесты исключения администратора (`tests/test_status_guard_worker.py`):**
   - При глобально включенном `StatusGuard` (`enabled=True`) для аккаунта с `owner_tg_id=437225657` (даже если `role="user"`) и для аккаунта с `role="admin"`:
     - `StatusGuardWorker` совершает **0 вызовов** `update_status_message` и возвращает `reason == "admin_exempt"`;
     - для обычного пользователя (`owner_tg_id != 437225657`, `role="user"`) при том же включенном рубильнике 3-уровневая замена/подпись работает штатно.
2. **Тесты таблицы `/admin` (`tests/test_admin_panel.py`):**
   - `GET /api/v1/admin/status-guard` возвращает `users` с `exempt == True` для админа и `exempt == False` для обычного пользователя.
   - Smoke-проверка `web/static/admin/admin.js` через `node`: вызов `renderStatusGuardUsersTable` с тестовыми данными (включая `null` и HTML-символы `<b>test</b>`) отрабатывает без `ReferenceError`, экранирует HTML и выводит статус `Исключен (Админ)`.
3. **Проверка синтаксиса JS и полный регрессионный прогон на PostgreSQL 18.7:**
   - `node --check web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Исправить `escapeHtml` в `web/static/admin/admin.js`**:
  - Проверить все вызовы `escapeHtml` в `web/static/admin/admin.js`, добавить функцию `escapeHtml` и добавить бейдж `Исключен (Админ)` для `exempt`-строк.
- [ ] **Шаг 2. Исключить аккаунт администратора (`437225657` + роль `admin`/`superadmin`) из автозамены**:
  - Добавить `STATUS_GUARD_EXEMPT_TG_IDS = (437225657,)` в `core/config.py`, обновить `is_account_admin` и `StatusGuardWorker` (`0` вызовов `update_status_message` при `is_account_admin`), обновить `web/admin_routes.py`.
- [ ] **Шаг 3. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Обновить `tests/test_status_guard_worker.py`, `tests/test_admin_panel.py` и `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json` и клиентский Mini App.
  - Прогнать `node --check web/static/admin/admin.js`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете подтвердить исправление `escapeHtml`, исключение `437225657` / `admin` из автозамены, привести результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/admin/admin.js
python -m pytest -v tests/test_status_guard_worker.py tests/test_admin_panel.py tests/test_web_hardening.py
python -m pytest -q tests/
git status --short
```