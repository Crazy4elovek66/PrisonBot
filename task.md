# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ TYPEERROR В POST /API/V1/ADMIN/CATALOG/SYNC И ГАРАНТИРОВАННАЯ СИНХРОНИЗАЦИЯ НОВЫХ БОССОВ

Ты выступаешь в роли Senior Principal Backend & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, `685 passed`):**
- После деплоя при нажатии кнопки ручной синхронизации каталога в админ-панели (`POST /api/v1/admin/catalog/sync`) возникает необработанный `TypeError` (`HTTP 500`):
  ```text
  File "/opt/prisonbot/web/admin_routes.py", line 2509, in post_admin_catalog_sync
    result = await svc.sync_bosses_and_rewards(
  File "/opt/prisonbot/core/catalog_sync.py", line 355, in sync_bosses_and_rewards
    cos_res = await self.sync_catalog(http_client=client, lifecycle_manager=lifecycle_manager, force=True)
  TypeError: CatalogSyncService.sync_catalog() got an unexpected keyword argument 'http_client'
  ```
- Из-за этого сбоя ручная синхронизация падает с `HTTP 500`, и новые боссы (Ява, Беня, Кощей), их режимы и награды не синхронизируются.

**Жесткие ограничения:**
- Не ломать существующую логику `CatalogSyncService`, автообновление админки, `ServerHealthMonitor` и все `685` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Исправление сигнатуры и вызова `CatalogSyncService.sync_catalog()` (`core/catalog_sync.py`)
1. Проверить точную сигнатуру `CatalogSyncService.sync_catalog(...)` и все места его вызова в проекте (включая `sync_bosses_and_rewards(...)` на строке `355` и `web/admin_routes.py`).
2. Согласовать сигнатуры и передаваемые аргументы (`http_client`, `lifecycle_manager`, `force` и любые другие параметры):
   - Убедиться, что `sync_catalog(...)` корректно принимает `http_client` (либо `sync_bosses_and_rewards(...)` передает ровно те аргументы, которые ожидает `sync_catalog(...)`, без лишних keyword-аргументов).
   - Если `http_client` передан напрямую в `sync_catalog(...)`, использовать его вместо повторного поиска клиента через `lifecycle_manager`, сохраняя обратную совместимость со всеми существующими вызовами `sync_catalog(...)`.

### 1.2. Изоляция этапов и надежность `sync_bosses_and_rewards()` (`core/catalog_sync.py`, `web/admin_routes.py`)
1. В `CatalogSyncService.sync_bosses_and_rewards(...)`:
   - Изолировать подэтапы синхронизации (`game_api` боссы, парсинг новостей `@itheprison`, синхронизация косметики/гардероба `sync_catalog`) через раздельные `try/except`:
     - Сбой одного вспомогательного этапа (например, недоступность `t.me/s/itheprison` или ошибка косметики) НЕ должен срывать сохранение новых боссов, режимов и наград в `storage/bosses_catalog.json` и инвалидацию кэшей.
     - Любые ошибки подэтапов фиксировать в `warnings: list[str]` в возвращаемом отчете и логировать через `logger.warning(...)`.
   - Убедиться, что при успешном получении боссов из `/api/boss/list?categoryId=1..4` и/или `@itheprison` новые боссы (включая Яву, Беню, Кощея) со всеми 4 режимами (`pacansky`, `blotnoy`, `avtoritetny`, `odin`), HP, ключами и наградами реально попадают в `storage/bosses_catalog.json` и сразу становятся видны в WebApp после сброса кэшей (`invalidate_runtime_caches()` + `invalidate_boss_live_overlay()`).
2. В `post_admin_catalog_sync` (`web/admin_routes.py`):
   - Проверить все передаваемые параметры в `svc.sync_bosses_and_rewards(...)` и корректную обработку ошибок без утечки необработанных `HTTP 500` при штатных сбоях сети/отсутствии активных аккаунтов.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/catalog_sync.py` - исправление вызова/сигнатуры `sync_catalog(...)`, изоляция подэтапов в `sync_bosses_and_rewards(...)`, гарантированное сохранение боссов и сброс кэшей.
- `web/admin_routes.py` - проверка аргументов и обработки ошибок в `POST /api/v1/admin/catalog/sync`.
- `tests/test_multiuser_and_catalog_improvements.py` - интеграционный тест `POST /api/v1/admin/catalog/sync`, вызывающий реальные `sync_bosses_and_rewards()` и `sync_catalog()` (с моком только HTTP-слоя, без мока самого `sync_catalog`).
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
POST /api/v1/admin/catalog/sync -> CatalogSyncService.sync_bosses_and_rewards():
  ├── Этап 1: Запрос /api/boss/list?categoryId=1..4 (живой аккаунт) -> парсинг всех режимов, HP, ключей и наград
  ├── Этап 2: Парсинг @itheprison (изолирован в try/except) -> дополнение режимов/HP/наград
  ├── Этап 3: Атомарная запись storage/bosses_catalog.json + сброс кэшей (BossAPI, CatalogCache, SetCatalogIndex)
  ├── Этап 4: sync_catalog(...) с валидной сигнатурой (изолирован в try/except) -> обновление косметики/сетов
  └── Возврат отчета {ok, added_bosses, updated_bosses, cosmetics_updated, warnings} без HTTP 500
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена ошибка при ручной синхронизации каталога боссов и наград из панели управления.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новый интеграционный тест в `tests/test_multiuser_and_catalog_improvements.py`:**
   - Вызов `POST /api/v1/admin/catalog/sync` через реальный `CatalogSyncService.sync_bosses_and_rewards()` -> реальный `CatalogSyncService.sync_catalog()` (мокается только HTTP-клиент/сеть, НЕ сам метод `sync_catalog`), проверяющий:
     - отсутствие `TypeError` и статус `HTTP 200`;
     - корректное добавление нового босса (например, Ява) со всеми 4 режимами и наградами в каталог;
     - изоляцию сбоя подэтапа (`sync_catalog` или `@itheprison`), при которой боссы все равно сохраняются и возвращается `warnings`.
2. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Фикс сигнатуры и изоляция этапов (`core/catalog_sync.py`, `web/admin_routes.py`)**:
  - Проверить сигнатуру `CatalogSyncService.sync_catalog()` и устранить `TypeError: got an unexpected keyword argument 'http_client'`.
  - Изолировать подэтапы в `sync_bosses_and_rewards()` и убедиться, что каталог боссов атомарно обновляется и кэши сбрасываются для всех пользователей.
- [ ] **Шаг 2. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Добавить реальный интеграционный тест (без мока `sync_catalog`) в `tests/test_multiuser_and_catalog_improvements.py`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_multiuser_and_catalog_improvements.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```