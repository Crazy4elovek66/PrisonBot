# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 1В - ТОНКАЯ ДОЧИСТКА ФОНОВОГО ТРАФИКА БОССОВ И КОРЕШЕЙ В РЕЖИМЕ «ЖИВОГО ЭФИРА» (С КОНФИГУРИРУЕМЫМИ ПОРОГАМИ И ЗАДЕЛОМ ПОД МНОГОПОЛЬЗОВАТЕЛЬСКОСТЬ)

Ты выступаешь в роли Senior Principal Backend & Performance архитектора (Python / AsyncIO / FastAPI / HTTPX / SQLAlchemy / Pytest).

После Фазы 1Б фоновая нагрузка на игровой API снизилась в 2.4 раза, полностью исчезли ошибки `429`/`403`, а `POST /api/auth/refresh` перешел на постоянный `HTTP/2`. Однако анализ живых логов активного боя выявил 4 точечных источника оставшегося дублирующегося трафика (~80% всех фоновых запросов).

Твоя задача - реализовать **Фазу 1В**: устранить эти 4 дублирующих механизма так, чтобы при открытом WebApp пользователь продолжал видеть максимально живой «прямой эфир» по HP босса, урону корешей, заявкам и характеристикам, а в фоне (и при масштабировании на десятки/сотни аккаунтов) трафик и пиковые залпы упали еще в 2-2.5 раза без потери ни одного игрового действия или единицы статистики.

**Жесткие ограничения и правила безопасности:**
- **Никакой «топорности» и деградации live-обновлений:** при открытой вкладке WebApp (`state_hub.has_active_subscribers(account_id) == True`) HP босса продолжает обновляться каждые `2-8` сек через `BattleWatcher` -> `StateHub` -> SSE, урон корешей обновляется каждые `15` сек, а все игровые события (удары, сбор наград, призывы, ходки, заявки) отрабатывают мгновенно.
- **Все новые интервалы вынести в `core/config.py`**, чтобы любой порог можно было легко подкрутить через `.env` без правки кода.
- **НЕ изменять** файлы фронтенда (`web/static/*`), **НЕ поднимать** `ASSET_VERSION`, **НЕ трогать** `version.json` и изолированную админ-панель `/admin`.
- **НЕ выполнять** `git commit`, `git push` и SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский патч (`<!-- bump: patch -->`).
- Во всех строках, коде, комментариях и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Устранение двойного опроса `GET /api/boss/bootstrap` между `BossWorker` и `BattleWatcher`:**
   - Сейчас во время активного боя `BattleWatcher` (каждые `2-8` сек) и `BossWorker` (каждые `12` сек) дергают `GET /api/boss/bootstrap` независимо, часто с разницей в `0.3-0.5` сек.
   - Нужно объединить их вокруг общего короткоживущего буфера `bootstrap` в `BossWorker` и перевести параллельный фоновый тик `BossWorker` при активном `BattleWatcher` в режим страховочного интервала (`BOSS_WATCHED_SAFETY_INTERVAL_SEC = 30` сек), сохраняя мгновенную реакцию `BattleWatcher` (`needs_action=True`) на готовые удары, `HP <= 0`, победу и поражение.
   - Вся live-телеметрия боя (`currentHp`, `maxHp`, `personalDamage`, `endsAt`) по-прежнему обновляется в `StateHub` на каждом тике `BattleWatcher`, сохраняя «прямой эфир» на экране без дублирования запросов.

2. **Ленивая загрузка тюрем `_fetch_prisons_safe()` в `BossWorker` (устранение залпов по 7 запросов посреди боя):**
   - Сейчас `BossWorker.run_cycle()` безусловно вызывает `_fetch_prisons_safe()` в самом начале цикла (каждые `90` сек отправляя `GET /api/prisons/all` + `6` запросов `GET /api/player/prison/1..6`), даже когда идет активный бой и оценка доступности новых боссов не выполняется.
   - Перевести вызов `_fetch_prisons_safe()` в **ленивый режим**: запрашивать данные тюрем строго тогда, когда нет активного боя и воркер действительно собирается оценивать/призывать следующего босса или запускать шаг пресета.
   - Увеличить TTL кэша `_fetch_prisons_safe()` с `90` сек до `PRISONS_EVAL_CACHE_TTL_SEC = 300` сек (при сохранении мгновенной инвалидации по флагу `dom.dirty`, когда `PrisonWorker` или пользователь завершает ходку).

3. **Умный интервальный троттлинг `GET /api/boss/friend-damage` в активном бою:**
   - В многомиллионных боях HP босса уменьшается на каждом тике (кореша бьют непрерывно), поэтому старая проверка «статичного HP» почти никогда не срабатывала, и `/api/boss/friend-damage` улетал каждые `12` сек.
   - Перевести `BossWorker.record_friends_damage(..., force=False)` на двухрежимный таймер по `boss_session_id`:
     - **открыт WebApp (`has_active_subscribers == True`):** обновление каждые `BOSS_FRIEND_DAMAGE_UI_INTERVAL_SEC = 15.0` сек (живой эфир урона корешей в реальном времени);
     - **фоновый режим (`has_active_subscribers == False`):** обновление каждые `BOSS_FRIEND_DAMAGE_BG_INTERVAL_SEC = 60.0` сек;
     - **при смене `boss_session_id`, при завершении боя (`HP <= 0` / `reward` / `defeat`) и перед сбором награды в `_claim_pending_rewards()`:** обязательный немедленный запрос (`force=True`), чтобы `100%` урона каждого кореша всегда фиксировались в `BossFriendDamageLog` и `FriendStats`.

4. **Устранение бесконечного повторного скачивания `/api/player/view/{userId}` в заявках в друзья (`client/api/social.py`):**
   - Сейчас в `get_enriched_friend_requests()` в условии дозагрузки стоит `or biceps is None`. Поскольку игровой сервер принципиально не отдает `biceps` чужих игроков в `/api/player/view/{userId}`, условие истинно всегда, а локальный кэш `_player_view_cache` живет всего `60` сек и не ограничен по размеру. В результате каждый висящий в заявках кандидат бесконечно перекачивается каждую минуту.
   - Убрать заведомо всегда истинную проверку `or biceps is None` из условия вызова `/api/player/view/{uid}` (дозагружать профиль только при реальной нехватке данных, которые `/api/player/view` может вернуть: `level == 0 or authority == 0 or obshak_info is None or tot_dmg == 0`).
   - Перевести кэш публичных профилей на общий ограниченный LRU-кэш уровня модуля (`_SHARED_PLAYER_VIEW_CACHE`, `OrderedDict`, макс `2000` записей) с TTL `PLAYER_VIEW_CACHE_TTL_SEC = 900.0` сек (15 мин) - это одновременно убирает лишние повторы для одного аккаунта и готовит общий кэш публичных профилей для будущей многопользовательской версии.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/config.py` - добавление настраиваемых порогов:
  - `BOSS_BOOTSTRAP_REUSE_TTL_SEC: float = 4.0`
  - `BOSS_WATCHED_SAFETY_INTERVAL_SEC: int = 30`
  - `PRISONS_EVAL_CACHE_TTL_SEC: float = 300.0`
  - `BOSS_FRIEND_DAMAGE_UI_INTERVAL_SEC: float = 15.0`
  - `BOSS_FRIEND_DAMAGE_BG_INTERVAL_SEC: float = 60.0`
  - `PLAYER_VIEW_CACHE_TTL_SEC: float = 900.0`
- `.env.example` - документирование новых опциональных параметров таймингов.
- `workers/boss_worker.py` - общий буфер свежего `bootstrap` между `watch_active_battle_tick()` и `run_cycle()`, ленивый вызов `_fetch_prisons_safe()`, обновленный двухрежимный троттлинг `record_friends_damage(..., force=...)` и гарантированный `force=True` перед `claim`.
- `core/scheduler.py` - перевод страховочного интервала джобы `boss_worker_{acc_id}` на `settings.BOSS_WATCHED_SAFETY_INTERVAL_SEC` при активном `BattleWatcher` (с сохранением `BOSS_FAST_INTERVAL_SEC = 12` как фоллбэка, если `BattleWatcher` не запущен).
- `client/api/social.py` - исправление условия дозагрузки в `get_enriched_friend_requests()` (убрать `or biceps is None`) и переход на общий ограниченный LRU-кэш `_SHARED_PLAYER_VIEW_CACHE` (`OrderedDict`, `max_size=2000`, TTL `settings.PLAYER_VIEW_CACHE_TTL_SEC`) + хелпер `clear_player_view_cache()`.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.
- `tests/test_performance_phase1c.py` (новый) - целевые тесты на все 4 оптимизации + проверка отсутствия регрессий по всей тестовой базе.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Общий свежий буфер `bootstrap` и согласование `BattleWatcher` + `BossWorker` (`workers/boss_worker.py`, `core/scheduler.py`)
1. В `BossWorker.__init__`:
   - Добавить поля:
     - `self._last_bootstrap_data: Optional[Dict[str, Any]] = None`
     - `self._last_bootstrap_mono: float = 0.0`
   - Добавить методы:
     - `def _store_bootstrap_cache(self, bootstrap: Dict[str, Any]) -> None`: сохраняет `dict(bootstrap)` и `time.monotonic()`, если `isinstance(bootstrap, dict)` и `bootstrap`.
     - `def invalidate_bootstrap_cache(self) -> None`: обнуляет `self._last_bootstrap_data = None` и `self._last_bootstrap_mono = 0.0`.
     - `def _get_reusable_active_bootstrap(self) -> Optional[Dict[str, Any]]`: возвращает `self._last_bootstrap_data`, **только** если:
       - `self._last_bootstrap_data` не пуст;
       - `(time.monotonic() - self._last_bootstrap_mono) < max(0.0, float(settings.BOSS_BOOTSTRAP_REUSE_TTL_SEC))`;
       - `state, battle = self._extract_battle(self._last_bootstrap_data)` дает `state in ("active", "in_progress")` и `isinstance(battle, dict)` и `cur_hp is not None and int(cur_hp) > 0`.
2. В `BossWorker._fetch_bootstrap_ready()`:
   - После успешного получения ответа от `self.api.get_bootstrap()` вызывать `self._store_bootstrap_cache(bootstrap)`.
3. В `BossWorker.run_cycle(force_manual: bool = False)`:
   - На первой итерации (`chain_idx == 0`) при `not force_manual`: сначала проверить `reused = self._get_reusable_active_bootstrap()`. Если `reused is not None`, использовать `bootstrap = reused` без лишнего HTTP-вызова.
   - В любых остальных случаях (`force_manual=True`, `chain_idx > 0`, кэш истек или статус не `active` / `HP <= 0`) делать прямой `await self._fetch_bootstrap_ready()`.
   - После любого мутирующего действия внутри цикла (удар по боссу, сбор награды, призыв нового босса, докупка ключа) вызывать `self.invalidate_bootstrap_cache()`.
4. В `core/scheduler.py`:
   - Оставить константу `BOSS_FAST_INTERVAL_SEC = 12` для обратной совместимости.
   - В `set_boss_fast_mode(active: bool)`:
     - при `target_fast == True`: сначала запустить `self._start_battle_watcher()`; если `self._battle_watcher_task is not None and not self._battle_watcher_task.done()`, выставлять страховочный интервал `boss_worker_{acc_id}` равным `max(12, int(settings.BOSS_WATCHED_SAFETY_INTERVAL_SEC))` (`30` сек), иначе `self.BOSS_FAST_INTERVAL_SEC` (`12` сек).
     - внутри `_battle_watcher_loop()`: если `tick.get("needs_action")` -> перед вызовом `await self.boss_worker.run_cycle()` сбрасывать кэш (`invalidate_bootstrap_cache()`), чтобы действие выполнялось на гарантированно свежем состоянии, а в `finally` при непредвиденной остановке `BattleWatcher` во время активного боя возвращать `boss_worker_{acc_id}` на `self.BOSS_FAST_INTERVAL_SEC` (`12` сек), чтобы мониторинг никогда не замедлялся при сбое таски!

### 3.2. Ленивая загрузка тюрем в `BossWorker` (`workers/boss_worker.py`)
1. В `BossWorker.run_cycle()`:
   - Заменить `prisons_data = await self._fetch_prisons_safe()` в начале метода на `prisons_data: Optional[Any] = None`.
   - Во всех местах внутри `run_cycle()`, где `prisons_data` реально передается в `_fetch_evaluated_bosses(...)` или используется для проверки открытых тюрем перед призывом/пресетом, добавить ленивую загрузку:
     ```python
     if prisons_data is None:
         prisons_data = await self._fetch_prisons_safe()
     ```
   - Убедиться, что во время обычного тика активного боя (когда `boss_active == True` и призыв не требуется) `_fetch_prisons_safe()` **не вызывается ни разу**.
2. В `BossWorker._fetch_prisons_safe()`:
   - Заменить захардкоженные `max_age_seconds=90.0` на `max_age_seconds=float(settings.PRISONS_EVAL_CACHE_TTL_SEC)` (`300.0` сек), сохранив проверку `not dom.dirty` (при завершении любой ходки данные по-прежнему обновляются мгновенно).

### 3.3. Двухрежимный троттлинг `record_friends_damage()` (`workers/boss_worker.py`)
1. Обновить сигнатуру `record_friends_damage(self, bootstrap: Dict[str, Any], boss_session_id: Optional[str] = None, boss_id: Optional[int] = None, *, force: bool = False) -> int`:
   - Определить `state, session_data = self._extract_battle(bootstrap)` и `cur_hp`.
   - Определить `is_battle_finished = (state in ("reward", "reward_processing", "defeat", "lost", "timeout", "failed")) or (cur_hp is not None and int(cur_hp) <= 0)`.
   - Если `not force and not is_battle_finished`:
     - проверить `has_ui = bool(self.state_hub and hasattr(self.state_hub, "has_active_subscribers") and self.state_hub.has_active_subscribers(self.account_id))`;
     - `interval_sec = float(settings.BOSS_FRIEND_DAMAGE_UI_INTERVAL_SEC if has_ui else settings.BOSS_FRIEND_DAMAGE_BG_INTERVAL_SEC)`;
     - если `self._last_friend_dmg_sess_id == str(sess_id)` и `(time.monotonic() - self._last_friend_dmg_mono) < interval_sec`: вернуть `0` без HTTP-запроса (не сбрасывая таймер от мелкого снижения HP корешами!).
   - После успешного запроса обновить `self._last_friend_dmg_sess_id = str(sess_id)` и `self._last_friend_dmg_mono = time.monotonic()`.
2. Проверить все места вызова `record_friends_damage()` в `workers/boss_worker.py`:
   - при сборе награды (`_claim_pending_rewards`), при обнаружении победы/поражения и при ручном вызове передавать `force=True`;
   - при рутинном тике середины боя оставлять `force=False`.

### 3.4. Общий ограниченный LRU-кэш профилей кандидатов (`client/api/social.py`)
1. В `client/api/social.py` на уровне модуля создать:
   - `_SHARED_PLAYER_VIEW_CACHE: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()`
   - `_SHARED_PLAYER_VIEW_CACHE_MAX_SIZE = 2000`
   - Функции:
     - `clear_player_view_cache() -> None`
     - `_get_cached_player_view(uid_key: str, now_mono: float, ttl_sec: float) -> Optional[Dict[str, Any]]` (при попадании вызывает `move_to_end`, при истечении удаляет ключ)
     - `_set_cached_player_view(uid_key: str, data: Dict[str, Any], now_mono: float) -> None` (при переполнении `> _SHARED_PLAYER_VIEW_CACHE_MAX_SIZE` удаляет самый старый элемент `popitem(last=False)`).
2. В `SocialAPI.get_enriched_friend_requests()`:
   - В `_fetch_player_view_safe(uid)`: использовать общий `_SHARED_PLAYER_VIEW_CACHE` с `ttl_sec = float(settings.PLAYER_VIEW_CACHE_TTL_SEC)` (`900.0` сек, использовать `time.monotonic()` вместо `loop.time()` для единообразия). Сохранить совместимость с тестами, если какие-то тесты проверяют `self._player_view_cache` (можно связать `self._player_view_cache = _SHARED_PLAYER_VIEW_CACHE`).
   - В `_enrich_candidate(c)`: заменить условие:
     ```python
     if uid and (level == 0 or authority == 0 or biceps is None or talents == 0 or tot_dmg == 0):
     ```
     на точное условие без заведомо всегда истинного `biceps is None`:
     ```python
     if uid and (level == 0 or authority == 0 or obshak_info is None or tot_dmg == 0):
     ```
     (Примечание: если `/api/friendship/requests` уже прислал `level`, `authority`, `talents`, `weaponDamage` и общак - вообще `0` лишних запросов к `/api/player/view`; если не прислал `level`/`authority`/`obshak_info` - запрашивает `/api/player/view/{uid}` ровно `1` раз за `15` минут на всю платформу!).

### 3.5. `RELEASE_NOTES.md` (без изменения `ASSET_VERSION`)
- Файлы фронтенда и `ASSET_VERSION` не трогать.
- Обновить `RELEASE_NOTES.md`:
  ```markdown
  <!-- bump: patch -->
  Устранены дублирующиеся фоновые запросы во время активного боя с боссом и при проверке входящих заявок в друзья с полным сохранением обновления данных в реальном времени.
  ```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_performance_phase1c.py` и проверить всю существующую тестовую базу:

1. **Переиспользование свежего `bootstrap` между `BattleWatcher` и `BossWorker`:**
   - Вызов `watch_active_battle_tick()` (активный бой, `HP > 0`) -> сразу следом `run_cycle(force_manual=False)`: `api.get_bootstrap` вызывается ровно **1** раз (а не 2).
   - Вызов `run_cycle(force_manual=True)` -> кэш НЕ переиспользуется, `api.get_bootstrap` вызывается заново.
   - При `HP <= 0` или `state == "reward"` в кэше -> кэш НЕ переиспользуется, всегда идет свежий запрос.
   - После истечения `BOSS_BOOTSTRAP_REUSE_TTL_SEC` -> идет свежий запрос.
2. **Согласование страховочного интервала в `SchedulerController`:**
   - При `set_boss_fast_mode(True)` с запущенным `BattleWatcher` джоба `boss_worker_{acc_id}` перенастраивается на `BOSS_WATCHED_SAFETY_INTERVAL_SEC` (`30` сек), при `set_boss_fast_mode(False)` - возвращается на `60` сек.
3. **Ленивая загрузка тюрем `_fetch_prisons_safe()` в `BossWorker`:**
   - При активном бое (`state == "active"`, `HP > 0`, без призыва) `run_cycle()` совершает **0** вызовов `prison_api.get_all_prisons` / `get_prison_state`.
   - При отсутствии активного боя (`state == "none"`) и включенном автопризыве `_fetch_prisons_safe()` вызывается лениво для оценки доступности боссов.
4. **Двухрежимный троттлинг `record_friends_damage()`:**
   - При активном бое и **меняющемся HP** (`147592414 -> 147556283`), но `0` SSE-подписчиков: 2 последовательных вызова `record_friends_damage(..., force=False)` в пределах `60` сек делают ровно **1** вызов `api.get_friend_damage()`.
   - При наличии активного SSE-подписчика (`state_hub.subscribe(1)`): после прохождения `15` сек (при тесте с `BOSS_FRIEND_DAMAGE_UI_INTERVAL_SEC=0.05`) `get_friend_damage()` обновляется снова.
   - При `force=True` или `HP <= 0` / `state == "reward"`: `get_friend_damage()` вызывается немедленно независимо от таймера.
5. **Общий LRU-кэш `_SHARED_PLAYER_VIEW_CACHE` и удаление `biceps is None` (`client/api/social.py`):**
   - Два вызова `get_enriched_friend_requests()` подряд (даже на разных экземплярах `SocialAPI`!) для одного и того же кандидата вызывают `GET /api/player/view/{uid}` ровно **1** раз (при TTL `900` сек).
   - Если в сырой заявке уже есть `level`, `authority`, `weaponDamage` и явное поле общака, но `biceps` отсутствует (`None`) -> `GET /api/player/view/{uid}` вызывается **0** раз.
   - При заполнении `_SHARED_PLAYER_VIEW_CACHE` сверх лимита самые старые записи вытесняются, размер не превышает `_SHARED_PLAYER_VIEW_CACHE_MAX_SIZE`.
6. **Полный регрессионный прогон:**
   - `node --check web/static/app.js && node --check web/static/sw.js && node --check web/static/admin/admin.js`
   - `python -m pytest -q tests/` -> `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Конфигурируемые тайминги (`core/config.py`, `.env.example`)**:
  - Добавить 6 параметров (`BOSS_BOOTSTRAP_REUSE_TTL_SEC`, `BOSS_WATCHED_SAFETY_INTERVAL_SEC`, `PRISONS_EVAL_CACHE_TTL_SEC`, `BOSS_FRIEND_DAMAGE_UI_INTERVAL_SEC`, `BOSS_FRIEND_DAMAGE_BG_INTERVAL_SEC`, `PLAYER_VIEW_CACHE_TTL_SEC`) с безопасными дефолтами.
- [ ] **Шаг 2. Оптимизация `BossWorker` и `SchedulerController` (`workers/boss_worker.py`, `core/scheduler.py`)**:
  - Добавить общий короткий буфер `bootstrap` между `watch_active_battle_tick()` и `run_cycle()` с автоматической инвалидацией при действиях и `force_manual`.
  - Перевести `_fetch_prisons_safe()` в `run_cycle()` на ленивый вызов только при призыве/оценке боссов и поднять TTL кэша до `PRISONS_EVAL_CACHE_TTL_SEC` (`300` сек) с сохранением `dirty`-инвалидации.
  - Перевести `record_friends_damage()` на двухрежимный интервал (`15` сек при открытом SSE / `60` сек в фоне) + обязательный `force=True` на финише боя и перед сбором награды.
  - Перевести страховочный интервал `boss_worker_{acc_id}` при активном `BattleWatcher` на `BOSS_WATCHED_SAFETY_INTERVAL_SEC` (`30` сек) с фоллбэком на `12` сек при остановке `BattleWatcher`.
- [ ] **Шаг 3. Общий LRU-кэш профилей кандидатов (`client/api/social.py`)**:
  - Убрать `or biceps is None` из условия дозагрузки `/api/player/view/{uid}` в `get_enriched_friend_requests()`.
  - Перевести `_player_view_cache` на общий ограниченный `OrderedDict` LRU-кэш уровня модуля (`max_size=2000`, TTL `PLAYER_VIEW_CACHE_TTL_SEC = 900` сек) с хелпером `clear_player_view_cache()`.
- [ ] **Шаг 4. Тестирование, `RELEASE_NOTES.md` и проверка чистоты**:
  - Написать `tests/test_performance_phase1c.py`, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая фронтенд, `ASSET_VERSION` и `version.json`.
  - Прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`), удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести изменения по всем 4 пунктам, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_performance_phase1c.py tests/test_performance_phase1b.py tests/test_boss_worker.py tests/test_social_worker.py tests/test_realtime_scheduler.py
python -m pytest -q tests/
git status --short
```