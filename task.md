# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СНИЖЕНИЕ ЧАСТОТЫ `429` ПРИ СЛИВЕ ЭНЕРГИИ В `PrisonWorker` И ПОНИЖЕНИЕ ЛОГА `HTTP 400` ДЛЯ `/api/interaction/perform`

Ты выступаешь в роли Senior Backend Python инженера (Python 3.10/3.11 / SQLAlchemy 2.0 / PostgreSQL 18 / Asyncio / Pytest).

По результатам разбора боевого лога (`prisonbot-logs-2026-12-05T21-04-39.txt`) после выката `v3.18.4` выявлены две точечные причины лишнего шума и алертов:
1. В `workers/prison_worker.py` при сливе энергии подряд (`POST /api/player/prison/<id>/work`) интервал между запросами оказывается слишком коротким (`~0.47-0.65с`), из-за чего игровой API возвращает `429 Too Many Requests` (`Too many requests. Slow down.`), а воркер логирует это как `[ERROR]`, провоцируя ложные алерты в Telegram при рабочем ретрае через 15 секунд.
2. В `workers/routine_worker.py` (и любом другом месте вызова `POST /api/interaction/perform` для авто-взаимодействий «Качать бицуху» / «Кидать дрожжи») штатный игровой ответ `HTTP 400` (`Ты уже сегодня качнул бицуху этому игроку` / `Ты уже подкинул дрожжей этому игроку сегодня`) пишет повторяющиеся `[WARNING]` в `client.http_client`.

Необходимо выполнить **строго точечные правки** по этим двум пунктам, не меняя логику выбора тюрем, расчетов энергии, авто-взаимодействий, `OutreachRateGuard`, клиентский Mini App и `version.json`.

**Жесткие ограничения и правила безопасности:**
- **Минимальное вмешательство:** трогать только `workers/prison_worker.py`, вызов `/api/interaction/perform` (например, в `workers/routine_worker.py` / соответствующем методе API-клиента), регрессионные тесты и `RELEASE_NOTES.md`.
- **Сохранение корректной логики слива энергии:** оставить существующий механизм повторного цикла / переноса остатка энергии при нехватке энергии или временном ограничении запроса, просто задав более бережную паузу между последовательными вызовами `/work` (`~1.2с`, с учетом уже существующего `GameHttpClient` rate-limiter) и не логируя транзиентный `429` с ретраем как тяжелый `[ERROR]`.
- **Не трогать клиентский Mini App и `version.json`:** файлы `web/static/*`, `core/version.py` и `version.json` не изменяются.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания БД, кэша, воркеров, API-эндпоинтов, логов и внутренней архитектуры (обязательно проверить `test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях, текстах, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Бережная пауза между ходками и корректный уровень лога при `429` в `workers/prison_worker.py`
- Проверить цикл выполнения ходок (`POST /api/player/prison/<id>/work`) и обработку `HTTPStatusError` (`429`) в `workers/prison_worker.py`:
  1. Между последовательными вызовами ходок в рамках цикла слива энергии добавить мягкую паузу (`~1.2с`), чтобы снизить вероятность `429 Too Many Requests` со стороны игрового сервера.
  2. Если при выполнении ходки получен `429 Too Many Requests`, логировать это на уровне `WARNING` (а не `ERROR`), сохраняя штатный механизм повторного запуска/дослива остатка энергии. Другие HTTP-ошибки (например `5xx` или `401`/`403`) оставлять с прежним уровнем логирования.

### 1.2. Тихий `DEBUG`-лог для штатного `HTTP 400` на `/api/interaction/perform`
- Найти вызов `/api/interaction/perform` при массовых/рутинных взаимодействиях (`routine_worker.py` / API-клиент).
- Передать `quiet_statuses=(400,)` (по аналогии с `quiet_statuses=(403, 404)` в `client/http_client.py`), чтобы штатные отказы «уже сегодня качнул бицуху / подкинул дрожжей» уходили в `DEBUG` вместо спама `WARNING` в логах.
- Проверить, что сам подсчет успешно выполненных действий (`выполнено=...`) и остальная логика цикла взаимодействий не меняются.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `workers/prison_worker.py` - пауза между ходками (`~1.2с`) и `WARNING` вместо `ERROR` при транзиентном `429` на `/work`.
- `workers/routine_worker.py` (и/или API-клиент для `/api/interaction/perform`) - `quiet_statuses=(400,)` на вызове `/api/interaction/perform`.
- `tests/test_prison_worker.py` и `tests/test_routine_worker.py` (или соответствующие существующие тесты воркеров) - регрессионные тесты.
- `RELEASE_NOTES.md` - нейтральная пользовательская заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Схема точечных исправлений
```text
1. workers/prison_worker.py:
   └── Между последовательными /work -> пауза ~1.2с
   └── При HTTP 429 -> logger.warning(...) вместо logger.error(...) + штатный ретрай/дослив
2. /api/interaction/perform (рутинные взаимодействия):
   └── quiet_statuses=(400,) -> штатный отказ "уже сегодня" пишется в DEBUG, а не в WARNING
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Повышена плавность выполнения ходок и уменьшен лишний шум в журнале при ежедневных взаимодействиях.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты:**
   - В тестах `PrisonWorker`: при серии ходок выдерживается пауза между запросами (`~1.2с`), а при ответе `429 Too Many Requests` пишется `WARNING` (не `ERROR`), после чего цикл корректно планирует дослив остатка энергии.
   - В тестах рутинных взаимодействий (`/api/interaction/perform`): при ответе `HTTP 400` («уже сегодня...») в `caplog` нет записей уровня `WARNING` от `client.http_client`, а счетчик выполненных действий и работа воркера сохраняются как раньше.
   - Нейтральность `RELEASE_NOTES.md`: прогон `test_release_notes_neutral_and_admin_zero_emoji`.
2. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -v tests/test_prison_worker.py tests/test_routine_worker.py` -> `0 failed`, `0 errors`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Точечный анализ `prison_worker.py` и места вызова `/api/interaction/perform`**:
  - Найти цикл ходок и обработку `429` в `workers/prison_worker.py`, а также вызов `/api/interaction/perform` в `workers/routine_worker.py` / клиенте.
- [ ] **Шаг 2. Минимальные правки и обновление `RELEASE_NOTES.md`**:
  - Добавить паузу `~1.2с` между ходками и `logger.warning` при `429` в `workers/prison_worker.py`.
  - Добавить `quiet_statuses=(400,)` на вызове `/api/interaction/perform`.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `web/static/*`, `core/version.py` и `version.json`.
- [ ] **Шаг 3. Регрессионные тесты и финальная верификация**:
  - Добавить тесты на паузу/429 в `PrisonWorker` и на `quiet_statuses=(400,)` при `/api/interaction/perform`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете кратко описать оба исправления, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_prison_worker.py tests/test_routine_worker.py
python -m pytest -q tests/
git status --short
```