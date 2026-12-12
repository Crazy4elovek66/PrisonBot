# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ВСТРОЕННАЯ БЕТА-СРЕДА (FEATURE FLAGS, БЕЛЫЙ СПИСОК ТЕСТЕРОВ, ТИХИЙ BETA-ДЕПЛОЙ И УПРАВЛЕНИЕ В АДМИНКЕ)

Ты выступаешь в роли Senior Principal Full-Stack, DevOps & Architecture инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / CSS / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `727 passed`, VPS 1 vCPU / 2 ГБ RAM, многопользовательский режим):**
- Сейчас любой `git push` в `main` запускает `.github/workflows/deploy.yml`, вызывает `scripts/bump_version.py`, поднимает публичную версию в `version.json`, добавляет запись в публичную «Историю релизов» и показывает всем пользователям WebApp баннер «Вышло обновление. Требуется перезагрузка страницы.».
- Из-за этого сырые новые механики (крупные модули, новые вкладки, сложные интеграции) сразу попадают ко всем игрокам, что приводит к лишним перезагрузкам у пользователей и спаму ошибками в админский Telegram до завершения живой отладки.
- Поднимать второй сервер или вторую БД на текущем VPS (2 ГБ RAM) недопустимо. Требуется реализовать **встроенную бета-среду** внутри существующей системы на базе:
  1. **Реестра фича-флагов (`off` / `beta` / `public`)** и **белого списка тестеров** (по умолчанию `@Crazy4elovek` и `@wick_mode`, где `@wick_mode` - обычный пользователь без админ-прав).
  2. **Тихого бета-деплоя через метку `<!-- bump: beta -->` в `RELEASE_NOTES.md`**: CI прогоняет все тесты и выкатывает код на VPS, но **не** меняет публичную версию, **не** пишет в «Историю релизов» и **не** показывает баннер перезагрузки обычным пользователям (баннер обновления и новый функционал видят **только** бета-тестеры).
  3. **Тройной изоляции** (фронтенд UI, бэкенд-роутеры через `require_feature`, фоновые задачи планировщика) и **экстренного переключателя (kill-switch)** в админ-панели.
  4. Сохранения привычного процесса работы через `main` и `RELEASE_NOTES.md`: срочные фиксы по-прежнему выходят сразу всем через `patch`, а проверенные бета-фичи открываются всем одним финальным `minor`/`major`-релизом с одной красивой записью в «Истории релизов».

**Жесткие ограничения:**
- **Никаких вторых баз данных, вторых процессов и лишней нагрузки на RAM:** все работает в текущем процессе FastAPI и PostgreSQL 18.7.
- **Изоляция без ложных ошибок:** если обычный пользователь обращается к эндпоинту фичи в статусе `beta` или `off`, сервер возвращает тихий `HTTP 404`, **без** `ERROR`-логов и **без** уведомлений в Telegram админу.
- **Независимость от `is_admin`:** проверка бета-доступа идет строго по белому списку (`tg_username` без `@` в нижнем регистре и/или `tg_id`), чтобы аккаунт `@wick_mode` (без админ-статуса) получал бета-функции точно так же, как обычный игрок с ранним доступом.
- **Бюджет строк `web/static/app.js`:** строго соблюдать лимит `< 1200` строк в `web/static/app.js` (вынести фронтенд-логику фича-флагов в отдельный компактный файл `web/static/js/feature_flags.js`).
- **Строго 0 эмодзи в админ-панели** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис всех измененных и новых JS-файлов через `node --check`.
- Файл `version.json` **НЕ изменять** (его обновляет только CI).
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: minor -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Модуль фича-флагов и белого списка тестеров (`core/feature_flags.py`, `core/models.py`, `core/db/migrations.py`, `core/db/config_repo.py`)
1. Создать центральный модуль `core/feature_flags.py`:
   - Константы стадий: `STAGE_OFF = "off"`, `STAGE_BETA = "beta"`, `STAGE_PUBLIC = "public"`.
   - Белый список тестеров по умолчанию: `DEFAULT_BETA_TESTERS = ["crazy4elovek", "wick_mode"]` (хранить и сравнивать в нормализованном виде: без ведущего `@`, в нижнем регистре; также поддерживать числовые `tg_id` строкой, например `"123456789"`).
   - Кодовый реестр `FEATURE_REGISTRY: dict[str, dict]` - единый источник описаний фич (поля: `key`, `title`, `description`, `default_stage`). Добавить минимум 1 встроенный системный/демонстрационный флаг для самодиагностики (например, `beta_sandbox_badge` со стадией `beta`, показывающий тестерам компактный индикатор `BETA` в шапке WebApp, чтобы сразу визуально подтвердить работу бета-среды на `@Crazy4elovek` и `@wick_mode` и ее отсутствие у остальных пользователей).
2. Хранение переопределений в БД (PostgreSQL 18.7 + совместимость с SQLite в тестах):
   - Добавить компактную таблицу или использовать существующее глобальное key-value хранилище настроек системы (проверить, как хранятся глобальные настройки вроде `ui_appearance` в `core/ui_appearance.py` / `core/models.py` и следовать тому же проверенному паттерну, без избыточных таблиц).
   - Хранить:
     - `beta_testers`: список нормализованных username / `tg_id` (при пустом/незаданном значении в БД используется `DEFAULT_BETA_TESTERS`);
     - `feature_overrides`: словарь `{feature_key: "off" | "beta" | "public"}` (перекрывает `default_stage` из `FEATURE_REGISTRY`, позволяя мгновенно включать/выключать любую фичу из админки без деплоя).
   - Добавить легкий in-memory кэш (TTL или инвалидация при сохранении из админки), чтобы проверка `is_feature_enabled()` в каждом HTTP-запросе и в планировщике не делала лишних SQL-запросов к PostgreSQL.
3. Публичный Python API модуля `core/feature_flags.py`:
   - `normalize_tester_identifier(raw: str) -> str` (убирает пробелы и `@`, приводит username к lowercase).
   - `is_beta_tester(tg_username: str | None = None, tg_id: int | str | None = None) -> bool`.
   - `get_effective_stage(feature_key: str) -> str` (`feature_overrides.get(key)` -> `FEATURE_REGISTRY[key]["default_stage"]` -> `"off"`).
   - `is_feature_enabled(feature_key: str, *, tg_username: str | None = None, tg_id: int | str | None = None) -> bool`:
     - `"public"` -> `True` всем;
     - `"beta"` -> `True` только если `is_beta_tester(...)`;
     - `"off"` или неизвестный ключ -> `False`.
   - `get_user_feature_snapshot(*, tg_username: str | None = None, tg_id: int | str | None = None) -> dict` (возвращает `{"is_beta_tester": bool, "features": {key: bool, ...}}`).
   - `should_run_feature_for_account(feature_key: str, account) -> bool` - удобная проверка для фоновых воркеров/планировщика (`core/scheduler.py`).

### 1.2. Защита бэкенд-роутеров (`web/deps.py`)
1. Добавить в `web/deps.py` фабрику зависимости FastAPI `require_feature(feature_key: str)`:
   - Получает текущий аккаунт/пользователя из стандартной авторизации WebApp.
   - Проверяет `is_feature_enabled(feature_key, tg_username=..., tg_id=...)`.
   - Если доступ запрещен - выбрасывает `HTTPException(status_code=404, detail="Not Found")` (обычный `404` не триггерит `HTTP 500`, не пишет `ERROR` и не отправляет алерт админу в Telegram).

### 1.3. Тихий бета-деплой (`scripts/bump_version.py`, `core/version.py`, `.github/workflows/deploy.yml`, `AGENTS.md`)
1. Расширить `scripts/bump_version.py` и `core/version.py` поддержкой скрытой метки **`<!-- bump: beta -->`** в `RELEASE_NOTES.md`:
   - Когда в `RELEASE_NOTES.md` указана метка `<!-- bump: beta -->`:
     - **НЕ** менять публичную `version` (например, `3.30.4` остается `3.30.4`);
     - **НЕ** менять публичный `release_type` и `updated_at_msk` публичного релиза;
     - **НЕ** добавлять запись в публичный массив `history` (пользователи в «Истории релизов» ничего чернового не видят);
     - Увеличить целочисленный счетчик `beta_build` на `+1` (если отсутствовал - установить `1`), записать `beta_updated_at_msk` и `beta_note` (текст из `RELEASE_NOTES.md`) в `version.json`.
   - Когда в `RELEASE_NOTES.md` указана обычная метка `patch | minor | major` (или классификатор определил ее автоматически):
     - Вся текущая логика бампа версии и добавления записи в `history` работает **без изменений**;
     - Поле `beta_build` в `version.json` сохраняется как целое число (или сбрасывается в `0` при новом публичном релизе - важно, чтобы `effective_ui_version` публичного релиза гарантированно отличалась от предыдущей и у обычных пользователей, и у бета-тестеров!).
   - Проверить `.github/workflows/deploy.yml`: убедиться, что `scripts/bump_version.py` при `<!-- bump: beta -->` отрабатывает штатно (возвращает `exit code 0`, коммитит обновленный `version.json` с новым `beta_build` и деплоит код на VPS).
2. Обновить отдачу версии на API (проверить эндпоинты в `web/routers/system.py` / `web/routers/profile.py` / `web/app.py`, откуда WebApp берет `version`, `history` и проверяет выход обновлений):
   - Определять, является ли текущий авторизованный пользователь бета-тестером (`is_beta_tester`).
   - Отдавать в ответе:
     - `version`: публичная версия (например, `"3.30.4"`) - одинаковая для всех;
     - `is_beta_tester`: `bool`;
     - `features`: `{key: bool, ...}` (доступные конкретно этому пользователю фичи);
     - `beta_build`: `int` (отдавать `0` обычным пользователям, реальное число - только тестерам);
     - `effective_ui_version`:
       - для обычного пользователя: строго `version` (например, `"3.30.4"`) -> при `<!-- bump: beta -->` она **не меняется**, баннер перезагрузки **не появляется**;
       - для бета-тестера: `f"{version}-beta.{beta_build}"` при `beta_build > 0`, иначе `version` -> при каждом `<!-- bump: beta -->` она меняется, и баннер перезагрузки появляется **только у тестеров**.
3. Обновить `AGENTS.md` (раздел `## Оформление заметок релиза и коммитов`):
   - Документировать четвертую метку `<!-- bump: beta -->` и правила ее использования (тихий бета-деплой только для тестеров без изменения публичной версии и «Истории релизов»).

### 1.4. Фронтенд WebApp (`web/static/js/feature_flags.js`, `web/static/index.html`, `web/static/app.js`, `web/static/styles.css`)
1. Создать легкий модуль `web/static/js/feature_flags.js` (подключить в `web/static/index.html` до основных модулей, чтобы не раздувать `app.js`):
   - `window.setFeatureContext({ is_beta_tester, features, beta_build, effective_ui_version })`
   - `window.isFeatureEnabled(featureKey)` -> `boolean`
   - `window.isBetaTester()` -> `boolean`
   - `window.applyFeatureFlagsToDOM()` -> автоматически скрывает (`hidden` / `display: none`) элементы с атрибутом `data-feature="..."`, если `isFeatureEnabled(key)` равно `false`, и показывает их, если `true`.
2. Обновить механизм проверки обновлений UI (баннер «Вышло обновление. Требуется перезагрузка страницы.»):
   - Сравнивать сохраненную версию с `effective_ui_version` (с безопасным fallback на `version`, если `effective_ui_version` не передан).
   - Тем самым при тихом `beta`-деплое баннер обновления срабатывает **только** у `@Crazy4elovek` и `@wick_mode`.
3. Добавить компактный бейдж `BETA` в шапке WebApp (помеченный `data-feature="beta_sandbox_badge"`, скрыт по умолчанию для всех остальных пользователей):
   - Адаптирован под обе темы (`default` и `winter`), показывает тестерам (включая `@wick_mode`), что для них активна бета-среда (в `title` можно вывести номер сборки `beta_build`).

### 1.5. Управление бета-средой в админ-панели (`web/routers/admin.py`, `web/static/admin.html`, `web/static/admin.js`, `web/static/admin.css`)
1. Добавить админские эндпоинты (строго под админ-авторизацией `require_admin`):
   - `GET /api/v1/admin/feature-flags` - возвращает список всех фич из `FEATURE_REGISTRY` (ключ, название, описание, `default_stage`, `override_stage`, `effective_stage`), текущий список `beta_testers`, а также `beta_build` и публичную `version`.
   - `POST /api/v1/admin/feature-flags/{feature_key}` - устанавливает стадию `off` / `beta` / `public` (или `null` / `"default"` для сброса к значению из кода) с немедленной инвалидацией кэша.
   - `POST /api/v1/admin/beta-testers` - обновляет белый список тестеров (валидирует и нормализует, сохраняет в БД, инвалидирует кэш).
2. Добавить аккуратный блок **«Бета-среда и флаги функций»** в админ-панели (`web/static/admin.html`, `web/static/admin.js`):
   - **Строго 0 эмодзи** во всех заголовках, кнопках, статусах и сообщениях!
   - Таблица/список фич с 3-позиционным переключателем `Выкл` (`off`) / `Бета` (`beta`) / `Всем` (`public`) + кнопка сброса к дефолту.
   - Блок управления белым списком тестеров (текущие чипы `@crazy4elovek`, `@wick_mode` с кнопкой удаления и полем добавления нового username или `tg_id`).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые и изменяемые файлы
- `core/feature_flags.py` (новый) - реестр фича-флагов, белый список тестеров (`crazy4elovek`, `wick_mode`), кэширование, проверки `is_beta_tester`, `is_feature_enabled`, `should_run_feature_for_account`.
- `core/models.py`, `core/db/migrations.py` (если требуется новое поле/таблица для хранения настроек бета-среды; предпочтительно переиспользовать существующий паттерн глобальных системных настроек в PostgreSQL 18.7).
- `web/deps.py` - зависимость FastAPI `require_feature(feature_key: str)`.
- `scripts/bump_version.py`, `core/version.py` - поддержка `<!-- bump: beta -->`, поля `beta_build`, `beta_updated_at_msk`, `beta_note`, без изменения публичной `version` и `history`.
- Роутер версии/метаданных (проверить точный файл в `web/routers/` или `web/app.py`) - отдача `is_beta_tester`, `features`, `beta_build`, `effective_ui_version`.
- `web/routers/admin.py`, `web/static/admin.html`, `web/static/admin.js` - управление флагами (`off`/`beta`/`public`) и белым списком тестеров (строго 0 эмодзи).
- `web/static/js/feature_flags.js` (новый), `web/static/index.html`, `web/static/app.js` (в рамках бюджета `< 1200` строк), `web/static/styles.css` - клиентская проверка флагов, `data-feature`, баннер обновления по `effective_ui_version`, компактный бейдж `BETA` для тестеров.
- `AGENTS.md` - добавление правил метки `<!-- bump: beta -->`.
- `tests/test_feature_flags.py` (новый) и `tests/test_versioning.py` - полное покрытие всех сценариев.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: minor -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
1. Жизненный цикл фичи через Feature Flags:
   Разработка в «Бета» (<!-- bump: beta -->):
     ├── git push main -> CI (727+ тестов) -> bump_version.py:
     │     ├── version ("3.30.4") НЕ меняется
     │     ├── history НЕ меняется
     │     └── beta_build: 0 -> 1
     ├── Обычный пользователь:
     │     ├── effective_ui_version == "3.30.4" -> баннер перезагрузки НЕ появляется
     │     ├── UI элементы с data-feature="X" скрыты
     │     └── Прямой запрос к роутеру с require_feature("X") -> тихий HTTP 404 (0 ERROR, 0 TG алертов)
     └── Тестеры (@Crazy4elovek и обычный аккаунт @wick_mode):
           ├── effective_ui_version == "3.30.4-beta.1" -> видят баннер обновления
           ├── Видят бейдж BETA и все фичи со стадией "beta"
           └── Тестируют и UI, и API, и воркеры на реальной БД

   Финальный релиз всем (<!-- bump: minor -->):
     ├── Перевод default_stage фичи в "public" + 1 итоговое описание в RELEASE_NOTES.md
     └── git push main -> version: 3.30.4 -> 3.31.0, 1 чистая запись в history, 1 баннер обновления всем

   Экстренный откат (Kill-Switch в админке):
     └── Переключение фичи public -> beta / off в админ-панели -> мгновенная инвалидация кэша (0 сек, без деплоя)
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: minor -->
Добавлена встроенная система раннего тестирования новых функций и гибкого управления доступом к обновлениям без прерывания работы остальных пользователей.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые тесты бета-среды (`tests/test_feature_flags.py`):**
   - Белый список по умолчанию содержит `crazy4elovek` и `wick_mode`; проверка регистронезависимости и снятия `@` (`@Crazy4elovek`, `WICK_MODE` -> `True`; `random_user` -> `False`).
   - Проверка аккаунта `@wick_mode` без `is_admin`: получает доступ к `beta`-фичам, но получает `HTTP 403` при попытке вызвать админский эндпоинт `/api/v1/admin/feature-flags`.
   - Матрица `off` / `beta` / `public`:
     - `off`: недоступна никому;
     - `beta`: доступна тестерам, недоступна обычным пользователям;
     - `public`: доступна всем.
   - Зависимость `require_feature(...)`: обычный пользователь получает `HTTP 404` (и в `caplog` нет записей уровня `ERROR`), тестер получает `HTTP 200`.
   - Админские эндпоинты: переключение стадии флага (`public` -> `beta` -> `off` -> сброс к дефолту), добавление/удаление тестера, персистентность в PostgreSQL.
   - Изоляция `effective_ui_version`: при `beta_build > 0` тестер получает `"{version}-beta.{beta_build}"`, обычный пользователь - строго `"{version}"` и `beta_build == 0`.
2. **Тесты версионирования (`tests/test_versioning.py`):**
   - При `<!-- bump: beta -->` в `RELEASE_NOTES.md`:
     - публичная `version` не меняется;
     - `history` не пополняется;
     - `beta_build` увеличивается (`0 -> 1 -> 2`), заполняются `beta_updated_at_msk` и `beta_note`.
   - При последующем `<!-- bump: minor -->`:
     - публичная версия поднимается (`3.30.4 -> 3.31.0`), `beta_build` сбрасывается в `0`, в `history` добавляется ровно 1 чистая запись.
3. **Фронтенд и общие инварианты:**
   - `node --check web/static/js/feature_flags.js`
   - `node --check web/static/app.js`
   - `node --check web/static/admin.js`
   - Бюджет строк `web/static/app.js` строго `< 1200`.
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed` (0 эмодзи в админке и нейтральный `RELEASE_NOTES.md`).
   - Полный прогон `python -m pytest -q tests/` на PostgreSQL 18.7 -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Ядро фича-флагов и хранение в БД (`core/feature_flags.py`, `core/models.py` / `core/db/migrations.py`, `web/deps.py`)**:
  - Реализовать `FEATURE_REGISTRY`, белый список `DEFAULT_BETA_TESTERS = ["crazy4elovek", "wick_mode"]`, персистентное хранение настроек в PostgreSQL с кэшированием и инвалидацией.
  - Добавить `require_feature(feature_key)` в `web/deps.py` и `should_run_feature_for_account` для воркеров.
- [ ] **Шаг 2. Поддержка тихого бета-деплоя (`scripts/bump_version.py`, `core/version.py`, `AGENTS.md`, роутер версии)**:
  - Реализовать обработку `<!-- bump: beta -->` (инкремент `beta_build` без изменения публичной `version` и `history`).
  - Добавить в ответ API версии поля `is_beta_tester`, `features`, `beta_build`, `effective_ui_version`.
  - Обновить `AGENTS.md`.
- [ ] **Шаг 3. Фронтенд WebApp (`web/static/js/feature_flags.js`, `web/static/index.html`, `web/static/app.js`, `web/static/styles.css`)**:
  - Добавить клиентскую проверку флагов (`isFeatureEnabled`, `data-feature`), переключить детектор обновления баннера на `effective_ui_version` и добавить компактный бейдж `BETA` только для тестеров (под `default` и `winter` темы).
- [ ] **Шаг 4. Блок управления в админ-панели (`web/routers/admin.py`, `web/static/admin.html`, `web/static/admin.js`)**:
  - Реализовать просмотр/переключение стадий фич (`off` / `beta` / `public` / сброс) и редактирование белого списка тестеров (строго 0 эмодзи).
- [ ] **Шаг 5. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: minor -->`), не трогая `version.json`.
  - Добавить тесты в `tests/test_feature_flags.py` и `tests/test_versioning.py`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать: структуру хранения флагов и тестеров, поведение `<!-- bump: beta -->`, список новых эндпоинтов, результаты всех тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/js/feature_flags.js
node --check web/static/app.js
node --check web/static/admin.js
python -m pytest -v tests/test_feature_flags.py tests/test_versioning.py tests/test_admin_panel.py tests/test_admin_observability.py tests/test_phase2d_frontend_modules.py
python -m pytest -q tests/
git status --short
```