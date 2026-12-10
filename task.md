# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ДИАГНОСТИКА И ИСПРАВЛЕНИЕ ПРОВЕРКИ ПОДПИСКИ НА КАНАЛ (ТОКЕН ПУБЛИЧНОГО БОТА, СТАТУС AIOGRAM, ТАЙМЕР АУДИТА И ВИДИМОСТЬ ОШИБОК В АДМИНКЕ)

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / Aiogram 3 / SQLAlchemy 2.0 Async / PostgreSQL 18 / APScheduler / Vanilla JS / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, `669 passed`):**
- Боевой тест на проде с тестовым фильтром (`@obwak_channel`, `test_tg_ids = [8712229364]`, аккаунт `#30`, статус `active`) выявил критический баг:
  1. Аккаунт `8712229364` **НЕ подписан** на `@obwak_channel`, но при нажатии кнопки **«Проверить сейчас»** в админке появляется зеленый тост: `Проверка завершена: проверено 1, пауза 0, возобновлено 0, удалено 0`, а аккаунт остается `active` и никаких сообщений в Telegram не приходит.
  2. После ожидания 10 минут автоматический фоновый аудит также не поставил аккаунт на паузу.
- **Наиболее вероятные причины (проверить все 4 в коде!):**
  1. **Неверный бот/токен:** в проекте есть два бота - публичный `@obwak_bot` (`PUBLIC_BOT_TOKEN`, именно он добавлен в админы `@obwak_channel` и общается с пользователями) и админ-бот для алертов (`TELEGRAM_BOT_TOKEN`). Если `ChannelSubscriptionService` использует админ-бота вместо публичного, то `getChatMember` падает с ошибкой прав (`member list is inaccessible` / `Forbidden`), срабатывает `fail-open` (`status == "error"`), а счетчик `errors` скрыт от админа!
  2. **Баг парсинга Enum в Python 3.11+ / Aiogram 3:** `str(ChatMemberStatus.LEFT)` в Python 3.11 возвращает `"chatmemberstatus.left"`, а не `"left"`. Если сравнение идет со строкой `"left"` без `.value`, статус `"unsubscribed"` никогда не распознается.
  3. **Скрытый `errors` в UI админки:** тост «Проверить сейчас» не показывает количество ошибок `errors` и текст `last_error`, из-за чего сбой `getChatMember` выглядит как успешная проверка (`проверено 1, пауза 0`).
  4. **Таймер APScheduler:** необходимо проверить регистрацию и фактический запуск задачи `global_channel_subscription_audit` в `LifecycleManager` (интервал 10 минут, `misfire_grace_time`, `next_run_time`).

**Жесткие ограничения:**
- Сохранить строгий `fail-open` при реальных сетевых сбоях Telegram API и неприкосновенность админа (`id == 1` / `ADMIN_TG_ID`).
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис измененных JS через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные пользовательские формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Аудит и исправление `ChannelSubscriptionService` (`core/channel_subscription.py`)
1. **Использование строго публичного бота (`@obwak_bot`):**
   - Проверить, откуда `ChannelSubscriptionService` берет экземпляр бота и токен для `getChatMember` и `sendMessage` пользователям.
   - Использовать **строго публичный бот** (токен `settings.PUBLIC_BOT_TOKEN` / активный инстанс публичного бота из `bot/`), а **НЕ** админ-бот `TELEGRAM_BOT_TOKEN`.
   - Если `PUBLIC_BOT_TOKEN` не задан, логировать явную ошибку `"PUBLIC_BOT_TOKEN не настроен"` в `last_error`.
2. **Корректный парсинг статуса `getChatMember` (Aiogram 3 + raw HTTP JSON):**
   - Извлекать статус участника безопасно для `Enum` и `str`:
     ```python
     raw_status = getattr(member, "status", None) if not isinstance(member, dict) else member.get("status")
     status_str = str(getattr(raw_status, "value", raw_status) or "").strip().lower()
     ```
   - Обрабатывать все статусы Bot API:
     - Подписан (`"subscribed"`): `status_str in {"member", "administrator", "creator"}` или (`status_str == "restricted"` и `is_member is True`).
     - Не подписан (`"unsubscribed"`): `status_str in {"left", "kicked"}` или (`status_str == "restricted"` и `is_member is False`).
     - Любой неизвестный статус или ошибка API -> `"error"` с записью точного текста причины в `self._last_error` (включая `error_code` и `description` от Telegram API) и `logger.warning(...)`.
   - Проверить также случай, когда Telegram возвращает `400 Bad Request: user not found` / `PARTICIPANT_ID_INVALID` (пользователь никогда не был в канале и не виден в списке) vs `400 Bad Request: member list is inaccessible` (бот не админ канала - это строго `"error"`).
3. **Обход кэша при аудите и сохранение диагностики:**
   - В `run_global_subscription_audit(force=True)` всегда передавать `force=True` в `check_member_status`, чтобы ручная и плановая проверки всегда получали свежий статус от Telegram API.
   - Сохранять `self._last_error: Optional[str]` (сбрасывать в `None`, если цикл прошел с `errors == 0`), `self._last_error_at`, а в возвращаемый словарь аудита обязательно включать:
     `{ "checked": int, "paused": int, "resumed": int, "deleted": int, "errors": int, "last_error": Optional[str], "bot_source": str }`.

### 1.2. Аудит и надежный запуск 10-минутного таймера (`core/lifecycle_manager.py`, `core/channel_subscription.py`)
1. Проверить регистрацию задачи `global_channel_subscription_audit` в `LifecycleManager`:
   - Убедиться, что задача гарантированно добавляется в активный `AsyncIOScheduler` при старте приложения (проверить, не падает ли регистрация тихо и не сбрасывается ли планировщик после нее).
   - Задать явные параметры: `IntervalTrigger(minutes=10)`, `id="global_channel_subscription_audit"`, `replace_existing=True`, `max_instances=1`, `coalesce=True`, `misfire_grace_time=300`.
   - При каждом запуске задачи обновлять `last_audit_at` и логировать в `logger.info(...)` итог цикла (`checked`, `paused`, `resumed`, `deleted`, `errors`).
2. Добавить в `GET /api/v1/admin/channel-subscription` поля диагностики:
   - `next_audit_at`: `Optional[str]` (из `scheduler.get_job("global_channel_subscription_audit").next_run_time`, чтобы в админке было видно, что таймер реально живой и тикает!).
   - `last_error`: `Optional[str]` (если последний запрос к Telegram API упал с ошибкой).
   - `last_audit_errors`: `int`.

### 1.3. Прозрачный статус и ошибки в админ-панели (`web/admin_routes.py`, `web/static/admin/admin.js`, `web/static/admin/index.html`)
1. В `web/static/admin/admin.js` (строго **без эмодзи**):
   - В тосте после нажатия **«Проверить сейчас»** всегда выводить:
     `Проверка завершена: проверено X, пауза Y, возобновлено Z, удалено W, ошибок E`
     Если `errors > 0`, показывать тост как предупреждение/ошибку с добавлением текста `last_error` (чтобы сбой Telegram API никогда не маскировался под зеленый успех).
   - В строке статуса блока «Обязательная подписка на канал» отображать:
     - `Следующая проверка: ...` (если таймер активен) или `Таймер: не запущен`.
     - При наличии `last_error` выводить отдельной красной/оранжевой строкой: `Последняя ошибка проверки: <текст>`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/channel_subscription.py` - исправление выбора публичного бота (`PUBLIC_BOT_TOKEN`), парсинг `Enum.value`, `force=True` в аудите, сохранение `last_error` и `last_audit_errors`.
- `core/lifecycle_manager.py` - проверка и надежная регистрация `global_channel_subscription_audit` + метод получения `next_run_time` задачи.
- `web/admin_routes.py` - отдача `next_audit_at`, `last_error`, `last_audit_errors` в `/api/v1/admin/channel-subscription` и `/check-now`.
- `web/static/admin/admin.js`, `web/static/admin/index.html` - отображение `ошибок` в тосте, `Следующая проверка` и `Последняя ошибка проверки` (без эмодзи).
- `tests/test_channel_subscription.py` - новые регрессионные тесты на парсинг Aiogram `Enum`, выбор `PUBLIC_BOT_TOKEN`, диагностику `last_error` и регистрацию таймера.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
getChatMember(chat_id="@obwak_channel", user_id=tg_user_id) через PUBLIC_BOT_TOKEN (@obwak_bot):
  ├── raw_status = getattr(member.status, "value", member.status).lower()
  ├── {"member", "administrator", "creator"} -> "subscribed"
  ├── {"left", "kicked"} (или restricted + is_member=False) -> "unsubscribed" -> пауза + TG-уведомление + SSE
  └── Ошибка API / сети -> "error" (fail-open) + last_error = "<код и описание>" -> видно в админке!
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена автоматическая проверка подписки на официальный канал и добавлено отображение статуса и ошибок проверки в панели управления.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые тесты в `tests/test_channel_subscription.py`:**
   - **Парсинг Enum (`ChatMemberStatus.LEFT` / `ChatMemberStatus.MEMBER`):** проверка, что реальный `Enum` из `aiogram.enums.ChatMemberStatus` (где `str(enum)` в Python 3.11 дает `"ChatMemberStatus.LEFT"`) корректно распознается как `"unsubscribed"` / `"subscribed"`, и аккаунт реально ставится на паузу.
   - **Выбор публичного бота:** проверка, что `ChannelSubscriptionService` использует именно `PUBLIC_BOT_TOKEN` (публичный бот), а не админ-токен `TELEGRAM_BOT_TOKEN`.
   - **Диагностика `last_error` и `errors`:** при ошибке `getChatMember` (например, `Bad Request: member list is inaccessible`) аудит возвращает `errors == 1`, `paused == 0` и заполняет `last_error`, который отдается в `GET /api/v1/admin/channel-subscription`.
   - **Регистрация таймера:** проверка, что `global_channel_subscription_audit` регистрируется в планировщике с интервалом 10 минут и возвращает `next_audit_at`.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/admin/admin.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика первопричины (`core/channel_subscription.py`, `core/lifecycle_manager.py`)**:
  - Проверить в коде, какой бот/токен использовался в `ChannelSubscriptionService`, как парсился `member.status` и как регистрировался 10-минутный таймер. В отчете явно назвать найденную первопричину бага.
- [ ] **Шаг 2. Исправление проверки и таймера (`core/channel_subscription.py`, `core/lifecycle_manager.py`)**:
  - Перевести проверку и отправку уведомлений строго на публичный бот (`PUBLIC_BOT_TOKEN`), исправить парсинг `Enum.value`, добавить `force=True` в аудит, сохранение `last_error` и надежный 10-минутный таймер с `next_audit_at`.
- [ ] **Шаг 3. Диагностика в админке (`web/admin_routes.py`, `web/static/admin/admin.js`, `web/static/admin/index.html`)**:
  - Выводить `ошибок: E` в тосте, `Следующая проверка` и `Последняя ошибка проверки` в блоке подписки (строго без эмодзи).
- [ ] **Шаг 4. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Дополнить `tests/test_channel_subscription.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать точную найденную первопричину, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/admin/admin.js
python -m pytest -v tests/test_channel_subscription.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```