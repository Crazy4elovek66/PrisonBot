# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ТОЧЕЧНАЯ ПОЛИРОВКА 4 МЕЛКИХ ДЕФЕКТОВ ИЗ БОЕВОГО СЛЕПКА (`v3.18.2`) БЕЗ ИЗМЕНЕНИЯ БАЗОВОЙ ЛОГИКИ

Ты выступаешь в роли Senior Backend Python инженера (Python 3.10/3.11 / FastAPI / SQLAlchemy 2.0 / PostgreSQL 18 / Pytest).

По результатам анализа боевого диагностического слепка `v3.18.2` на VPS (`3894/3894` обогащенных игроков, `0` ошибок `429`, `CPU 0.0%`) выявлены 4 мелкие точечные шероховатости, которые засоряют `ActionLog`, предохранители и системные логи:
1. В `workers/boss/*` (докупка ключей) при незабранной награде с босса сервер возвращает `HTTP 400: Reward not claimed`, из-за чего 4 босса (Махно, Лютый, Пресс, Палыч) попадают в `boss_buy_blocklist` (`TRIPPED`) вместо того, чтобы сначала забрать зависшую награду.
2. В `workers/boss/melee.py` воркер повторно отправляет рукопашные удары (`pokeeyes`, `kickballs`), пока они еще на перезарядке (`осталось: 02:54:25` - `07:19:50`), записывая лишние ошибки `boss_melee_hit` в `ActionLog`.
3. В `client/api/raids.py` / `client/http_client.py` штатные ответы `HTTP 404 (no_active_battle)` и `HTTP 403 (forbidden)` от опционального источника `/api/dungeons/guild-damage?topN=50` каждые 10 минут пишут шумные `WARNING` в журнал.
4. В `web/app.py` при остановке сервиса в `notify_system_lifecycle("Система остановлена", ...)` не передается `version`, из-за чего второй бот присылает `Версия: -`.

Необходимо выполнить **строго минимальные, хирургические правки** по этим 4 пунктам, не меняя существующую бизнес-логику, алгоритмы призыва/боя с боссами, расписание, лимиты и антибан-защиту.

**Жесткие ограничения и правила безопасности:**
- **Никакого рефакторинга и изменения существующей логики:** трогать только конкретные 4 точки; порядок призыва боссов, лимиты трат на ключи, формулы урона, Discovery, Enrichment, `OutreachRateGuard` и все остальные воркеры остаются неизменными.
- **Сохранение всех защит `BossWorker`:** fail-closed защита покупок ключей за рубли/мыло/сахар, блок-лист на реальные ошибки (`Invalid boss or mode`, нехватка валюты и т.д.) и многопользовательская изоляция по `account_id` сохраняются в полном объеме.
- **Не трогать клиентский Mini App и `version.json`:** файлы `web/static/*`, `core/version.py` и `version.json` в этой задаче не изменяются.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания БД, кэша, админ-панели, логов, воркеров и внутренней архитектуры (обязательно проверить `test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях, текстах, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Корректная обработка `Reward not claimed` при докупке ключей (`workers/boss/summon.py` / `workers/boss_worker.py`)
- Изучить текущую ветку обработки `HTTP 400` при вызове `buy_boss_key` (попадание в `boss_buy_blocklist` с текстом `HTTP 400: Reward not claimed`).
- Если сервер вернул `HTTP 400` с признаком `reward not claimed` (регистронезависимо):
  1. Сначала выполнить безопасную попытку забрать зависшую награду через существующий механизм `claim_boss_reward` (точно так же, как это уже делает `workers/boss/rewards.py`).
  2. Если награда успешно забрана -> **не добавлять** босса в `boss_buy_blocklist` (и не писать ошибку `boss_buy_circuit_breaker`), чтобы на следующей итерации/повторной попытке докупка ключа прошла штатно.
  3. Если забрать награду не удалось -> применить прежний fail-closed механизм (`boss_buy_blocklist`), не нарушая существующую защиту от цикличных списаний.
- Все остальные `HTTP 400` (например `Invalid boss or mode`, `Not enough ...`) продолжают работать строго как раньше (моментальный блок-лист без изменений).

### 1.2. Устранение холостых ударов рукопашки на перезарядке (`workers/boss/melee.py`)
- Изучить, откуда `workers/boss/melee.py` берет таймеры перезарядки `pokeeyes`, `kickballs`, `kneeear`, `punchchest` и почему удар отправляется, когда на сервере осталось `2-7 часов` перезарядки.
- Исправить точечно, не меняя логику выбора и приоритета ударов:
  1. Проверить парсинг полей перезарядки из ответа `/api/boss/bootstrap` (единицы измерения, часовой пояс, имена ключей в актуальном ответе игры).
  2. Если сервер все же вернул ответ `{"success": false, "message": "Перезарядка <skill> (осталось: HH:MM:SS)"}`: распарсить остаток времени `HH:MM:SS` и зафиксировать локальный cooldown для `(account_id, skill)` (в памяти воркера / `StateHub`), чтобы бот **не дергал** этот удар повторно до истечения перезарядки и не засорял `ActionLog` повторяющимися ошибками.
  3. При успешном ударе обновлять cooldown как раньше.

### 1.3. Понижение шумных `404`/`403` от `/api/dungeons/guild-damage` до `DEBUG` (`client/http_client.py`, `client/api/raids.py`)
- В `client/api/raids.py` (при вызове `get_dungeon_guild_damage`) и/или в `client/http_client.py` (через опциональный флаг вроде `quiet_statuses=(403, 404)` на методе `get`, если это чисто и не ломает существующие сигнатуры и тесты) сделать так, чтобы ожидаемые ответы `404 (no_active_battle)` и `403 (forbidden)` на `/api/dungeons/guild-damage` логировались на уровне `DEBUG`, а не `WARNING`.
- Для всех остальных эндпоинтов логирование `403`/`404` в `client/http_client.py` остается без изменений.

### 1.4. Версия в уведомлении остановки сервиса (`web/app.py`)
- В `web/app.py` внутри `lifespan` при вызове `notify_system_lifecycle("Система остановлена", ...)` передать актуальную версию `version=ver` (так же, как она уже передается в `notify_system_lifecycle("Система запущена", version=ver, ...)`), чтобы второй бот присылал `Версия: 3.18.2` вместо `Версия: -`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `workers/boss/summon.py` (и/или `workers/boss_worker.py`) - точечная обработка `Reward not claimed` через предварительный claim награды без ложного срабатывания `boss_buy_blocklist`.
- `workers/boss/melee.py` - корректный учет перезарядки рукопашных ударов и парсинг `Перезарядка <skill> (осталось: HH:MM:SS)`.
- `client/http_client.py` и `client/api/raids.py` - тихий `DEBUG`-лог для ожидаемых `403`/`404` на `/api/dungeons/guild-damage`.
- `web/app.py` - передача `version=ver` в `notify_system_lifecycle("Система остановлена", ...)`.
- `tests/test_boss_auto_buy_keys_fix.py`, `tests/test_boss_worker.py`, `tests/test_raids_api.py`, `tests/test_admin_observer.py` - точечные регрессионные тесты на каждый из 4 пунктов.
- `RELEASE_NOTES.md` - нейтральная пользовательская заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Схема точечных исправлений (без изменения базовой логики)
```text
1. buy_boss_key -> HTTP 400 "Reward not claimed":
   └── Попытка claim_boss_reward() -> при успехе не триппить boss_buy_blocklist; при неуспехе -> штатный blocklist
2. boss_melee_hit -> "Перезарядка <skill> (осталось: HH:MM:SS)":
   └── Запомнить cooldown до now + parsed_seconds для (account_id, skill) -> 0 повторных холостых ударов до отката
3. GET /api/dungeons/guild-damage -> 403 / 404:
   └── Логировать на уровне DEBUG вместо WARNING (остальные маршруты без изменений)
4. web/app.py lifespan shutdown:
   └── notify_system_lifecycle("Система остановлена", version=ver, authorized_accounts=..., active_accounts=...)
```

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Улучшена обработка перезарядки ударов и получения наград на боссах.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Точечные регрессионные тесты (4 проверки):**
   - `Reward not claimed` при докупке ключа: при успешном claim награды босс **не** попадает в `boss_buy_blocklist`; при других `HTTP 400` (`Invalid boss or mode`) блок-лист срабатывает как раньше.
   - Рукопашка на перезарядке (`pokeeyes` / `kickballs`): после ответа `Перезарядка pokeeyes (осталось: 02:54:25)` следующий цикл `BossWorker` пропускает этот удар (0 повторных HTTP-запросов и 0 новых ошибок в `ActionLog`) до истечения таймера; аккаунты изолированы по `account_id`.
   - `/api/dungeons/guild-damage` при `404` / `403`: в `caplog` нет записей уровня `WARNING` для этого маршрута, discovery продолжает работу штатно.
   - `web/app.py` shutdown: в `notify_system_lifecycle("Система остановлена", ...)` передается `version=ver` (не `None` и не `"-"`).
   - Нейтральность `RELEASE_NOTES.md`: прогон `test_release_notes_neutral_and_admin_zero_emoji`.
2. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -v tests/test_boss_auto_buy_keys_fix.py tests/test_boss_worker.py tests/test_raids_api.py tests/test_admin_observer.py` -> `0 failed`, `0 errors`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Точечный анализ 4 мест в коде**:
  - Проверить `workers/boss/summon.py` / `workers/boss/rewards.py`, `workers/boss/melee.py`, `client/http_client.py` + `client/api/raids.py`, `web/app.py`.
- [ ] **Шаг 2. Минимальные правки без изменения базовой логики**:
  - Реализовать ровно 4 исправления из раздела `1`, не затрагивая клиентский Mini App (`web/static/*`), `core/version.py` и `version.json`.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
- [ ] **Шаг 3. Регрессионные тесты и финальная верификация**:
  - Добавить 4 точечных теста и прогнать целевой и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете кратко описать каждое из 4 исправлений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_boss_auto_buy_keys_fix.py tests/test_boss_worker.py tests/test_raids_api.py tests/test_admin_observer.py
python -m pytest -q tests/
git status --short
```