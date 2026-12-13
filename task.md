# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ВЫДЕЛЕНИЕ ПЕРЕИСПОЛЬЗУЕМОЙ ЛОКАЛЬНОЙ ПЕСОЧНИЦЫ ИГРОВОГО СЕРВЕРА В `TESTS/SANDBOX` И ДОКУМЕНТИРОВАНИЕ В `AGENTS.MD`

Ты выступаешь в роли Senior Principal QA Automation & Backend Architect инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / HTTPX / Pytest).

**Контекст текущего состояния (`Общак Бот`, PostgreSQL 18.7, `774 passed`, релиз в бета-среду `<!-- bump: beta -->`):**
- В `tests/test_auto_combo_e2e_simulator.py` успешно реализован in-memory симулятор игрового сервера `FakePrisonGameServer` на базе `httpx.MockTransport`, который позволил без единого реального запроса к игре и без траты ресурсов игроков прогнать 7 полных E2E-сценариев Авто-комбо поверх реального `BossWorker` и PostgreSQL 18.7 и выявить 2 реальных бага до выхода в прод.
- Необходимо вынести этот симулятор в постоянный, модульный и переиспользуемый локальный пакет `tests/sandbox/`, чтобы в будущем выборочно и быстро тестировать любую сложную серверную механику (новые ивенты, воркеры, трату рублей/ресурсов, гонки между несколькими аккаунтами, сетевые аварии) локально, не затрагивая реальные аккаунты и не нагружая боевой VPS.

**Жесткие ограничения:**
- **Нулевое влияние на прод:** весь код песочницы живет строго внутри `tests/sandbox/` (не импортируется боевыми модулями `core/`, `workers/`, `client/`, `web/` и не потребляет память/CPU на VPS).
- **100% обратная совместимость существующих E2E-тестов:** `tests/test_auto_combo_e2e_simulator.py` должен перейти на импорт из `tests.sandbox` и сохранить все 7 сценариев в статусе `PASSED` без ослабления проверок.
- **Строгая изоляция от реальной сети:** симулятор работает исключительно на нижнем транспортном уровне (`httpx.MockTransport`), гарантируя отсутствие реальных запросов к `oldprison-prod.luckygem.online` и Telegram API.
- **НЕ изменять** `version.json`, `web/static/app.js` (`1199` строк, бюджет `< 1200`) и боевой код приложения (`core/`, `workers/`, `client/`, `web/`).
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: beta -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки (без технического жаргона, без слов с подстрокой «лог» и без длинного тире).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Создание пакета локальной песочницы (`tests/sandbox/`)
1. Вынести `FakePrisonGameServer` и его вспомогательные структуры данных (состояние аккаунта, активная боевая сессия, генерация mock-JWT, хранилище ключей/оружия/комбо) из `tests/test_auto_combo_e2e_simulator.py` в пакет `tests/sandbox/`:
   - `tests/sandbox/__init__.py` - чистый публичный экспорт (`FakePrisonGameServer`, `FakeAccountState`, `SandboxRequestRecord`, `make_mock_jwt` и др.).
   - `tests/sandbox/fake_game_server.py` - базовое ядро симулятора игрового сервера.
2. Спроектировать `FakePrisonGameServer` так, чтобы его было удобно расширять для любых будущих модулей (ивенты, ходки, игры, социалка, рутина, боссы):
   - **Реестр аккаунтов:** `add_account(account_id, *, user_id=..., rubles=..., cigarettes=..., sugar=..., keys=..., weapons=..., guild_id=..., daily_wins=...)` и `get_account(account_id)` со строгой изоляцией состояния по `account_id` / JWT-токену.
   - **Модульная маршрутизация и кастомные обработчики:** встроенные обработчики для уже покрытых эндпоинтов (`/api/auth/refresh`, `/api/player/init`, `/api/player/me`, `/api/boss/bootstrap`, `/api/boss/list`, `/api/boss/weapons`, `/api/boss/start-attack`, `/api/boss/use-weapon`, `/api/boss/claim`, покупка оружия и ключей и т.д.) + метод `register_route(method, path_pattern, handler)` для быстрого добавления или переопределения любого нового игрового эндпоинта прямо из конкретного E2E-теста без раздувания базового класса.
   - **Универсальная инъекция аварий (Fault Injection):**
     - `inject_429(path, *, count=1, account_id=None)` - выдача `HTTP 429 Too Many Requests` на заданный эндпоинт;
     - `inject_timeout(path, *, applied_on_server=False, count=1, account_id=None)` - эмуляция `httpx.TimeoutException` в обоих режимах (запрос не дошел до сервера / запрос успел выполниться на сервере, но ответ потерялся);
     - `inject_error(path, *, status_code=400, payload=None, count=1, account_id=None)` - произвольная ошибка сервера игры;
     - хелперы боевых событий (например, `kill_active_boss(account_id)` для имитации досрочного убийства босса друзьями).
   - **Журнал запросов и ассерты песочницы:**
     - фиксация каждого перехваченного HTTP-запроса (`method`, `path`, `account_id`, `request_json`, `status_code`, `response_json`);
     - удобные методы инспекции: `get_requests(path=..., account_id=..., method=...)`, `count_requests(...)`, `clear_requests()`.
   - **Простое подключение к `AsyncHTTPClient`:** хелпер `build_transport()` / `create_http_client(account_id, ...)` для быстрого подключения симулятора в любом новом E2E-тесте за 1-2 строки.

### 1.2. Перевод `tests/test_auto_combo_e2e_simulator.py` и подключение фикстуры (`tests/conftest.py`)
1. Обновить `tests/test_auto_combo_e2e_simulator.py`:
   - удалить дублирующую локальную реализацию `FakePrisonGameServer`;
   - импортировать `FakePrisonGameServer` и хелперы из `tests.sandbox`;
   - убедиться, что все 7 существующих E2E-сценариев Авто-комбо проходят без единой потери проверок.
2. Добавить в `tests/conftest.py` переиспользуемую фикстуру `game_sandbox`, которая создает свежий изолированный экземпляр `FakePrisonGameServer` для каждого теста.

### 1.3. Документирование песочницы в `AGENTS.md`
1. Добавить в `AGENTS.md` краткий и четкий раздел **«Локальная песочница игрового сервера (`tests/sandbox/`)»**:
   - описание назначения (выборочное E2E-тестирование сложной серверной механики, трат ресурсов, гонок между аккаунтами и сетевых аварий поверх реальной PostgreSQL 18 без реального трафика к игре);
   - когда использовать (при добавлении/изменении воркеров, механик траты рублей/оружия/ключей, ивентов и сложных многошаговых сценариев);
   - краткий пример использования фикстуры `game_sandbox`, `register_route` и методов инъекции аварий (`inject_429`, `inject_timeout`, `inject_error`).

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые и изменяемые файлы
- `tests/sandbox/__init__.py` - экспорт публичного API локальной песочницы.
- `tests/sandbox/fake_game_server.py` - переиспользуемый `FakePrisonGameServer` с реестром аккаунтов, базовыми игровыми эндпоинтами, `register_route`, инъекцией аварий и журналом запросов.
- `tests/conftest.py` - pytest-фикстура `game_sandbox`.
- `tests/test_auto_combo_e2e_simulator.py` - перевод на импорт из `tests.sandbox` с сохранением всех 7 E2E-сценариев.
- `tests/test_sandbox_framework.py` - компактные тесты самого фреймворка песочницы (изоляция аккаунтов, `register_route`, `inject_429`, `inject_timeout` в обоих режимах, `inject_error`, подсчет запросов).
- `AGENTS.md` - документация по использованию локальной песочницы.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: beta -->`).
- `version.json` и `web/static/app.js` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
tests/sandbox/
  ├── __init__.py           # Публичный импорт: FakePrisonGameServer, FakeAccountState, make_mock_jwt
  └── fake_game_server.py   # Единый in-memory симулятор игрового сервера:
                            #   - Multi-account state (rubles, keys, weapons, sessions, combos)
                            #   - Built-in routes (auth, player, bosses, weapons, combo)
                            #   - register_route(method, pattern, handler) для новых модулей
                            #   - Fault injection: inject_429 / inject_timeout / inject_error
                            #   - Request audit: get_requests / count_requests / clear_requests

tests/conftest.py
  └── @pytest.fixture def game_sandbox() -> FakePrisonGameServer

Потребители:
  - tests/test_auto_combo_e2e_simulator.py (7 E2E-сценариев Авто-комбо)
  - tests/test_sandbox_framework.py (проверка самого движка песочницы)
  - Любые будущие E2E-тесты новых модулей и ивентов
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: beta -->
Внутренняя тестовая среда проверки игровых сценариев вынесена в отдельный переиспользуемый модуль для безопасного тестирования будущих обновлений без траты ресурсов игроков.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Тесты фреймворка песочницы (`tests/test_sandbox_framework.py`):**
   - Проверка изоляции состояния между двумя аккаунтами в одном `FakePrisonGameServer`.
   - Проверка `register_route` (добавление кастомного эндпоинта нового модуля/ивента и переопределение существующего).
   - Проверка `inject_429`, `inject_error` и обоих режимов `inject_timeout` (`applied_on_server=False` и `applied_on_server=True`).
   - Проверка журнала запросов (`get_requests`, `count_requests`, `clear_requests`) и фикстуры `game_sandbox`.
2. **Полная проверка E2E-сценариев Авто-комбо и всего набора тестов на PostgreSQL 18.7:**
   - `python -m pytest -v tests/test_sandbox_framework.py tests/test_auto_combo_e2e_simulator.py` -> `0 failed`.
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Создание пакета `tests/sandbox/` (`tests/sandbox/__init__.py`, `tests/sandbox/fake_game_server.py`)**:
  - Вынести `FakePrisonGameServer` и вспомогательные модели из `tests/test_auto_combo_e2e_simulator.py` в `tests/sandbox/fake_game_server.py`.
  - Добавить `register_route`, универсальные методы `inject_429`, `inject_timeout`, `inject_error`, а также журнал запросов `get_requests` / `count_requests` / `clear_requests`.
- [ ] **Шаг 2. Рефакторинг `tests/test_auto_combo_e2e_simulator.py` и фикстура в `tests/conftest.py`**:
  - Перевести `tests/test_auto_combo_e2e_simulator.py` на импорт из `tests.sandbox` без потери ни одной проверки.
  - Добавить фикстуру `game_sandbox` в `tests/conftest.py`.
- [ ] **Шаг 3. Тесты песочницы и документация (`tests/test_sandbox_framework.py`, `AGENTS.md`, `RELEASE_NOTES.md`)**:
  - Написать `tests/test_sandbox_framework.py` на ключевые возможности песочницы.
  - Добавить в `AGENTS.md` раздел с инструкцией и примером использования `tests/sandbox/`.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: beta -->`), не трогая `version.json` и `web/static/app.js`.
- [ ] **Шаг 4. Финальная верификация**:
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты всех проверок и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_sandbox_framework.py tests/test_auto_combo_e2e_simulator.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```