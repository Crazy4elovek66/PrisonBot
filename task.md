# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ХОТФИКС CI - ИСПРАВЛЕНИЕ NODE-ТЕСТА XSS-ЭКРАНИРОВАНИЯ (`_escFr`)

Ты выступаешь в роли Senior Python/JavaScript Engineer и QA Automation Architect. Твоя задача - устранить единственное оставшееся падение GitHub Actions CI (`1 failed, 867 passed`) в `tests/test_sprint3_security_telethon_and_slots.py::test_js_xss_escaping_in_fitting_wardrobe_onboarding` (`Missing _escFr`), вызванное ошибкой разбора JS-регулярок и передачей многострочного JS-кода через аргумент `node -e` вместо `stdin`.

**ВАЖНЫЕ ОГРАНИЧЕНИЯ:**
- **НЕ ЛОМАТЬ СУЩЕСТВУЮЩИЕ ТЕСТЫ `fitting_room.js`:** сохранить доступность `_escFr` внутри `openFittingRoom` (если другие тесты извлекают `openFittingRoom` изолированно, они не должны сломаться).
- **КРОССПЛАТФОРМЕННОСТЬ:** тест обязан работать идентично на Windows (`CRLF`) и Linux CI (`LF`, `Node.js v20`).
- **ЧИСТОТА РЕПОЗИТОРИЯ:** не трогать `storage/`, не менять бизнес-логику бэкенда.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

### Точная причина падения в Linux CI
В `web/static/js/fitting_room.js` функция `_escFr` содержит регулярное выражение с двойной кавычкой:
```js
.replace(/"/g, "&quot;")
.replace(/'/g, "&#39;");
```
1. Самописный парсер `extractBalancedFunction` в `tests/test_sprint3_security_telethon_and_slots.py` отслеживает строковые литералы (`'`, `"`, `` ` ``), но **не** распознает JS-регулярные выражения (`/.../`) и комментарии (`//`, `/* */`).
2. Кавычка внутри `/"/g` переводит парсер в состояние `inDouble = true`, а закрывающая кавычка `"&quot;"` оставляет его внутри строки после нечетного числа кавычек, из-за чего закрывающая скобка `}` функции `_escFr` пропускается до конца файла, и тест падает с `AssertionError: Missing _escFr`.
3. Локально на Windows баг маскировался тем, что многострочный скрипт с обратными слэшами и кавычками передавался через аргумент командной строки `subprocess.run(["node", "-e", node_script])`, где Windows искажал экранирование, тогда как на Linux `execve` передавал байты напрямую.

### Ожидаемый результат
- Тест `test_js_xss_escaping_in_fitting_wardrobe_onboarding` стабильно и детерминированно проходит и локально на Windows, и в Linux GitHub Actions CI (`868 passed, 0 failed`).
- Реальная защита от DOM XSS в `web/static/js/fitting_room.js`, `web/static/js/wardrobe.js` и `web/static/js/onboarding.js` подтверждена без хрупких допущений.

---

## 2. КОНФИГУРАЦИЯ

### Затрагиваемые файлы
- `tests/test_sprint3_security_telethon_and_slots.py`
- `web/static/js/fitting_room.js` (проверить, при необходимости оставить совместимой с изолированными тестами `openFittingRoom`)
- `web/static/js/wardrobe.js` (только проверка)
- `web/static/js/onboarding.js` (только проверка)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Передача скрипта в Node.js через `stdin` (`tests/test_sprint3_security_telethon_and_slots.py`)
- Заменить вызов `subprocess.run(["node", "-e", node_script], ...)` на передачу скрипта через `stdin`:
  ```python
  proc = subprocess.run(
      ["node"],
      input=node_script,
      capture_output=True,
      text=True,
      encoding="utf-8",
      check=False,
  )
  ```
- Это полностью исключает расхождения экранирования аргументов командной строки между Windows и Linux.

### 3.2. Надежное извлечение JS-функций с поддержкой регулярок и комментариев (`tests/test_sprint3_security_telethon_and_slots.py`)
- В `extractBalancedFunction(source, fnName)` корректно обрабатывать:
  - однострочные (`//...`) и многострочные (`/*...*/`) комментарии;
  - строковые литералы (`'...'`, `"..."`, `` `...` ``) с экранированием `\`;
  - литералы регулярных выражений (`/.../flags`, включая классы символов `[...]` и экранирование `\/`, чтобы `/"/g` и `/'/g` не ломали состояние кавычек и скобок);
  - как `function fnName(...) { ... }`, так и `(const|let|var) fnName = ...`.
- Добавить sanity-check `assert(fnSource.length > 0 && fnSource.length < 1000, ...)` в `loadEscapeFn`, чтобы исключить тихое проглатывание остатка файла.
- Сохранить проверку на эквивалентность извлечения при `LF` и `CRLF` и проверку экранирования payload `<img src=x onerror="alert(1)"> & 'test'` (проверить наличие `&lt;img`, `&gt;`, `&amp;`, `&quot;` и отсутствие сырых `<`, `<img` во всех трех хелперах: `_escFr`, `_escW`, `_obEscapeHtml`).

### 3.3. Проверка `web/static/js/fitting_room.js`
- Проверить все тесты, затрагивающие `fitting_room.js` и `openFittingRoom`, чтобы убедиться, что текущее размещение `function _escFr(v)` внутри `openFittingRoom` не конфликтует ни с одним тестом и корректно экранирует все 8 мест `innerHTML`.
- Также проверить `web/static/js/wardrobe.js` и `web/static/js/onboarding.js` на отсутствие неэкранированных вставок и синтаксис через `node --check`.

---

## 4. ТЕСТИРОВАНИЕ

1. Запустить `test_js_xss_escaping_in_fitting_wardrobe_onboarding` напрямую (через `stdin` в `node`) и убедиться, что он извлекает именно короткое тело функции `_escFr` (а не весь файл) и проверяет все 3 файла.
2. Дополнительно проверить, что `extractBalancedFunction` корректно работает на тестовом примере с `/"/g` и `/'/g` (можно отдельным ассертом внутри того же теста).
3. Прогнать `node --check` для всех трех JS-файлов, все тесты из `tests/test_sprint3_security_telethon_and_slots.py` и все тесты, упоминающие `fitting_room`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] Прочитать `test_js_xss_escaping_in_fitting_wardrobe_onboarding` в `tests/test_sprint3_security_telethon_and_slots.py` и реализации `_escFr`, `_escW`, `_obEscapeHtml` в JS-файлах.
- [ ] Перевести запуск `node` в тесте на `stdin` (`subprocess.run(["node"], input=node_script, ...)`).
- [ ] Исправить `extractBalancedFunction` так, чтобы корректно обрабатывались JS-регулярки (`/"/g`, `/'/g`), классы символов `[...]`, комментарии и строки, и добавить проверку длины извлеченной функции.
- [ ] Убедиться, что существующие тесты `fitting_room` и весь `tests/test_sprint3_security_telethon_and_slots.py` проходят без ошибок и предупреждений.
- [ ] Очистить `.pytest_cache` и `__pycache__`, проверить `git status -s`.

### Команды проверки
```bash
node --check web/static/js/fitting_room.js web/static/js/wardrobe.js web/static/js/onboarding.js
python -m pytest -q tests/test_sprint3_security_telethon_and_slots.py
python -m pytest -q tests/ -k "fitting_room or wardrobe or onboarding or xss"
git status -s
```