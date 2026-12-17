# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СРОЧНОЕ ВОССТАНОВЛЕНИЕ СКРОЛЛА ОСНОВНОЙ СТРАНИЦЫ И УПРОЩЕНИЕ БЛОКИРОВКИ ФОНА ПОД МОДАЛКАМИ

Ты выступаешь в роли Senior Frontend / Mobile WebView Engineer (Vanilla JS / CSS / Telegram Mini Apps). Твоя задача - срочно исправить критический регресс, из-за которого после добавления `web/static/js/modal_scroll_lock.js` полностью пропал скролл на всех основных страницах Mini App даже без открытых модальных окон, убрать переусложненную логику и оставить максимально простой, надежный и физически неспособный сломать основную страницу механизм.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Критическая проблема в продакшене:** После последнего релиза у пользователей полностью перестал работать скролл на всех основных страницах приложения, даже когда ни одно модальное окно не открыто.
- **Наиболее вероятная корневая причина (обязательно проверить в коде):**
  - В `web/static/js/modal_scroll_lock.js` реализована переусложненная схема с `body.style.position = "fixed"`, `html.modal-open { overflow: hidden !important }` и глобальным перехватом `document.addEventListener("touchmove", ..., { passive: false })`.
  - При старте страницы какой-то из скрытых элементов в `web/static/index.html` (скрытый через `opacity: 0` / `visibility: hidden` / `pointer-events: none` или класс, а не `display: none`, либо имеющий `display: flex` по умолчанию в `styles.css`) ошибочно определяется как «открытая модалка». В итоге `modal-open` и глобальный блок `touchmove` вешаются сразу при загрузке и намертво замораживают всю страницу.
- **Простое и единственно правильное требование:**
  1. Когда **нет** реально видимого модального окна - скролл основной страницы должен работать на 100% нативно, без `position: fixed` на `body` и без каких-либо глобальных перехватчиков `touchmove` на `document`.
  2. Когда **есть** реально видимое модальное окно поверх - пользователь взаимодействует только с ним (скроллит список внутри модалки, а при касании темной подложки/шапки/футера модалки основная страница на фоне не прокручивается).
  3. Сохранить рабочие фиксы прошлого релиза для Android WebView (`vh`-fallback перед `dvh`, `min-height: 0`, сброс `scrollTop = 0` в меню боссов, кастомный чекбокс `.boss-queue-toggle`) и бюджет строк `web/static/app.js` (`< 1200` строк).

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `web/static/js/modal_scroll_lock.js`
  - `web/static/styles.css` (и `web/static/theme_concrete_copper.css`, если затронуто)
  - `tests/test_modal_scroll_and_webview_compat.py`
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)
- Ограничения:
  - Не трогать `web/static/app.js` (бюджет `< 1200` строк) и каталог `storage/`.
  - Не откатывать фиксы `max-height: 88vh; max-height: 88dvh;`, `.boss-queue-toggle` и `scrollTop = 0` в `boss_menu_presets.js`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Диагностика конкретной причины блокировки

1. Проверить в `web/static/index.html` и `web/static/styles.css` **все** элементы, которые попадают под селекторы в `web/static/js/modal_scroll_lock.js` (`.modal-overlay`, `#terms-modal-overlay` и др.):
   - Найти конкретный элемент, который при обычной загрузке страницы без открытых модалок прошел проверку `isOpen` в `modal_scroll_lock.js`, и зафиксировать его `id` / `class` и CSS-свойства в отчете.

### 3.2. Максимально простое и надежное решение в `web/static/js/modal_scroll_lock.js`

1. **Убрать все хрупкие хаки:**
   - **Полностью удалить** выставление `body.style.position = "fixed"`, `body.style.top = ...` и `window.scrollTo(...)` - в Telegram WebView это ломает скролл и viewport.
   - **Полностью удалить** глобальный `document.addEventListener("touchmove", ..., { passive: false })` - перехват жестов на уровне `document` не должен существовать, чтобы при отсутствии открытой модалки основную страницу было физически невозможно заблокировать.
2. **Строгая проверка реальной видимости модального оверлея (`isOverlayTrulyVisible(el)`):**
   - Элемент считается открытой модалкой **только** если выполнены **все** условия одновременно:
     - `el` не имеет атрибута `hidden` и класса `hidden`;
     - `getComputedStyle(el)`:
       - `display !== "none"`
       - `visibility !== "hidden"` и `visibility !== "collapse"`
       - `pointerEvents !== "none"`
       - `parseFloat(opacity || "1") > 0.05`
     - `el.getBoundingClientRect()` имеет `width > 0 && height > 0`.
3. **Изолированная блокировка прокрутки фона (только пока модалка реально видна):**
   - **CSS-уровень:** добавлять класс `modal-open` на `html` и `body` (`overflow: hidden !important; overscroll-behavior: none !important;`) **только** когда `getVisibleOverlays().length > 0`. Как только видимых оверлеев `0` - гарантированно снимать `modal-open`.
   - **Уровень самого оверлея (а не `document`):** вешать обработчик `touchmove` (`{ passive: false }`) и `wheel` (`{ passive: false }`) **непосредственно на сами элементы оверлеев** (`.modal-overlay`, `#terms-modal-overlay`):
     - Если жест/колесико происходит **внутри** прокручиваемого контейнера модалки (элемент внутри этого оверлея, у которого `overflow-y: auto|scroll` и `scrollHeight > clientHeight`) - **не вызывать `preventDefault()`** (разрешить штатный скролл списка внутри модалки).
     - Если жест/колесико происходит на темной подложке оверлея, шапке или футере модалки (вне прокручиваемого списка) - вызывать `e.preventDefault()`, чтобы фон под модалкой не двигался.
     - Когда модалка закрыта (`display: none` или `pointer-events: none`), ее элемент физически не получает никаких событий `touchmove`/`wheel`, поэтому скролл основной страницы **ни при каких условиях не может быть заблокирован**.

---

## 4. ТЕСТИРОВАНИЕ

Обновить `tests/test_modal_scroll_and_webview_compat.py`, добавив критическую регрессионную проверку на реальной разметке:

1. **Тест стартового состояния реального `index.html` + `styles.css`:**
   - Прочитать реальные элементы-оверлеи из `web/static/index.html` и их дефолтные правила из `web/static/styles.css`.
   - Проверить, что при загрузке страницы без открытых модалок `modal_scroll_lock.js` находит **ровно 0 открытых модалок**, НЕ добавляет класс `modal-open` на `html`/`body` и НЕ выставляет `body.style.position = "fixed"`.
2. **Тест реального открытия и закрытия модалки:**
   - Оверлей со стилем `display: flex; opacity: 0; pointer-events: none` (скрытый через opacity/pointer-events) НЕ активирует `modal-open`.
   - Реально видимый оверлей (`display: flex; opacity: 1; visibility: visible; pointer-events: auto; rect > 0`) активирует `modal-open`, блокирует `touchmove` на своей подложке, разрешает `touchmove` внутри прокручиваемого списка и полностью снимает `modal-open` после закрытия.
3. **Отсутствие опасных паттернов:**
   - В `web/static/js/modal_scroll_lock.js` нет `document.addEventListener("touchmove"` и нет `body.style.position = "fixed"`.
4. **Синтаксис и бюджет строк:**
   - `node --check` и тесты модульности/версионирования проходят на 100%.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Найти в `web/static/index.html`, `web/static/styles.css` и `web/static/js/modal_scroll_lock.js` конкретный элемент, который ложно сработал как открытая модалка на старте, и указать его в отчете.
- [ ] Переписать `web/static/js/modal_scroll_lock.js` по простой и надежной схеме из раздела `3.2` (без `position: fixed` на `body`, без `document`-слушателя `touchmove`, со строгой проверкой видимости и обработчиками только на самих оверлеях).
- [ ] Проверить `web/static/styles.css` на отсутствие правил, блокирующих скролл основной страницы без класса `modal-open`.
- [ ] Обновить `tests/test_modal_scroll_and_webview_compat.py` и `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
- [ ] Запустить проверки:

```bash
node --check web/static/js/modal_scroll_lock.js web/static/js/boss_menu_presets.js web/static/app.js
python -m pytest tests/test_modal_scroll_and_webview_compat.py tests/test_phase2d_frontend_modules.py tests/test_versioning.py -v
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`) и проверить `git status -s` (убедиться, что `storage/` и `web/static/app.js` не затронуты).