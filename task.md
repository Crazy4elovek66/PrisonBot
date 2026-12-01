# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ФАЗА 2В - ДЕКОМПОЗИЦИЯ `workers/boss_worker.py` И `core/drop_parser.py` НА ДОМЕННЫЕ ПАКЕТЫ `workers/boss/` И `core/drops/`

Ты выступаешь в роли Senior Principal Backend архитектора (Python / AsyncIO / SQLAlchemy / Pytest).

Это третий этап **Фазы 2** (архитектурная нормализация и подготовка к многопользовательской платформе на 100-1000 аккаунтов). После успешной декомпозиции `core/database.py` (Фаза 2А) и `web/routes.py` (Фаза 2Б) необходимо разбить два последних крупных бэкенд-монолита - `core/drop_parser.py` (~1968 строк) и `workers/boss_worker.py` (~3495 строк, 51 метод) - на чистые тематические модули внутри пакетов `core/drops/` и `workers/boss/`, сохранив **100% функциональной идентичности**, все игровые таймеры, защиту ключей/сетов и прохождение всех `450` автотестов.

**Жесткие ограничения и правила безопасности:**
- **Строго структурный рефакторинг (Zero Behavior Change):** НЕ изменять алгоритмы боя, таймеры рукопашных атак, логику Just-in-Time докупки ключей, предохранители, формулы прогресса сетов, тексты Telegram/веб-уведомлений и существующие значения по умолчанию.
- **100% обратная совместимость импортов и `monkeypatch` в тестах:**
  - `core/drop_parser.py` остается тонким фасадом, реэкспортирующим `DropParser`, `SetCatalogIndex`, `enrich_drops_with_set_progress` и все константы/функции;
  - `workers/boss_worker.py` остается компактным оркестратором `BossWorker`, реэкспортирующим `format_boss_outcome_telegram_message`, `MELEE_CONFIG`, `MODE_ALIASES`, `compute_melee_weapon_cooldowns`, `compute_adaptive_battle_poll_interval`, `resolve_catalog_boss_max_hp`, `resolve_defeat_boss_hp`, `_extract_fight_session_key`, `_extract_fight_started_at`, `_normalize_boss_mode`;
  - существующие `monkeypatch.setattr` на `workers.boss_worker.is_night_mode_active` и `workers.boss_worker.server_health_monitor` (в `tests/test_boss_worker.py`, `tests/test_performance_phase1c.py`, `tests/test_server_health.py`) обязаны работать без единой правки в тестах.
- **Многоаккаунтная изоляция:** все кэши, таймеры, блоклисты покупок ключей и счетчики сетов внутри `workers/boss/*` и `core/drops/*` должны оставаться строго привязанными к `self.account_id` / `account_id` (без общих изменяемых per-account полей уровня модуля).
- **НЕ изменять** файлы фронтенда (`web/static/*`), **НЕ поднимать** `ASSET_VERSION` и `sw.js`, **НЕ трогать** `version.json` вручную и изолированную админ-панель `/admin`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели и внутренних архитектурных деталей.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Декомпозиция `core/drop_parser.py` в пакет `core/drops/`:**
   - Разбить 1968 строк монолита на 6 логических модулей по зонам ответственности:
     - `core/drops/constants.py` - константы и базовые утилиты классификации (`CLOTHING_ZONE_LABELS`, `TATTOO_ZONE_LABELS`, `STASH_GEAR_NAMES`, `CURRENCY_LABELS`, `MODE_TITLES`, `_STASHED_PREFIX_RE`, `_STASHED_SUFFIX_RE`, `resolve_zone_label`, `clean_stashed_gear_name`, `is_stashed_gear_item`, `_normalize_set_token`, `_parse_set_bonuses`, `format_set_bonus_text`, `_normalize_currency`);
     - `core/drops/catalog.py` - `SetCatalogIndex` + миксин каталогов (`DropCatalogMixin`: `load_cosmetic_catalog`, `_build_cosmetic_drop`, `load_collection_catalog`, `update_collection_cache`);
     - `core/drops/normalizer.py` - миксин нормализации и прогресса сетов (`DropNormalizerMixin`: `normalize_drop_item`, `reclassify_drop_items`, `enrich_drop`, `enrich_drops_with_set_progress`, `enrich_drops`, `merge_inventory_diff_drops`);
     - `core/drops/formatters.py` - миксин форматирования (`DropFormatterMixin`: `_resolve_boss_name`, `format_boss_mode`, `format_boss_rewards_lines`, `format_boss_rewards_inline`, `format_space_num`, `format_hp_percent`);
     - `core/drops/parsers.py` - миксин парсеров игровых ответов (`DropParsersMixin`: `parse_boss_claim`, `parse_boss_defeat`, `parse_prison_work`, `parse_business_collect`, `parse_kolsik_roll`, `parse_monthly_claim`, `parse_other`);
     - `core/drops/storage.py` - миксин сохранения уведомлений в БД (`DropStorageMixin`: `save_notification`).
   - Собрать итоговый класс `DropParser(DropCatalogMixin, DropNormalizerMixin, DropFormatterMixin, DropParsersMixin, DropStorageMixin)` в `core/drops/__init__.py` с сохранением всех классовых атрибутов кэша (`_cosmetic_cache_loaded`, `_tattoo_by_id`, `_clothing_by_id`, `_camera_by_id`, `_clothing_set_ids`, `_tattoo_set_ids`, `_collection_item_map`, `_collection_image_map`, `_last_prune_ts`).
   - Превратить `core/drop_parser.py` в тонкий фасад (< 100 строк), реэкспортирующий все символы из `core/drops`.

2. **Декомпозиция `workers/boss_worker.py` в пакет `workers/boss/`:**
   - Разбить 3495 строк (51 метод `BossWorker` + 8 функций уровня модуля) на 5 логических модулей + компактный оркестратор:
     - `workers/boss/common.py` - безопасный резолвер monkeypatch-переопределений на `workers.boss_worker` (`resolve_boss_worker_attr("is_night_mode_active", ...)`, `resolve_boss_worker_attr("server_health_monitor", ...)`) для 100% совместимости всех тестов;
     - `workers/boss/formatting.py` - `format_boss_outcome_telegram_message`, `MODE_ALIASES`, `_normalize_boss_mode`, `resolve_catalog_boss_max_hp`, `resolve_defeat_boss_hp`;
     - `workers/boss/melee.py` - `MELEE_CONFIG`, `_extract_fight_session_key`, `_extract_fight_started_at`, `compute_melee_weapon_cooldowns` и `BossMeleeMixin` (`_reset_melee_fight_state`, `_schedule_melee_wakeup`, `trigger_auto_melee`, `execute_ready_melee_hits`, `on_boss_fight_finished`);
     - `workers/boss/watcher.py` - `compute_adaptive_battle_poll_interval` и `BossWatcherMixin` (`watch_active_battle_tick`, `_store_bootstrap_cache`, `invalidate_bootstrap_cache`, `_get_reusable_active_bootstrap`, `_fetch_bootstrap_ready`, `_save_live_battle_snapshot`, `_load_live_battle_snapshot`, `_clear_live_battle_snapshot`, `_extract_battle`, `record_friends_damage`);
     - `workers/boss/rewards.py` - `BossRewardsMixin` (`_claim_pending_rewards`, `_is_claim_not_ready`, `_claim_reward_with_retry`, `_fetch_wardrobe_inventory_safe`, `_extract_wardrobe_sets`, `_merge_wardrobe_diff_drops`, `_fetch_profile_snapshot_safe`, `_extract_profile_resources`, `_merge_profile_delta_rewards`, `_record_battle_start`, `_save_active_boss_context`, `_load_active_boss_context`, `_clear_active_boss_context`, `_resolve_battle_duration`, `_apply_catalog_fallback_rewards`, `classify_boss_outcome`, `_resolve_boss_name`);
     - `workers/boss/summon.py` - `BossSummonMixin` (`_normalize_boss_target`, `_fetch_prisons_safe`, `_fetch_evaluated_bosses`, `_count_total_steps`, `_publish_presets_slice`, `_load_active_preset`, `_advance_preset_step`, `check_scheduled_presets`, `_parse_auto_buy_keys_ids`, `_get_daily_buy_blocklist`, `_record_daily_buy_block`, `_is_business_start_rejection`, `_maybe_auto_buy_keys_for_boss`, `_try_summon_next_boss`).
   - В `workers/boss_worker.py` оставить чистый оркестратор `class BossWorker(BossWatcherMixin, BossMeleeMixin, BossRewardsMixin, BossSummonMixin)` (~480-550 строк): `__init__`, базовые хелперы (`_jitter`, `_transition_pause`, `_log_action`, `_load_fresh_boss_config`), главный конвейер `run_cycle()` и реэкспорт всех публичных/приватных функций верхнего уровня.

---

## 2. КОНФИГУРАЦИЯ

### Создаваемые файлы
- `core/drops/__init__.py` - сборка `DropParser` и реэкспорт всех символов пакета.
- `core/drops/constants.py` - константы, словари зон/валют/режимов, классификаторы заныканного шмота и бонусов сетов.
- `core/drops/catalog.py` - `SetCatalogIndex` и загрузка справочников тату/шмота/камер/коллекций.
- `core/drops/normalizer.py` - нормализация дропов, прогресс сетов `X/N` (включая `preserve_existing_progress`) и inventory diff.
- `core/drops/formatters.py` - форматирование наград боссов для веба и Telegram (включая `include_drops`).
- `core/drops/parsers.py` - парсеры ответов боссов, ходок, бизнесов, кольщика и месячных делюг.
- `core/drops/storage.py` - `save_notification` и очистка старых уведомлений.
- `workers/boss/__init__.py` - агрегирующий экспорт пакета `workers/boss/`.
- `workers/boss/common.py` - резолвер `monkeypatch`-переопределений на `workers.boss_worker`.
- `workers/boss/formatting.py` - Telegram-форматтер побед/поражений и резолверы HP боссов.
- `workers/boss/melee.py` - рукопашные удары, расчет КД и `BossMeleeMixin`.
- `workers/boss/watcher.py` - `BattleWatcher` тик, буфер `bootstrap`, снимки боя и `record_friends_damage`.
- `workers/boss/rewards.py` - сбор наград, Pre/Post-Claim Diff, классификация исхода и длительность боя.
- `workers/boss/summon.py` - пресеты, очередь `boss_targets` и Just-in-Time докуп ключей с Anti-Drain Guard.
- `tests/test_phase2c_boss_and_drops.py` - целевые тесты на декомпозицию, совместимость импортов, monkeypatch и многоаккаунтную изоляцию.

### Изменяемые файлы
- `core/drop_parser.py` - компактный фасад (< 100 строк) поверх `core/drops/`.
- `workers/boss_worker.py` - компактный оркестратор `BossWorker` (~480-550 строк) поверх `workers/boss/`.
- `RELEASE_NOTES.md` - нейтральная заметка `<!-- bump: patch -->`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Сохранение состояния класса `DropParser` и `SetCatalogIndex` (`core/drops/`)
1. **Единое состояние кэша справочников:**
   - В `core/drops/__init__.py` класс `DropParser` наследует 5 миксинов и объявляет на себе классовые поля кэша:
     ```python
     class DropParser(
         DropCatalogMixin,
         DropNormalizerMixin,
         DropFormatterMixin,
         DropParsersMixin,
         DropStorageMixin,
     ):
         _cosmetic_cache_loaded: bool = False
         _tattoo_by_id: Dict[int, Dict[str, Any]] = {}
         _clothing_by_id: Dict[int, Dict[str, Any]] = {}
         _camera_by_id: Dict[int, Dict[str, Any]] = {}
         _clothing_set_ids: Dict[str, List[int]] = {}
         _tattoo_set_ids: Dict[str, List[int]] = {}
         _collection_item_map: Dict[str, str] = {}
         _collection_image_map: Dict[str, str] = {}
         _last_prune_ts: float = 0.0
         clean_stashed_gear_name = staticmethod(clean_stashed_gear_name)
     ```
   - Все методы в миксинах, которые обращаются к кэшу, работают через `cls._tattoo_by_id`, `cls._cosmetic_cache_loaded`, `cls.load_cosmetic_catalog()` и т.д.
   - В `SetCatalogIndex.get_instance()` (в `core/drops/catalog.py`) обращаться к `DropParser` (либо через ленивый импорт `from core.drops import DropParser`) - строго без циклического импорта при загрузке модуля.
2. **Точное сохранение последних фиксов из пред-Фазы 2:**
   - Убедиться, что при переносе в `core/drops/*` сохранены в 100% целости:
     - `is_stashed_gear_item()` с ранним `return False` для `k in ("stash", "nycka", "hides")`;
     - исправленный отступ ветки `if kind in ("stash", "nycka", "hides"):` в `normalize_drop_item()`;
     - параметр `preserve_existing_progress: bool = False` в `enrich_drops_with_set_progress()`;
     - параметр `include_drops: bool = True` в `format_boss_rewards_inline()`;
     - алиас уровня модуля `enrich_drops_with_set_progress = DropParser.enrich_drops_with_set_progress`.

### 3.2. Совместимость `monkeypatch` и ацикличность в `workers/boss/`
1. **Модуль `workers/boss/common.py`:**
   ```python
   import sys
   from typing import Any

   def resolve_boss_worker_attr(attr_name: str, default: Any) -> Any:
       """Возвращает актуальный атрибут из workers.boss_worker (поддержка monkeypatch в тестах)."""
       mod = sys.modules.get("workers.boss_worker")
       if mod is not None and hasattr(mod, attr_name):
           return getattr(mod, attr_name)
       return default
   ```
   - Во всех миксинах `workers/boss/{watcher,melee,rewards,summon}.py`, где используются `is_night_mode_active` или `server_health_monitor`, обращаться через `resolve_boss_worker_attr("is_night_mode_active", is_night_mode_active)` и `resolve_boss_worker_attr("server_health_monitor", server_health_monitor)`.
   - В `workers/boss_worker.py` на верхнем уровне обязательно импортировать и оставить `is_night_mode_active` и `server_health_monitor`, чтобы `monkeypatch.setattr("workers.boss_worker.is_night_mode_active", ...)` и `monkeypatch.setattr(bw_mod, "server_health_monitor", ...)` срабатывали мгновенно.
2. **Точное сохранение всех последних фиксов в `workers/boss/*`:**
   - При переносе методов из `workers/boss_worker.py` прочитать актуальный файл с диска целиком (не опираться на старые копии!) и перенести **все правки Фазы 1Б, Фазы 1В и пред-Фазы 2** без единой потери:
     - `format_boss_outcome_telegram_message()` с `DropParser.format_boss_rewards_inline(vic, include_drops=False)`;
     - общий буфер `_last_bootstrap_data` / `_last_bootstrap_mono` / `invalidate_bootstrap_cache()` / `_get_reusable_active_bootstrap()`;
     - ленивый `_fetch_prisons_safe()` в `_try_summon_next_boss()` с TTL `settings.PRISONS_EVAL_CACHE_TTL_SEC`;
     - двухрежимный троттлинг `record_friends_damage(..., *, force: bool = False)` (`15с` с SSE / `60с` в фоне / `force=True` перед claim);
     - проверка ночного режима и авто-рукопашки в `watch_active_battle_tick()` (с сохранением `needs_action=True` при `HP <= 0`, `reward`, `defeat`);
     - отправка событий `boss_auto_melee` и `boss_summoned` в `state_hub` и строгий Just-in-Time докуп ключей с `_record_daily_buy_block`.
3. **Проверка логгеров:**
   - В модулях `workers/boss/*.py` использовать `logger = logging.getLogger("workers.boss_worker")` (или дочерний `workers.boss.*`), а для основных записей цикла боя (`=== [Аккаунт ...] Запуск цикла проверки боссов ===`, `Активен бой с боссом!`) сохранить логгер `workers.boss_worker`, чтобы формат живых логов в админке и возможные проверки `caplog` в тестах остались неизменными.

### 3.3. Обновление `RELEASE_NOTES.md`
- Файлы фронтенда, `ASSET_VERSION`, `sw.js`, `version.json` и `/admin` не трогать.
- Обновить `RELEASE_NOTES.md`:
  ```markdown
  <!-- bump: patch -->
  Проведена модульная реструктуризация обработчика боссов и парсера наград без изменения игровой логики, таймеров и интерфейса.
  ```

---

## 4. ТЕСТИРОВАНИЕ

Создать `tests/test_phase2c_boss_and_drops.py` и прогнать всю тестовую базу:

1. **Проверка размеров фасадов и полноты реэкспортов:**
   - `core/drop_parser.py` < 120 строк; все ключевые классы, методы и константы (`DropParser`, `SetCatalogIndex`, `enrich_drops_with_set_progress`, `CURRENCY_LABELS`, `MODE_TITLES`, `is_stashed_gear_item`, `clean_stashed_gear_name`, `resolve_zone_label`, `format_set_bonus_text`) импортируются из `core.drop_parser` и идентичны (`is`) объектам в `core.drops`.
   - `workers/boss_worker.py` < 650 строк; все публичные и используемые вспомогательные символы (`BossWorker`, `format_boss_outcome_telegram_message`, `MELEE_CONFIG`, `MODE_ALIASES`, `compute_melee_weapon_cooldowns`, `compute_adaptive_battle_poll_interval`, `resolve_catalog_boss_max_hp`, `resolve_defeat_boss_hp`, `_extract_fight_session_key`, `_extract_fight_started_at`, `_normalize_boss_mode`) импортируются из `workers.boss_worker` и идентичны (`is`) объектам в `workers.boss`.
   - Проверить через `inspect`, что все 51 метод `BossWorker` и все 25 методов `DropParser` доступны на классах после сборки из миксинов.
2. **Проверка `monkeypatch`-совместимости через `workers.boss_worker`:**
   - `monkeypatch.setattr("workers.boss_worker.is_night_mode_active", lambda _cfg: True)` влияет на `watch_active_battle_tick()` (в `workers/boss/watcher.py`) и на `run_cycle()`.
   - `monkeypatch.setattr("workers.boss_worker.server_health_monitor", fake_mon)` влияет на `watch_active_battle_tick()` и `run_cycle()`.
3. **Проверка многоаккаунтной изоляции `BossWorker` (`account_id=1` vs `account_id=2`):**
   - Два независимых экземпляра `BossWorker(account_id=1, ...)` и `BossWorker(account_id=2, ...)` имеют полностью независимые буферы `_last_bootstrap_data`, таймеры `melee_ready_at`, `melee_next_ready_at`, `_completed_set_keys`, `_notified_victory_keys` и кэши `record_friends_damage` - мутация одного не влияет на второй.
4. **Проверка целостности ключевых инвариантов `DropParser`:**
   - `format_boss_rewards_inline(parsed, include_drops=False)` возвращает только валюты;
   - `normalize_drop_item` различает `stash` и `stashed_gear`;
   - `enrich_drops_with_set_progress(..., preserve_existing_progress=True)` сохраняет исторический `set_progress`.
5. **Полный регрессионный прогон:**
   - `node --check web/static/app.js && node --check web/static/sw.js && node --check web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed` (все 450+ тестов зеленые).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Инвентаризация символов перед переносом**:
  - Снять AST-список всех функций, методов и констант в текущих `core/drop_parser.py` и `workers/boss_worker.py` с диска, чтобы не потерять ни одного символа и ни одной правки из предыдущих фаз.
- [ ] **Шаг 2. Декомпозиция `core/drop_parser.py` -> `core/drops/*`**:
  - Создать `core/drops/constants.py`, `catalog.py`, `normalizer.py`, `formatters.py`, `parsers.py`, `storage.py`, `__init__.py` и перевести `core/drop_parser.py` на тонкий фасад.
- [ ] **Шаг 3. Декомпозиция `workers/boss_worker.py` -> `workers/boss/*`**:
  - Создать `workers/boss/common.py`, `formatting.py`, `melee.py`, `watcher.py`, `rewards.py`, `summon.py`, `__init__.py` и перевести `workers/boss_worker.py` на компактный оркестратор `BossWorker` с сохранением `monkeypatch`-совместимости.
- [ ] **Шаг 4. Тестирование, `RELEASE_NOTES.md` и проверка чистоты**:
  - Написать `tests/test_phase2c_boss_and_drops.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая фронтенд, `ASSET_VERSION`, `sw.js`, `version.json` и `/admin`.
  - Прогнать `node --check`, целевые наборы (`test_phase2c_boss_and_drops.py`, `test_boss_worker.py`, `test_boss_keys_and_stashed_gear.py`, `test_boss_context_and_notif_validation.py`, `test_drop_parser.py`, `test_performance_phase1c.py`, `test_pre_phase2_fixes.py`, `test_server_health.py`) и полный `python -m pytest -q tests/` (`0 failed`).
  - Удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете привести таблицы новых модулей `core/drops/` и `workers/boss/` с числом строк (до/после), подтверждение сохранения всех методов и `monkeypatch`-совместимости, результаты тестов и рекомендованное нейтральное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_phase2c_boss_and_drops.py tests/test_boss_worker.py tests/test_boss_keys_and_stashed_gear.py tests/test_boss_context_and_notif_validation.py tests/test_drop_parser.py tests/test_performance_phase1c.py tests/test_pre_phase2_fixes.py tests/test_server_health.py
python -m pytest -q tests/
git status --short
```