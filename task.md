# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ ОПТ-4 - ФИКСЫ ИГРОВЫХ ВОРКЕРОВ, УСТРАНЕНИЕ ДУБЛЕЙ ЗАПРОСОВ И ЧИСТКА ЛОГОВ

Ты выступаешь в роли Senior Python / Asyncio / Game Automation Engineer. Твоя задача - устранить баги и неэффективности в игровых воркерах (`workers/`), подтвержденные аудитом и живым слепком VPS (`109` спам-ошибок `Invalid boss or mode` за час в `BossWorker`, досрочный обрыв многошаговых `BossPreset`, `400`-спам в `ZarubyWorker` и `SledWorker`, гонки в `SocialWorker`/`RoutineWorker`, дубли запросов `monthly`/`friends`/`toilet_paper`, баг таймзоны в `FartovyWorker`, падения циклов из-за `notifier` и гигантские сырые JSON-дампы на уровне `INFO`), без изменения контрактов Web API и без регрессий в игровой логике.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Устранение спама `Invalid boss or mode` и починка плановых `BossPreset` (`workers/boss/`):**
  - Разобраться, почему `POST /api/boss/start-attack` дает `229` ошибок `4xx` из `294` запросов (78% брака, из них `109` раз `{"success":false,"message":"Invalid boss or mode"}` за час): валидировать допустимость `(boss_id, mode)` по актуальному списку боссов до отправки `start-attack` и ставить per-account кулдаун (например, 30-60 мин или до изменения настроек) на конкретную пару `(boss_id, mode)` при получении `Invalid boss or mode`, чтобы воркер не долбил сломанную цель каждую минуту.
  - Исправить баг досрочного завершения плановых многошаговых `BossPreset`: `check_scheduled_presets()` не должен сбрасывать `is_running = False` сразу после запуска 1-го шага - завершение пресета должно происходить штатно в `_advance_preset_step` / `on_boss_fight_finished` после прохождения всех шагов `1..N`.
- **Корректный backoff в `ZarubyWorker`, `SledWorker` и фикс таймзоны в `FartovyWorker`:**
  - В `workers/zaruby_worker.py`: перед `start` проверять доступность режима/лимита по `parsed["modes"]` / `parsed["limits"]`; явно проверять `s_res.get("success") is False` (не считать проваленный старт успешным); при `mode_locked` / `limit_reached` выставлять per-account backoff (до 00:00 МСК для лимита или на 60 мин для `mode_locked`, со сбросом при смене настроек).
  - В `workers/sled_worker.py`: при получении `HTTP 400` выставлять backoff на 5-15 минут, чтобы 4-минутный цикл не спамил сломанный/закрытый ивент.
  - В `workers/fartovy_worker.py`: исправить парсинг наивного `datetime.fromisoformat(...)` (использовать `parse_iso_utc(...)` / явный UTC, чтобы пробуждение не сдвигалось на +3 часа локальной таймзоны ОС), а также делать ранний `break` при терминальных кодах `HTTP 400`.
- **Исключение гонок и дублирующих игровых запросов в `SocialWorker` и `RoutineWorker`:**
  - Добавить `self._cycle_lock = asyncio.Lock()` в `SocialWorker` (защита `run_cycle()` и `cleanup_inactive_friends()` от наложения).
  - Добавить локальные блокировки (`_podogrev_lock`, `_katala_lock`, `_interactions_lock`) в `RoutineWorker`, чтобы автономные крон-триггеры в 00:00 МСК и `run_cycle()` не отправляли дублирующие запросы.
  - Убрать дублирующий поллинг `/api/monthly/state` и сбор тиров из `SocialWorker` (оставить только в `RoutineWorker`).
  - В `SocialWorker` переиспользовать ID друзей, уже полученные из `get_all_friend_profiles()`, вместо повторной пагинации через `get_all_friend_ids()`.
  - В `RoutineWorker` кэшировать `_tp_claimed_day_msk`, чтобы при включенной туалетной бумаге не слать `init_player(force=True)` на каждом тике после того, как бумага за сегодня уже собрана.
- **Устойчивость к сбоям Telegram `notifier` и чистка логов:**
  - Обернуть вызовы `notifier.notify` / `dispatch_notification` в `workers/boss_worker.py`, `workers/routine_worker.py`, `workers/social_worker.py`, `workers/fartovy_worker.py` в `try/except Exception` с `logger.warning`, чтобы временный сбой Telegram API не обрывал цикл воркера и постобработку (запуск `PrisonWorker`, проверку `rubles_after`); повесить done-callback на фоновую задачу запуска `PrisonWorker`.
  - Перевести гигантские сырые JSON-дампы (`claim_reward`, `rewards`/`drops`, `kolsik_res`, `c_res` и др.) с `logger.info` на `logger.debug`, оставив на `INFO` компактную сводку с префиксом `[Аккаунт %s]`.
  - Заменить тихие `except Exception: pass` в `workers/boss/melee.py`, `workers/boss/watcher.py` (и в остальных изменяемых файлах воркеров) на `logger.debug(...)` с контекстом; убедиться в надежности очистки зависшего live-battle снапшота в `watcher.py`.
  - Закрыть мелкую гигиену: заменить ручной `+ timedelta(hours=3)` в `workers/boss/summon.py` на `.astimezone(MSK_TZ)`, ограничить `ServerHealthMonitor._scoped_states` (макс. 256 записей) и поправить мертвый импорт `core.context` в `core/admin_observer.py:L668` на `bot.handlers`.
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js`, `web/routers/storefront.py`, `services/billing.py`, `core/db/billing_repo.py`, `web/routers/admin_billing.py`, `core/subscription_enforcer.py` и `core/channel_subscription.py`.
  - **Ноль эмодзи** во всем измененном коде админки.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Файлы для предварительного анализа:
  - `workers/boss/summon.py` (`L1-L430`, логика выбора босса/режима, `start-attack` и `check_scheduled_presets`)
  - `workers/boss_worker.py` (`L540-L610`)
  - `workers/boss/rewards.py` (`L140-L315`), `workers/boss/melee.py` (`L530-L560`), `workers/boss/watcher.py` (`L110-L330`)
  - `workers/zaruby_worker.py` (`L1-L210`)
  - `workers/sled_worker.py` (`L620-L680`)
  - `workers/fartovy_worker.py` (`L165-L200`, `L285-L435`)
  - `workers/social_worker.py` (`L55-L230`, `L680-L1045`)
  - `workers/routine_worker.py` (`L145-L245`, `L460-L520`, `L705-L745`, `L820-L1375`)
  - `workers/poker_worker.py` (`L100-L140`), `workers/prison_worker.py` (`L230-L360`, `L595-L620`)
  - `core/server_health.py` (`L240-L265`, `L375-L410`) и `core/admin_observer.py` (`L655-L680`)
- Изменяемые и создаваемые файлы:
  - `workers/boss/summon.py`, `workers/boss_worker.py`, `workers/boss/rewards.py`, `workers/boss/melee.py`, `workers/boss/watcher.py`
  - `workers/zaruby_worker.py`, `workers/sled_worker.py`, `workers/fartovy_worker.py`
  - `workers/social_worker.py`, `workers/routine_worker.py`, `workers/poker_worker.py`, `workers/prison_worker.py`
  - `core/server_health.py`, `core/admin_observer.py`
  - `tests/test_workers_normalization_opt4.py` (новый комплексный набор тестов на все исправления Спринта ОПТ-4)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. `workers/boss/summon.py` и `workers/boss_worker.py`

1. **Устранение спама `Invalid boss or mode`:**
   - Проверить, какие пары `(boss_id, mode)` и при каких условиях попадают в `POST /api/boss/start-attack` и вызывают `Invalid boss or mode` (например, неподдерживаемый режим для босса, ивентовый/закрытый босс или невалидный `mode` из очереди/настроек).
   - Перед вызовом `start_attack(boss_id, mode)` валидировать доступность режима по данным `boss_list` / метаданным босса (если сервер явно отдает доступные режимы/статус открытости).
   - Добавить per-instance словарь кулдаунов `self._invalid_boss_mode_cooldowns: dict[tuple[int, str], float]` (например, на 3600 с с очисткой при изменении настроек или смене суток МСК): если `start_attack` вернул `400` с `Invalid boss or mode`, записать пару `(boss_id, mode)` в кулдаун, залогировать одно понятное сообщение и пропустить эту цель в следующих минутных тиках вместо спама.
2. **Исправление плановых многошаговых `BossPreset` (`check_scheduled_presets`):**
   - В `workers/boss/summon.py:L378-L415`: при срабатывании расписания выставлять `preset.is_running = True`, `preset.current_step_index = 0` (или стартовый шаг по контракту), `preset.last_run_date_msk = today_msk`, запускать `await self.run_cycle()`, но **не** сбрасывать `preset.is_running = False` и не перезаписывать `last_status = "Выполнен по расписанию"` сразу после первого `run_cycle()` (если пресет не завершился на самом деле в рамках этого цикла). Завершение пресета должно происходить только по факту прохождения всех шагов через `_advance_preset_step` / `on_boss_fight_finished`.
   - Заменить ручное `+ timedelta(hours=3)` в `workers/boss/summon.py` на `.astimezone(MSK_TZ)`.

### 3.2. `workers/zaruby_worker.py`, `workers/sled_worker.py`, `workers/fartovy_worker.py`

1. **`workers/zaruby_worker.py`:**
   - Перед вызовом `start` проверять доступность выбранного режима и остаток лимита по `parsed["modes"]` / `parsed["limits"]`.
   - Явно проверять `if isinstance(s_res, dict) and s_res.get("success") is False:` (не проваливаться в ветку успешного старта).
   - Добавить per-instance backoff `_start_backoff_until` (до 00:00 МСК при `limit_reached` или на 3600 с при `mode_locked`), сбрасывать его при изменении выбранного режима/настроек.
2. **`workers/sled_worker.py`:**
   - При получении `HTTP 400` в рабочем цикле выставлять backoff на `300-900` с (например, `600` с), чтобы воркер не долбил закрытый/ошибочный ивент каждые 4 минуты.
3. **`workers/fartovy_worker.py`:**
   - Исправить разбор ISO-даты пробуждения: использовать `parse_iso_utc(...)` (или при `dt.tzinfo is None` принудительно выставлять `tzinfo=timezone.utc`) вместо `.astimezone(timezone.utc)` на наивном `datetime`.
   - При терминальных кодах `HTTP 400` (например, нет спинов / бонус недоступен / недостаточно средств) делать ранний `break` из цикла спинов, не продолжая бессмысленные попытки.

### 3.3. `workers/social_worker.py` и `workers/routine_worker.py`

1. **Блокировки от гонок:**
   - В `SocialWorker.__init__`: добавить `self._cycle_lock = asyncio.Lock()` и оборачивать им тело `run_cycle()` и `cleanup_inactive_friends()` (или пропускать тик, если лок уже занят, чтобы избежать наложения).
   - В `RoutineWorker.__init__`: добавить `self._podogrev_lock`, `self._katala_lock`, `self._interactions_lock` и защитить ими `send_podogrev_if_ready`, `play_katala_if_ready`, `process_auto_interactions`.
2. **Устранение дублей запросов:**
   - Удалить дублирующий вызов `get_monthly_state()` и клейм `claimable_tiers` из `workers/social_worker.py` (оставив единую точку обработки в `workers/routine_worker.py`).
   - В `workers/social_worker.py`: извлекать множество `friend_ids` напрямую из результата `get_all_friend_profiles()`, не вызывая следом `get_all_friend_ids()` (если профили уже успешно загружены).
   - В `workers/routine_worker.py`: добавить `self._tp_claimed_day_msk: Optional[str] = None`; если туалетная бумага за текущую дату МСК уже собрана, пропускать лишний `init_player(force=True)` в блоке проверки бумаги.

### 3.4. Безопасный `notifier`, чистка шумных логов и гигиена

1. **Безопасная отправка уведомлений:**
   - В `workers/boss_worker.py`, `workers/routine_worker.py`, `workers/social_worker.py`, `workers/fartovy_worker.py` обернуть вызовы `notifier.notify(...)` / `dispatch_notification(...)` в `try/except Exception as e: logger.warning(...)`, чтобы сбой Telegram API не ронял цикл воркера и не прерывал постобработку.
   - На фоновый `asyncio.create_task(self.prison_worker.run_cycle())` в `RoutineWorker` повесить трекинг/done-callback с логированием исключений.
2. **Понижение шумных JSON-дампов до `DEBUG` и замена `except Exception: pass`:**
   - В `workers/boss/rewards.py`, `workers/routine_worker.py`, `workers/zaruby_worker.py`, `workers/poker_worker.py`, `workers/prison_worker.py` перевести логирование полных сырых словарей (`claim_reward`, `rewards`/`drops`, `kolsik_res`, `c_res`) в `logger.debug(...)`; на уровне `INFO` оставлять лаконичную сводку с `[Аккаунт %s]`.
   - В `workers/boss/melee.py` (`L542-L543`), `workers/boss/watcher.py` (`L122-L123`, `L271-L320`) и остальных изменяемых воркерах заменить `except Exception: pass` на `logger.debug(...)`; в `watcher.py` гарантировать очистку устаревшего live-battle снапшота при завершении/ошибке.
3. **Мелкая гигиена (`core/server_health.py`, `core/admin_observer.py`):**
   - В `ServerHealthMonitor._scoped_states`: ограничить размер словаря до `256` записей (эвикция самого старого ключа при переполнении).
   - В `core/admin_observer.py:L668`: исправить мертвый импорт `core.context` на актуальный `bot.handlers` (проверить, где живет `bot_context`).

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_workers_normalization_opt4.py` и покрыть:

1. **`BossWorker` (`Invalid boss or mode` и `BossPreset`):**
   - При получении `HTTP 400 Invalid boss or mode` на `start_attack(boss_id, mode)` эта пара ставится на кулдаун и на следующем тике `start_attack` для нее не вызывается.
   - Плановый многошаговый `BossPreset` (2+ шага) после срабатывания `check_scheduled_presets()` и призыва 1-го босса **остается** в состоянии `is_running=True` и корректно продолжает к шагу 2 после завершения 1-го боя.
2. **`ZarubyWorker`, `SledWorker`, `FartovyWorker`:**
   - `ZarubyWorker` при `{"success": False, "error": "mode_locked"}` (и при HTTP 400 `mode_locked` / `limit_reached`) не считает зарубу запущенной и ставит backoff (следующий тик не шлет `POST /api/zaruba/start`).
   - `SledWorker` при `HTTP 400` ставит backoff и пропускает следующий тик.
   - `FartovyWorker` корректно парсит наивный ISO-timestamp как UTC (без 3-часового сдвига).
3. **`SocialWorker`, `RoutineWorker` и `notifier`:**
   - `SocialWorker` не вызывает `get_monthly_state()` и не делает повторную пагинацию `get_all_friend_ids()`, если `get_all_friend_profiles()` уже вернул список друзей.
   - `RoutineWorker` при уже собранной за сегодня МСК туалетной бумаге не вызывает `init_player(force=True)` на повторном тике.
   - Исключение внутри `notifier.notify()` не прерывает выполнение цикла `RoutineWorker` / `FartovyWorker` / `BossWorker` / `SocialWorker`.
   - `ServerHealthMonitor._scoped_states` не превышает `256` записей.
4. **Регрессии и полный прогон:**
   - `python -m pytest tests/test_workers_normalization_opt4.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v` -> все зеленые.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` -> `0 failed, 0 skipped`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `workers/boss/summon.py`, `workers/boss_worker.py`, `workers/boss/rewards.py`, `workers/boss/melee.py`, `workers/boss/watcher.py`, `workers/zaruby_worker.py`, `workers/sled_worker.py`, `workers/fartovy_worker.py`, `workers/social_worker.py`, `workers/routine_worker.py`, `workers/poker_worker.py`, `workers/prison_worker.py`, `core/server_health.py`, `core/admin_observer.py`.
- [ ] Исправить `Invalid boss or mode` кулдаун/валидацию, многошаговые плановые `BossPreset` и `.astimezone(MSK_TZ)` в `workers/boss/summon.py` и `workers/boss_worker.py`.
- [ ] Добавить backoff и проверки в `workers/zaruby_worker.py` и `workers/sled_worker.py`, исправить таймзону UTC и терминальные 400 в `workers/fartovy_worker.py`.
- [ ] Добавить per-account локи в `SocialWorker` и `RoutineWorker`, убрать дубль `monthly` и `get_all_friend_ids()` из `SocialWorker`, закэшировать `_tp_claimed_day_msk` в `RoutineWorker`.
- [ ] Обернуть вызовы `notifier` в `try/except`, понизить сырые JSON-дампы до `DEBUG`, заменить `except Exception: pass` в изменяемых воркерах на `logger.debug`, ограничить `ServerHealthMonitor._scoped_states` (256) и поправить импорт в `core/admin_observer.py`.
- [ ] Написать `tests/test_workers_normalization_opt4.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
python -m pytest tests/test_workers_normalization_opt4.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js`, `web/routers/storefront.py`, `services/billing.py`, `core/db/billing_repo.py`, `core/subscription_enforcer.py`, `core/channel_subscription.py` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.