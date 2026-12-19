# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 2.7.2 - УДАЛЕНИЕ УПОМИНАНИЙ ДОМЕНА ИЗ ТЕКСТОВ И ЗАМЕНА ЛОГОТИПА В ШАПКЕ /OBWAK

Ты выступаешь в роли Senior Python / FastAPI / Frontend Systems Engineer. Твоя задача - выполнить две финальные доработки публичной витрины `/obwak` и юридических документов перед отправкой на модерацию Robokassa: убрать все явные упоминания домена `zvezdoed.space` из видимого текста страниц и заменить стандартную иконку в шапке рядом с названием «Общак Бот» на качественную версию иконки сайта (`web/static/favicon.ico`).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Удаление явных упоминаний домена из текстов:**
  - Полностью убрать строки `zvezdoed.space` и `https://zvezdoed.space/obwak` из видимого текста всех страниц витрины (`/obwak`, `/obwak/offer`, `/obwak/privacy`, `/obwak/billing/success`, `/obwak/billing/fail`).
  - Внутренние навигационные ссылки между страницами витрины остаются строго относительными (`/obwak`, `/obwak/offer`, `/obwak/privacy`, `/obwak#tariffs` и т.д.).
  - Переменная `LEGAL_PUBLIC_URL` в `core/config.py` может остаться в конфиге для будущих серверных задач (например, генерации ссылок в API), но **не должна** выводиться в видимом тексте HTML-страниц `/obwak*`.
- **Замена иконки в шапке на логотип из `favicon.ico` в хорошем качестве:**
  - Убрать стандартную оранжевую иконку-заглушку рядом с «Общак Бот» в шапке всех страниц витрины.
  - Проверить `web/static/favicon.ico` и остальные файлы в `web/static/` (а также исходные ассеты проекта, из которых собирался `favicon.ico`):
    - Если в проекте есть исходник в высоком разрешении (SVG или PNG/WebP размером не менее `64x64`) или внутри самого `favicon.ico` присутствует качественный слой (`>= 64x64`, например `128x128` или `256x256`) - использовать его.
    - Если `favicon.ico` содержит только мелкие растровые слои (например, `16x16` / `32x32`) и крупного исходника нет - воссоздать точную четкую векторную копию этой эмблемы в `web/static/storefront/brand-logo.svg` (или четкий PNG `128x128` с чистой геометрией, без мыльного апскейла).
  - Вывести логотип в шапке всех 4 шаблонов (`index.html`, `offer.html`, `privacy.html`, `payment_result.html`) рядом с текстом «Общак Бот» в едином стиле (`32x32` px, аккуратное скругление, четкое отображение на Retina-экранах).
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js`, `storage/` и существующую бизнес-логику бота/Mini App.
  - **Ноль эмодзи** на всех страницах `/obwak*` и в админке.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые и добавляемые файлы:
  - `web/static/storefront/brand-logo.svg` или `web/static/storefront/brand-logo.png` (качественный файл логотипа для шапки)
  - `web/routers/storefront.py` (новый маршрут `GET /obwak/assets/brand-logo.svg` или `.png`, очистка неиспользуемого URL из публичного контекста)
  - `web/static/storefront/storefront.css` (стили `.sf-brand-mark` / `.sf-brand-logo` под изображение логотипа)
  - `web/templates/storefront/index.html`
  - `web/templates/storefront/offer.html`
  - `web/templates/storefront/privacy.html`
  - `web/templates/storefront/payment_result.html`
  - `tests/test_storefront.py`
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Удаление упоминаний домена из текстов (`offer.html`, `privacy.html`, `index.html`, `payment_result.html`)

1. В `web/templates/storefront/offer.html`:
   - Подзаголовок документа: `Редакция для веб-сервиса «Общак Бот»` (убрать `(https://zvezdoed.space/obwak)`).
   - Пункт `1.1`: убрать `(https://zvezdoed.space/obwak)` после названия `«Общак Бот»`.
   - Пункт `2.1`: заменить `опубликованной на странице https://zvezdoed.space/obwak:` на `опубликованной на сайте веб-сервиса «Общак Бот»:`.
   - Раздел `5. Реквизиты Исполнителя`: удалить строку `Адрес ресурса: https://zvezdoed.space/obwak`.
2. В `web/templates/storefront/privacy.html`:
   - Раздел `1. Оператор персональных данных`: заменить `предоставляющий доступ к веб-сервису «Общак Бот» (https://zvezdoed.space/obwak).` на `предоставляющий доступ к веб-сервису «Общак Бот».`.
3. Проверить `index.html`, `payment_result.html` и `web/routers/storefront.py`: убедиться, что подстрока `zvezdoed.space` нигде не попадает в рендер HTML-страниц `/obwak*` (включая `<meta>`, футер, модальное окно и страницы результата оплаты).

### 3.2. Исследование `favicon.ico` и подключение логотипа в шапке

1. Проверить содержимое `web/static/favicon.ico` (размеры встроенных изображений) и поискать исходники иконки в `web/static/` (например, `icon*.png`, `logo*`, `*.svg`).
2. Подготовить качественный ассет логотипа в `web/static/storefront/`:
   - Если найден исходник `>= 64x64` (или слой `>= 64x64` внутри `favicon.ico`) - сохранить его в `web/static/storefront/brand-logo.png` (или `.svg`).
   - Если исходник отсутствует и в `.ico` только мелкие слои - аккуратно воспроизвести дизайн этой иконки в четком `web/static/storefront/brand-logo.svg` (вектор, идеальная четкость при любом масштабе).
3. В `web/routers/storefront.py`:
   - Добавить публичный маршрут `GET /obwak/assets/brand-logo.svg` (или `.png` в зависимости от выбранного формата) через `FileResponse` с корректным `media_type` (`image/svg+xml` или `image/png`) и `Cache-Control: public, max-age=86400`.
4. В `index.html`, `offer.html`, `privacy.html`, `payment_result.html`:
   - Заменить стандартный inline SVG в шапке (`.sf-brand-mark`) на `<img class="sf-brand-logo" src="/obwak/assets/brand-logo.svg" alt="Общак Бот" width="32" height="32">` (или `.png`).
5. В `web/static/storefront/storefront.css`:
   - Стилизовать `.sf-brand-logo`: `width: 32px; height: 32px; border-radius: 8px; object-fit: cover; display: block; flex-shrink: 0;` без лишнего оранжевого фона-подложки, если логотип самодостаточный.

---

## 4. ТЕСТИРОВАНИЕ

Обновить `tests/test_storefront.py` и проверить:

1. **Отсутствие упоминаний домена в HTML:**
   - Ответы `GET /obwak`, `GET /obwak/offer`, `GET /obwak/privacy`, `GET /obwak/billing/success`, `GET /obwak/billing/fail` **не содержат** подстроку `zvezdoed.space` (без учета регистра).
2. **Доступность и подключение логотипа в шапке:**
   - `GET /obwak/assets/brand-logo.svg` (или `.png`) возвращает HTTP `200`, непустое тело и валидный image `content-type`.
   - Все 4 страницы (`/obwak`, `/obwak/offer`, `/obwak/privacy`, `/obwak/billing/success`, `/obwak/billing/fail`) содержат тег `<img` со ссылкой `/obwak/assets/brand-logo.` в шапке.
   - `GET /obwak/assets/favicon.ico` по-прежнему возвращает `200`.
3. **Регрессии:**
   - Все существующие проверки текстов, тарифов, `@wick_mode`, отсутствия телефона и `24/7` зеленые.
   - `test_release_notes_neutral_and_admin_zero_emoji` зеленый.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `web/static/favicon.ico` (включая размеры слоев), `web/static/`, `web/routers/storefront.py`, `web/static/storefront/storefront.css` и шаблоны `web/templates/storefront/*.html`.
- [ ] Подготовить качественный логотип `web/static/storefront/brand-logo.svg` (или `.png`) на основе `favicon.ico` и добавить маршрут его раздачи в `web/routers/storefront.py`.
- [ ] Обновить шапку во всех 4 шаблонах и стили в `storefront.css` для отображения нового логотипа.
- [ ] Удалить все видимые упоминания `zvezdoed.space` из `offer.html`, `privacy.html`, `index.html`, `payment_result.html` и контекста `storefront.py`.
- [ ] Обновить `tests/test_storefront.py` и `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_storefront.py tests/test_admin_panel.py tests/test_versioning.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js` и `storage/` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.