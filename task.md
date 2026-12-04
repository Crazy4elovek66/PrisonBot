# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: БЕЗОПАСНЫЙ ТЕХНИЧЕСКИЙ ХАРДЕНИНГ WEB-СЕРВЕРА БЕЗ ИЗМЕНЕНИЯ ЛОГИКИ И ПРОИЗВОДИТЕЛЬНОСТИ

Ты выступаешь в роли Senior Principal Backend & Security инженера (Python / FastAPI / Starlette / Uvicorn / PostgreSQL 18 / Pytest).

Необходимо выполнить аккуратный, строго технический харденинг веб-слоя платформы **Общак Бот** (`ObwakBot`) для повышения «чистоты» продакшн-приложения: убрать публичную карту API, запретить индексацию поисковиками, скрыть внутренние трассировки и технические заголовки сервера, а также защитить статические изображения от прямого встраивания (hotlinking) на сторонних сайтах.

**КРИТИЧЕСКИ ВАЖНОЕ ТРЕБОВАНИЕ - НУЛЕВОЙ РИСК РЕГРЕССИЙ:**
- **Никаких изменений бизнес-логики, контрактов API, верстки, JS/CSS-файлов и воркеров.** Все существующие маршруты, ответы JSON, WebApp (Telegram Desktop, Telegram Web, iOS, Android), админ-панель `/admin` и Service Worker должны работать **на 100% идентично** текущему поведению и без малейшего замедления (оверхед middleware < 0.1 мс).
- **ЗАПРЕЩЕНО добавлять `X-Frame-Options: DENY` или `SAMEORIGIN`** и жесткий `Content-Security-Policy` (CSP): Telegram Mini App в веб-клиентах (`web.telegram.org`, `webk.telegram.org`, `weba.telegram.org`) работает внутри `<iframe>`, а интерфейс использует `telegram-web-app.js`, WebGL/Canvas и игровые ассеты. Любой запрет фреймов или строгий CSP сломает загрузку WebApp.
- **ЗАПРЕЩЕНО ломать мобильные WebView проверкой `Referer`:** мобильные клиенты Telegram (iOS/Android) и PWA часто присылают **пустой** `Referer`. Защита от хотлинка должна блокировать **только явно чужие сторонние домены** и всегда безусловно пропускать пустой `Referer`, свой `Host`, `localhost`/`127.0.0.1` и домены Telegram (`telegram.org`, `t.me`).
- **ЗАПРЕЩЕНО добавлять анти-DevTools ловушки, обфускацию или переписывать `web/static/*.js`:** клиентские скрипты и `web/static/index.html` в этой задаче вообще не меняются (бамп `ASSET_VERSION` не требуется, если статика не затронута).
- **НЕ менять** `version.json` вручную, **НЕ трогать** Telegram-бота (`bot/handlers.py`), админ-панель (`/admin`), БД и воркеры.
- **НЕ выполнять** `git commit`, `git push` и ручной SSH/SFTP-деплой на VPS.
- В `RELEASE_NOTES.md` и рекомендованном сообщении коммита использовать строго нейтральные пользовательские формулировки (`<!-- bump: patch -->`) без упоминания админ-панели, БД и внутренней архитектуры.
- Во всех файлах, комментариях, тестах и `RELEASE_NOTES.md` использовать обычный дефис `-` вместо длинного тире.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Отключение публичной карты API на продакшене (`web/app.py`, `core/config.py`):**
   - Добавить конфигурируемый флаг `EXPOSE_API_DOCS: bool` в `core/config.py` (читается из переменной окружения `EXPOSE_API_DOCS`, значение по умолчанию - `False`).
   - При создании экземпляра `FastAPI(...)` в `web/app.py` передавать:
     - `docs_url="/docs" if EXPOSE_API_DOCS else None`
     - `redoc_url="/redoc" if EXPOSE_API_DOCS else None`
     - `openapi_url="/openapi.json" if EXPOSE_API_DOCS else None`
   - В результате на продакшене запросы к `/docs`, `/redoc` и `/openapi.json` возвращают чистый `404 Not Found`, не раскрывая полный список эндпоинтов и схем Pydantic. При локальной отладке разработчик при желании может включить документацию флагом `EXPOSE_API_DOCS=true`.
   - Предварительно проверить все существующие тесты в `tests/` - если какой-либо тест зависит от `/openapi.json` или `/docs`, аккуратно согласовать это без ослабления прод-дефолта `False`.

2. **Запрет индексации и чистый `robots.txt` (`web/app.py` / `web/routers/system.py`):**
   - Добавить легкий эндпоинт `GET /robots.txt` (если еще не существует), возвращающий `PlainTextResponse("User-agent: *\nDisallow: /\n", media_type="text/plain")`.
   - В заголовки ответов добавлять `X-Robots-Tag: noindex, nofollow, noarchive` (запрещает поисковым ботам индексировать домен и статические страницы, никак не влияет на Telegram WebApp и браузеры).

3. **Легковесные безопасные HTTP-заголовки без вреда для WebView (`web/app.py`):**
   - Добавить ультралегкий HTTP-middleware (или дополнить существующий), который проставляет строго безопасные заголовки, гарантированно не ломающие Telegram Mini App:
     - `X-Content-Type-Options: nosniff`
     - `Referrer-Policy: strict-origin-when-cross-origin`
     - `Permissions-Policy: camera=(), microphone=(), geolocation=()`
     - `X-Robots-Tag: noindex, nofollow, noarchive`
   - Подавить утечку версии сервера в заголовке `Server` (удалить/перезаписать заголовок `server` на уровне ответа или настроек запуска Uvicorn `server_header=False` в `main.py`, если Uvicorn запускается программно).
   - **Повторная проверка:** убедиться, что `X-Frame-Options` НЕ выставляется, `Cache-Control` для статики и API не ломается, а `CORS` (если используется) не нарушен.

4. **Санитизация необработанных 500-х ошибок (`web/app.py`):**
   - Проверить глобальный обработчик исключений FastAPI: при любых неожиданных внутренних ошибках (`Exception`, HTTP `500`) полный traceback должен писаться **только в серверный лог** (`logger.exception(...)`), а клиенту возвращаться строго нейтральный JSON `{"detail": "Internal server error"}` без стектрейсов, локальных путей к файлам и текстов SQL-ошибок.
   - Обычные `HTTPException` (`400`, `401`, `403`, `404`, `422` и т.д.) и существующие форматы ответов валидации НЕ менять.

5. **Мягкая защита статических изображений от хотлинка и блокировка служебных файлов (`web/app.py`, `core/config.py`):**
   - Добавить флаг `STATIC_HOTLINK_PROTECTION: bool` в `core/config.py` (по умолчанию `True`, отключаемый через env `STATIC_HOTLINK_PROTECTION=false`).
   - В middleware для запросов к `/static/`:
     - Блокировать (`404 Not Found`) любые запросы к скрытым файлам/директориям (сегменты, начинающиеся с точки `.`, например `/.env`, `/.git`, `/.htaccess`) и source-map файлам (`.map`), если они случайно окажутся в директории.
     - Если включен `STATIC_HOTLINK_PROTECTION` и запрос идет к графическому файлу (`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.svg`, `.ico`) внутри `/static/`:
       - извлечь заголовок `Referer`;
       - если `Referer` **отсутствует или пустой** -> **ПРОПУСТИТЬ** (критично для мобильных Telegram WebView и прямых системных загрузок!);
       - если хост из `Referer` совпадает с текущим `Host` запроса (или `X-Forwarded-Host`), либо относится к `localhost`, `127.0.0.1`, `telegram.org`, `*.telegram.org`, `t.me`, `*.t.me` -> **ПРОПУСТИТЬ**;
       - только если `Referer` явно указывает на **сторонний чужой домен** -> вернуть `403 Forbidden`.
   - При наличии в репозитории шаблона конфигурации Nginx (проверить `deploy/` или корень проекта) - не ломать существующие рабочие конфиги; при желании указать в итоговом отчете 3-4 готовые строки рекомендаций для Nginx/Cloudflare (например, `server_tokens off;`, проксирование через Cloudflare), не меняя боевые скрипты деплоя без необходимости.

---

## 2. КОНФИГУРАЦИЯ

### Изменяемые и создаваемые файлы
- `core/config.py` - добавление флагов `EXPOSE_API_DOCS` (default `False`) и `STATIC_HOTLINK_PROTECTION` (default `True`).
- `web/app.py` (и при необходимости `main.py` для `server_header=False` в `uvicorn.Config`) - отключение `/docs`, `/redoc`, `/openapi.json` по умолчанию, добавление `GET /robots.txt`, безопасный middleware заголовков и мягкой защиты от хотлинка/скрытых файлов, санитизация неожиданных `500` ответов.
- `tests/test_web_hardening.py` - новый набор целевых тестов на все пункты харденинга.
- `RELEASE_NOTES.md` - нейтральная заметка (`<!-- bump: patch -->`).

*Примечание:* файлы `web/static/*`, `core/version.py`, `web/static/sw.js` и `version.json` в этой задаче НЕ изменяются.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Проверка допустимого `Referer` для мягкого anti-hotlink
```python
from urllib.parse import urlparse

_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico")
_ALLOWED_REFERER_SUFFIXES = ("telegram.org", "t.me")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def is_allowed_static_referer(referer: str | None, request_host: str | None) -> bool:
    if not referer or not referer.strip():
        return True
    try:
        ref_host = (urlparse(referer).hostname or "").strip().lower()
    except Exception:
        return True
    if not ref_host:
        return True
    if ref_host in _LOCAL_HOSTS:
        return True
    own_host = (request_host or "").split(",")[0].strip().split(":")[0].lower()
    if own_host and ref_host == own_host:
        return True
    for suffix in _ALLOWED_REFERER_SUFFIXES:
        if ref_host == suffix or ref_host.endswith("." + suffix):
            return True
    return False
```

### 3.2. Безопасный набор заголовков
```python
response.headers.setdefault("X-Content-Type-Options", "nosniff")
response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
response.headers.setdefault("X-Robots-Tag", "noindex, nofollow, noarchive")
```
- Заголовок `X-Frame-Options` намеренно **отсутствует**, чтобы не блокировать `<iframe>` веб-клиентов Telegram.

### 3.3. Обновление `RELEASE_NOTES.md`
```markdown
<!-- bump: patch -->
Усилена техническая защита веб-сервера: скрыты служебные схемы, добавлены защитные HTTP-заголовки и фильтрация сторонних обращений к статическим ресурсам без влияния на работу приложения.
```

---

## 4. ТЕСТИРОВАНИЕ

1. **Новые целевые тесты (`tests/test_web_hardening.py`):**
   - `/docs`, `/redoc`, `/openapi.json` возвращают `404` при настройке по умолчанию (`EXPOSE_API_DOCS=False`).
   - `/robots.txt` возвращает `200`, `text/plain` с `Disallow: /`.
   - Обычные ответы API и `/` содержат `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Robots-Tag: noindex, nofollow, noarchive` и **НЕ** содержат `X-Frame-Options`.
   - Запрос к `/static/.env` и `/static/app.js.map` возвращает `404`.
   - Запрос к существующей картинке в `/static/...`:
     - без `Referer` -> `200` (мобильный WebView не ломается);
     - с `Referer: https://web.telegram.org/` -> `200`;
     - с `Referer` на собственный `Host` -> `200`;
     - с чужим `Referer: https://evil-scraper.example/page` -> `403`.
   - Необработанное исключение (имитация сбоя) возвращает `500` с `{"detail": "Internal server error"}` без утечки текста исключения и путей к файлам.
2. **Полный регрессионный прогон на PostgreSQL 18.7:**
   - `python -m pytest -q tests/` -> `0 failed`, `0 errors`, без висячих схем `t_*` и таблиц в `public`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит `web/app.py`, `core/config.py`, `main.py` и существующих тестов**:
  - Проверить текущую инициализацию `FastAPI`, существующие middleware, обработчики исключений, параметры `uvicorn.Config` и наличие обращений к `/docs` или `/openapi.json` в `tests/`.
- [ ] **Шаг 2. Реализация безопасного харденинга**:
  - Добавить `EXPOSE_API_DOCS` (`False` по умолчанию) и `STATIC_HOTLINK_PROTECTION` (`True` по умолчанию) в `core/config.py`.
  - Отключить `/docs`, `/redoc`, `/openapi.json` по умолчанию в `web/app.py` и добавить `GET /robots.txt`.
  - Добавить легковесный middleware: безопасные заголовки (строго без `X-Frame-Options` и ломающего CSP), блокировка скрытых файлов/source-maps в `/static/` и мягкая защита изображений от чужих `Referer` (с безусловным пропуском пустого `Referer`, своего `Host` и доменов Telegram).
  - Обеспечить чистый `500` JSON-ответ без стектрейсов и `server_header=False` при запуске Uvicorn в `main.py`.
- [ ] **Шаг 3. Тесты, `RELEASE_NOTES.md` и финальная верификация**:
  - Написать `tests/test_web_hardening.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`), не трогая `version.json` и `web/static/*`.
  - Прогнать целевые тесты и полный `python -m pytest -q tests/` на PostgreSQL 18.7 (`0 failed`, `0 errors`).
  - Очистить `__pycache__` и `.pytest_cache`, убедиться в чистоте `prisonbot_test` и `git status --short` (`git commit` и `git push` НЕ делать!).
  - В итоговом отчете привести: список добавленных защитных мер, подтверждение сохранности работы WebView/фреймов и отсутствия изменений в клиентском JS/CSS, результаты тестов и рекомендованное **нейтральное русскоязычное commit-сообщение**.

### Команды верификации

```bash
python -m pytest -v tests/test_web_hardening.py tests/test_web_endpoints.py tests/test_web_api.py tests/test_admin_panel.py tests/test_ui_theme.py
python -m pytest -q tests/
git status --short
```