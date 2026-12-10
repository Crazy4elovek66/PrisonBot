# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ТЕСТОВЫЙ ФИЛЬТР ПО TELEGRAM ID ДЛЯ ОБЯЗАТЕЛЬНОЙ ПОДПИСКИ НА КАНАЛ

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, `667 passed`):**
- В системе уже реализована обязательная проверка подписки на `@obwak_channel` (`core/channel_subscription.py`, `web/routers/accounts.py`, `web/routers/system.py`, `web/admin_routes.py`, `web/static/admin/*`).
- Перед массовым включением проверки на всех текущих пользователей (~13 аккаунтов) требуется добавить **тестовый фильтр по Telegram ID** в настройки обязательной подписки:
  - Если поле фильтра **заполнено** (один или несколько `tg_user_id` через запятую) - проверка подписки, шаг онбординга `subscribe_channel`, фоновый аудит, пауза, уведомления и 72-часовое авто-удаление действуют **строго только на указанные Telegram ID**, а остальные пользователи работают без ограничений.
  - Если поле фильтра **пустое** - правило действует на **всех пользователей** платформы (кроме админа `id == 1` / `ADMIN_TG_ID`).

**Жесткие ограничения:**
- Не ломать уже реализованный функционал подписки, онбординга, паузы, авто-удаления и существующие `667` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис измененных JS через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Персистентная настройка фильтра и единая проверка таргетинга (`core/channel_subscription.py`)
1. В `platform_settings` добавить ключ `channel_sub_test_tg_ids` (строка со списком целых `tg_user_id` через запятую, по умолчанию `""` - пустая строка означает «все пользователи»).
2. Реализовать парсинг и валидацию списка ID (`parse_test_tg_ids(raw: str) -> list[int]`):
   - Допускает пустую строку (возвращает `[]`).
   - Разбивает по запятым, пробелам или переводам строк, убирает дубликаты с сохранением порядка.
   - При наличии некорректных нечисловых значений или отрицательных/нулевых ID выбрасывает `ValueError` (роутер админки возвращает `HTTP 400`).
3. Добавить единый метод `is_user_targeted(tg_user_id: Optional[int], account_id: Optional[int] = None, settings_dict: Optional[dict] = None) -> bool`:
   - Если `enabled == False` -> `False`.
   - Если пользователь является админом (`account_id == 1` или `tg_user_id == settings.ADMIN_TG_ID`) -> всегда `False`.
   - Если `test_tg_ids` пустой -> `True` (таргетинг на всех пользователей).
   - Если `test_tg_ids` не пустой -> `True` **только** если `tg_user_id is not None and int(tg_user_id) in test_tg_ids`.
4. Применить `is_user_targeted(...)` во всех точках:
   - `run_global_subscription_audit()`:
     - Проверяет, ставит на паузу и удаляет по истечении 72 часов **только** аккаунты, для которых `is_user_targeted(acc.tg_user_id, acc.id)` вернул `True`.
     - Если аккаунт стоит на подписочной паузе (`subscription_paused_at IS NOT NULL`), но **больше не попадает** в `test_tg_ids` (например, админ сузил тестовый список) -> автоматически снимает с него паузу (`resume_account_after_subscription(..., notify_user=False)`).
   - `update_settings(enabled, channel_username, channel_url, test_tg_ids)`:
     - Сохраняет `channel_sub_test_tg_ids` в `platform_settings` (переживает перезапуски и деплои).
     - Если тумблер включен (`enabled == True`) и изменился `test_tg_ids` (например, добавили тестовый ID или очистили поле для раскатки на всех) -> запускает фоновый цикл `run_global_subscription_audit()`, чтобы изменения применились сразу без ожидания 10 минут.

### 1.2. Гейты онбординга и WebApp (`web/routers/accounts.py`, `web/routers/system.py`)
1. В `GET /api/v1/account/me`, `GET /api/v1/onboarding/status`, `POST /api/v1/onboarding/phone/start`, `POST /api/v1/account/connect/tg/qr/start`, `POST /api/v1/account/connect/game/initdata`:
   - Использовать `channel_subscription_service.is_user_targeted(tg_user_id, account_id)` вместо сырой проверки `enabled`.
   - Если пользователь не попадает в `test_tg_ids`, для него `channel_sub_required` отдается как `False`, шаг `subscribe_channel` пропускается, а подключение игровой сессии не блокируется `403`.
2. В `GET /api/v1/state` (`web/routers/system.py`):
   - В блоке `subscription_gate` отдавать `required: False, paused: False`, если `is_user_targeted(...) == False`.

### 1.3. Поле фильтра в админ-панели (`web/admin_routes.py`, `web/static/admin/index.html`, `web/static/admin/admin.js`)
1. В `GET /api/v1/admin/channel-subscription` добавить поля:
   - `test_tg_ids`: `list[int]`
   - `test_tg_ids_raw`: `str` (строка вида `"123456789, 987654321"` или `""`)
   - `scope_mode`: `"test_only"` (если список не пуст) | `"all_users"` (если список пуст)
2. В `POST /api/v1/admin/channel-subscription` принимать опциональное поле `test_tg_ids` (`str` или `list[int]`), валидировать и сохранять в `platform_settings`.
3. В `web/static/admin/index.html` и `web/static/admin/admin.js` (строго **без эмодзи**):
   - Внутри блока «Обязательная подписка на канал» добавить поле ввода:
     - Подпись: `Тестовые TG ID (через запятую; пусто - для всех пользователей)`
     - Placeholder: `Например: 123456789`
   - Рядом со статусом выводить понятную метку режима: `Охват: только тестовые TG ID (N)` или `Охват: все пользователи`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/channel_subscription.py` - хранение `channel_sub_test_tg_ids`, `parse_test_tg_ids`, `is_user_targeted`, учет фильтра в аудите и `update_settings`.
- `web/routers/accounts.py` - проверка через `is_user_targeted` в онбординге и роутах подключения.
- `web/routers/system.py` - проверка через `is_user_targeted` в `subscription_gate`.
- `web/admin_routes.py` - чтение, валидация и сохранение `test_tg_ids` в `/api/v1/admin/channel-subscription`.
- `web/static/admin/index.html`, `web/static/admin/admin.js` - поле ввода тестовых TG ID и индикатор охвата (без эмодзи).
- `tests/test_channel_subscription.py` - дополнить регрессионными тестами фильтра по TG ID.
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
channel_sub_required == True:
  ├── test_tg_ids = [222222] (тестовый режим):
  │     ├── Пользователь 222222 -> проходит шаг подписки, попадает в аудит, паузится при отписке
  │     └── Остальные 13 пользователей -> is_user_targeted == False (работают штатно без изменений)
  └── test_tg_ids = [] (поле очищено в админке -> «Сохранить»):
        └── Запускается аудит -> правило начинает действовать на всех пользователей (кроме id == 1)
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые тесты в `tests/test_channel_subscription.py`:**
   - **Изоляция тестового TG ID при аудите:** при `enabled=True` и `test_tg_ids=[222222]` аудит ставит на паузу только аккаунт с `tg_user_id=222222`, а неподписанный аккаунт с `tg_user_id=333333` остается активным (`subscription_paused_at is None`).
   - **Изоляция в онбординге и `/api/v1/state`:** для `tg_user_id=333333` шаг `subscribe_channel` не требуется и `phone/start` не блокируется `403`, а для `tg_user_id=222222` шаг `subscribe_channel` обязателен и `phone/start` возвращает `403 subscription_required`.
   - **Переход в глобальный режим:** после очистки `test_tg_ids=""` через `POST /api/v1/admin/channel-subscription` последующий аудит проверяет и ставит на паузу также аккаунт `333333`.
   - **Валидация некорректного ввода:** передача `test_tg_ids="abc, -5"` в `POST /api/v1/admin/channel-subscription` возвращает `HTTP 400`.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/admin/admin.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Бэкенд-фильтр (`core/channel_subscription.py`, `web/routers/accounts.py`, `web/routers/system.py`)**:
  - Добавить `channel_sub_test_tg_ids` в `platform_settings`, `parse_test_tg_ids` и `is_user_targeted`.
  - Подключить `is_user_targeted` в аудите, онбординге, роутах подключения и `/api/v1/state`.
- [ ] **Шаг 2. Админ-панель (`web/admin_routes.py`, `web/static/admin/index.html`, `web/static/admin/admin.js`)**:
  - Добавить поддержку `test_tg_ids` в `GET/POST /api/v1/admin/channel-subscription` и поле ввода с индикатором охвата в UI админки (строго без эмодзи).
- [ ] **Шаг 3. Тесты и финальная верификация**:
  - Добавить тесты в `tests/test_channel_subscription.py`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/admin/admin.js
python -m pytest -v tests/test_channel_subscription.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```