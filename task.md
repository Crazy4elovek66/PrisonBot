# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ТОЧНЫЙ ЗАМЕР WARM_MS ПРИ HTTP 405 В PROXYPOOL

Ты выступаешь в роли Senior Python / AsyncIO Engineer. Твоя задача - исправить точечный недочет замера теплого пинга `warm_ms` на Шаге 2б в `core/proxy_pool.py`, чтобы при ответе сервера `HTTP 405` на `HEAD` таймер не суммировал два последовательных запроса (`HEAD` + `GET`) и не отсеивал быстрые рабочие прокси.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Проблема:** В `core/proxy_pool.py` на Шаге 2б таймер `t0 = time.perf_counter()` запускается до `client.head(probe_url)`, и если игровой сервер возвращает `405 Method Not Allowed`, следом внутри того же таймера выполняется `client.get(probe_url)`. В результате `warm_ms` измеряет сумму двух запросов вместо одного, и рабочий прокси с реальным пингом ~`90` мс показывает `~180` мс и ложно отсеивается по порогу `150` мс.
- **Цель:** Запоминать рабочий HTTP-метод (`HEAD` или `GET`) еще на Шаге 2а (прогрев) и на Шаге 2б сразу выполнять ровно один запрос этим методом, измеряя честный RTT одного запроса.
- **Жесткие ограничения:**
  - Не менять остальную логику `core/proxy_pool.py`, `client/`, `web/static/app.js`, `web/static/admin/admin.js`, `storage/` и `RELEASE_NOTES.md`.
  - Сохранить 100% существующих тестов (`0 failed, 0 skipped`).

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `core/proxy_pool.py` (метод Stage 2 HTTPS-проверки прокси)
  - `tests/test_sprint2_2_proxy_pool.py` (добавить регрессионный тест на `HTTP 405` для `HEAD`)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

В `core/proxy_pool.py` на этапе Stage 2 (прогрев + замер `warm_ms`):

1. На Шаге 2а определить рабочий метод:
   ```python
   probe_method = "HEAD"
   r1 = await client.head(probe_url)
   if r1.status_code == 405:
       probe_method = "GET"
       r1 = await client.get(probe_url)
   if r1.status_code in _BAD_PROXY_STATUSES:
       return None
   ```
2. На Шаге 2б выполнить ровно один запрос выбранным методом внутри таймера:
   ```python
   t0 = time.perf_counter()
   r2 = await (client.get(probe_url) if probe_method == "GET" else client.head(probe_url))
   warm_ms = (time.perf_counter() - t0) * 1000.0
   if r2.status_code in _BAD_PROXY_STATUSES or warm_ms > max_lat:
       return None
   return warm_ms
   ```

---

## 4. ТЕСТИРОВАНИЕ

Добавить в `tests/test_sprint2_2_proxy_pool.py` тест `test_stage2_warm_rtt_reuses_get_after_head_405`:
- Смоделировать ответ `HEAD` -> `405` и `GET` -> `200`, где каждый запрос занимает условные `90` мс (при `max_latency_ms = 150`).
- Проверить, что:
  - `HEAD` вызывается ровно `1` раз (только на Шаге 2а);
  - `GET` вызывается ровно `2` раза (fallback на Шаге 2а и замер на Шаге 2б);
  - итоговый `warm_ms` отражает время одного `GET`-запроса (`<= 150` мс), и прокси успешно проходит отбор.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Обновить Stage 2 в `core/proxy_pool.py` так, чтобы Шаг 2б сразу использовал метод (`GET` или `HEAD`), подтвержденный на Шаге 2а.
- [ ] Добавить тест `test_stage2_warm_rtt_reuses_get_after_head_405` в `tests/test_sprint2_2_proxy_pool.py`.
- [ ] Запустить профильные тесты:

```bash
python -m pytest tests/test_sprint2_2_proxy_pool.py -v
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` и выдать краткий отчет строго по формату Verification Receipt из `AGENTS.md`.