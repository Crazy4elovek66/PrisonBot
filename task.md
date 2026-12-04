# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: РУЧНОЕ ПРИМЕНЕНИЕ МЫСЛИ АДМИНА ИЗ `/admin` И ЕДИНЫЙ АКТУАЛЬНЫЙ ИСТОЧНИК ДАННЫХ ДЛЯ «В ИГРЕ СЕЙЧАС» И ТАБЛИЦЫ ПОЛЬЗОВАТЕЛЕЙ

Ты выступаешь в роли Senior Principal Full-Stack инженера (Python / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Vanilla JavaScript / Pytest).

В системе **Общак Бот** (`ObwakBot`) админский аккаунт всего один (`#1 Кодер`, `TG: 437225657`, `role="admin"`). Необходимо доработать раздел «Мысль персонажа (StatusGuard)» в `/admin` и фоновый мониторинг так, чтобы:
1. **Администратор мог вручную менять свою мысль прямо из панели `/admin`** (кнопкой «Применить сейчас» для админского аккаунта), **не затрагивая и не нарушая трехуровневую логику** для всех остальных пользователей и **не включая фоновую автозамену** для самого админа (фоновый `StatusGuardWorker` по-прежнему никогда не перезаписывает мысль админа автоматически).
2. **Верхнее поле «В игре сейчас» и строка админа в нижней таблице «Актуальные мысли авторизованных пользователей» брали данные строго из одного источника** и всегда показывали актуальную мысль из игры и свежее время проверки (устранить рассинхрон, когда наверху `BBBB...`, а в таблице старая фраза с зависшим временем проверки).

**Жесткие ограничения и правила безопасности:**
- **Клиентский Mini App и `version.json` НЕ трогать:** файлы `web/static/index.html`, `web/static/app.js`, `web/static/js/*.js`, `web/static/sw.js`, `core/version.py` и `version.json` в этой задаче не изменяются.
- **Полная сохранность логики для обычных пользователей:** трехуровневая система мыслей (кастомный текст + подпись `@obwak_bot`, пустая мысль -> рекламная фраза, глобальный рубильник `status_guard_global`) для всех не-админских аккаунтов должна работать строго без изменений.
- **Нулевая фоновая перезапись админа:** автоматический цикл `StatusGuardWorker` по-прежнему совершает **0 вызовов** `update_status_message` для админского аккаунта (`admin_exempt`), но при этом актуализирует наблюдаемую мысль админа для таблицы `/admin`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания админ-панели, БД и внутренней архитектуры.
- Во всех файлах, комментариях, текстах UI, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Ручное применение мысли администратора из `/admin` (`web/admin_routes.py`, `web/static/admin/admin.js`)
- **Аудит и доработка `POST /api/v1/admin/status-guard/apply` (`apply_admin_status_guard`):**
  - Эндпоинт вызывается вручную самим администратором по нажатию кнопки **«Применить сейчас»** в `/admin`.
  - Разделить фоновую автозамену (`StatusGuardWorker`, где админ строго `admin_exempt`) и явное ручное применение из `/admin`:
    - при ручном вызове `POST /api/v1/admin/status-guard/apply` находить единственный админский аккаунт (по переданному `account_id` или по `is_account_admin` / `owner_tg_id=437225657` с fallback `account_id=1`);
    - брать целевой текст из тела запроса (если передан `text`) или из `BotConfig.status_guard_text` админского аккаунта, очищать от HTML-тегов и проверять длину (`<= 55` символов, без добавления пользовательских подписей);
    - отправлять текст в игру через `player_api.update_status_message(target_text)` **строго для админского аккаунта**, не трогая конфиги и мысли обычных пользователей;
    - после успешного ответа игры синхронно обновлять в `BotConfig` админского аккаунта единый набор полей наблюдения и применения:
      - `thoughts_last_seen_text = applied_text`
      - `status_guard_last_observed = applied_text`
      - `thoughts_last_checked_at = now_utc`
      - `thoughts_last_applied_at = now_utc`
      - `status_guard_last_applied_at = now_utc`
    - обновить срез в `StateHub` (если он есть в памяти), чтобы и профиль, и `/admin` сразу видели новый текст.
- **Сохранение настроек (`POST / PATCH /api/v1/admin/status-guard`):**
  - При сохранении поля «Целевой текст мысли» обновлять `status_guard_text` **только** у админского аккаунта; глобальные параметры (`enabled`, `interval_min`) синхронно применять для всех аккаунтов и перепланировщика, не затрагивая `thoughts_custom_text` обычных пользователей.

### 1.2. Единый источник данных для «В игре сейчас» и таблицы пользователей (`web/admin_routes.py`, `workers/status_guard_worker.py`, `web/static/admin/admin.js`)
- **Единый источник чтения (`GET /api/v1/admin/status-guard`):**
  - Ввести единую вспомогательную функцию извлечения актуальной наблюдаемой мысли для аккаунта (например, `_resolve_observed_status(cfg)`), которая берет `thoughts_last_seen_text` (с fallback на `status_guard_last_observed`, если основное поле еще пустое).
  - Поле верхнего блока **`last_observed`** («В игре сейчас») и поле **`in_game_text` / `last_seen_text`** в строке админа внутри массива `users` обязаны формироваться из **одного и того же значения** и одного и того же времени проверки (`thoughts_last_checked_at`).
- **Синхронизация при кнопке «Считать из игры» (`POST /api/v1/admin/status-guard/read` или аналогичный эндпоинт):**
  - При чтении статуса админа из игры синхронно записывать считанный текст сразу в оба поля (`thoughts_last_seen_text` и `status_guard_last_observed`) и обновлять `thoughts_last_checked_at = now_utc`.
- **Актуальное пассивное чтение для админа в `workers/status_guard_worker.py`:**
  - В ветке `if is_account_admin(account):` воркер по-прежнему **НИКОГДА не вызывает** `update_status_message` (0 записей в игру).
  - Но для того чтобы строка админа в таблице `/admin` и поле «В игре сейчас» всегда показывали реальное состояние в игре и свежее время проверки:
    1. сначала проверять свежий срез в `StateHub` (если там есть актуальный `statusMessage` - брать его без HTTP-запросов к игре);
    2. если в `StateHub` поля `statusMessage` нет, выполнять один безопасный read-only вызов `player_api.get_status_message()` (только чтение, строго без `update_status_message`) и сохранять результат в `thoughts_last_seen_text`, `status_guard_last_observed` и `thoughts_last_checked_at = now_utc`;
    3. возвращать `{"status": "skipped", "reason": "admin_exempt", "observed": observed_text}`.
- **Синхронное обновление UI в `web/static/admin/admin.js`:**
  - После нажатия «Применить сейчас» (с передачей текущего значения из поля «Целевой текст мысли», если админ его отредактировал) или «Считать из игры» немедленно вызывать `loadStatusGuardSummary()`, чтобы и верхний блок «В игре сейчас», и время «Последнее восстановление», и строка админа в таблице обновлялись синхронно за одно действие.
  - В таблице пользователей для админа отображать актуальный бейдж (например, `Автозамена откл. (Админ)` или `Исключен (Админ)`), актуальную мысль из игры и свежее время проверки.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/admin_routes.py` - разрешение ручного применения мысли админа в `POST /api/v1/admin/status-guard/apply`, синхронное обновление `thoughts_last_seen_text` + `status_guard_last_observed` + `thoughts_last_checked_at` при применении и чтении, единый источник истины для `last_observed` и `users` в `GET /api/v1/admin/status-guard`.
- `workers/status_guard_worker.py` - пассивное обновление `thoughts_last_seen_text`, `status_guard_last_observed` и `thoughts_last_checked_at` для админа (из `StateHub` или read-only `get_status_message()`) при строгом запрете `update_status_message`.
- `web/static/admin/admin.js` - синхронное обновление верхнего блока и таблицы после «Применить сейчас» и «Считать из игры», передача актуального текста при нажатии «Применить сейчас».
- `tests/test_status_guard_worker.py`, `tests/test_admin_panel.py` - тесты на ручное применение мысли админа из `/admin`, изоляцию обычных пользователей, пассивное обновление наблюдаемого статуса админа в воркере и равенство «В игре сейчас» и строки таблицы.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Разделение фонового воркера и ручного применения админа
```text
[StatusGuardWorker (фон)]
  ├── Обычный пользователь -> 3-уровневая логика (если global_enabled == True)
  └── Админ (#1, 437225657) -> 0 записей в игру (admin_exempt), но обновляет
                               thoughts_last_seen_text + status_guard_last_observed + thoughts_last_checked_at

[Панель /admin -> Кнопка «Применить сейчас»]
  └── Явное ручное действие -> update_status_message(text) ТОЛЬКО для админа (#1)
                               -> обновляет thoughts_last_seen_text + status_guard_last_observed + timestamps
                               -> обычные пользователи не затрагиваются

[GET /api/v1/admin/status-guard]
  ├── Верхнее поле «В игре сейчас» (last_observed) ──┐
  └── Строка админа в таблице users (in_game_text) ──┴── один и тот же источник (thoughts_last_seen_text)
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Улучшена синхронизация отображения актуальной мысли профиля и ручного обновления статуса.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Тесты в `tests/test_status_guard_worker.py` и `tests/test_admin_panel.py`:**
   - **Фоновый `StatusGuardWorker` для админа:** при включенном глобальном рубильнике воркер делает **0 вызовов** `update_status_message` для админа (`owner_tg_id=437225657` / `role="admin"`), но при этом обновляет в БД `thoughts_last_seen_text`, `status_guard_last_observed` и `thoughts_last_checked_at` актуальной строкой из `StateHub` или `get_status_message()`.
   - **Ручное применение из `/admin` (`POST /api/v1/admin/status-guard/apply`):**
     - вызывает `update_status_message` ровно 1 раз строго для админского аккаунта с целевым текстом (без подписей обычных пользователей);
     - синхронно обновляет `thoughts_last_seen_text`, `status_guard_last_observed` и `thoughts_last_checked_at`;
     - не изменяет `thoughts_custom_text` и статус обычных пользователей;
     - последующий `GET /api/v1/admin/status-guard` возвращает идентичный текст в верхнем поле `last_observed` («В игре сейчас») и в строке админа массива `users`.
   - **Кнопка «Считать из игры»:** обновляет одновременно `last_observed` и `thoughts_last_seen_text` / `thoughts_last_checked_at` админа.
2. **Проверка JS и полный регрессионный прогон на PostgreSQL 18.7:**
   - `node --check web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Единый источник данных и ручное применение для админа в `web/admin_routes.py`**:
  - Разрешить явное ручное применение мысли для админского аккаунта в `POST /api/v1/admin/status-guard/apply` (строго для админа, не затрагивая обычных пользователей).
  - Синхронизировать поля `thoughts_last_seen_text`, `status_guard_last_observed` и `thoughts_last_checked_at` при применении, чтении «Считать из игры» и выдаче `GET /api/v1/admin/status-guard` (верхнее поле и строка админа в таблице всегда равны).
- [ ] **Шаг 2. Актуальное пассивное чтение для админа в `workers/status_guard_worker.py`**:
  - В ветке `admin_exempt` сохранить строгий запрет на `update_status_message` (`0` записей), но обновлять `thoughts_last_seen_text`, `status_guard_last_observed` и `thoughts_last_checked_at` из `StateHub` или read-only `get_status_message()`.
- [ ] **Шаг 3. Обновление `web/static/admin/admin.js`, тесты и финальная верификация**:
  - Убедиться, что кнопки «Применить сейчас» и «Считать из игры» в `web/static/admin/admin.js` сразу обновляют и верхний блок, и таблицу пользователей.
  - Обновить `tests/test_status_guard_worker.py`, `tests/test_admin_panel.py` и `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая клиентский Mini App и `version.json`.
  - Прогнать `node --check web/static/admin/admin.js`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете подтвердить: 1) ручное применение мысли админа из `/admin` без влияния на обычных пользователей, 2) единый источник истины для «В игре сейчас» и таблицы пользователей, 3) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/admin/admin.js
python -m pytest -v tests/test_status_guard_worker.py tests/test_admin_panel.py tests/test_web_hardening.py
python -m pytest -q tests/
git status --short
```