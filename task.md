# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 2.7.3 - ВЫНЕСЕНИЕ SERVICE_BOT_USERNAME ДЛЯ КНОПКИ ВОЗВРАТА В @OBWAK_BOT НА /OBWAK/BILLING/SUCCESS

Ты выступаешь в роли Senior Python / FastAPI Systems Engineer. Твоя задача - исправить ссылку кнопки перехода в Telegram-бота на странице `/obwak/billing/success` (и в любых других местах публичной витрины `/obwak*`), чтобы она вела строго на сервисного бота `@obwak_bot` (`https://t.me/obwak_bot`), не затрагивая существующую переменную `BOT_USERNAME`, которая используется для игровой авторизации (`RequestWebViewRequest`).

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Разделение игрового и сервисного Telegram-ботов:**
  - Переменная `BOT_USERNAME` в `core/config.py` и `.env` используется в `telegram/webview.py` и `core/onboarding.py` для игрового `RequestWebViewRequest` - ее **категорически запрещено менять или переиспользовать** для ссылок на витрине.
  - Добавить новую отдельную настройку `SERVICE_BOT_USERNAME: str = "obwak_bot"` для публичных ссылок возврата в Telegram-бота сервиса «Общак Бот».
- **Исправление ссылки на `/obwak/billing/success`:**
  - Кнопка перехода в Telegram-бота на `/obwak/billing/success` (и везде в `web/routers/storefront.py`, где ранее читался `BOT_USERNAME`) должна формировать URL `https://t.me/<SERVICE_BOT_USERNAME>` (по умолчанию `https://t.me/obwak_bot`).
  - Исключить любую возможность попадания значения `BOT_USERNAME` (например, `true_prison_bot` или `oldprison_bot`) в HTML страниц `/obwak*`.
- **Жесткие ограничения:**
  - **Не трогать** `BOT_USERNAME`, `telegram/webview.py`, `core/onboarding.py`, `web/static/app.js`, `storage/` и бизнес-логику бота/Mini App.
  - **Ноль эмодзи** на всех страницах `/obwak*` и в админке.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `core/config.py` (добавить `SERVICE_BOT_USERNAME: str = "obwak_bot"`)
  - `.env.example` (добавить `SERVICE_BOT_USERNAME="obwak_bot"`)
  - `web/routers/storefront.py` (переключить чтение юзернейма бота для ссылки возврата с `BOT_USERNAME` на `SERVICE_BOT_USERNAME`)
  - `tests/test_storefront.py` (добавить тесты на ссылку `https://t.me/obwak_bot` и изоляцию от `BOT_USERNAME`)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Конфигурация (`core/config.py`, `.env.example`)

1. В классе `Settings` (`core/config.py`):
   - Оставить `BOT_USERNAME` без изменений.
   - Добавить поле `SERVICE_BOT_USERNAME: str = "obwak_bot"` рядом с настройками витрины/бота.
2. В `.env.example`:
   - Оставить `BOT_USERNAME` без изменений.
   - Добавить `SERVICE_BOT_USERNAME="obwak_bot"`.

### 3.2. Роутер витрины (`web/routers/storefront.py`)

1. Найти все обращения к `BOT_USERNAME` в `web/routers/storefront.py` (включая строку ~245).
2. Заменить чтение `settings.BOT_USERNAME` на `settings.SERVICE_BOT_USERNAME`:
   - Нормализовать значение: `str(getattr(settings, "SERVICE_BOT_USERNAME", "") or "").strip().lstrip("@")`.
   - Если значение не пустое - формировать безопасный URL `https://t.me/{_esc(service_bot_username)}` (или валидировать/экранировать аналогично `_get_legal_context()`).
   - Если значение пустое - корректно скрывать или фоллбэчить кнопку возврата без битой ссылки `https://t.me/`.
3. Проверить шаблоны `web/templates/storefront/*.html`, чтобы убедиться, что в них нет жестких упоминаний стороннего бота или `BOT_USERNAME`.

---

## 4. ТЕСТИРОВАНИЕ

Обновить `tests/test_storefront.py` и проверить:

1. **Изоляция от `BOT_USERNAME` и корректный дефолт:**
   - При `monkeypatch.setattr(settings, "BOT_USERNAME", "true_prison_bot")` страница `GET /obwak/billing/success` содержит ссылку `https://t.me/obwak_bot` и **не содержит** `true_prison_bot`.
   - На `/obwak`, `/obwak/offer`, `/obwak/privacy`, `/obwak/billing/fail` также отсутствует `true_prison_bot`.
2. **Нормализация и экранирование `SERVICE_BOT_USERNAME`:**
   - При подмене `SERVICE_BOT_USERNAME` на `"@custom_obwak_bot"` ссылка корректно строится как `https://t.me/custom_obwak_bot` (без двойного `@`).
   - При подмене `SERVICE_BOT_USERNAME` на значение со спецсимволами HTML корректно экранируется.
3. **Регрессии:**
   - `test_release_notes_neutral_and_admin_zero_emoji` зеленый.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `core/config.py`, `.env.example`, `web/routers/storefront.py` и `tests/test_storefront.py`.
- [ ] Добавить `SERVICE_BOT_USERNAME: str = "obwak_bot"` в `core/config.py` и `.env.example`, не изменяя `BOT_USERNAME`.
- [ ] Переключить формирование ссылки на бота в `web/routers/storefront.py` на `SERVICE_BOT_USERNAME` с очисткой пробелов, ведущего `@` и HTML-экранированием.
- [ ] Добавить тесты в `tests/test_storefront.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_storefront.py tests/test_admin_panel.py tests/test_versioning.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`telegram/webview.py`, `core/onboarding.py`, `web/static/app.js` и `storage/` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.