# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 2.7.1 - ЗАМЕНА ТЕЛЕФОНА НА ПОДДЕРЖКУ В TELEGRAM И ПОДКЛЮЧЕНИЕ FAVICON НА ВИТРИНЕ /OBWAK

Ты выступаешь в роли Senior Python / FastAPI / Frontend Systems Engineer. Твоя задача - внести точечные правки в публичную витрину `/obwak` перед отправкой ресурса на модерацию Robokassa: полностью убрать личный номер телефона из кода и отображаемых страниц, добавить контакт поддержки в Telegram (`@wick_mode`) и подключить иконку вкладки `web/static/favicon.ico` на всех страницах `/obwak*`.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Удаление личного телефона:**
  - Убрать захардкоженный номер `+7 961 677-43-04` из `core/config.py`, `.env.example`, шаблонов и тестов.
  - Переменная `LEGAL_CONTACT_PHONE` должна остаться опциональной со значением по умолчанию `""` (пустая строка). Если она пустая - строка «Телефон» на страницах `/obwak`, `/obwak/offer`, `/obwak/privacy` и `/obwak/billing/*` **не рендерится вообще** (никаких пустых строк и двоеточий).
- **Добавление контакта поддержки в Telegram:**
  - Добавить настройку `LEGAL_SUPPORT_TELEGRAM` со значением по умолчанию `"@wick_mode"`.
  - В подвале витрины (`/obwak`), в реквизитах Оферты (`/obwak/offer`), в контактах Политики ПДн (`/obwak/privacy`) и в блоке поддержки на `/obwak/billing/fail` отображать кликабельную ссылку на поддержку в Telegram (`https://t.me/wick_mode`, текст `@wick_mode`, с `target="_blank" rel="noopener noreferrer"`).
- **Подключение иконки вкладки (`favicon.ico`):**
  - Отдавать существующий файл `web/static/favicon.ico` по маршруту `GET /obwak/assets/favicon.ico` (чтобы браузер стабильно загружал иконку через уже настроенный в Nginx блок `location ^~ /obwak` без зависимости от корня `/`).
  - Прописать `<link rel="icon" href="/obwak/assets/favicon.ico" type="image/x-icon">` в `<head>` всех HTML-шаблонов витрины.
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js`, `storage/` и существующую бизнес-логику бота/Mini App.
  - **Ноль эмодзи** на всех страницах `/obwak*` и в админке.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `core/config.py` (`LEGAL_CONTACT_PHONE: str = ""`, новая переменная `LEGAL_SUPPORT_TELEGRAM: str = "@wick_mode"`)
  - `.env.example` (очистить дефолтный телефон `LEGAL_CONTACT_PHONE=`, добавить `LEGAL_SUPPORT_TELEGRAM=@wick_mode`)
  - `web/routers/storefront.py` (новый маршрут `GET /obwak/assets/favicon.ico`, условный рендер телефона и рендер ссылки на Telegram-поддержку в `_get_legal_context()`)
  - `web/templates/storefront/index.html`
  - `web/templates/storefront/offer.html`
  - `web/templates/storefront/privacy.html`
  - `web/templates/storefront/payment_result.html`
  - `tests/test_storefront.py` (обновить проверки контактов и добавить тест `favicon.ico`)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Конфигурация контактов (`core/config.py`, `.env.example`)

1. В `Settings` (`core/config.py`):
   - Изменить `LEGAL_CONTACT_PHONE: str = ""` (убрать `+7 961 677-43-04` из кода полностью).
   - Добавить `LEGAL_SUPPORT_TELEGRAM: str = "@wick_mode"`.
2. В `.env.example`:
   - Заменить строку `LEGAL_CONTACT_PHONE=...` на пустую `LEGAL_CONTACT_PHONE=`.
   - Добавить `LEGAL_SUPPORT_TELEGRAM=@wick_mode`.

### 3.2. Безопасный рендер контактов и раздача `favicon.ico` (`web/routers/storefront.py`)

1. **Утилита нормализации Telegram-контакта:**
   - Из `settings.LEGAL_SUPPORT_TELEGRAM` (если не пусто) убирать пробелы и ведущий `@` для формирования URL `https://t.me/<handle>`, а для отображения использовать `@<handle>` (с обязательным HTML-экранированием через `_esc()`).
   - Если `settings.LEGAL_CONTACT_PHONE.strip()` не пусто - формировать готовый HTML-фрагмент строки телефона (для футера и карточек реквизитов). Если пусто - передавать пустую строку `""`, чтобы блок телефона полностью отсутствовал в DOM.
   - Аналогично для `LEGAL_SUPPORT_TELEGRAM`: если задано - рендерить строку «Поддержка в Telegram: `<a href="https://t.me/wick_mode" target="_blank" rel="noopener noreferrer">@wick_mode</a>`» в подвале, в разделе «5. Реквизиты Исполнителя» Оферты и в разделе «6. Контакты Оператора» Политики ПДн.
2. **Маршрут иконки `GET /obwak/assets/favicon.ico`:**
   - Добавить публичный `GET /obwak/assets/favicon.ico` в `storefront_router`, возвращающий `FileResponse` для `web/static/favicon.ico` с `media_type="image/x-icon"` и заголовком `Cache-Control: public, max-age=86400`.
   - Проверить корректное разрешение пути относительно корня проекта (аналогично тому, как резолвится `storefront.css`), чтобы маршрут не зависел от текущей рабочей директории.

### 3.3. Обновление шаблонов (`web/templates/storefront/*.html`)

1. Во все 4 шаблона (`index.html`, `offer.html`, `privacy.html`, `payment_result.html`) внутри `<head>` добавить:
   ```html
   <link rel="icon" href="/obwak/assets/favicon.ico" type="image/x-icon">
   ```
2. Заменить жесткую разметку строки «Телефон: ...» на условный плейсхолдер из контекста и добавить плейсхолдер ссылки на поддержку в Telegram (`@wick_mode`).
3. На странице неуспешной оплаты (`/obwak/billing/fail` в `payment_result.html`) убедиться, что пользователь может обратиться в поддержку как на `obwakbot@gmail.com`, так и в Telegram `@wick_mode`.

---

## 4. ТЕСТИРОВАНИЕ

Обновить `tests/test_storefront.py` и проверить:

1. **Отсутствие личного телефона по умолчанию:**
   - При дефолтных настройках на `/obwak`, `/obwak/offer` и `/obwak/privacy` **не встречаются** строка `961 677-43-04` и слово `Телефон:`.
   - При подмене `settings.LEGAL_CONTACT_PHONE` через `monkeypatch` строка телефона корректно появляется и HTML-экранируется.
2. **Наличие контакта поддержки в Telegram:**
   - На `/obwak`, `/obwak/offer` и `/obwak/privacy` присутствуют `@wick_mode` и ссылка `https://t.me/wick_mode`.
   - При подмене `settings.LEGAL_SUPPORT_TELEGRAM` на значение со спецсимволами выполняется HTML-экранирование.
3. **Доступность и подключение `favicon.ico`:**
   - `GET /obwak/assets/favicon.ico` возвращает HTTP `200`, непустое тело и `content-type` `image/x-icon` (или `image/vnd.microsoft.icon`).
   - Все 4 страницы (`/obwak`, `/obwak/offer`, `/obwak/privacy`, `/obwak/billing/success`, `/obwak/billing/fail`) содержат `<link rel="icon" href="/obwak/assets/favicon.ico"`.
4. **Регрессии:**
   - `test_release_notes_neutral_and_admin_zero_emoji` зеленый.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `core/config.py`, `.env.example`, `web/routers/storefront.py`, `web/templates/storefront/*.html` и `tests/test_storefront.py`.
- [ ] Убрать дефолтный номер `+7 961 677-43-04` из `core/config.py` и `.env.example`, добавить `LEGAL_SUPPORT_TELEGRAM: str = "@wick_mode"`.
- [ ] Обновить `web/routers/storefront.py`: добавить `GET /obwak/assets/favicon.ico`, условный рендер телефона и рендер ссылки на Telegram-поддержку с HTML-экранированием.
- [ ] Обновить все шаблоны в `web/templates/storefront/`: добавить `<link rel="icon" href="/obwak/assets/favicon.ico" type="image/x-icon">`, убрать жесткий вывод телефона, вывести `@wick_mode`.
- [ ] Обновить `tests/test_storefront.py` и `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов).
- [ ] Запустить проверки и полный прогон:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_storefront.py tests/test_admin_panel.py tests/test_versioning.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js` и `storage/` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.