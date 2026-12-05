# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ `TypeError` ПРИ ПАРСИНГЕ `campActivity` (`dict`) В `bulk_upsert_tracked_candidates` И ЗАЩИТА ТИПОВ В ПАЙПЛАЙНЕ DISCOVERY

Ты выступаешь в роли Senior Backend Python инженера (Python 3.10/3.11 / SQLAlchemy 2.0 / PostgreSQL 18 / Asyncio / Pytest).

После запуска нового фонового конвейера **Global Candidate Discovery** (`run_discovery_pass` каждые 10 мин) на боевом сервере падает сохранение участников бригад в `core/db/social_repo.py` с ошибкой `TypeError`:
```text
File "/opt/prisonbot/workers/friend_outreach_worker.py", line 298, in run_discovery_pass
  return await self.raids_api.run_discovery_cycle(...)
File "/opt/prisonbot/client/api/raids.py", line 1136, in run_discovery_cycle
  guilds_res = await self.scan_active_guilds(...)
File "/opt/prisonbot/client/api/raids.py", line 609, in scan_active_guilds
  stats = await bulk_upsert_tracked_candidates(...)
File "/opt/prisonbot/core/db/social_repo.py", line 842, in bulk_upsert_tracked_candidates
  camp_act = max(0, int(raw.get("campActivity") or raw.get("camp_activity") or 0))
TypeError: int() argument must be a string, a bytes-like object or a real number, not 'dict'
```

Причина: игровой API в ответах по участникам бригад возвращает `campActivity` как объект (`dict`), а не целое число, в то время как `bulk_upsert_tracked_candidates` делает прямое `int(...)` без безопасного разбора словаря.

Необходимо сверить реальную структуру `campActivity` по `parsed_js/bundle.js` (и существующему `upsert_tracked_candidate`), исправить разбор `campActivity` и всех остальных числовых полей в `core/db/social_repo.py` и `client/api/raids.py` так, чтобы ни один `dict` / `list` / `None` / невалидный тип из живого API больше не ронял пакетное сохранение кандидатов.

**Жесткие ограничения и правила безопасности:**
- **Не трогать клиентский Mini App и `version.json`:** файлы `web/static/*`, `core/version.py` и `version.json` в этой задаче не изменяются.
- **Никакого ослабления антибан-лимитов:** не менять `OutreachRateGuard` и суточные лимиты отправки заявок в друзья.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания БД, кэша, воркеров и внутренней архитектуры (обязательно проверить `test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Сверка структуры `campActivity` и аудит числовых преобразований
- Проверить в `parsed_js/bundle.js` и в существующем коде (`core/db/social_repo.py`, `client/api/raids.py`), какую именно структуру имеет `campActivity` (например, `{"total": ..., "score": ..., "points": ..., "count": ...}` или вложенные метрики по дням/сходнякам).
- Провести аудит **всех** вызовов `int(...)` и `float(...)` в:
  - `bulk_upsert_tracked_candidates` и `upsert_tracked_candidate` (`core/db/social_repo.py`);
  - `_extract_guild_members`, `scan_active_guilds`, `sync_weekly_top_and_achievements` и `run_discovery_cycle` (`client/api/raids.py`).

### 1.2. Безопасный парсер типов (`_safe_int`, `_extract_camp_activity`)
- Реализовать в `core/db/social_repo.py` (и переиспользовать при необходимости в `client/api/raids.py`) детерминированные хелперы:
  - `_safe_int(val, default=0) -> int`: безопасно преобразует `int`, `float`, числовые строки (включая пробелы/разделители), возвращает `default` для `None`, `bool`, `dict`, `list` и невалидных строк без выброса `TypeError`/`ValueError`.
  - `_extract_camp_activity(raw) -> int`:
    - если `campActivity` / `camp_activity` - число или числовая строка -> `_safe_int(...)`;
    - если `dict` -> извлекает реальное числовое поле согласно структуре из `parsed_js/bundle.js` (с безопасным fallback по числовым ключам вроде `total`, `points`, `score`, `value`, `count`, `activity` или сумме числовых значений, если структура агрегированная, иначе `0`);
    - никогда не выбрасывает `TypeError`.
- Применить `_safe_int` и `_extract_camp_activity` ко всем полям в `bulk_upsert_tracked_candidates` (`user_id`, `authority`, `level`, `biceps`, `talents`, `poison_damage`, `total_damage`, `guild_id`, `camp_activity` и др.) и в `client/api/raids.py`.
- Добавить изоляцию на уровне отдельного элемента внутри `bulk_upsert_tracked_candidates`: один некорректный элемент (например, без валидного `user_id`) аккуратно пропускается с debug-логом и не срывает сохранение остальных игроков в батче.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/db/social_repo.py` - добавление `_safe_int` и `_extract_camp_activity`, защита всех преобразований в `bulk_upsert_tracked_candidates` (и `upsert_tracked_candidate` при необходимости).
- `client/api/raids.py` - аудит и защита преобразований полей участников бригад и рейтингов (включая `campActivity`).
- `tests/test_global_tracked_candidates.py` и `tests/test_raids_api.py` - регрессионные тесты на `campActivity` в виде `dict` и смешанные типы полей.
- `RELEASE_NOTES.md` - нейтральная пользовательская заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Защищенный разбор батча в `bulk_upsert_tracked_candidates`
```text
Входящий элемент raw (из бригады / топа / рейтинга):
  ├── user_id = _safe_int(raw.get("userId") or raw.get("user_id") or raw.get("id"))
  │     └── Если user_id <= 0 -> пропустить элемент (не ронять весь батч)
  ├── camp_act = max(0, _extract_camp_activity(raw.get("campActivity") or raw.get("camp_activity")))
  ├── authority / level / biceps / talents / guild_id -> _safe_int(..., 0)
  └── Пакетный upsert в PostgreSQL 18 без TypeError и ValueError
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена обработка данных участников бригад при автоматическом обновлении списка игроков.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_global_tracked_candidates.py`, `tests/test_raids_api.py`):**
   - `bulk_upsert_tracked_candidates` корректно сохраняет игроков, когда `campActivity` передан как `dict` (как в реальной структуре из `bundle.js`, так и пустой `{}`), как `None`, как строка и как `int` - `0` исключений `TypeError`.
   - `scan_active_guilds` с ответом бригады, содержащим `campActivity: {...}` у участников, успешно сохраняет всех участников в БД и продвигает курсор.
   - При наличии одного битого элемента в батче (например, `userId: None` или `authority: {"bad": 1}`) остальные валидные игроки из батча сохраняются без ошибки.
   - Нейтральность `RELEASE_NOTES.md`: прогон `test_release_notes_neutral_and_admin_zero_emoji`.
2. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -v tests/test_global_tracked_candidates.py tests/test_raids_api.py tests/test_friend_outreach_worker.py` -> `0 failed`, `0 errors`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Проверка структуры `campActivity` и аудит `social_repo.py` / `raids.py`**:
  - Проверить формат `campActivity` в `parsed_js/bundle.js` и в `core/db/social_repo.py`.
  - Найти все небезопасные `int(...)` / `float(...)` в пайплайне discovery (`social_repo.py`, `raids.py`).
- [ ] **Шаг 2. Реализация `_safe_int` / `_extract_camp_activity` и исправление батч-апсерта**:
  - Защитить `bulk_upsert_tracked_candidates` и `client/api/raids.py` от `dict`/`list`/`None` в числовых полях.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `web/static/*`, `core/version.py` и `version.json`.
- [ ] **Шаг 3. Тесты и финальная верификация**:
  - Добавить регрессионные тесты на `campActivity: dict` и битые поля в `tests/test_global_tracked_candidates.py` и `tests/test_raids_api.py`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете указать: 1) точную структуру `campActivity` из `bundle.js`, 2) список защищенных полей, 3) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_global_tracked_candidates.py tests/test_raids_api.py tests/test_friend_outreach_worker.py
python -m pytest -q tests/
git status --short
```