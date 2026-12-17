# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ВЕРСТКИ КАРТОЧКИ PROXYPOOL В АДМИН-ПАНЕЛИ

Ты выступаешь в роли Senior Frontend Engineer (HTML / CSS / Vanilla JS). Твоя задача - исправить сломанную верстку блока `ProxyPool` в админ-панели (`web/static/admin/index.html`, стили админки и `web/static/admin/admin.js`), чтобы карточка выглядела аккуратно и чисто в стиле остальных блоков админки, без наложения текста, без пропавших тумблеров и без лишних символов `|`.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Дефекты на продакшене (подтверждено скриншотом вкладки системы в админке):**
  1. **Наложение текста и пропавшие переключатели:** оба блока тумблеров («Сбор и проверка прокси» и «Редирект фонового трафика») схлопнулись в узкую колонку слева (~50px), наехали друг на друга, перекрыли заголовок карточки `ProxyPool` и верхние строки метрик, а сами ползунки тумблеров не отображаются. Причина - конфликт с существующими CSS-классами админки (фиксированная ширина / `position: absolute`), навешенными на текстовые `<label>` или контейнеры.
  2. **Мусорные префиксы `|` в строках метрик:** перед каждой строкой метрик отображается лишний символ `|` (`| Живые прокси:`, `| Средний пинг:`, `| Карантин:`, `| Редиректы / Direct fallback:`, `| Последняя проверка:`).
- **Цель:**
  1. Изучить реальный CSS админ-панели (`web/static/admin/`), найти точную причину наложения и появления `|`.
  2. Переверстать карточку `ProxyPool` с использованием собственных изолированных CSS-классов с префиксом `proxy-pool-*`, чтобы ни один внешний класс админки не мог сломать раскладку.
  3. Сделать визуально понятные, кликабельные тумблеры (toggle switch), четкое состояние `disabled` для второго тумблера при выключенном первом, аккуратную сетку метрик без `|` и чистую таблицу активных прокси.
- **Жесткие ограничения:**
  - Не менять бэкенд-логику `core/proxy_pool.py` и `web/admin_routes.py`, если в этом нет прямой необходимости.
  - Не трогать `web/static/app.js` (бюджет `< 1200` строк) и каталог `storage/`.
  - **Ноль эмодзи** в админ-панели (HTML / CSS / JS).
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) строго запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `web/static/admin/index.html` (разметка карточки `ProxyPool`)
  - Файл стилей админки в `web/static/admin/` (например, `web/static/admin/admin.css` или `<style>` внутри `web/static/admin/index.html` - уточнить по факту в репозитории)
  - `web/static/admin/admin.js` (если лишние `|` или классы рендерятся из JS)
  - `tests/test_sprint2_2_proxy_pool.py` (добавить регрессионную проверку верстки против реальных файлов админки)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Диагностика реального CSS админки

1. Проверить все CSS-правила, которые сейчас применяются к элементам карточки `ProxyPool` в `web/static/admin/index.html` (в частности, классы `.switch`, `.toggle`, `.slider`, `.metric-row`, `label`, `span` и любые правила с `position: absolute` или фиксированной шириной `width`).
2. Найти источник лишних символов `|` в строках метрик (текст в HTML, JS-шаблон или CSS `::before`).

### 3.2. Изолированная верстка карточки `ProxyPool` (`.proxy-pool-*`)

Переверстать карточку в единой темной стилистике соседних блоков админки («Блок 1. Сервер (VPS)», «Сервисные инструменты обслуживания»):

1. **Шапка карточки (`.proxy-pool-header`):**
   - `display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 14px;`
   - Слева: заголовок `ProxyPool` и подзаголовок «Пул прокси для разгрузки прямого IP от фоновых запросов».
   - Справа (`.proxy-pool-actions`): статус-бейдж (`ВЫКЛЮЧЕН` / `ПРОГРЕВ` / `ГОТОВ` / `АКТИВЕН` с понятной цветовой индикацией) и кнопка «Проверить пул сейчас».
2. **Сетка двух тумблеров (`.proxy-pool-toggles`):**
   - `display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; margin-bottom: 14px;`
   - Каждый блок тумблера (`.proxy-pool-toggle-card`):
     - `display: flex; justify-content: space-between; align-items: center; gap: 16px; padding: 12px 14px; border-radius: 10px; border: 1px solid rgba(255,255,255,0.08); background: rgba(255,255,255,0.02);`
     - Слева (`.proxy-pool-toggle-info`, `min-width: 0; flex: 1;`):
       - заголовок (`.proxy-pool-toggle-title`, `font-weight: 600; font-size: 14px; line-height: 1.3; margin-bottom: 4px;`);
       - описание (`.proxy-pool-toggle-desc`, `font-size: 12px; line-height: 1.4; opacity: 0.72;`).
     - Справа - **изолированный** переключатель (`.proxy-pool-switch`):
       - `<label class="proxy-pool-switch">` с `position: relative; display: inline-block; width: 44px; height: 24px; flex-shrink: 0; cursor: pointer;` (никакого текста внутри этого `<label>`, только `<input type="checkbox">` и `<span class="proxy-pool-slider"></span>`!).
       - Четкие стили для `:checked`, `:disabled` (`opacity: 0.45; cursor: not-allowed;`) и плавного сдвига кружка-ползунка.
       - При выключенном первом тумблере карточка второго тумблера получает модификатор `.is-disabled` (`opacity: 0.6;`), а сам `<input>` - `disabled`.
3. **Сетка метрик (`.proxy-pool-metrics`):**
   - Убрать все лишние символы `|` перед названиями метрик.
   - Оформить компактной адаптивной сеткой карточек-метрик (`display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px;`) или аккуратными строками `label` (слева) / `value` (справа, `font-weight: 600`), без наложений и пустых разрывов по ширине:
     - `Живые прокси` (`0 / 8`)
     - `Средний пинг` (`0 мс`)
     - `Карантин` (`0`)
     - `Редиректы / Direct fallback` (`0 / 0`)
     - `Последняя проверка` (`-`)
4. **Таблица активных прокси (`.proxy-pool-table-wrap`):**
   - Обернуть в `overflow-x: auto;`, скрывать когда активных прокси `0`, отображать аккуратную таблицу (Адрес, Страна, Пинг, Успехи / Ошибки) при наличии живых прокси.
5. **Сохранение JS-контрактов:**
   - Проверить все ID элементов, используемые в `web/static/admin/admin.js`, и убедиться, что оба тумблера и кнопка «Проверить пул сейчас» полностью кликабельны и корректно обновляют состояние и класс `.is-disabled`.

---

## 4. ТЕСТИРОВАНИЕ

Дополнить `tests/test_sprint2_2_proxy_pool.py` проверками реальных файлов админки (`web/static/admin/index.html`, CSS админки и `web/static/admin/admin.js`):

1. **Проверка реального HTML и CSS:**
   - Карточка `ProxyPool` использует изолированные классы `.proxy-pool-switch` / `.proxy-pool-toggle-card`, а текстовые заголовки «Сбор и проверка прокси» и «Редирект фонового трафика» **не** обернуты внутрь `.switch` / `.proxy-pool-switch` с `position: absolute`.
   - В HTML и JS отсутствуют мусорные префиксы `| Живые прокси`, `| Средний пинг`, `| Карантин`, `| Редиректы`, `| Последняя проверка`.
   - Все ID, на которые ссылается `admin.js` для блока `ProxyPool`, реально присутствуют в `web/static/admin/index.html`.
2. **Обязательные проверки синтаксиса и регрессии:**
   - `node --check web/static/admin/admin.js`
   - `tests/test_sprint2_2_proxy_pool.py`
   - `tests/test_admin_observability.py` (0 эмодзи в админке, 0 запрещенных слов в `RELEASE_NOTES.md`)
   - `tests/test_admin_panel.py`, `tests/test_versioning.py`

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Проверить реальные стили в `web/static/admin/` и зафиксировать точную причину наложения текста тумблеров и появления символов `|`.
- [ ] Переверстать карточку `ProxyPool` в `web/static/admin/index.html` и добавить изолированные стили `.proxy-pool-*` (без `position: absolute` на текстовых блоках, с чистыми toggle switch, сеткой метрик без `|` и адаптивной таблицей прокси).
- [ ] Проверить и при необходимости синхронизировать `web/static/admin/admin.js` (убрать лишние `|`, обновлять класс `.is-disabled` на карточке второго тумблера).
- [ ] Добавить проверки реальной разметки/CSS в `tests/test_sprint2_2_proxy_pool.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, без запрещенных слов).
- [ ] Выполнить проверки:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_sprint2_2_proxy_pool.py tests/test_admin_observability.py tests/test_admin_panel.py tests/test_versioning.py -v
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`storage/` и `web/static/app.js` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md` (в разделе «Ключевая логика» обязательно привести итоговый HTML-фрагмент блока тумблеров и основные правила `.proxy-pool-switch` / `.proxy-pool-toggle-card`).