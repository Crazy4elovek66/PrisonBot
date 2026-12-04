# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ `AttributeError` (`DomainState.is_stale`) В `web/routers/sled.py`, АУДИТ `StateHub` В МОДУЛЕ «САНКИ» И ТЕСТЫ НА ПРОГРЕТЫЙ КЭШ

Ты выступаешь в роли Senior Backend Python инженера (Python 3.10/3.11 / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Pytest).

После деплоя раздела события **«Санки»** фронтенд успешно обращается к `GET /api/v1/sled/state`, но сервер возвращает `HTTP 500`:
```text
File "/opt/prisonbot/web/routers/sled.py", line 71, in get_sled_state
  if dom is not None and isinstance(dom.data, dict) and dom.data and not dom.is_stale():
AttributeError: 'DomainState' object has no attribute 'is_stale'
```

Причина: в `web/routers/sled.py` при чтении кэша из `StateHub` вызывается несуществующий метод `dom.is_stale()`. В тестах `StateHub` был пустым (`dom is None`), поэтому ветка проверки свежести не выполнялась; на боевом сервере `SledWorker` уже успел записать срез в `StateHub`, что сразу привело к `AttributeError`.

Необходимо исправить работу с `DomainState` в `web/routers/sled.py` строго по реальному контракту `core/state_hub.py`, провести полный аудит `web/routers/sled.py` и `workers/sled_worker.py` на предмет других несовпадающих методов/атрибутов `StateHub` и покрыть тестами сценарии с уже прогретым кэшем.

**Жесткие ограничения и правила безопасности:**
- **Не трогать клиентский фронтенд и `version.json`:** файлы `web/static/*`, `core/version.py` и `version.json` в этой задаче не изменяются (исправление строго серверное).
- **Многопользовательская изоляция:** кэш `StateHub` в `web/routers/sled.py` и `workers/sled_worker.py` обязан оставаться строго изолированным по `account_id`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания внутренней архитектуры и имен классов.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Исправление проверки свежести `DomainState` в `web/routers/sled.py`
- Изучить реальный контракт `DomainState` и `StateHub` в `core/state_hub.py` (а также как свежесть кэша проверяется в соседних роутерах `web/routers/games.py`, `web/routers/profile.py`, `web/routers/bosses.py`).
- Заменить ошибочный вызов `dom.is_stale()` в `web/routers/sled.py` (строка `71` и любые другие места) на корректную проверку актуальности по реальным полям `DomainState` (например, сравнение `updated_at` / `monotonic` с TTL, либо использование существующего метода `StateHub`, если он предусмотрен).
- Убедиться, что при `force=False` и свежем прогретом кэше возвращаются актуальные данные (с пересчетом текущей дыхалки и таймера до `+1` на текущий момент `now`, чтобы пользователь всегда видел точный таймер даже из кэша), а при `force=True` или устаревшем/пустом кэше выполняется свежий запрос к `SledAPI`.

### 1.2. Аудит `web/routers/sled.py`, `workers/sled_worker.py` и `client/api/sled.py`
- Проверить все обращения к `state_hub`, `DomainState`, `runtime_registry`, `sled_api`, `ActionLog` и `BotConfig` во всех трех файлах модуля «Санки»:
  - `GET /api/v1/sled/state` (с холодным кэшем, свежим кэшем, устаревшим кэшем и `?force=true`);
  - `POST /api/v1/sled/race` (чтение/обновление `StateHub`, запись `ActionLog`, обработка ответа игры);
  - `PATCH /api/v1/sled/config` (обновление `BotConfig`, пробуждение планировщика для `account_id`, обновление/инвалидация `StateHub`);
  - `SledWorker.run_cycle` / `_run_cycle_locked` (все вызовы `state_hub.*`, `on_wakeup_schedule`, `server_health_monitor`).
- Устранить любые другие потенциальные `AttributeError` / `TypeError` на живом прогретом состоянии.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/routers/sled.py` - исправление работы с `DomainState` / `StateHub` (устранение `dom.is_stale()`) и актуализация таймера дыхалки при чтении из кэша.
- `workers/sled_worker.py` - только если аудит выявит дополнительные несовпадения методов/атрибутов `StateHub` или других сервисов.
- `tests/test_sled.py` - новые регрессионные тесты на прогретый (свежий и устаревший) кэш `StateHub` для всех эндпоинтов `/api/v1/sled/*`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Чтение состояния «Санок» из прогретого `StateHub`
```text
GET /api/v1/sled/state (account_id = N, force = False/True)
  ├── Если force == False и DomainState в StateHub[N]["sled"] существует и не истек по TTL:
  │     └── Взять данные из кэша + пересчитать breath.current / next_regen_in_sec на текущий now_ts -> HTTP 200
  └── Иначе (force == True, кэш пуст или TTL истек):
        └── Запросить свежие данные через SledAPI -> обновить StateHub[N]["sled"] -> HTTP 200
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена ошибка загрузки состояния события «Санки» при использовании кэшированных данных.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты в `tests/test_sled.py`:**
   - **Прогретый свежий кэш `StateHub`:** предварительно записать состояние санок через `state_hub.set_domain_data(account_id, "sled", ...)` (так же, как это делает `SledWorker`), выполнить `GET /api/v1/sled/state` (без `force`) -> убедиться, что возвращается `HTTP 200` (без `AttributeError`), `SledAPI` повторно не дергается, а данные соответствуют аккаунту.
   - **Прогретый устаревший кэш и `?force=true`:** при устаревшем `DomainState` или при `?force=true` `GET /api/v1/sled/state` возвращает `HTTP 200`, вызывает `SledAPI` и обновляет `StateHub`.
   - **Работа `POST /api/v1/sled/race` и `PATCH /api/v1/sled/config` поверх прогретого `StateHub`:** оба эндпоинта возвращают `HTTP 200` и корректно обновляют состояние и баланс жетонов для текущего `account_id` без затрагивания других аккаунтов.
2. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -v tests/test_sled.py tests/test_web_hardening.py` -> `0 failed`, `0 errors`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит `core/state_hub.py`, `web/routers/sled.py` и `workers/sled_worker.py`**:
  - Проверить реальные атрибуты и методы `DomainState` в `core/state_hub.py` и паттерн проверки свежести в других роутерах.
  - Проверить все вызовы `state_hub` и `DomainState` в `web/routers/sled.py` и `workers/sled_worker.py`.
- [ ] **Шаг 2. Исправление `web/routers/sled.py` и добавление тестов на прогретый кэш**:
  - Заменить `dom.is_stale()` на корректную проверку по контракту `DomainState`.
  - Добавить в `tests/test_sled.py` тесты на свежий кэш, устаревший кэш, `?force=true`, а также `race` и `config` с прогретым `StateHub`.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `web/static/*`, `core/version.py` и `version.json`.
- [ ] **Шаг 3. Финальная верификация**:
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете указать: 1) как именно исправлена проверка свежести `DomainState` в `web/routers/sled.py`, 2) результаты аудита `workers/sled_worker.py`, 3) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_sled.py tests/test_web_hardening.py
python -m pytest -q tests/
git status --short
```