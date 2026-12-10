# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: БЕЛЫЙ СПИСОК ИСКЛЮЧЕНИЙ ОТ ПРОВЕРКИ ПОДПИСКИ НА КАНАЛ И ОКОНЧАТЕЛЬНОЕ УСТРАНЕНИЕ ДУБЛЕЙ ОПОВЕЩЕНИЯ [СОГЛАШЕНИЕ]

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, `677 passed`):**
- Перед глобальным включением обязательной подписки на `@obwak_channel` на всех пользователей требуется добавить **белый список исключений (иммунитет)** по `tg_user_id` в админ-панели, чтобы администратор мог вручную освободить конкретного важного пользователя от проверки подписки (с мгновенным снятием паузы, возвратом воркеров в работу и сбросом 72-часового таймера авто-удаления).
- На проде после предыдущего фикса все равно пришло **два** оповещения `[СОГЛАШЕНИЕ] Приняты условия использования` для одного и того же аккаунта с разницей в 2 секунды, причем с разным набором полей:
  - `23:33:26` - с полем `Ник: Иначе всё это зря` (`account_id: 50`, `TG ID: 420039157`, `Версия: v1`);
  - `23:33:28` - без поля `Ник` (`account_id: 50`, `TG ID: 420039157`, `Версия: v1`).
  Это однозначно указывает на наличие **второго места вызова** `notify_terms_accepted(...)` (другой роут, хендлер бота или фронтенд-вызов), который обошел `rowcount == 1` в `POST /api/v1/account/accept-offer`.

**Жесткие ограничения:**
- Не ломать существующую логику подписки на канал, тестового фильтра `test_tg_ids`, онбординга, админ-оповещений и все `677` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис измененных JS через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные пользовательские формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Белый список исключений от проверки подписки (`core/channel_subscription.py`, `web/admin_routes.py`, `web/static/admin/*`)
1. **Хранение в `platform_settings` (`core/channel_subscription.py`):**
   - Добавить персистентный ключ `channel_sub_exempt_tg_ids` (строка со списком целых положительных `tg_user_id` через запятую, по умолчанию `""`).
   - Использовать общую функцию парсинга и валидации списка ID (`parse_tg_id_list` / `parse_test_tg_ids`): пустая строка -> `[]`, дедупликация, при невалидных значениях -> `ValueError` (в админ-роутере -> `HTTP 400`).
2. **Приоритет иммунитета в `is_user_targeted(...)`:**
   - В `ChannelSubscriptionService.is_user_targeted(tg_user_id, account_id, settings_dict)`:
     1. Если `enabled == False` -> `False`.
     2. Если админ (`account_id == 1` или `tg_user_id == settings.ADMIN_TG_ID`) -> `False`.
     3. **Если `tg_user_id is not None and int(tg_user_id) in exempt_tg_ids` -> всегда `False`** (иммунитет имеет высший приоритет, обходит и глобальный режим, и `test_tg_ids`).
     4. Далее текущая проверка `test_tg_ids`.
3. **Мгновенное снятие паузы при добавлении в исключения:**
   - В `update_settings(enabled, channel_username, channel_url, test_tg_ids, exempt_tg_ids)`:
     - Сохранять `channel_sub_exempt_tg_ids` в `platform_settings`.
     - Если появились новые ID в `exempt_tg_ids` (или изменился список исключений при `enabled == True`), немедленно находить среди них аккаунты с `subscription_paused_at IS NOT NULL` и сразу вызывать `resume_account_after_subscription(acc.id, acc.tg_user_id, notify_user=False)` (сбрасывает `subscription_paused_at=None`, `subscription_notified_at=None`, ставит `status="active"`, запускает воркеры в `LifecycleManager` и шлет SSE `subscription_status` `paused=False` в `StateHub`, чтобы WebApp сразу разблокировался).
   - В `run_global_subscription_audit()` также соблюдать: если аккаунт стоит на подписочной паузе (`subscription_paused_at IS NOT NULL`), но `is_user_targeted(...) == False` (например, попал в `exempt_tg_ids`), автоматически снимать его с паузы без уведомления админу о подписке.
4. **API и UI админ-панели (`web/admin_routes.py`, `web/static/admin/index.html`, `web/static/admin/admin.js`):**
   - В `GET /api/v1/admin/channel-subscription` добавить:
     - `exempt_tg_ids`: `list[int]`
     - `exempt_tg_ids_raw`: `str`
   - В `POST /api/v1/admin/channel-subscription` принимать опциональное поле `exempt_tg_ids` (`str` или `list[int]`), валидировать (`HTTP 400` при ошибке) и сохранять.
   - В `web/static/admin/index.html` и `web/static/admin/admin.js` (строго **без эмодзи**):
     - В блоке «Обязательная подписка на канал» добавить поле ввода:
       - Подпись: `Исключения - TG ID без проверки (через запятую)`
       - Placeholder: `Например: 1335131776`
     - В строке статуса блока, если `exempt_tg_ids.length > 0`, выводить `| Исключений: N`.

### 1.2. Полный аудит и устранение дублирования `[СОГЛАШЕНИЕ] Приняты условия использования` (`core/admin_observer.py`, `web/routers/*`, `bot/*`, `web/static/js/*`)
1. **Поиск всех точек вызова:**
   - Проверить по всему репозиторию все вхождения `notify_terms_accepted`, `Приняты условия использования`, `accept-offer`, `terms/accept`, `terms_accepted` (включая бэкенд-роутеры, бот-хендлеры и фронтенд JS).
   - Найти точную причину, почему у `account_id: 50` пришло 2 сообщения с разницей в 2 секунды (первое с `Ник: ...`, второе без `Ник`). Явно описать найденную первопричину в финальном отчете.
2. **Устранение лишнего вызова и единый атомарный путь:**
   - Убрать дублирующий вызов (на фронтенде и/или во втором бэкенд-роуте), чтобы принятие оферты одной версии `terms_version` всегда проходило через единый атомарный `UPDATE accounts ... WHERE id = :id AND (terms_accepted_at IS NULL OR terms_version IS NULL OR terms_version != :ver)` с проверкой `rowcount == 1`.
   - Убедиться, что единственное отправляемое оповещение `[СОГЛАШЕНИЕ]` использует `format_admin_user_lines(...)` со всеми доступными полями аккаунта (`Имя`, `Username`, `TG ID`, `account_id`, и при наличии `Ник`, `Игровой профиль`).
3. **Защитная дедупликация в `core/admin_observer.py`:**
   - Внутри `notify_terms_accepted(...)` добавить дедупликацию по ключу `(account_id, terms_version)` (TTL не менее 600 секунд в памяти процесса, защищенную от гонки), чтобы даже при повторном вызове из любого другого модуля второе сообщение `[СОГЛАШЕНИЕ]` для той же пары `(account_id, terms_version)` гарантированно отбрасывалось.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/channel_subscription.py` - ключ `channel_sub_exempt_tg_ids`, приоритет иммунитета в `is_user_targeted`, мгновенное снятие паузы при добавлении в исключения.
- `web/admin_routes.py` - поддержка `exempt_tg_ids` / `exempt_tg_ids_raw` в `GET/POST /api/v1/admin/channel-subscription`.
- `web/static/admin/index.html`, `web/static/admin/admin.js` - поле «Исключения - TG ID без проверки» и счетчик исключений (строго без эмодзи).
- `core/admin_observer.py` - дедупликация в `notify_terms_accepted(...)` по `(account_id, terms_version)`.
- Найденные файлы с дублирующим вызовом принятия оферты (`web/routers/*`, `bot/*`, `web/static/js/*`).
- `tests/test_channel_subscription.py` и `tests/test_notifications_and_lifecycle_fixes.py` - регрессионные тесты на исключения и защиту от дублей `[СОГЛАШЕНИЕ]`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Приоритет проверки `is_user_targeted`
```text
is_user_targeted(tg_user_id, account_id):
  1. enabled == False                         -> False
  2. account_id == 1 или tg_user_id == ADMIN  -> False (неприкосновенность админа)
  3. tg_user_id in exempt_tg_ids              -> False (ручной иммунитет из админки)
  4. test_tg_ids пуст                         -> True  (глобальный режим)
  5. tg_user_id in test_tg_ids                -> True  (тестовый режим)
  6. иначе                                    -> False
```

### 3.2. Сценарий выдачи иммунитета пользователю на паузе
```text
Админ добавляет 1335131776 в поле «Исключения» -> POST /api/v1/admin/channel-subscription:
  ├── Сохраняет channel_sub_exempt_tg_ids в platform_settings
  ├── Находит аккаунт с tg_user_id=1335131776 и subscription_paused_at != None
  ├── Снимает паузу (subscription_paused_at=None, status="active") + start_account()
  ├── Шлет SSE subscription_status (paused=False) -> оверлей в WebApp исчезает
  └── Дальнейшие аудиты, онбординг и 72-часовое удаление обходят 1335131776 стороной
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Добавлена возможность задавать исключения для проверки подписки на канал в панели управления и окончательно устранено дублирование служебных уведомлений о принятии соглашения.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые тесты в `tests/test_channel_subscription.py`:**
   - **Иммунитет при глобальной проверке и в онбординге:** при `enabled=True`, `test_tg_ids=[]`, `exempt_tg_ids=[1335131776]` аудит не ставит на паузу и не удаляет неподписанного `1335131776` (включая проверку с `subscription_paused_at = now - 73h`), а онбординг и `/api/v1/state` отдают для него `required=False, paused=False`.
   - **Мгновенное снятие паузы при добавлении в исключения:** неподписанный `1335131776` сначала ставится на паузу аудитом (`subscription_paused_at is not None`); затем через `POST /api/v1/admin/channel-subscription` добавляется `exempt_tg_ids="1335131776"` -> аккаунт немедленно снимается с паузы (`subscription_paused_at is None`, `status == "active"`, воркеры запущены).
   - **Валидация `exempt_tg_ids`:** передача `"abc, -1"` в `POST /api/v1/admin/channel-subscription` возвращает `HTTP 400`.
2. **Новые тесты в `tests/test_notifications_and_lifecycle_fixes.py`:**
   - **Отсутствие дублей `[СОГЛАШЕНИЕ]`:** проверка всех найденных маршрутов принятия соглашения и прямого повторного вызова `notify_terms_accepted(...)` для одной пары `(account_id, terms_version)` -> уходит строго **1** сообщение.
3. **Проверка синтаксиса JS:**
   - `node --check web/static/admin/admin.js`
   - `node --check web/static/js/onboarding.js` (и других измененных JS-файлов).
4. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Белый список исключений (`core/channel_subscription.py`, `web/admin_routes.py`, `web/static/admin/*`)**:
  - Добавить `channel_sub_exempt_tg_ids` в `platform_settings`, приоритетную проверку в `is_user_targeted`, мгновенное снятие паузы в `update_settings` и поле «Исключения - TG ID без проверки» в UI админки (без эмодзи).
- [ ] **Шаг 2. Аудит и окончательный фикс дублей `[СОГЛАШЕНИЕ]`**:
  - Найти все места вызова `notify_terms_accepted` / принятия оферты по всему проекту, устранить дублирующий вызов и добавить дедупликацию по `(account_id, terms_version)` в `core/admin_observer.py`.
- [ ] **Шаг 3. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Дополнить `tests/test_channel_subscription.py` и `tests/test_notifications_and_lifecycle_fixes.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать точную первопричину второго сообщения `[СОГЛАШЕНИЕ]`, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/admin/admin.js
node --check web/static/js/onboarding.js
python -m pytest -v tests/test_channel_subscription.py tests/test_notifications_and_lifecycle_fixes.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```