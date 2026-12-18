# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 2.6 - РАСШИРЕНИЕ ИСТОЧНИКОВ PROXYPOOL, СТРОГИЙ ПОРОГ 350 МС, МЯГКАЯ ПЕРЕПРОВЕРКА И ДИАГНОСТИКА ЦИКЛА

Ты выступаешь в роли Senior Python / AsyncIO / FastAPI Systems & Network Engineer. Твоя задача - многократно расширить базу свежих автообновляемых источников `http://` и `socks5://` прокси в `ProxyPool`, установить жесткий потолок задержки строго `<= 350` мс, сделать перепроверку уже работающих прокси устойчивой к разовым дневным скачкам и вывести в карточке `ProxyPool` в админ-панели компактную строку диагностики последнего цикла проверки.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Причины опустения пула днем (`0 / 8`, `Карантин: 318`):**
  1. Единственный подключенный источник (`proxifly/free-proxy-list` по 13 странам) дает всего ~320 кандидатов - за 2 цикла все адреса уходят в 30-минутный карантин, и чекеру некого проверять.
  2. Порог `200` мс днем слишком строг для публичных прокси; при этом пользователь требует **жесткий верхний предел `350` мс** (ни миллисекундой выше, никаких медленных прокси).
  3. При 3-минутной перепроверке уже работающих прокси в `run_check_cycle()` единичный таймаут или скачок сразу выкидывает живой прокси в 30-минутный карантин.
  4. В UI админки не видно, на каком именно этапе отсеиваются кандидаты (сколько загружено, сколько прошло TCP, сколько прошло HTTPS).
- **Результат проверки найденных пользователем репозиториев (не добавлять в `ProxyPool`):**
  - `Barabama/FreeNodes` и `snakem982/proxypool` - это подписки VPN-узлов (`vless`, `vmess`, `trojan`, `ss`, `hysteria2` для Clash/V2Ray/Sing-box), а не `http`/`socks5` прокси.
  - `wanghongenpin/proxypin` - десктопное/мобильное приложение для перехвата HTTP-трафика (аналог Charles/Fiddler), а не список прокси.
- **Проверенные актуальные автообновляемые GitHub-источники `http` / `socks5` (обновляются от 1 раза в минуту до 1 раза в час):**
  1. `proxifly/free-proxy-list` (уже подключен, с разбивкой по странам Европы `DE, NL, FI, PL, CZ, FR, GB, SE, EE, LV, LT, AT, CH`).
  2. `monosans/proxy-list` (обновление каждый час, предварительная проверка реальным запросом, сортировка от самых быстрых):
     - `https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/all.txt` (формат `protocol://ip:port`)
  3. `stormsia/proxy-list` (обновление каждые 60 секунд, Rust-чекер без мертвых узлов):
     - `https://raw.githubusercontent.com/stormsia/proxy-list/main/http.txt` (`http://ip:port`)
     - `https://raw.githubusercontent.com/stormsia/proxy-list/main/socks5.txt` (`socks5://ip:port`)
  4. `proxygenerator1/ProxyGenerator` (автообновление, строгий тир `MostStable` без HTTPS-подмен):
     - `https://raw.githubusercontent.com/proxygenerator1/ProxyGenerator/main/MostStable/socks5.txt` (голый `ip:port` -> схема `socks5`)
     - `https://raw.githubusercontent.com/proxygenerator1/ProxyGenerator/main/MostStable/http.txt` (голый `ip:port` -> схема `http`)
  5. `TheSpeedX/PROXY-List` (регулярное автообновление, крупная база):
     - `https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt` (голый `ip:port` -> схема `socks5`)
     - `https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt` (голый `ip:port` -> схема `http`)
  6. `ErcinDedeoglu/proxies` (ежечасное автообновление через GitHub Actions):
     - `https://raw.githubusercontent.com/ErcinDedeoglu/proxies/main/proxies/socks5.txt` (голый `ip:port` -> схема `socks5`)
     - `https://raw.githubusercontent.com/ErcinDedeoglu/proxies/main/proxies/http.txt` (голый `ip:port` -> схема `http`)
  7. `zloi-user/hideip.me` (обновление каждые 10 минут):
     - `https://raw.githubusercontent.com/zloi-user/hideip.me/main/socks5.txt` (`ip:port` или `ip:port:CC` -> схема `socks5`)
     - `https://raw.githubusercontent.com/zloi-user/hideip.me/main/http.txt` (`ip:port` или `ip:port:CC` -> схема `http`)
- **Жесткие ограничения:**
  - Потолок задержки строго **`PROXY_POOL_MAX_LATENCY_MS = 350`** мс (все, что `> 350` мс на Этапе 1 или Этапе 2 - отбрасывать).
  - Не ломать существующую логику `ProxyPool` (`_BorrowedTransport`, дедупликацию IP, персистентность в PostgreSQL, инвариант тумблеров, `verify=True`, `fail-open` на `direct`).
  - Не трогать `web/static/app.js` и `storage/`.
  - **Ноль эмодзи** в админ-панели; в `RELEASE_NOTES.md` (`<!-- bump: patch -->`) строго запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `core/config.py` (`PROXY_POOL_MAX_LATENCY_MS=350`, `PROXY_POOL_TCP_TIMEOUT_SEC=0.38`, `PROXY_POOL_TCP_CONCURRENCY=50`, `PROXY_POOL_CANDIDATE_SAMPLE=240`, `PROXY_POOL_FEED_SOURCES` с дефолтным списком проверенных GitHub-источников и их схем)
  - `core/proxy_pool.py` (расширение `parse_proxy_lines` на голый `host:port` + опциональный `:CC`, параллельная загрузка всех источников с fallback на `jsDelivr`, мягкая перепроверка активных с 1 ретраем и мягким карантином `240` с, сбор и персистентность `last_cycle_stats`)
  - `web/templates/admin.html` (контейнер для короткой строки диагностики последнего цикла в карточке `ProxyPool`, если требуется разметка)
  - `web/static/admin/admin.js` (рендер строки диагностики последнего цикла в `renderProxyPoolStatus`)
  - `web/static/admin/admin.css` (аккуратный компактный стиль для `.proxy-pool-diag`)
  - `tests/test_sprint2_2_proxy_pool.py` (тесты парсера форматов, порога `350` мс, мягкой перепроверки активных и `last_cycle_stats`)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Расширение парсера и мульти-источники (`core/proxy_pool.py`, `core/config.py`)

1. **Универсальный парсер `parse_proxy_lines(raw_text, *, country="", default_scheme=None)`:**
   - Принимает 3 валидных формата строк (игнорируя пустые, `#`-комментарии, `socks4://`, строки с логином/паролем `@` и невалидные порты):
     1. Полный URL: `http://host:port` или `socks5://host:port`.
     2. Голый `host:port` (если передан `default_scheme` in `("http", "socks5")`).
     3. Формат `host:port:CC` (как в `zloi-user/hideip.me`, где `CC` - 2-буквенный код страны, если `default_scheme` in `("http", "socks5")`).
   - Возвращает дедуплицированный список `(norm_url, country_code_upper)`.
2. **Параллельная загрузка источников в `_fetch_candidates()`:**
   - Загружать параллельно (с общим таймаутом `5.0` с на источник и автоматическим fallback `raw.githubusercontent.com` -> `cdn.jsdelivr.net/gh/...` при ошибке):
     - пользовательские `PROXY_POOL_SOURCES` (если заданы);
     - страновые `proxifly/free-proxy-list` по `PROXY_POOL_COUNTRIES` (приоритетная Европа);
     - все дефолтные автообновляемые фиды из `PROXY_POOL_FEED_SOURCES` (`monosans`, `stormsia`, `proxygenerator1`, `TheSpeedX`, `ErcinDedeoglu`, `zloi-user/hideip.me`).
   - Сохранять дедуплицированный кэш в `_source_cache_items` на `PROXY_POOL_SOURCE_CACHE_SEC=600` с.
   - При формировании выборки до `PROXY_POOL_CANDIDATE_SAMPLE=240` исключать активные (включая занятые IP-хосты) и карантинные адреса; приоритетно брать европейские/быстрые фиды (`proxifly`, `monosans`, `stormsia`, `proxygenerator1`), затем добирать из остальных со сбалансированным чередованием `socks5://` и `http://`.

### 3.2. Строгий порог `350` мс и мягкая перепроверка активных (`core/proxy_pool.py`, `core/config.py`)

1. **Жесткий потолок `350` мс:**
   - В `core/config.py`: `PROXY_POOL_MAX_LATENCY_MS = 350`, `PROXY_POOL_TCP_TIMEOUT_SEC = 0.38`, `PROXY_POOL_TCP_CONCURRENCY = 50`, `PROXY_POOL_CANDIDATE_SAMPLE = 240`.
   - Этап 1 (`_tcp_prefilter_candidate`): отсекает любой адрес, если TCP-соединение не установлено за `0.38` с или `tcp_ms > 350.0`.
   - Этап 2 (`_probe_candidate`): отсекает любой адрес, если `warm_ms > 350.0` (или статус в `_BAD_PROXY_STATUSES`).
   - В `report_success()`: рантайм-порог деградации остается `max(PROXY_POOL_RUNTIME_DEGRADE_MS, max_lat * 2.5)` (`>= 875` мс на 4 подряд запросах), чтобы не выкидывать быстрые прокси из-за времени ответа тяжелых игровых эндпоинтов.
2. **Мягкая перепроверка уже активных прокси в `run_check_cycle()`:**
   - При плановой перепроверке адреса из `_active_proxies`: если первая проверка `_bounded_https(u)` не прошла (разовый дневной лаг), делать **1 короткую повторную попытку** (пауза `0.2` с).
   - Если и вторая попытка не прошла - выводить адрес из `_active_proxies`, но помещать его в **мягкий карантин** (`PROXY_POOL_SOFT_QUARANTINE_SEC = 240.0` с = 4 минуты) вместо 30-минутного жесткого карантина.
   - Если прокси не прошел Stage 1 / Stage 2 при первичном отборе - стандартный жесткий карантин `PROXY_POOL_QUARANTINE_SEC` (`1800` с).

### 3.3. Короткая строка диагностики последнего цикла (`core/proxy_pool.py`, `web/static/admin/*`)

1. **Метрики цикла в `core/proxy_pool.py`:**
   - В `ProxyPoolManager` хранить словарь `self.last_cycle_stats`:
     ```python
     {
         "sources_total": 0,      # всего уникальных прокси в кэше источников
         "sampled": 0,            # взято в проверку в этом цикле
         "tcp_ok": 0,             # прошло Этап 1 (TCP <= 350 мс)
         "https_ok": 0,           # прошло Этап 2 (HTTPS <= 350 мс) и добавлено/подтверждено
         "rechecked_ok": 0,       # сколько уже активных подтверждено
         "rechecked_total": 0,    # сколько уже активных перепроверялось
         "duration_ms": 0.0,      # длительность цикла в мс
     }
     ```
   - Заполнять `last_cycle_stats` в `run_check_cycle()`, сохранять/восстанавливать в `proxy_pool_state` (PostgreSQL) и отдавать в `get_status()["last_cycle_stats"]`.
2. **Отображение в админке (`web/static/admin/admin.js`, `web/static/admin/admin.css`, `web/templates/admin.html`):**
   - Под блоком метрик `#pp-metrics` в карточке `ProxyPool` выводить одну компактную приглушенную строку `#pp-cycle-diag` (без эмодзи, без длинных тире):
     - пример: `Последний цикл: база 4 820 | выборка 240 | TCP ок: 31 | HTTPS ок: 6 | активных: 2/3 | 2.4 с`
     - если циклов еще не было (`sampled == 0` и `rechecked_total == 0`) - скрывать строку или показывать `Последний цикл: ожидание первой проверки`.
   - Учесть `last_cycle_stats` в diff-сигнатуре `renderProxyPoolStatus()`, чтобы строка всегда обновлялась вовремя.

---

## 4. ТЕСТИРОВАНИЕ

Дополнить `tests/test_sprint2_2_proxy_pool.py`:

1. **Парсер `parse_proxy_lines`:**
   - Корректно парсит `http://1.2.3.4:8080`, `socks5://1.2.3.4:1080`, голый `1.2.3.4:1080` (с `default_scheme="socks5"`), `1.2.3.4:8080:DE` (с `default_scheme="http"`, извлекая страну `DE`).
   - Отбрасывает `socks4://`, голый `1.2.3.4:8080` без `default_scheme`, строки с `@`, невалидные порты и комментарии.
2. **Порог `350` мс:**
   - Прокси с `warm_ms = 320` мс принимается, а с `warm_ms = 365` мс отклоняется и уходит в карантин.
3. **Мягкая перепроверка активных:**
   - Активный прокси, у которого 1-я попытка перепроверки вернула `None`, а 2-я вернула `180` мс, остается в `_active_proxies`.
   - Активный прокси, проваливший обе попытки перепроверки, уходит в **мягкий** карантин (~`240` с), а не в 30-минутный.
4. **Диагностика цикла (`last_cycle_stats`):**
   - После `run_check_cycle()` в `get_status()["last_cycle_stats"]` присутствуют точные значения `sampled`, `tcp_ok`, `https_ok`, `rechecked_ok`, `rechecked_total`, `duration_ms`, и они сохраняются/восстанавливаются через `save_state_to_db()` / `load_from_db()`.
5. **Регрессия и JS:**
   - `node --check` по всем JS-файлам.
   - `test_release_notes_neutral_and_admin_zero_emoji` зеленый.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` зеленый (`0 failed, 0 skipped`).

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Обновить `core/config.py`: `PROXY_POOL_MAX_LATENCY_MS=350`, `PROXY_POOL_TCP_TIMEOUT_SEC=0.38`, `PROXY_POOL_TCP_CONCURRENCY=50`, `PROXY_POOL_CANDIDATE_SAMPLE=240`, добавить `PROXY_POOL_FEED_SOURCES` с проверенными GitHub-источниками (`monosans`, `stormsia`, `proxygenerator1`, `TheSpeedX`, `ErcinDedeoglu`, `zloi-user/hideip.me`).
- [ ] Обновить `core/proxy_pool.py`: расширить `parse_proxy_lines()`, подключить параллельную загрузку `PROXY_POOL_FEED_SOURCES` (с jsDelivr fallback), внедрить 1 ретрай + мягкий карантин при перепроверке активных, добавить сбор и персистентность `last_cycle_stats`.
- [ ] Добавить компактную строку диагностики `#pp-cycle-diag` в карточку `ProxyPool` (`web/templates/admin.html`, `web/static/admin/admin.js`, `web/static/admin/admin.css`, строго ноль эмодзи).
- [ ] Дополнить `tests/test_sprint2_2_proxy_pool.py` и обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, без запрещенных слов).
- [ ] Запустить проверки и полный прогон:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js