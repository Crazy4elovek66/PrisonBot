# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ИСПРАВЛЕНИЕ РЕГРЕССИИ ЗАГРУЗКИ ИКОНОК (`404 /static/assets/icons/...`) ЗА REVERSE-PROXY `/prison/` В `forwarded_prefix_middleware`

Ты выступаешь в роли Senior Principal Backend & FastAPI инженера (Python / Starlette / FastAPI / Nginx Reverse Proxy / Pytest).

После выкатки Фазы 1А/1Б на продакшне (`https://zvezdoed.space/prison/`) проявилась регрессия: все иконки внутри `index.html`, указанные через `/static/assets/icons/...`, перестали переписываться на `/prison/static/assets/icons/...`. Браузер запрашивает их от корня домена (`GET https://zvezdoed.space/static/assets/icons/keys.webp?v=20261130_05`) и получает `404 Not Found` (`Content-Type: application/json`, `Content-Length: 22` от корневого сервиса).

Твоя задача - найти точную причину поломки `forwarded_prefix_middleware` в `web/app.py`, исправить ее и закрыть жестким регрессионным тестом, воспроизводящим реальную последовательность запросов `deploy.yml` + Nginx + `Accept-Encoding: gzip`.

**Жесткие ограничения и правила безопасности:**
- **НЕ ослаблять** защиту безопасности из Фазы 1А (недопустимо принимать `X-Forwarded-Prefix` от произвольных внешних IP - доверять только `TRUSTED_PROXIES`, включая `127.0.0.1`, `::1`, `::ffff:127.0.0.1`, `testclient`).
- **НЕ трогать** игровые таймеры, бизнес-логику воркеров (включая все оптимизации Фазы 1Б и Фазы 1В), админ-панель `/admin`, `web/static/*`, `ASSET_VERSION` и `version.json`.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` написать строго нейтральный пользовательский текст (`<!-- bump: patch -->`) без упоминания админ-панели и внутренней инфраструктуры.
- Во всех строках, коде, комментариях и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Восстановление 100% загрузки всех иконок и статики под `/prison/`:**
   - При обращении к `GET /` (а также `GET /app.js`, `GET /static/app.js` и JSON-ответам `/api/v1/*`) за Nginx с заголовком `X-Forwarded-Prefix: /prison` (включая запросы с `Accept-Encoding: gzip` и после предварительного `curl http://127.0.0.1:8085/` без префикса из `deploy.yml`) все ссылки `"/static/...`, `'/static/...`, `` `/static/... `` и `"/api/v1...` в HTML/JS/JSON должны гарантированно переписываться на `"/prison/static/...` и `"/prison/api/v1...`.
   - В итоговом HTML-ответе `GET /` за прокси `/prison` не должно оставаться ни одного непереписанного `src="/static/assets/icons/` (0 ошибок `404` по иконкам в консоли браузера).
2. **Исключение отравления кэша между запросами с префиксом и без префикса:**
   - Запрос без `X-Forwarded-Prefix` (например health check в `deploy.yml`) никогда не должен отравлять кэш для последующих запросов с `X-Forwarded-Prefix: /prison` и наоборот.
   - На переписываемых HTML/JS/JSON ответах добавлять заголовок `Vary: X-Forwarded-Prefix`, чтобы браузер и промежуточные прокси (Cloudflare/Nginx) не смешивали версии ответа.
3. **Сохранение скорости из Фазы 1Б:**
   - Оставить байтовый fast-path для JSON-ответов без `/api/v1` и `/static`, а также RAM-кэш переписанных `/` и `/app.js` по корректному ключу `(prefix, req_path, mtime)`.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые файлы
- `web/app.py` - диагностика и исправление `forwarded_prefix_middleware`, порядка middleware относительно `SSEAwareGZipMiddleware` / `security_headers_middleware`, нормализации IPv4-mapped IPv6 (`::ffff:127.0.0.1`) в проверке `TRUSTED_PROXIES`, кэша `_PREFIX_REWRITE_CACHE` и заголовка `Vary: X-Forwarded-Prefix`.
- `web/auth.py` - при необходимости унифицировать хелпер проверки доверенного прокси (`is_trusted_proxy_ip(peer_ip)` с поддержкой `::ffff:127.0.0.1`), чтобы `web/auth.py` и `web/app.py` использовали единую надежную логику.
- `RELEASE_NOTES.md` - краткий нейтральный патч (`<!-- bump: patch -->`).
- `tests/test_web_api.py` и/или `tests/test_performance_phase1b.py` - полный регрессионный тест на последовательность `healthcheck без префикса -> браузер с X-Forwarded-Prefix: /prison + Accept-Encoding: gzip` и проверку отсутствия непереписанных `/static/assets/icons/`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Диагностика точной первопричины в `web/app.py`
Перед правкой выполнить `git diff pre-phase1-stable..HEAD -- web/app.py web/auth.py` и проверить **все 5 вероятных причин** поломки переписывания `GET /`:
1. **Порядок middleware относительно `SSEAwareGZipMiddleware`:**
   - В Starlette последний добавленный middleware оборачивает предыдущие (LIFO). Если `forwarded_prefix_middleware` оказался **снаружи** `SSEAwareGZipMiddleware` (или после сжатия), он получает сжатые gzip-байты (`b"\x1f\x8b..."`), в которых `b"/static/" not in raw_body` всегда истинно -> fast-path пропускает переписывание!
   - Убедиться, что `forwarded_prefix_middleware` выполняется **строго внутри** `SSEAwareGZipMiddleware` (работает с несжатым телом, а GZip сжимает уже переписанный ответ).
2. **Проверка `TRUSTED_PROXIES` и `peer_ip`:**
   - Проверить, что именно возвращает `request.client.host` (включая IPv4-mapped IPv6 `::ffff:127.0.0.1` и `localhost`).
   - В едином хелпере `is_trusted_proxy_ip(peer_ip: str) -> bool`: нормализовать `::ffff:` префикс (`if ip.startswith("::ffff:"): ip = ip[7:]`) перед сравнением с `TRUSTED_PROXIES`.
3. **Проверка `_PREFIX_REWRITE_CACHE` и `serve_index()`:**
   - Проверить, не перезаписывает ли кэш `serve_index()` или `_PREFIX_REWRITE_CACHE` один и тот же буфер, не используется ли неверный `mtime` / `req_path` (например `/` vs `/index.html`) и не пропускается ли `HTMLResponse` из-за несовпадения `content-type` или `raw_body`.
4. **Байтовый fast-path и замены:**
   - Проверить все варианты кавычек и пробелов в `index.html` (`src="/static/assets/icons/..."`, `href="/static/..."`, `'/static/...'`, `` `/static/... ``, `"/api/v1...`).
   - Проверить, что при переписывании через `bytes` корректно заменяются все 9 паттернов для кавычек `b'"'`, `b"'"`, `b"`"`:
     - `quote + b"/api/v1"` -> `quote + prefix_b + b"/api/v1"`
     - `quote + b"/static/"` -> `quote + prefix_b + b"/static/"`
     - `quote + b"/static" + quote` -> `quote + prefix_b + b"/static" + quote`
   - При переписывании обязательно удалять старый `content-length` из `raw_headers` и добавлять `Vary: X-Forwarded-Prefix` (не дублируя, если уже есть в `Vary`).
5. **Надежная работа `X-Forwarded-Prefix` при повторном чтении `response.body_iterator`:**
   - Убедиться, что `Response` пересоздается корректно с сохранением всех `Set-Cookie` заголовков (`raw_headers`), `media_type` и `status_code`.

### 3.2. Проверка сохранности Фазы 1В
- Проверить `git status --short` и `git log -n 3 --oneline`: убедиться, что все правки Фазы 1В (`workers/boss_worker.py`, `core/scheduler.py`, `client/api/social.py`, `core/config.py`) на месте и не потеряны.

### 3.3. Обновление `RELEASE_NOTES.md`
- `ASSET_VERSION` не менять (если фронтенд-файлы не трогаются).
- Обновить `RELEASE_NOTES.md`:
  ```markdown
  <!-- bump: patch -->
  Исправлена загрузка статических иконок интерфейса при работе веб-версии за прокси-сервером.
  ```

---

## 4. ТЕСТИРОВАНИЕ

Добавить в `tests/test_web_api.py` (или `tests/test_performance_phase1b.py`) комплексный регрессионный тест:

1. **Реальный сценарий деплоя и браузера (без префикса -> с префиксом + GZip):**
   - Шаг 1: `GET /` без `X-Forwarded-Prefix` (имитация `curl http://127.0.0.1:8085/` из `deploy.yml`) -> `200 OK`, содержит `src="/static/assets/icons/`.
   - Шаг 2: `GET /` с `X-Forwarded-Prefix: /prison` и `Accept-Encoding: gzip` -> `200 OK`, тело корректно распаковывается `httpx`, содержит `"/prison/static/assets/icons/keys.webp` и `"/prison/static/assets/icons/authority.webp`, и **НЕ содержит** ни одного непереписанного `src="/static/assets/icons/` и `href="/static/`!
   - Шаг 3: `GET /app.js` без префикса, затем `GET /app.js` с `X-Forwarded-Prefix: /prison` и `Accept-Encoding: gzip` -> содержит `const API_BASE = "/prison/api/v1"`.
   - Шаг 4: повторный `GET /` без префикса -> снова отдает чистые `/static/assets/icons/` (кэши с префиксом и без префикса изолированы).
2. **Проверка IPv4-mapped IPv6 и недоверенного IP:**
   - `is_trusted_proxy_ip("::ffff:127.0.0.1")` -> `True`.
   - Запрос от внешнего недоверенного IP (например `203.0.113.10`) с поддельным `X-Forwarded-Prefix: /evil` -> префикс игнорируется (`"/evil/static/` отсутствует в ответе).
3. **Проверка `Vary` и полного набора тестов:**
   - Проверить наличие `X-Forwarded-Prefix` в заголовке `Vary` ответа `GET /`.
   - Прогнать `node --check web/static/app.js && node --check web/static/sw.js && node --check web/static/admin/admin.js`.
   - Полный `python -m pytest -q tests/` -> `0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Диагностика первопричины (`git diff pre-phase1-stable..HEAD -- web/app.py web/auth.py`)**:
  - Найти конкретный дефект, из-за которого `GET /` за Nginx с `X-Forwarded-Prefix: /prison` отдавал непереписанные `src="/static/assets/icons/..."`.
- [ ] **Шаг 2. Точечный фикс в `web/app.py` (и `web/auth.py` при необходимости)**:
  - Исправить порядок middleware / проверку `TRUSTED_PROXIES` (включая `::ffff:127.0.0.1`) / байтовый fast-path / `_PREFIX_REWRITE_CACHE` и добавить `Vary: X-Forwarded-Prefix`.
  - Убедиться, что все оптимизации Фазы 1А, 1Б и 1В сохранены в целости.
- [ ] **Шаг 3. Регрессионный тест и `RELEASE_NOTES.md`**:
  - Написать тест на последовательность `GET / (no prefix) -> GET / (X-Forwarded-Prefix: /prison + Accept-Encoding: gzip)` с проверкой `0` непереписанных `src="/static/assets/icons/`.
  - Обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`).
- [ ] **Шаг 4. Верификация и очистка**:
  - Прогнать `node --check` и полный `python -m pytest -q tests/` (`0 failed`), удалить `__pycache__` и `.pytest_cache`, проверить `git status --short` (сам агент `git commit` и `git push` НЕ делает!).
  - В итоговом отчете точно назвать найденную первопричину `404` по иконкам, внесенный фикс, результаты тестов и рекомендованное русскоязычное commit-сообщение.

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
node --check web/static/admin/admin.js
python -m pytest -v tests/test_web_api.py -k "forwarded_prefix"
python -m pytest -v tests/test_performance_phase1b.py tests/test_security_phase1a.py tests/test_performance_phase1c.py
python -m pytest -q tests/
git status --short
```