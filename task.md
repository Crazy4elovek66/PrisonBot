# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СОБЫТИЙНАЯ ЛОГИКА АВТО-РУКОПАШКИ ПО БОССАМ СО СБРОСОМ КД НА КАЖДЫЙ НОВЫЙ БОЙ И ОТКАЗОМ ОТ ПУСТОГО ОПРОСА `/api/boss/weapons`

Ты выступаешь в роли Senior Principal Backend инженера (Python / AsyncIO / FastAPI / APScheduler / Pytest).

После устранения 1-секундной петли ретраев `boss_melee_hit` ошибки `4xx`/`429` полностью пропали, но вскрылся корневой баг расчета перезарядки рукопашных ударов в `BossWorker`:
- В игре перезарядка 4 рукопашных ударов (`punchChest`, `kickBalls`, `pokeEyes`, `kneeEar`) действует **строго в рамках текущего активного боя** - при старте каждого нового боя КД всех 4 ударов сбрасывается.
- Сейчас `BossWorker` берет `lastTime` последнего удара из `/api/boss/weapons` и считает от него глобальный КД (~8 часов) без привязки к текущему бою. В результате после ударов в предыдущем бою (`07:00:59`), когда стартовал новый бой (`11:22:20`, «Хирург»), в WebApp все 4 удара отображаются как **`Готов!`**, а `BossWorker` на каждом 12-секундном тике продолжает дергать `GET /api/boss/weapons`, вычисляет остаток старого КД (`~8963s`) и вообще не наносит удары[cite: 16, 19, 20].

Твоя задача - перевести авто-рукопашку в `BossWorker` на точную событийную модель с привязкой к текущему бою (`sessionId` / времени старта боя): сразу при старте нового боя наносить все 4 готовых удара, фиксировать точное время перезарядки каждого удара внутри этого боя, и **не опрашивать** `/api/boss/weapons` и не пытаться бить каждые 12 секунд до наступления ближайшего КД или смены боя.

**Жесткие ограничения и правила безопасности:**
- **НЕ трогать** боковое меню (`#drawer` / `#sidebar`) и пользовательский WebApp UI без прямой необходимости (если расчет в `web/routes.py` / `web/static/app.js` уже показывает `Готов!` корректно - использовать его как эталон для `BossWorker`).
- **Конфиденциальность `RELEASE_NOTES.md`**: строго нейтральный текст с `<!-- bump: patch -->` без упоминания админ-панели, телеметрии или логов.
- **НЕ редактировать** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SFTP-деплой на VPS.
- Во всех строках, коде, логах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Единый и точный расчет КД рукопашки строго в рамках текущего боя:**
   - Сверить точный контракт полей `/api/boss/bootstrap`, `/api/boss/check-session`, `/api/boss/weapons` и `/api/boss/hit` (в `parsed_js/bundle.js`, `client/api/boss.py`, `web/routes.py` и `web/static/app.js` - там, где WebApp уже корректно определяет статус **`Готов!`** на новом бое[cite: 20]).
   - Учесть главное правило игры: **при каждом новом бое КД всех 4 рукопашных ударов сбрасывается**. Если `lastTime` удара в `/api/boss/weapons` относится к прошлому бою (`lastTime < current_fight_started_at`) либо отсутствует - удар считается **готовым прямо сейчас** (`remaining = 0`).
2. **Мгновенная серия ударов сразу после начала боя:**
   - Как только `BossWorker` обнаруживает новый активный бой (сменился `session_key` боя либо только что успешно отработал `boss_auto_summon`), он немедленно сбрасывает все кэшированные КД и локальные backoff-таймеры прошлого боя, один раз запрашивает актуальное состояние оружия (если нужно), сразу наносит все готовые рукопашные удары и сохраняет точный `next_ready_at` по каждому из 4 ударов.
3. **Ноль пустых запросов `/api/boss/weapons` и попыток ударов во время ожидания КД:**
   - Пока бой остается тем же (`session_key` не менялся) и до ближайшего готового удара остается время (`now < min(next_ready_at)`), 12-секундные тики `BossWorker.run_cycle()` **не дергают** `GET /api/boss/weapons`, **не вызывают** `trigger_auto_melee()` и **не спамят** в логи строками «удар на КД» каждые 12 секунд[cite: 19].
   - Вместо поллинга планировщик ставит точный таймер пробуждения (`on_melee_reschedule` / `reschedule_boss_melee_in`) на `min(next_ready_at) + 1.5s` (и только если это время меньше времени окончания текущего боя).
   - Когда таймер КД срабатывает (`now >= min(next_ready_at)`), воркер просыпается, разово проверяет `/api/boss/weapons`, пробивает ставшие готовыми удары и снова уходит в тихое ожидание следующего ближайшего КД.
4. **Сохранение анти-спам защиты без самоблокировки между боями:**
   - Защита от `429 Too Many Requests` (глобальный backoff `>= 60s`), мгновенный выход при завершенном бое (`currentHp <= 0` / `400` «бой завершен») и per-weapon backoff при отказе `400` должны сохраниться, но per-weapon reject backoff обязан быть **привязан к `session_key` текущего боя** и мгновенно очищаться при старте нового боя.

---

## 2. КОНФИГУРАЦИЯ

### Файлы под анализ и доработку
- Боевой воркер и логика рукопашки: `workers/boss_worker.py`.
- Клиент боссов (формат ответов `/api/boss/bootstrap`, `/api/boss/weapons`, `/api/boss/hit`): `client/api/boss.py`.
- Планировщик точного пробуждения рукопашки: `core/scheduler.py`.
- Эталонный расчет готовности рукопашки для сверки контракта: `parsed_js/bundle.js`, `web/routes.py`, `web/static/app.js`.
- Заметки релиза: `RELEASE_NOTES.md` (`<!-- bump: patch -->`, строго нейтральный текст).
- Автотесты: `tests/test_boss_worker.py`, `tests/test_realtime_scheduler.py`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Сверка игрового контракта КД (обязательный шаг перед кодом)
Проверить в `parsed_js/bundle.js`, `web/routes.py` и `web/static/app.js`:
1. Какие поля возвращают `/api/boss/bootstrap` (или `/api/boss/check-session`) для идентификации конкретного боя (`sessionId` / `fightId` / `battleId`, `bossId`, `startedAt` / `createdAt` / `endTime` / `expiresAt` / `remainingSeconds` / `durationSeconds`).
2. Какие поля возвращает `/api/boss/weapons` для 4 рукопашных ударов (`punchChest`, `kickBalls`, `pokeEyes`, `kneeEar`): `lastTime` / `lastPunchChestTime` / `cooldownSeconds` / `readyAt` / `remainingSeconds` / `isReady` и как именно WebApp-фронтенд вычисляет зеленый статус **`Готов!`**[cite: 20].
3. Что возвращает ответ `POST /api/boss/hit` (возвращает ли он обновленное время удара, КД или оставшееся HP босса).

### 3.2. Вычисление `session_key` и времени старта текущего боя (`workers/boss_worker.py`)
Добавить детерминированные хелперы в `workers/boss_worker.py`:
1. `_extract_fight_session_key(session_data: dict) -> Optional[str]`:
   - Приоритетно берет уникальный ID боевой сессии (`sessionId` / `fightId` / `battleId` / `id` боя).
   - Если явного ID нет - формирует стабильный составной ключ из `bossId` + `mode` + округленного времени старта/окончания боя (`startedAt` или `endTime`), чтобы смена боя всегда гарантированно меняла `session_key`.
2. `_extract_fight_started_at(session_data: dict, now_utc: datetime) -> Optional[datetime]`:
   - Читает `startedAt` / `createdAt` / `startTime` из данных боя.
   - Если сервер отдает только `endTime` / `expiresAt` и длительность боя (например, 8 часов = `28800s` или из `durationSeconds`), вычисляет `fight_started_at = end_time - fight_duration`.
3. `compute_melee_weapon_cooldowns(weapons_data: dict, fight_started_at: Optional[datetime], now_utc: datetime, ...) -> Dict[str, float]`:
   - Возвращает словарь `{weapon: remaining_seconds}` для всех 4 рукопашных ударов, точно воспроизводя логику игры и WebApp:
     - если сервер явно отдает флаг готовности (`ready == True` или `cooldownRemaining <= 0` в рамках текущей сессии) -> `0.0`;
     - если используется `lastTime`: если `lastTime` отсутствует **или** `lastTime < fight_started_at - timedelta(seconds=5)` (удар был в прошлом бою!) -> **`0.0` (удар готов немедленно!)**;
     - если `lastTime >= fight_started_at - timedelta(seconds=5)` -> вычисляет точный остаток `max(0.0, (lastTime + weapon_cooldown) - now_utc)` с реальной длительностью КД этого удара из ответа сервера / конфига игры.

### 3.3. Состояние текущего боя и сброс КД при смене боя (`BossWorker`)
Ввести в `BossWorker` чистую привязку состояния рукопашки к активному бою:
- `self._active_melee_session_key: Optional[str] = None`
- `self._melee_synced_session_key: Optional[str] = None`
- `self._melee_next_ready_at: Dict[str, datetime] = {}` (точное UTC-время следующей готовности каждого из 4 ударов **в текущем бою**)
- `self._melee_reject_session_key: Optional[str] = None`
- `self._melee_reject_until: Dict[str, float] = {}` (monotonic backoff при отказе `400`, действителен **только** пока `_melee_reject_session_key == current_session_key`)
- `self._melee_rate_limit_until: float = 0.0` (глобальный backoff только при HTTP `429`)

Правила переходов:
1. **Сброс при смене или завершении боя (`_reset_melee_fight_state(new_session_key=None)`):**
   - Если бой неактивен (`active=False` или `currentHp <= 0`): очистить все 5 полей (`_active_melee_session_key = None`, `_melee_synced_session_key = None`, `_melee_next_ready_at.clear()`, `melee_ready_at.clear()`, `_melee_reject_until.clear()`).
   - Если активен **новый** бой (`current_session_key != self._active_melee_session_key`):
     - вызвать `_reset_melee_fight_state(current_session_key)` - все КД и reject-таймеры старого боя мгновенно сбрасываются;
     - сразу в этом же цикле выполнить `trigger_auto_melee(...)` (без ожидания следующего тика).
   - После успешного `boss_auto_summon`: немедленно сбросить состояние прошлого боя и запустить рукопашку по свежепризванному боссу сразу в том же цикле (или через немедленный вызов `trigger_auto_melee`).
2. **Тихое ожидание КД без поллинга `/api/boss/weapons`:**
   - В `run_cycle()` при активном бое и включенном `boss_auto_melee`:
     - если `current_session_key == self._melee_synced_session_key` AND `not force_manual`:
       - проверить `earliest_ready_at = min(self._melee_next_ready_at.values())` (с учетом только активных ударов);
       - если `now_utc < earliest_ready_at` (все 4 удара на КД в текущем бою):
         - **НЕ вызывать `GET /api/boss/weapons` и НЕ вызывать `trigger_auto_melee()`!**
         - Один раз убедиться, что в планировщике запланировано пробуждение на `(earliest_ready_at - now_utc) + 1.5s` (если оно наступит раньше окончания боя), и спокойно завершить проверку рукопашки без лишнего шума в логах.
     - если `current_session_key != self._melee_synced_session_key` (новый бой / первый проход после рестарта) ИЛИ `now_utc >= earliest_ready_at` (подошел КД хотя бы одного удара) ИЛИ `force_manual`:
       - выполнить `trigger_auto_melee(...)`: запросить `GET /api/boss/weapons`, вычислить `remaining` по `compute_melee_weapon_cooldowns(...)`, пробить все удары с `remaining <= 0` (и не заблокированные `_melee_reject_until` в рамках этого боя), обновить `self._melee_next_ready_at[w]` для всех 4 ударов, выставить `self._melee_synced_session_key = current_session_key` и поставить ровно один точный таймер пробуждения на следующий `min(self._melee_next_ready_at)`.
3. **Обработка ответов и ошибок `boss_melee_hit`:**
   - **Успешный удар (`200 OK`):** обновить `self._melee_next_ready_at[w] = now_utc + weapon_cooldown` (или из ответа сервера, если возвращается точный таймер), очистить `_melee_reject_until.pop(w, None)`. Если после удара `remainingHp <= 0` - немедленно выйти из цикла рукопашки (босс убит).
   - **HTTP `429`:** немедленно `break`, `self._melee_rate_limit_until = time.monotonic() + max(60.0, retry_after)`, запланировать пробуждение не раньше окончания backoff.
   - **HTTP `400` / `404` / `409` или `success: False`:**
     - если сервер сообщает, что бой завершен / босс мертв / нет активного боя -> немедленно `break` и `_reset_melee_fight_state(None)`;
     - если отказ по КД конкретного удара -> разово перечитать `/api/boss/weapons`, пересчитать `remaining` по `compute_melee_weapon_cooldowns(...)` (с фоллбэком `max(remaining, 120.0)`), записать в `_melee_next_ready_at[w]` и `_melee_reject_until[w]` **только для текущего `session_key`**.
4. **Перепланирование (`core/scheduler.py`):**
   - Проверить `SchedulerController.reschedule_boss_melee_in(seconds)`: не сбрасывать уже стоящую корректную отложенную задачу на ту же цель при каждом 12-секундном тике, сохранять минимальный защитный порог `>= 5.0s` и отменять ожидающий таймер рукопашки, если бой завершился или сменился на новый.

### 3.4. Нейтральный `RELEASE_NOTES.md`
Обновить `RELEASE_NOTES.md` строго нейтральным текстом с `<!-- bump: patch -->`:
```markdown
<!-- bump: patch -->
Исправлен расчет перезарядки рукопашных ударов при смене боя с боссом и оптимизировано ожидание откатов без лишних запросов.
```

---

## 4. ТЕСТИРОВАНИЕ

Добавить и обновить тесты в `tests/test_boss_worker.py` (и при необходимости `tests/test_realtime_scheduler.py`):

1. **Сброс КД при новом бое (воспроизведение реального бага «Хирурга»):**
   - `/api/boss/weapons` возвращает `lastTime = 07:00:59` (из прошлого боя), а текущий активный бой (`sessionId=202`) стартовал в `11:22:20` (сейчас `12:31:26`, `currentHp > 0`).
   - Проверить, что `BossWorker` распознает все 4 удара как **готовые немедленно** и наносит 4 удара `boss_melee_hit` в первом же цикле (а не ставит их в 2.5-часовой КД).
2. **Мгновенный сброс локальных КД и reject-таймеров при смене `sessionId`:**
   - В бою `sessionId=100` все 4 удара нанесены (и один из них получил `400` с `_melee_reject_until`).
   - На следующем тике начинается бой `sessionId=101` (или вызывается `boss_auto_summon`).
   - Проверить, что все таймеры боя `100` мгновенно сброшены и по бою `101` сразу наносятся все 4 удара.
3. **Отсутствие поллинга `/api/boss/weapons` во время ожидания КД в текущем бою:**
   - В бою `sessionId=101` все 4 удара нанесены, ближайший КД через 1 час.
   - Запустить `run_cycle()` еще 3 раза подряд в рамках того же боя `sessionId=101` до наступления КД.
   - Проверить, что за эти 3 повторных тика сделано **0 вызовов** `GET /api/boss/weapons` и **0 вызовов** `boss_melee_hit`, а `on_melee_reschedule` получил точное время ожидания до ближайшего КД.
4. **Пробуждение точно по истечении КД:**
   - Перевести время (или `self._melee_next_ready_at["punchChest"]`) в прошлое при том же `sessionId=101`.
   - Запустить цикл -> `BossWorker` делает 1 запрос к `/api/boss/weapons`, бьет готовым `punchChest`, не трогает остальные 3 удара на КД и планирует следующее пробуждение.
5. **Сохранение анти-спам защиты:**
   - `429 Too Many Requests` немедленно прерывает серию и ставит backoff `>= 60s`.
   - `400` («бой завершен») немедленно прерывает серию и сбрасывает состояние боя.
   - `RELEASE_NOTES.md` нейтральный (`<!-- bump: patch -->`), 0 упоминаний админ-панели.
   - Полный `python -m pytest -q tests/` - `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Сверка игрового контракта КД (`parsed_js/bundle.js`, `web/routes.py`, `web/static/app.js`, `client/api/boss.py`, `workers/boss_worker.py`)**:
  - Установить точные поля `sessionId` / `startedAt` / `endTime` боя и поля КД 4 рукопашных ударов из `/api/boss/weapons`, по которым WebApp корректно показывает **`Готов!`**[cite: 20].
  - Зафиксировать в отчете найденное расхождение между старой логикой `BossWorker` и реальным контрактом игры.
- [ ] **Шаг 2. Переработка авто-рукопашки в событийную модель (`workers/boss_worker.py`, `core/scheduler.py`)**:
  - Реализовать `_extract_fight_session_key`, `_extract_fight_started_at`, `compute_melee_weapon_cooldowns` со сбросом КД на каждый новый бой (`lastTime < fight_started_at` -> готов).
  - Привязать `_melee_next_ready_at` и `_melee_reject_until` к `session_key` текущего боя с автоматическим сбросом при смене/завершении боя и сразу после `boss_auto_summon`.
  - Убрать повторные запросы к `GET /api/boss/weapons` и попытки ударов на 12-секундных тиках, пока все 4 удара текущего боя находятся на КД; планировать пробуждение точно к `min(next_ready_at) + 1.5s`.
- [ ] **Шаг 3. Регрессионные тесты и нейтральный `RELEASE_NOTES.md` (`tests/test_boss_worker.py`, `RELEASE_NOTES.md`)**:
  - Покрыть тестами все 5 сценариев (старый `lastTime` из прошлого боя, смена `sessionId`, 0 лишних вызовов `/api/boss/weapons` на КД, пробуждение по КД, `429` и завершенный бой).
  - Обновить `RELEASE_NOTES.md` нейтральным текстом с `<!-- bump: patch -->`.
  - Прогнать `python -m pytest -q tests/` (`0 failed`), очистить `.pytest_cache` / `__pycache__`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести найденную формулу КД из игры, подтверждение прохождения тестов и рекомендованное нейтральное commit-сообщение.

### Команды верификации

```bash
python -m pytest -v tests/test_boss_worker.py tests/test_realtime_scheduler.py tests/test_boss_context_and_notif_validation.py
python -m pytest -q tests/
git status --short
```