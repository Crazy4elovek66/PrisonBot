# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ОШИБКИ `apiCall is not defined` В `web/static/js/sled.js`, АУДИТ КЛИЕНТСКИХ ВЫЗОВОВ И БАМП КЭША АССЕТОВ

Ты выступаешь в роли Senior Frontend & Full-Stack инженера (Vanilla JavaScript / Node.js / FastAPI / Pytest).

После деплоя раздела события **«Санки»** в консоли браузера при открытии раздела и при получении обновлений возникает ошибка времени выполнения:
`sled.js:208 loadSledState error: ReferenceError: apiCall is not defined at loadSledState (sled.js:203:18)`.

Причина: в новом модуле `web/static/js/sled.js` использован вызов несуществующей функции `apiCall(...)` вместо реального HTTP-хелпера, объявленного в `web/static/app.js` и используемого в остальных модулях `web/static/js/*.js`. Необходимо заменить все ошибочные вызовы, проверить весь `web/static/js/sled.js` на отсутствие других неопределенных идентификаторов, добавить регрессионный тест и выполнить синхронный бамп кэша ассетов.

**Жесткие ограничения и правила безопасности:**
- **Никаких правок бэкенда без необходимости:** если проблема локализована строго на фронтенде (`web/static/js/sled.js`), не менять `workers/*`, `client/*`, `core/db/*` и `web/routers/*`.
- **Запрет Emoji и пустых кнопок:** сохранить 100% соответствие `tests/test_ui_theme.py` (в клиентском UI без Emoji и пустых `<button></button>`).
- **НЕ менять** `version.json` вручную, **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания внутренней архитектуры и имен JS-функций.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Замена `apiCall` на реальный HTTP-хелпер из `web/static/app.js`
- Проверить в `web/static/app.js` и соседних модулях (`web/static/js/games_ui.js`, `web/static/js/bosses_prisons.js`, `web/static/js/profile_routine.js`), как именно называется, какую сигнатуру принимает и что возвращает глобальный HTTP-хелпер (например, `apiFetch` / `apiRequest` / `fetchJson` - сверяться строго по коду `web/static/app.js`).
- Заменить все вызовы `apiCall(...)` в `web/static/js/sled.js` (в `loadSledState`, ручном запуске заезда `POST /api/v1/sled/race`, переключении тумблера автослива и выборе силы толчка `PATCH /api/v1/sled/config` и любых других местах) на реальный хелпер с точным соблюдением формата аргументов (`method`, `body` / `json`, обработка ошибок и `res.json()` / уже распарсенного объекта).

### 1.2. Полный аудит внешних ссылок в `web/static/js/sled.js`
- Проверить все внешние функции и глобальные переменные, к которым обращается `web/static/js/sled.js` (уведомления/тосты, форматирование чисел, таймеры, `state`, `window.*`, DOM-элементы из `web/static/index.html`).
- Убедиться, что при открытии вкладки «Санки», переключении вкладки браузера (`visibilitychange`), обновлении по SSE (`live_sse.js`), переключении тумблера автослива, переключении силы толчка (`weak` / `normal` / `strong`) и нажатии ручного заезда в консоли не возникает ни одной ошибки `ReferenceError` или `TypeError`.

### 1.3. Синхронный бамп версий ассетов
- Синхронно обновить:
  - `ASSET_VERSION = "20261204_08"` в `web/static/app.js`, `web/static/index.html` и `core/version.py`;
  - `ASSET_CACHE_NAME = "prisonbot-assets-v77"` в `web/static/sw.js`.
- Обновить соответствующие ожидания версий в тестах (`tests/test_asset_cache.py`, `tests/test_ui_theme.py`, `tests/test_web_endpoints.py`, `tests/test_phase2d_frontend_modules.py`, `tests/test_post_launch_fixes.py`, `tests/test_pre_phase2_fixes.py`, `tests/test_improvements_v2.py`), не трогая `version.json`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/static/js/sled.js` - замена `apiCall` на реальный HTTP-хелпер из `web/static/app.js` и устранение любых других невалидных ссылок.
- `web/static/app.js`, `web/static/index.html`, `web/static/sw.js`, `core/version.py` - синхронный бамп до `ASSET_VERSION = "20261204_08"` и `prisonbot-assets-v77`.
- `tests/test_sled.py` - регрессионный тест (проверка отсутствия `apiCall` и реального выполнения ключевых функций `sled.js` в Node.js VM с контрактом хелпера из `app.js`).
- Тесты версий ассетов (`test_asset_cache.py`, `test_ui_theme.py`, `test_web_endpoints.py`, `test_phase2d_frontend_modules.py`, `test_post_launch_fixes.py`, `test_pre_phase2_fixes.py`, `test_improvements_v2.py`).
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Контрактная проверка `sled.js` в Node.js
- Помимо синтаксической проверки `node --check`, проверить реальное выполнение `loadSledState`, обработчиков переключения `auto_sled_enabled` / `sled_push_power` и ручного заезда в изолированном контексте `node` (через `vm.runInNewContext`), пробросив туда только те глобальные функции, которые реально объявлены в `web/static/app.js` (без мока `apiCall`). Это гарантирует, что скрытые `ReferenceError` не повторятся.

### 3.2. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Исправлена загрузка состояния и управление заездами в разделе события «Санки».
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Регрессионные проверки в `tests/test_sled.py`:**
   - В `web/static/js/sled.js` нет вызовов `apiCall(`.
   - Используемый в `web/static/js/sled.js` HTTP-хелпер реально объявлен в `web/static/app.js`.
   - Smoke-прогон через `node` подтверждает успешное выполнение `loadSledState`, переключения силы толчка и ручного заезда без `ReferenceError`.
2. **Проверка JS, целевых тестов и полного регрессионного прогона на PostgreSQL 18.7:**
   - `node --check` для `web/static/app.js`, всех `web/static/js/*.js`, `web/static/sw.js` и `web/static/admin/admin.js` -> код `0`.
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит `web/static/app.js` и `web/static/js/sled.js`**:
  - Определить точное имя и сигнатуру HTTP-хелпера в `web/static/app.js` (и проверить, как его вызывают `games_ui.js` / `bosses_prisons.js`).
  - Проверить все внешние вызовы в `web/static/js/sled.js` и заменить `apiCall` (и любые другие несуществующие идентификаторы) на реальные функции.
- [ ] **Шаг 2. Синхронный бамп ассетов и обновление `RELEASE_NOTES.md`**:
  - Обновить `ASSET_VERSION = "20261204_08"` (`app.js`, `index.html`, `core/version.py`) и `prisonbot-assets-v77` (`sw.js`), обновить тесты версий и `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json`.
- [ ] **Шаг 3. Регрессионный тест и финальная верификация**:
  - Добавить в `tests/test_sled.py` проверку отсутствия `apiCall` и Node.js smoke-тест вызовов `sled.js`.
  - Прогнать `node --check`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете указать: 1) какой именно HTTP-хелпер из `app.js` применен и сколько мест исправлено в `sled.js`, 2) подтверждение отсутствия других `ReferenceError` через Node.js smoke-прогон, 3) результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
for f in web/static/js/*.js; do node --check "$f"; done
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_sled.py tests/test_ui_theme.py tests/test_asset_cache.py tests/test_phase2d_frontend_modules.py tests/test_web_endpoints.py
python -m pytest -q tests/
git status --short
```