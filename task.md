# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСТРАНЕНИЕ NO_CLIENT ПРИ СИНХРОНИЗАЦИИ КАТАЛОГА, ИНТЕГРАЦИЯ БОССОВ ЯВА / БЕНЯ / КОЩЕЙ СО ВСЕМИ РЕЖИМАМИ И НАГРАДАМИ И ЧЕСТНЫЙ СТАТУС В АДМИНКЕ

Ты выступаешь в роли Senior Principal Full-Stack & Reliability инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / Chrome DevTools MCP / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, `686 passed`):**
- Боевая проверка кнопки **«Синхронизировать с игрой и @itheprison»** в админ-панели выявила 3 конкретные проблемы:
  1. **Первопричина `Статус: no_client`:** в карточке синхронизации отображается `Боссов в каталоге: 58 | Последнее обновление: 2026-12-06 12:22:13 | Статус: no_client`. При нажатии на кнопку `CatalogSyncService` не смог найти живой HTTP-клиент (хотя на сервере работают активные аккаунты), из-за чего запрос к игровому API (`/api/boss/list`) вообще не выполнился.
  2. **Зеленый ложный тост при сбое:** несмотря на `Статус: no_client`, админка показала зеленый тост успеха: `Каталог обновлен: добавлено боссов 0, обновлено 0, режимов 0, постов @itheprison 13`.
  3. **Новые боссы (Ява, Беня, Кощей) отсутствуют в каталоге и поиске WebApp:** поиск по «ява» в «Меню боссов» выдает `Боссы не найдены`, в списке после Бугора (`1 000 000 000`) сразу идет Змей (`13 000 000 000`), а парсер `@itheprison` прочитал `13` постов, но добавил `0` боссов и `0` режимов (вероятно, детальные таблицы патчноута лежат в прикрепленных ссылках `telegra.ph` / `graph.org` или не матчатся с новым форматом постов, а без `boss_id` из игрового API боссы пропускаются).

**Жесткие ограничения:**
- **Ничего не выдумывать по ID боссов, категориям, наградам и сетам:** использовать открытое окно игры через MCP DevTools (`--remote-debugging-port=9222`, если доступно) и реальный игровой API / `storage/bosses_catalog.json` / `https://t.me/s/itheprison` (включая переход по ссылкам патчноутов `telegra.ph`, если детальный список в статье).
- Сохранить многопользовательскую архитектуру, работу всех существующих модулей и `686` тестов.
- В админ-панели строго **0 эмодзи** (`test_release_notes_neutral_and_admin_zero_emoji`).
- Проверить синтаксис измененных JS через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки.
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Исправление поиска активного HTTP-клиента (`no_client`) в `CatalogSyncService` (`core/catalog_sync.py`, `web/admin_routes.py`)
1. Найти точную причину, почему `_resolve_active_http_client(lifecycle_manager)` возвращает `None` (`Статус: no_client`) при наличии активных аккаунтов на проде:
   - Проверить, что именно передается в `post_admin_catalog_sync` (`web/admin_routes.py`) и какие атрибуты реально есть у `lifecycle_manager` и `runtime_registry`.
2. Реализовать многоуровневый надежный поиск живого клиента в `_resolve_active_http_client(...)`:
   - 1) Явно переданный `http_client` (если не закрыт).
   - 2) Активные рантаймы из `runtime_registry` (приоритет: `account_id == 1`, затем любой активный аккаунт с живым `http_client` / `client`, где `not is_closed`).
   - 3) Активные клиенты из `lifecycle_manager` (если там хранятся отдельные ссылки).
   - 4) Логировать в `logger.info` / `logger.warning` выбранный `account_id` или точную причину, почему клиент не найден (сколько рантаймов проверено).
3. В ответе `GET /api/v1/admin/catalog/status` и `POST /api/v1/admin/catalog/sync` возвращать:
   - `status`: `"ok"` / `"partial"` / `"no_client"` / `"error"`;
   - `client_found`: `bool`;
   - `account_id_used`: `Optional[int]`;
   - `warnings`: `list[str]`.

### 1.2. Полная интеграция новых боссов (Ява, Беня, Кощей), их режимов, наград и парсинг `@itheprison` (`core/catalog_sync.py`, `client/api/boss.py`, `storage/bosses_catalog.json`, `storage/tattoo_clothing_cache.json`, `web/static/js/bosses_prisons.js`)
1. **Проверка реальных данных игры:**
   - Проверить через MCP DevTools (`localhost:9222`, если вкладка игры открыта) и/или `bundle.js` / игровой API:
     - какие `categoryId` реально существуют в `/api/boss/list?categoryId=...` (проверить `1..6`, не вынесены ли Ява, Беня, Кощей в новую категорию или в конец существующей);
     - точные `id`, `name`, `categoryId`, `modes`/`battleModes`, `hp`, `keys` (`keyBossId`, `keysRequired`), валютные награды, сеты наколок («Гиперион», «Ужасный сон» и др.), комплекты одежды («Механик» и др.), хаты и заныканный шмот для **Явы**, **Бени** и **Кощея**.
2. **Обновление `storage/bosses_catalog.json` и `storage/tattoo_clothing_cache.json`:**
   - Актуализировать локальный каталог реальными данными новых боссов (Ява, Беня, Кощей) со всеми 4 режимами (`pacansky`, `blotnoy`, `avtoritetny`, `odin`), точными HP (`Ява: 6/18/36 млрд`, `Беня: 9/27/54 млрд`, `Кощей: 12/36/72 млрд`), ключами (`Ява: 3 ключа Полтоса`, `Беня: 2 ключа Явы`, `Кощей: 3 ключа Бени`) и всеми наградами, чтобы они сразу отображались в WebApp в «Меню боссов» и на вкладке «Боссы», корректно находились поиском (`ява`, `беня`, `кощей`) и сортировались в правильном порядке.
3. **Доработка парсера `@itheprison` (`core/catalog_sync.py`):**
   - Проверить реальную HTML-структуру постов `https://t.me/s/itheprison` (включая возможные ссылки на `telegra.ph` / `graph.org` / Instant View статьи, где расписаны таблицы HP, ключей и наград).
   - Если в посте `@itheprison` есть ссылка на статью патчноута (`telegra.ph` и т.п.), загружать ее и парсить таблицы HP, ключей и наград по боссам.
   - Гарантировать, что данные из `@itheprison` реально обогащают записи боссов в `storage/bosses_catalog.json` (режимы, HP, ключи, награды), а не возвращают `обновлено 0, режимов 0` при наличии 13 постов.
4. **Проверка отображения на фронтенде WebApp (`web/static/js/bosses_prisons.js`, `web/static/js/boss_menu_presets.js`):**
   - Убедиться, что новые боссы не отфильтровываются фронтендом по категории, отсутствию иконки или формату поля `rewards` / `modes`, и корректно отображают все 4 режима и блоки наград аналогично Бугру и Змею.

### 1.3. Честный статус и тост в админ-панели (`web/static/admin/admin.js`)
1. В обработчике кнопки `#btn-catalog-sync` (`web/static/admin/admin.js`, строго **без эмодзи**):
   - Если `data.status === "no_client"` или `data.ok === false` -> показывать тост типа `error` с понятной причиной (например: `Синхронизация не выполнена: нет активного игрового клиента (no_client)`).
   - Если есть `warnings` (`data.warnings.length > 0`) -> показывать тост типа `warning` с указанием предупреждений.
   - Зеленый тост успеха показывать **только** при `data.status === "ok"` и `data.client_found === true`.
   - Сразу обновлять метаданные карточки `#admin-catalog-sync-card` (количество боссов, время последнего обновления и статус).

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `core/catalog_sync.py` - исправление `_resolve_active_http_client()` через `runtime_registry` + `lifecycle_manager`, поддержка всех `categoryId`, доработка парсера `@itheprison` (включая статьи патчноутов), честный `status` и `client_found`.
- `web/admin_routes.py` - корректная передача `lifecycle_manager`/`runtime_registry` и отдача `status`, `client_found`, `account_id_used`, `warnings`.
- `client/api/boss.py` - проверка загрузки и мержа всех категорий, режимов и наград для новых боссов.
- `storage/bosses_catalog.json` (и при необходимости `storage/tattoo_clothing_cache.json`) - актуализация данных Явы, Бени, Кощея и их наград.
- `web/static/admin/admin.js` - честный тип тоста (`error`/`warning`/`success`) без эмодзи и мгновенное обновление карточки статуса.
- `web/static/js/bosses_prisons.js` / `web/static/js/boss_menu_presets.js` (если требуется для корректного рендера новых боссов/режимов/наград).
- `tests/test_multiuser_and_catalog_improvements.py` - новые тесты на резолв клиента из `runtime_registry`, наличие Явы/Бени/Кощея со всеми 4 режимами и наградами, и парсинг поста/статьи `@itheprison`.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
POST /api/v1/admin/catalog/sync:
  ├── _resolve_active_http_client():
  │     1. явный http_client (если не закрыт)
  │     2. runtime_registry (аккаунт #1 -> любой active с живым http_client)
  │     3. lifecycle_manager (fallback)
  │     └── если None -> status="no_client", client_found=False -> админка показывает ERROR-тост
  ├── game_api: опрос всех категорий /api/boss/list?categoryId=1..N + гардероб/сеты
  ├── @itheprison: парсинг постов + переход по ссылкам патчноутов (telegra.ph)
  ├── Мерж в storage/bosses_catalog.json (Ява, Беня, Кощей: 4 режима, HP, ключи, награды)
  └── Сброс кэшей (BossAPI, CatalogCache, SetCatalogIndex) -> мгновенно видно всем пользователям
```

### Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлен поиск активного игрового клиента при синхронизации каталога, добавлены новые боссы со всеми режимами и наградами и уточнен статус синхронизации в панели управления.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_multiuser_and_catalog_improvements.py`):**
   - **Резолв клиента из `runtime_registry`:** при `lifecycle_manager=None` и наличии активного аккаунта в `runtime_registry` `CatalogSyncService` находит его `http_client`, выполняет синк и возвращает `status == "ok"`, `client_found is True`.
   - **Честный `no_client`:** при отсутствии активных клиентов `POST /api/v1/admin/catalog/sync` возвращает `status == "no_client"`, `client_found is False` и непустой `warnings`.
   - **Новые боссы в каталоге и `get_all_bosses()`:** проверка, что **Ява**, **Беня** и **Кощей** присутствуют в каталоге и возвращаются `get_all_bosses()` со всеми 4 режимами (`pacansky`, `blotnoy`, `avtoritetny`, `odin`), корректными HP (`6/18/36 млрд`, `9/27/54 млрд`, `12/36/72 млрд`), ключами и непустыми наградами.
   - **Парсинг `@itheprison`:** проверка извлечения таблицы HP, ключей и наград из реального формата поста/статьи `@itheprison`.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/admin/admin.js`
   - `node --check web/static/js/bosses_prisons.js`
   - `node --check web/static/js/boss_menu_presets.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика `no_client` и исследование новых боссов**:
  - Найти точную причину `Статус: no_client` в `core/catalog_sync.py` / `web/admin_routes.py`.
  - Проверить через MCP DevTools (`localhost:9222`, если открыто) и/или игровой API + `@itheprison` точные ID, категории, режимы, HP, ключи и награды для Явы, Бени и Кощея.
- [ ] **Шаг 2. Исправление `CatalogSyncService`, каталога и фронтенда**:
  - Починить `_resolve_active_http_client()` с использованием `runtime_registry`.
  - Доработать парсер `@itheprison` (включая переход по ссылкам патчноутов, если таблица там) и актуализировать `storage/bosses_catalog.json` (и `tattoo_clothing_cache.json` при необходимости) реальными данными Явы, Бени и Кощея.
  - Поправить `web/static/admin/admin.js`, чтобы `no_client` / `warnings` показывались как ошибка/предупреждение, а не зеленый успех (строго 0 эмодзи).
- [ ] **Шаг 3. Релиз-ноты, тесты и финальная верификация**:
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Дополнить `tests/test_multiuser_and_catalog_improvements.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать: точную причину `no_client`, какие ID/категории/награды найдены для Явы/Бени/Кощея, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/admin/admin.js
node --check web/static/js/bosses_prisons.js
node --check web/static/js/boss_menu_presets.js
python -m pytest -v tests/test_multiuser_and_catalog_improvements.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```