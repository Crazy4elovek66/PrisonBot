# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ОФЕРТА СТРОГО ДО АВТОРИЗАЦИИ, ФИКС INTEGRITYERROR В /FRIENDS/STATS, ПЛАВНЫЙ СКРОЛЛ НА IOS И МГНОВЕННЫЙ ОТКЛИК ЧЕКБОКСОВ В МЕНЮ БОССОВ

Ты выступаешь в роли Senior Principal Full-Stack & Mobile WebApp инженера (Python 3.11 / FastAPI / SQLAlchemy 2.0 Async / PostgreSQL 18 / Vanilla JS / iOS Safari WebKit / Pytest).

**Контекст текущего состояния (`ObwakBot`, PostgreSQL 18.7, `654 passed`):**
- Боевой тест нового мобильного входа на iPhone (Telegram Mini App) прошел успешно, но выявил 4 конкретные проблемы, которые нужно исправить:
  1. **Порядок экранов онбординга:** для нового (или переподключающегося) пользователя сейчас сначала показывается окно авторизации, а нужно **строго сначала показывать пользовательское соглашение (оферту)**, и только после его принятия переходить к выбору способа входа (номер / QR / `initData`).
  2. **HTTP 500 `IntegrityError` на `GET /api/v1/friends/stats` сразу после авторизации:** в момент первого входа нового аккаунта параллельные запросы (`GET /api/v1/friends/stats` + фоновые воркеры) ловят конфликт уникальности в PostgreSQL 18 (`asyncpg` -> `sqlalchemy.exc.IntegrityError`).
  3. **Пропадание контента («пустые дыры») при быстром скролле на iOS WebApp:** на скриншотах с iPhone видно, что при быстром скролле основной ленты и модального окна «Меню боссов» часть карточек становится полностью пустой/прозрачной (классический баг композитинга iOS WebKit с `content-visibility: auto`, тяжелым `backdrop-filter` или обрезкой `overflow`), а в «Меню боссов» при 14 боссах блок «Порядок ротации (14)» занимает почти всю высоту экрана, схлопывая список боссов в узкую щель.
  4. **Тормоза и пропуски нажатий на чекбоксы в «Меню боссов»:** при выборе боссов в очередь автоатаки галочки ставятся с задержкой, и часто приходится нажимать по 2-3 раза, чтобы чекбокс сработал (из-за полной перерисовки DOM списка на каждый клик, гонки `PATCH /api/v1/config` без дебаунса и/или перезаписи состояния входящим SSE-патчем).

**Жесткие ограничения:**
- **Нулевые регрессии:** не ломать мобильный вход по номеру, QR, `initData`, удаление аккаунтов и сохранение очереди боссов.
- **Проверка статики:** проверить синтаксис всех измененных JS через `node --check` и актуальность `ASSET_VERSION` / `sw.js`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать строго нейтральные пользовательские формулировки без технических терминов (`test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Пользовательское соглашение (оферта) строго ДО окна авторизации (`web/static/js/onboarding.js`, `web/routers/accounts.py`, `core/onboarding.py`)
1. Проверить порядок шагов в `web/static/js/onboarding.js` (`checkOnboardingGate` / `renderOnboardingModal`) и `GET /api/v1/account/me` / `GET /api/v1/onboarding/status`:
   - Если у пользователя не принята актуальная версия оферты (`offer_accepted` is `False` / `offer_accepted_version != CURRENT_OFFER_VERSION`), **первым и единственным экраном** обязан показываться экран пользовательского соглашения с кнопкой принятия.
   - Переход к экрану авторизации (номер телефона / QR / `initData`) происходит **только после** успешного принятия оферты (`POST /api/v1/account/accept-offer`).
   - На бэкенде убедиться, что `POST /api/v1/onboarding/phone/start` и `POST /api/v1/account/connect/qr/start` также проверяют принятие оферты (если оферта не принята - возвращают понятный статус/ошибку, а не обходят шаг).

### 1.2. Устранение `HTTP 500 IntegrityError` на `GET /api/v1/friends/stats` (`web/routers/social.py`, `core/db/social_repo.py`)
1. Провести аудит `GET /api/v1/friends/stats` в `web/routers/social.py` и всех вызываемых им методов в `core/db/social_repo.py`:
   - Найти точное место, где при первом открытии нового аккаунта возникает гонка вставок (например, одновременная запись в `BotConfig`, `FriendStat`, `AccountFriend`, `TrackedCandidate` или другую таблицу с `UNIQUE`-индексом через паттерн `SELECT -> if None: INSERT`).
   - Заменить небезопасные `SELECT -> INSERT` на атомарный PostgreSQL upsert (`sqlalchemy.dialects.postgresql.insert(...).on_conflict_do_update(...)` / `on_conflict_do_nothing(...)`) и/или безопасную обработку `IntegrityError` с `session.rollback()` и повторным чтением.
   - Убедиться, что при 5 параллельных одновременных запросах `GET /api/v1/friends/stats` для только что созданного аккаунта все 5 возвращают `HTTP 200 OK` без единой ошибки в логах.

### 1.3. Плавный скролл без «пустых дыр» на iOS WebApp и эргономика «Меню боссов» (`web/static/styles.css`, `web/static/theme_concrete_copper.css`, `web/static/theme_winter.css`, `web/static/js/boss_menu_presets.js`)
1. **Устранение пропадания блоков при быстром скролле на iOS Safari / Telegram WebApp:**
   - Провести аудит всех CSS-файлов (`styles.css`, `theme_concrete_copper.css`, `theme_winter.css`):
     - Найти и убрать проблемные для iOS WebKit свойства на скроллируемых элементах и карточках: `content-visibility: auto` (главная причина белых/пустых дыр при быстром скролле на iOS), избыточный `contain: layout paint` на динамических карточках, тяжелые `backdrop-filter: blur(...)` внутри скроллируемых списков.
     - Добавить корректные правила скролла для мобильных контейнеров (`-webkit-overflow-scrolling: touch`, `overscroll-behavior: contain`) без сломанных `transform: translateZ(0)` на родителях `position: sticky/fixed`.
2. **Верстка модального окна «Меню боссов» на мобильных экранах:**
   - Блок «Порядок ротации (N)» не должен съедать 70% высоты экрана, когда выбрано 10-14 боссов: ограничить его высоту на мобильных (например, `max-height: 110px; overflow-y: auto` или компактная сворачиваемая полоса), чтобы основной список боссов всегда занимал большую часть модального окна и комфортно скроллился.

### 1.4. Мгновенный отклик чекбоксов в «Меню боссов» (`web/static/js/boss_menu_presets.js`, `web/static/js/bosses_prisons.js`, `web/static/js/live_sse.js`)
1. **Optimistic UI без полной перерисовки DOM:**
   - При клике на чекбокс босса (или изменении режима/лимита) немедленно (`0 мс`) обновлять визуальное состояние конкретной карточки (класс `selected`, галочка, бейдж порядка) и компактный блок «Порядок ротации», **НЕ перерисовывая `innerHTML` всего списка боссов** (это убирает дерганье скролла и потерю тапов на iOS).
   - Увеличить кликабельную область чекбокса на мобильных (`min-width: 36px; min-height: 36px; touch-action: manipulation`), чтобы на iPhone не было промахов и 300ms-задержек.
2. **Debounce сохранения и защита от гонки с SSE:**
   - Вместо отправки отдельного `PATCH /api/v1/config` на каждый одиночный клик использовать дебаунс (`350-450 мс`) + немедленную отправку при нажатии кнопки «Готово» / закрытии модалки.
   - Пока модальное окно «Меню боссов» открыто или идет сохранение (`_bossMenuDirty` / `_bossMenuSaving`), игнорировать перезапись локальной очереди боссов из входящих SSE-событий `domain_sync` / `config`, чтобы серверный кэш не «отщелкивал» только что поставленную пользователем галочку обратно.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/static/js/onboarding.js`, `web/routers/accounts.py`, `core/onboarding.py` - строгий порядок `Оферта -> Авторизация`.
- `web/routers/social.py`, `core/db/social_repo.py` - атомарный upsert и защита от `IntegrityError` на `GET /api/v1/friends/stats`.
- `web/static/styles.css`, `web/static/theme_concrete_copper.css`, `web/static/theme_winter.css` - удаление iOS-ломающих правил (`content-visibility: auto` и т.п.), адаптивная высота блока «Порядок ротации» в модалке боссов, `touch-action: manipulation` и удобная зона тапа для чекбоксов.
- `web/static/js/boss_menu_presets.js`, `web/static/js/bosses_prisons.js`, `web/static/js/live_sse.js` - Optimistic UI без перерисовки всего списка, дебаунс `PATCH /api/v1/config`, защита от перезаписи состояния через SSE во время редактирования.
- `tests/test_ux_and_friends_stats_fixes.py` - новый файл с регрессионными тестами.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Порядок онбординга
```text
Новый / удаленный пользователь открывает WebApp:
  1. Проверка offer_accepted_version:
     ├── НЕ принята -> показать ТОЛЬКО экран «Пользовательское соглашение»
     │     └── Клик «Принять» -> POST /api/v1/account/accept-offer -> переход к шагу 2
     └── Принята -> переход к шагу 2
  2. Экран авторизации (Номер телефона / QR / initData) -> авто-дожим TG -> Игра -> Основной UI
```

### 3.2. Мгновенный чекбокс в «Меню боссов»
```text
Тап по чекбоксу босса #ID:
  ├── 0 мс: обновить локальный массив _draftQueue + точечно обновить DOM карточки и бейджи ротации (БЕЗ innerHTML всего списка)
  ├── _bossMenuDirty = true (входящие SSE-обновления config не перезаписывают _draftQueue)
  ├── Перезапуск таймера debounce (400 мс)
  └── По таймеру (или клику «Готово»): 1 запрос PATCH /api/v1/config -> статус «Сохранено» -> _bossMenuDirty = false
```

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Улучшена плавность прокрутки и отклик выбора боссов на телефонах, пользовательское соглашение теперь отображается строго до входа, а также устранена ошибка загрузки статистики друзей сразу после подключения.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые регрессионные тесты (`tests/test_ux_and_friends_stats_fixes.py`):**
   - **Оферта до авторизации:** новый пользователь получает `offer_accepted=False` и `onboarding_step="offer"`; попытка стартовать авторизацию до принятия оферты корректно блокируется; после `accept-offer` открывается шаг авторизации.
   - **Конкурентный `GET /api/v1/friends/stats`:** 5 параллельных `asyncio.gather` вызовов `GET /api/v1/friends/stats` на свежем аккаунте завершаются с `200 OK` без `IntegrityError`.
   - **Фронтенд-контракты:** проверка, что в CSS нет `content-visibility: auto` на скроллируемых блоках/карточках, а в `boss_menu_presets.js` используется дебаунс сохранения и защита от перезаписи SSE.
2. **Проверка синтаксиса JS:**
   - `node --check web/static/app.js`
   - `node --check web/static/js/onboarding.js`
   - `node --check web/static/js/boss_menu_presets.js`
   - `node --check web/static/js/bosses_prisons.js`
   - `node --check web/static/js/live_sse.js`
   - `node --check web/static/sw.js`
3. **Полный прогон на PostgreSQL 18.7:**
   - `test_release_notes_neutral_and_admin_zero_emoji` -> `passed`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Порядок оферты до авторизации (`web/static/js/onboarding.js`, `web/routers/accounts.py`, `core/onboarding.py`)**:
  - Гарантировать, что экран оферты всегда показывается строго до окна авторизации для новых и повторно входящих пользователей.
- [ ] **Шаг 2. Фикс `IntegrityError` на `GET /api/v1/friends/stats` (`web/routers/social.py`, `core/db/social_repo.py`)**:
  - Найти источник гонки и перевести запись на атомарный PostgreSQL `ON CONFLICT` / безопасный retry.
- [ ] **Шаг 3. Плавный скролл на iOS и мгновенное «Меню боссов» (`styles.css`, `theme_*.css`, `boss_menu_presets.js`, `bosses_prisons.js`, `live_sse.js`)**:
  - Убрать причины пустых дыр при быстром скролле на iOS WebKit, сделать блок «Порядок ротации» компактным/скроллируемым на мобильных.
  - Перевести чекбоксы «Меню боссов» на мгновенный Optimistic UI (точечное обновление DOM), дебаунс сохранения и защиту от отката через SSE.
- [ ] **Шаг 4. Релиз-ноты, тесты и финальный отчет**:
  - Проверить `ASSET_VERSION` / `sw.js`, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
  - Создать `tests/test_ux_and_friends_stats_fixes.py`, прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать первопричину каждого из 4 пунктов, список изменений, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/js/onboarding.js
node --check web/static/js/boss_menu_presets.js
node --check web/static/js/bosses_prisons.js
node --check web/static/js/live_sse.js
node --check web/static/sw.js
python -m pytest -v tests/test_ux_and_friends_stats_fixes.py tests/test_phone_onboarding.py tests/test_admin_delete_account.py tests/test_versioning.py
python -m pytest -q tests/
git status --short
```