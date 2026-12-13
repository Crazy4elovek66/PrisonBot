# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ПРИВЯЗКА АВТО-КОМБО К БЕТА-ФЛАГУ `auto_combo` И ФИЛЬТРАЦИЯ СПИСКА БОССОВ С МЕХАНИКОЙ КОМБО

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `766 passed`, релиз в бета-среду `<!-- bump: beta -->`):**
- Ядро и интерфейс «Авто-комбо» реализованы, но при проверке на бете выявлены два критичных упущения:
  1. **Отсутствует флаг функции `auto_combo` в `core/feature_flags.py`:** в админке в блоке «Бета-среда и флаги функций» виден только `beta_sandbox_badge`, а подвкладка «Авто-комбо», API `/api/v1/combo/auto-settings` и логика в `BossWorker` оказались доступны сразу всем пользователям, а не только бета-тестерам.
  2. **Лишние боссы в списке «Авто-комбо»:** `GET /api/v1/combo/auto-settings` отдает весь общий каталог боссов подряд, включая боссов, у которых в игре вообще нет механики комбо.

**Жесткие ограничения:**
- **Бета-изоляция по умолчанию:** флаг `auto_combo` должен иметь режим по умолчанию `beta` (доступен только бета-тестерам из списка в админке, пока администратор не переключит его в `Всем`). Для остальных пользователей «Авто-комбо» должно быть полностью скрыто в UI, закрыто в API и отключено в `BossWorker`.
- **Никаких правок `web/static/app.js` в сторону увеличения** (`app.js` сейчас ровно `1199` строк при жестком бюджете `< 1200`) - всю фронтенд-логику проверки флага `auto_combo` размещать в `web/static/js/combo.js` и `web/static/js/boss_menu_presets.js`.
- **В админ-панели строго 0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`) - название и описание флага `auto_combo` в `core/feature_flags.py` писать без эмодзи.
- **Никакого хрупкого хардкода списка боссов**, если в `storage/bosses_catalog.json`, `client/api/combo.py` или существующих комбо-справочниках есть объективный признак поддержки комбо (награды комбо, режимы комбо, флаг в каталоге) - определить источник истины по коду и использовать его.
- Проверить синтаксис всех измененных JS-файлов через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: beta -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки (без технического жаргона, без слов с подстрокой «лог» и без длинного тире).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Регистрация флага `auto_combo` и полная изоляция бета-доступа (`core/feature_flags.py`, `web/routers/combo.py`, `web/routers/bosses.py`, `workers/boss_worker.py`, `workers/boss/summon.py`, `workers/boss/melee.py`, `web/static/js/combo.js`, `web/static/js/boss_menu_presets.js`)
1. **Реестр флагов (`core/feature_flags.py`):**
   - Зарегистрировать новый флаг `auto_combo` по образцу `beta_sandbox_badge`:
     - ключ: `auto_combo`;
     - режим по умолчанию: `beta` (только для бета-тестеров);
     - название и описание на русском языке, строго **0 эмодзи** (например: `Авто-комбо`, описание: `Открывает подвкладку и автоматическое пробитие комбо в боях с боссами для участников раннего тестирования.`).
   - Убедиться, что флаг автоматически появляется в админке во вкладке «Бета-среда и флаги функций» с кнопками `Выкл / Бета / Всем / Сбросить` и корректно пробрасывается на фронтенд в том же объекте флагов, где уже передается `beta_sandbox_badge`.
2. **Защита API (`web/routers/combo.py`, `web/routers/bosses.py`):**
   - В `GET /api/v1/combo/auto-settings` и `POST /api/v1/combo/auto-settings` проверять доступность флага `auto_combo` для текущего аккаунта: если флаг недоступен - возвращать `403 Forbidden` с понятным сообщением (`Функция Авто-комбо доступна только в бета-режиме`).
   - В `GET /api/v1/bosses/catalog` (`web/routers/bosses.py`): если флаг `auto_combo` недоступен для текущего аккаунта - не возвращать (или возвращать `None`) `auto_combo_badge`.
3. **Защита воркеров (`workers/boss/summon.py`, `workers/boss_worker.py`, `workers/boss/melee.py`):**
   - Перед расчетом брони лимитов (`compute_boss_reserved_wins`), перед авто-призывом комбо (`_try_summon_auto_combo_boss`), перед возобновлением серии комбо (`_run_or_resume_auto_combo`) и перед блокировкой авто-рукопашки проверять, включен ли флаг `auto_combo` для данного `account_id`.
   - Если флаг для аккаунта выключен - Авто-комбо полностью игнорируется (даже если в БД остались старые настройки), лимиты не бронируются, обычная автоатака, пресеты и авто-рукопашка работают в обычном режиме.
4. **Скрытие на фронтенде (`web/static/js/combo.js`, `web/static/js/boss_menu_presets.js`):**
   - Проверить, откуда фронтенд читает активные feature flags (например, `state.feature_flags` / `window.__featureFlags` - посмотреть, как проверяется `beta_sandbox_badge`).
   - Если `auto_combo` не включен для текущего пользователя:
     - полностью скрывать кнопку подвкладки `Авто-комбо` (и принудительно держать активной подвкладку `Комбинации`);
     - не делать фоновых запросов на `GET /api/v1/combo/auto-settings` (чтобы не было лишних `403` в консоли);
     - не отображать `auto-combo-reserve-badge` в «Меню боссов».
   - Если администратор переключает флаг в админке в `Всем` или добавляет аккаунт в бета-тестеры - подвкладка «Авто-комбо» появляется без перезапуска сервера.

### 1.2. Фильтрация списка боссов в «Авто-комбо» только по боссам с комбо (`client/api/combo.py`, `web/routers/combo.py`, `workers/boss/summon.py`)
1. **Определение реального списка боссов с комбо (`client/api/combo.py`):**
   - Проанализировать `client/api/combo.py`, `storage/bosses_catalog.json` и данные комбо-наград/режимов в проекте, чтобы точно определить, у каких боссов в игре существует механика комбо (и для каких конкретно режимов).
   - Вынести единый чистый хелпер в `client/api/combo.py` (например, `is_boss_combo_supported(boss_meta)` / `get_combo_supported_boss_ids()`), который определяет поддержку комбо по реальным данным игры, исключая боссов без комбо.
2. **Применение фильтрации в API и воркере:**
   - В `GET /api/v1/combo/auto-settings` (`web/routers/combo.py`) возвращать в поле `bosses` **только** боссов, у которых реально существует комбо.
   - В `POST /api/v1/combo/auto-settings` отклонять (или валидировать с `400 Bad Request`) попытку сохранить квоту для `boss_id`, у которого нет комбо в игре.
   - В `workers/boss/summon.py` при расчете брони и выборе задач Авто-комбо также пропускать любые `boss_id`, не поддерживающие комбо.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/feature_flags.py` - регистрация флага `auto_combo` (по умолчанию `beta`, 0 эмодзи).
- `client/api/combo.py` - единый хелпер определения боссов с поддержкой комбо.
- `web/routers/combo.py` - проверка флага `auto_combo` (`403` для не-бета аккаунтов), фильтрация `bosses` в `GET` и валидация `boss_id` в `POST`.
- `web/routers/bosses.py` - скрытие `auto_combo_badge` при выключенном флаге `auto_combo`.
- `workers/boss/summon.py`, `workers/boss_worker.py`, `workers/boss/melee.py` - проверка флага `auto_combo` и фильтрация боссов без комбо.
- `web/static/js/combo.js`, `web/static/js/boss_menu_presets.js` - скрытие подвкладки «Авто-комбо» и бейджа брони при выключенном флаге `auto_combo` без лишних запросов в API.
- `tests/` - тесты бета-гейтинга `auto_combo` (админка, API, воркер, UI) и фильтрации боссов без комбо.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: beta -->`).
- `version.json` и `web/static/app.js` - НЕ изменять (или не увеличивать `app.js`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
Бета-доступ (core/feature_flags.py):
  auto_combo (default = "beta")
    |-- Админка: «Бета-среда и флаги функций» -> [Выкл] [Бета] [Всем] [Сбросить]
    |-- Обычный пользователь (флаг=beta):
    |     UI: подвкладка «Авто-комбо» скрыта, запросов к /auto-settings нет, бейджа брони нет
    |     API: GET/POST /api/v1/combo/auto-settings -> 403 Forbidden
    |     BossWorker: Авто-комбо и бронь лимитов полностью отключены
    +-- Бета-тестер (или флаг=all):
          UI/API/BossWorker работают штатно

Фильтрация боссов в Авто-комбо:
  Общий каталог боссов -> фильтр is_boss_combo_supported(boss)
    -> в GET /api/v1/combo/auto-settings попадают ТОЛЬКО боссы с механикой комбо
    -> POST /api/v1/combo/auto-settings отклоняет боссов без комбо
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: beta -->
Автоматическое пробитие комбо переведено под управление флагом бета-среды в панели администратора, а список боссов в разделе Авто-комбо ограничен только боссами с поддержкой комбо.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Тесты флага `auto_combo` (`tests/test_auto_combo_core.py`, `tests/test_feature_flags.py` или смежный файл):**
   - Флаг `auto_combo` зарегистрирован в `core/feature_flags.py` с режимом по умолчанию `beta` и без эмодзи.
   - Для обычного аккаунта (не бета-тестера):
     - `GET/POST /api/v1/combo/auto-settings` возвращает `403`;
     - `auto_combo_badge` не отдается в каталоге боссов;
     - `BossWorker` не бронирует лимиты и не запускает Авто-комбо.
   - Для бета-тестера (или при переключении флага в `all`):
     - `GET/POST /api/v1/combo/auto-settings` возвращает `200`;
     - `BossWorker` штатно бронирует лимиты и запускает Авто-комбо.
2. **Тесты фильтрации боссов с комбо (`tests/test_auto_combo_core.py`):**
   - В ответе `GET /api/v1/combo/auto-settings` отсутствуют боссы без механики комбо и присутствуют боссы с комбо.
   - `POST /api/v1/combo/auto-settings` отклоняет `boss_id` без поддержки комбо (`400`).
3. **Проверка JS, бюджета `app.js` и полный прогон на PostgreSQL 18.7:**
   - `node --check web/static/js/combo.js` и `node --check web/static/js/boss_menu_presets.js`.
   - `web/static/app.js` строго `< 1200` строк.
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Регистрация флага `auto_combo` (`core/feature_flags.py`)**:
  - Добавить флаг `auto_combo` с дефолтом `beta` и чистым русскоязычным описанием без эмодзи.
- [ ] **Шаг 2. Фильтрация боссов с поддержкой комбо (`client/api/combo.py`)**:
  - По реальным данным каталога/комбо-наград реализовать единый хелпер определения боссов с поддержкой комбо и исключить боссов без комбо.
- [ ] **Шаг 3. Гейтинг API, воркеров и фронтенда (`web/routers/combo.py`, `web/routers/bosses.py`, `workers/boss_worker.py`, `workers/boss/summon.py`, `workers/boss/melee.py`, `web/static/js/combo.js`, `web/static/js/boss_menu_presets.js`)**:
  - Закрыть `GET/POST /api/v1/combo/auto-settings` проверкой флага `auto_combo` (`403`), отфильтровать боссов без комбо в `GET` и валидировать в `POST`.
  - Отключить бронь лимитов, запуск/возобновление Авто-комбо и замок рукопашки в `BossWorker` для аккаунтов без доступа к `auto_combo`.
  - Скрыть подвкладку «Авто-комбо» и `auto-combo-reserve-badge` на фронтенде без отправки запросов к `/api/v1/combo/auto-settings` при выключенном флаге (не увеличивая `web/static/app.js`).
- [ ] **Шаг 4. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: beta -->`), не трогая `version.json`.
  - Добавить тесты бета-гейтинга `auto_combo` и фильтрации боссов без комбо (обновить существующие тесты `test_auto_combo_core.py`, включив в них бета-доступ для тестовых аккаунтов).
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать, по какому точно признаку отфильтрованы боссы с комбо (и сколько их осталось в списке), список изменений, результаты проверок и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/js/combo.js
node --check web/static/js/boss_menu_presets.js
python -m pytest -v tests/test_auto_combo_core.py tests/test_combo_module.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```