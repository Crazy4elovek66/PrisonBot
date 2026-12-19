# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 4.2 - МИНИ-ЧИП ПОДПИСКИ В ШАПКЕ И INFO-ЛОГИРОВАНИЕ ПЛАТЕЖЕЙ

Ты выступаешь в роли Senior Full-Stack (FastAPI + Vanilla JS/CSS + Telegram Mini App) Engineer. Твоя задача - заменить растянутую на всю ширину вторую полосу индикатора подписки под шапкой Mini App на компактный стильный мини-чип прямо в первой строке шапки (без второй строки, наложений и горизонтального скролла на любых размерах экрана), а также добавить безопасное `[INFO]`-логирование ключевых этапов оплаты в `services/billing.py` для прозрачной диагностики в `journalctl`.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Компактный мини-чип `#header-sub-pill` в первой строке шапки:**
  - Полностью убрать поведение полноширинной второй строки (баннера от края до края) под шапкой на экранах `< 960px` (включая окно Telegram Desktop шириной ~420-520px).
  - Разместить `#header-sub-pill` строго в основной (первой) строке верхней панели в единой визуальной стилистике с существующими капсулами `BETA` и пинга (`50 мс`): высота `24-28px`, тонкая цветная рамка, темный полупрозрачный фон с легким оттенком статуса, без стрелки `>` справа.
  - Клик по чипу по-прежнему сразу открывает вкладку `#sec-billing` («Подписка») с полной датой, временем и тарифами.
  - Адаптивное сжатие по ширине окна (без переноса на вторую строку, без перекрытий и без обрезки тумблера `БОТ: ВКЛ`, бейджа `Активен`, `BETA`, пинга и кнопок справа):
    - широкие экраны (`>= 1100px`): иконка щита + полный текст (`Подписка до: DD.MM HH:MM` или `Подписка не активна`);
    - средние экраны (`430px - 1099px`): компактный чип с иконкой щита + коротким текстом (`DD.MM` при активной подписке, `Нет` при неактивной);
    - узкие экраны (`< 430px`, либо если в шапке одновременно отображаются `Активен` и `BETA` и строка становится тесной): иконка-кнопка (`28x28px` / `30x30px`, в стиле кнопок меню и колокольчика) со щитом и маленькой цветной точкой-индикатором, без текстового спана.
  - Цветовые состояния сохраняются:
    - активна (`days_left > 3`): зеленый акцент (`.is-active`);
    - скоро истекает (`days_left <= 3`): янтарный/оранжевый акцент (`.is-expiring`);
    - не активна / истекла: приглушенный красный акцент (`.is-inactive`).
  - Атрибуты `title` и `aria-label` на `#header-sub-pill` всегда содержат полный текст статуса (`Подписка до: DD.MM.YYYY HH:MM` или `Подписка не активна`) для доступности и всплывающей подсказки на ПК.
- **Прозрачное `[INFO]`-логирование платежного цикла (`services/billing.py`):**
  - Сейчас в `journalctl` попадают только `WARNING` (неверная подпись) и `ERROR` (ошибка конфигурации), а успешные операции не видны.
  - Добавить информативные `[INFO]`-записи с префиксом `[BILLING]` при создании checkout-заказа, первом успешном подтверждении оплаты и продлении подписки, повторном идемпотентном вызове `ResultURL` (`already_paid`), а также понятные `WARNING`-записи при отклонении (`not_found`, `invalid_state`, `amount_mismatch`).
  - **Безопасность логов:** категорически запрещено логировать пароли Robokassa, `SignatureValue`, токены и сырые дампы `provider_payload`.
- **Жесткие ограничения:**
  - **Не трогать** `web/static/app.js` (в файле ровно `1199` строк при бюджетном тесте `< 1200`), `core/`, `storage/`, `workers/` и `web/routers/storefront.py`.
  - Сохранить скрытие `#header-sub-pill`, `#drawer-item-billing` и `#sec-billing` при `billing_enabled === false`.
  - **Ноль эмодзи** во всем измененном HTML/CSS/JS и админке.
  - В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"` (не писать ни `"лог"`, ни `"логирование"` в тексте заметок о релизе).

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `web/static/index.html` (при необходимости добавить внутренние спаны `.sub-pill-text-full` / `.sub-pill-text-short` и `.sub-pill-dot` внутри `#header-sub-pill`, убрать лишний chevron SVG `>`, обновить cache-busting параметр у `styles.css` и `billing.js` по конвенции проекта)
  - `web/static/styles.css` (заменить полноширинные sub-bar стили `#header-sub-pill` на компактный однострочный мини-чип с брейкпоинтами `>= 1100px`, `430px - 1099px` и `< 430px`)
  - `web/static/js/billing.js` (обновить `renderHeaderPill` для заполнения полного/короткого текста, `title` и `aria-label` без переполнения)
  - `services/billing.py` (добавить `[INFO]` и `[WARNING]` записи с префиксом `[BILLING]`; при необходимости сверить вызовы в `web/routers/billing.py`, чтобы не дублировать записи)
  - `tests/test_billing.py` (добавить тесты на отсутствие sub-bar правил/наличие мини-чипа и проверку `[INFO]`-логов через `caplog`)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Разметка мини-чипа (`web/static/index.html`)

1. Проверить текущую разметку шапки и `#header-sub-pill` в `web/static/index.html`.
2. Убрать стрелку-chevron (`>`) из `#header-sub-pill`, оставив элемент максимально компактным и скрытым по умолчанию (`hidden`):
   - иконка щита `svg` (`13x13` или `14x14`, `flex-shrink: 0`);
   - короткий текст `<span class="sub-pill-text sub-pill-text-short"></span>` (например, `17.06` или `Нет`);
   - полный текст `<span class="sub-pill-text sub-pill-text-full"></span>` (например, `Подписка до: 17.06 16:16` или `Подписка не активна`);
   - компактная точка-индикатор `<span class="sub-pill-dot" aria-hidden="true"></span>` (показывается только в icon-only режиме на узких экранах).
3. Проверить порядок DOM внутри шапки, чтобы мини-чип стоял в той же flex-линии, что и `BETA`, тумблер `БОТ: ВКЛ` и чип пинга (не нарушая позиционирование `left` / `center` / `right` групп шапки).
4. При наличии версионного query-параметра (`?v=...`) у подключений `styles.css` и `billing.js` в `web/static/index.html` аккуратно актуализировать его (чтобы Telegram WebView не отдавал старый CSS со второй строкой).

### 3.2. Адаптивные стили (`web/static/styles.css`)

1. Удалить старые правила для `#header-sub-pill`, которые задавали `flex-basis: 100%`, `width: 100%`, `order: ...` и растягивали индикатор на всю ширину под шапкой.
2. Задать базовые стили компактного мини-чипа в стиле `BETA` и `50 мс`:
   - `display: inline-flex; align-items: center; justify-content: center; gap: 5px;`
   - `height: 28px; padding: 0 9px; border-radius: 999px;`
   - `width: auto; max-width: fit-content; flex: 0 0 auto; white-space: nowrap;`
   - спокойный полупрозрачный темный фон и тонкая рамка (`1px solid ...`) с цветами состояний `.is-active` (зеленый), `.is-expiring` (янтарный), `.is-inactive` (приглушенный красный), аккуратный `:hover` / `:active`.
   - обязательно сохранить `#[id][hidden] { display: none !important; }` (либо существующее правило `.hidden` / `[hidden]`), чтобы при `billing_enabled === false` элемент не занимал ни пикселя.
3. Адаптивные брейкпоинты (проверить, что сама строка шапки не получает горизонтальный скролл и не сжимает тумблер/пинг/иконки):
   ```css
   /* По умолчанию: компактный чип (430px - 1099px) */
   #header-sub-pill .sub-pill-text-full { display: none; }
   #header-sub-pill .sub-pill-text-short { display: inline; }
   #header-sub-pill .sub-pill-dot { display: none; }

   /* Широкие экраны: полный текст */
   @media (min-width: 1100px) {
     #header-sub-pill .sub-pill-text-full { display: inline; }
     #header-sub-pill .sub-pill-text-short { display: none; }
   }

   /* Узкие экраны: аккуратная квадратная иконка-кнопка со щитом и цветной точкой */
   @media (max-width: 429px) {
     #header-sub-pill {
       position: relative;
       width: 30px;
       height: 30px;
       padding: 0;
       border-radius: 9px;
     }
     #header-sub-pill .sub-pill-text-full,
     #header-sub-pill .sub-pill-text-short {
       display: none;
     }
     #header-sub-pill .sub-pill-dot {
       display: block;
       position: absolute;
       top: 4px;
       right: 4px;
       width: 6px;
       height: 6px;
       border-radius: 50%;
       background: currentColor;
     }
   }
   ```
4. Дополнительно проверить поведение шапки на ширине `360px`, `430px` и `500px`, когда одновременно видны **оба** бейджа (`Активен` и `BETA`): при необходимости слегка поджать `gap` внутри `.header` на `max-width: 520px` или переключить `#header-sub-pill` в icon-only режим с `max-width: 520px`, если фактический суммарный width элементов первой строки превышает `500px`. Ориентир: на `320px - 1280px` **нет переноса шапки на вторую строку, нет наложений, нет обрезки и нет `overflow-x`**.

### 3.3. Обновление рендера в `web/static/js/billing.js`

1. Добавить компактный форматтер даты `formatSubDayMonth(iso)` -> `DD.MM` (с ведущими нулями, локальное время устройства).
2. В `renderHeaderPill(data)`:
   - безопасно заполнять `.sub-pill-text-full` и `.sub-pill-text-short` через `textContent` (без `innerHTML`);
   - для `sub.is_active === true`:
     - `fullText = "Подписка до: " + formatSubShort(sub.expires_at)` (формат `DD.MM HH:MM`);
     - `shortText = formatSubDayMonth(sub.expires_at)` (формат `DD.MM`);
     - `tooltip = "Подписка до: " + formatSubFull(sub.expires_at)` (формат `DD.MM.YYYY HH:MM`);
   - для `sub.is_active === false`:
     - `fullText = "Подписка не активна"`;
     - `shortText = "Нет"`;
     - `tooltip = "Подписка не активна - нажмите, чтобы оформить"`;
   - выставлять `pill.setAttribute("title", tooltip)` и `pill.setAttribute("aria-label", tooltip)`.
   - при `billing_enabled === false` полностью скрывать `#header-sub-pill` и `#drawer-item-billing`.

### 3.4. Безопасное `[INFO]`-логирование (`services/billing.py`)

1. Проверить текущие функции создания checkout и подтверждения оплаты в `services/billing.py` (и вызывающие обработчики в `web/routers/billing.py`, чтобы не было дублирования).
2. Добавить логирование через существующий `logger = logging.getLogger(__name__)`:
   - При создании заказа `pending`:
     ```python
     logger.info(
         "[BILLING] Checkout created: inv_id=%s telegram_id=%s plan=%s amount=%s is_test=%s source=%s",
         inv_id,
         telegram_id,
         plan_code,
         amount_rub,
         is_test,
         source,
     )
     ```
   - При успешной оплате (`status == "paid"`, первый переход):
     ```python
     logger.info(
         "[BILLING] Payment confirmed: inv_id=%s telegram_id=%s plan=%s amount=%s is_test=%s expires_at=%s",
         inv_id,
         telegram_id,
         plan_code,
         amount_rub,
         is_test,
         expires_at,
     )
     ```
   - При повторном идемпотентном вебхуке (`status == "already_paid"`):
     ```python
     logger.info(
         "[BILLING] Duplicate ResultURL ignored (already paid): inv_id=%s telegram_id=%s",
         inv_id,
         telegram_id,
     )
     ```
   - При отклонении подтверждения (`not_found`, `invalid_state`, `amount_mismatch`):
     ```python
     logger.warning(
         "[BILLING] Payment confirmation rejected: reason=%s inv_id=%s out_sum=%s",
         reason,
         inv_id,
         raw_out_sum,
     )
     ```
   - Проверить, что в лог **никогда** не попадают `password_1`, `password_2`, `SignatureValue` или секреты из `.env`.

---

## 4. ТЕСТИРОВАНИЕ

1. **Синтаксис JS:**
   - `node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js` -> `exit code 0`.
2. **Автотесты (`tests/test_billing.py`):**
   - Проверить HTML/CSS/JS на:
     - отсутствие правил `flex-basis: 100%` / `width: 100%` для `#header-sub-pill` в `web/static/styles.css`;
     - наличие `.sub-pill-text-short`, `.sub-pill-text-full` и `.sub-pill-dot` в `web/static/index.html` и логики `title` / `aria-label` в `web/static/js/billing.js`;
     - отсутствие эмодзи в `web/static/js/billing.js` и измененных блоках `index.html` / `styles.css`.
   - Проверить через `pytest` `caplog` (уровень `INFO`):
     - при создании checkout пишется `[BILLING] Checkout created` с `inv_id`, `plan`, `is_test`;
     - при успешном `POST /obwak/billing/result` пишется `[BILLING] Payment confirmed` (и в тексте лога нет тестовых паролей и `SignatureValue`);
     - при повторном `POST /obwak/billing/result` пишется `[BILLING] Duplicate ResultURL ignored (already paid)`.
     - при `amount_mismatch` пишется `[BILLING] Payment confirmation rejected`.
3. **Регрессии:**
   - `tests/test_billing.py`, `tests/test_storefront.py`, `tests/test_admin_panel.py`, `tests/test_versioning.py`, `tests/test_phase2d_frontend_modules.py` зеленые (включая проверку бюджета строк `web/static/app.js` < `1200`).
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить текущую разметку шапки и `#header-sub-pill` в `web/static/index.html`, стили `#header-sub-pill` и `.header` в `web/static/styles.css`, `renderHeaderPill` в `web/static/js/billing.js` и функции checkout/confirm в `services/billing.py` (и `web/routers/billing.py`).
- [ ] Обновить разметку `#header-sub-pill` в `web/static/index.html` (убрать chevron, добавить `.sub-pill-text-short`, `.sub-pill-text-full`, `.sub-pill-dot` и при необходимости обновить cache-busting версию ассетов).
- [ ] Заменить в `web/static/styles.css` полноширинный sub-bar на компактный однострочный мини-чип с брейкпоинтами для широких, средних и узких экранов (с учетом одновременного показа `Активен` и `BETA`, без переноса на вторую строку и без наложений).
- [ ] Обновить `renderHeaderPill` в `web/static/js/billing.js` (`formatSubDayMonth`, `title`, `aria-label`, `textContent` без `innerHTML`).
- [ ] Добавить безопасное `[INFO]` / `[WARNING]`-логирование с префиксом `[BILLING]` в `services/billing.py` без паролей и подписей.
- [ ] Расширить `tests/test_billing.py` проверками мини-чипа и `caplog`-проверками логов, обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов, включая `"лог"`).
- [ ] Выполнить проверки и полный прогон тестов:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_billing.py tests/test_storefront.py tests/test_admin_panel.py tests/test_versioning.py tests/test_phase2d_frontend_modules.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`web/static/app.js`, `core/`, `storage/`, `workers/` не затронуты) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.