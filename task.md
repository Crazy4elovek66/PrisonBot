# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ ПАДЕНИЯ ТЕСТА TEST_COMBO_SECTION_NAVIGATION_IN_APP_JS В LINUX CI

Ты выступаешь в роли Senior Principal Full-Stack & QA инженера (Python 3.11 / Node.js / Vanilla JS / Pytest / GitHub Actions Linux).

**Контекст текущего состояния (`ObwakBot`, GitHub Actions CI на Ubuntu Linux):**
- При деплое в GitHub Actions (`704 passed, 1 failed`) упал тест `tests/test_combo_module.py::test_combo_section_navigation_in_app_js`:
  ```text
  AssertionError: Node probe failed: [eval]:8
    if (!fnMatch) throw new Error("switchSection not found");
  Error: switchSection not found
  ```
- В тесте используется хрупкое регулярное выражение `code.match(/function switchSection\(sec\)\s*\{[\s\S]*?\n\}/)` для извлечения функции `switchSection` из `web/static/app.js`, которое зависит от формата переносов строк (CRLF vs LF), пробелов/сигнатуры и отступа закрывающей фигурной скобки.

**Жесткие ограничения:**
- Не ослаблять суть проверки: тест должен реально выполнять `switchSection('combo')` в `vm` и проверять активацию `sec-combo`, установку заголовка `Комбо` и отсутствие редиректа на `sec-main`.
- Проверить работоспособность теста как на LF (`\n`), так и на CRLF (`\r\n`) переносах строк, чтобы полностью исключить расхождения между Windows и Ubuntu Linux CI.
- Не ломать существующие `705` тестов.
- Проверить синтаксис `web/static/app.js` через `node --check`.
- Файл `version.json` **НЕ изменять**.
- **НЕ выполнять** `git commit`, `git push` и правки на VPS.
- В `RELEASE_NOTES.md` (`<!-- bump: patch -->`) и рекомендованном commit-сообщении использовать нейтральные русскоязычные формулировки (проверить `test_release_notes_neutral_and_admin_zero_emoji`).
- Во всех файлах, комментариях и текстах использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### 1.1. Диагностика и кроссплатформенное исправление `test_combo_section_navigation_in_app_js` (`tests/test_combo_module.py`)
1. Проверить фактическое объявление и тело `switchSection` в `web/static/app.js` (включая переносы строк, отступы и закрывающую скобку) и выяснить точную причину несовпадения регулярного выражения `/function switchSection\(sec\)\s*\{[\s\S]*?\n\}/` в Linux CI.
2. Заменить хрупкое регулярное выражение в `js_probe` (`tests/test_combo_module.py`) на надежное извлечение функции:
   - Нормализовать переносы строк: `const code = fs.readFileSync("web/static/app.js", "utf8").replace(/\r\n?/g, "\n");`.
   - Извлекать `sectionTitles` и `function switchSection(...)` надежным способом (поиск объявления `function switchSection` + вырезание тела функции по балансу фигурных скобок `{` / `}` с учетом строк/комментариев либо через устойчивый парсер), без привязки к `\n\}` на нулевом отступе.
3. Убедиться, что тест корректно проверяет:
   - наличие `data-sec="combo"` и `id="sec-combo"` в `web/static/index.html`;
   - наличие `sectionTitles.combo === "Комбо"`;
   - вызов `switchSection('combo')` активирует `sec-combo` (а не `sec-main`) и выставляет `page-title` в `"Комбо"`;
   - тест одинаково стабильно проходит как при LF (`\n`), так и при CRLF (`\r\n`).

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `tests/test_combo_module.py` - кроссплатформенное извлечение `switchSection` и `sectionTitles` в `test_combo_section_navigation_in_app_js` (без зависимости от CRLF/LF и отступа `}`).
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`), если требуется, без изменения `version.json`.
- `version.json` - НЕ изменять.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

```text
test_combo_section_navigation_in_app_js:
  1. Читает web/static/app.js и нормализует \r\n -> \n
  2. Извлекает const sectionTitles = {...}; и function switchSection(...) по балансу скобок {...}
  3. Запускает vm.runInNewContext(..., sandbox) -> switchSection('combo')
  4. Проверяет: sectionTitles.combo === "Комбо", active === "sec-combo", titleText === "Комбо"
```

---

## 4. ТЕСТИРОВАНИЕ

1. Прогнать `python -m pytest -v tests/test_combo_module.py tests/test_versioning.py tests/test_admin_observability.py`.
2. Проверить, что `js_probe` проходит на копии `app.js` с принудительными LF (`\n`) и CRLF (`\r\n`).
3. Прогнать полный `python -m pytest -q tests/` на PostgreSQL 18.7 -> `705 passed, 0 failed, 0 errors`.
4. Проверить `node --check web/static/app.js`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Проверка `web/static/app.js` и фикс `tests/test_combo_module.py`**:
  - Посмотреть точное объявление `switchSection` в `web/static/app.js`.
  - Заменить хрупкий regex в `test_combo_section_navigation_in_app_js` на нормализацию переносов строк + извлечение функции по балансу фигурных скобок.
- [ ] **Шаг 2. Верификация и очистка**:
  - Проверить прохождение теста с LF и CRLF, прогнать `node --check web/static/app.js`, целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7.
  - Очистить `__pycache__` и `.pytest_cache`, проверить `git status --short` (`git commit` и `git push` НЕ делать!).
  - В отчете указать точную причину падения в Linux CI, внесенные изменения, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
node --check web/static/app.js
python -m pytest -v tests/test_combo_module.py tests/test_versioning.py tests/test_admin_observability.py
python -m pytest -q tests/
git status --short
```