# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: СПРИНТ 2.4 - СТАБИЛИЗАЦИЯ PROXYPOOL (ТРАНСПОРТ, 200 МС, ДЕДУПЛИКАЦИЯ IP, КАРАНТИН) И КЛАССИФИКАЦИЯ ЗАЩИТЫ ПОКЕРА

Ты выступаешь в роли Senior Python / AsyncIO / FastAPI / Frontend Systems Engineer. Твоя задача - выполнить два взаимосвязанных улучшения без нарушения существующей логики системы:
1. Устранить корневые причины быстрого выбывания живых прокси в `ProxyPool` (закрытие общего транспорта в `client/http_client.py`, ложное выбытие по времени ответа игрового API, отсутствие per-proxy троттлинга, дубли IP и жесткий карантин с первой ошибки), а также поднять порог чекера до `200` мс.
2. Перевести защиту авто-покера в `client/api/poker.py` на точную классификацию причин списания (чтобы параллельные траты игрока в игре не вызывали ложный `CRITICAL` и блокировку `GameGuard`), а для ручной кнопки «Сыграть за 5 мыла» убрать лишние проверки/спам и блокировать кнопку на фронте при нехватке мыла по слепку профиля.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

- **Проблемы, выявленные по ночному продакшен-слепку и аудиту кода:**
  1. **Критический баг закрытия общего транспорта в `client/http_client.py::_send_via_dynamic_proxy`:**
     - На каждый запрос берется общий переиспользуемый `transport = coord.get_transport()` и передается в `async with httpx.AsyncClient(transport=transport, ...) as dyn_client:`.
     - При выходе из `async with` клиент `httpx` закрывает этот общий `transport`. Следующий или параллельный запрос по тому же прокси падает на закрытом транспорте, попадает в `except Exception`, и `report_failure()` выкидывает рабочий прокси с пингом `60-70` мс в 30-минутный карантин.
  2. **Ложное выбытие прокси по времени ответа самой игры (`core/proxy_pool.py::report_success`):**
     - Чекер замеряет пустой `HEAD`/`GET` (`<= 150` мс), а в рантайме `http_client.py` передает полное время ответа тяжелых игровых запросов (`POST /api/player/init` и т.п.), которые со стороны игрового сервера часто отвечают `225-350` мс. Порог `max_lat * 1.5` (`225` мс) за 2 запроса выкидывал живые прокси в карантин.
  3. **Отсутствие троттлинга на прокси, дубли IP и жесткий карантин с 1-й ошибки:**
     - `_send_via_dynamic_proxy` не вызывает `await coord.acquire(...)`, из-за чего 30 аккаунтов могут одновременно бить в один прокси и ловить `429`.
     - `acquire_proxy()` крутит трафик только по топ-`4` прокси вместо всех `8`, а один и тот же IP может занимать 2 слота (`http://` + `socks5://` или разные порты).
     - Единичный `429` или временный сбой отправляет проверенный прокси в 30-минутный карантин наравне с мертвыми по TCP адресами.
  4. **Ложный `CRITICAL` в Авто-Покере (`client/api/poker.py`) и UX ручной кнопки «Сыграть за 5 мыла»:**
     - В `03:28` сработал `CRITICAL: Авто-Покер списал платные ресурсы! soap 344->69, rubles 610->1239`, хотя `PokerAPI.start_game()` при `allow_paid=False` физически не может играть за мыло. Пользователь параллельно потратил `275` мыла в игре (акция/ручные партии), и проверка по голой дельте `soap_after < soap_before` дала ложную тревогу.
     - Ручная игра «Сыграть за 5 мыла» - осознанное платное действие пользователя: она не должна запускать `GameGuard` или спамить ошибками; при нехватке мыла по слепку профиля (`soap < 5`) кнопку нужно блокировать на фронте и мягко уведомлять пользователя.
- **Жесткие ограничения:**
  - **Запрещено ломать существующую логику:** инвариант двух тумблеров `ProxyPool`, персистентность `proxy_pool_state`, `fail-open` возврат в `direct`, изоляция `CookieJar` между аккаунтами, `verify=True` для TLS, Fail-Closed защита бесплатного авто-покера и формат даты `дд.мм ЧЧ:ММ` в админке должны остаться полностью рабочими.
  - Не увеличивать и не перегружать `web/static/app.js` (бюджет `< 1200` строк; фронтовую правку кнопки покера вносить в профильный JS-модуль покера в `web/static/js/`).
  - Не трогать каталог `storage/`.
  - **Ноль эмодзи** в админ-панели; в `RELEASE_NOTES.md` (`<!-- bump: patch -->`) строго запрещены слова: `"админ"`, `"admin"`, `"statusguard"`, `"мысль"`, `"cookie"`, `"телеметр"`, `"кэш"`, `"реестр"`, `"лог"`.

---

## 2. КОНФИГУРАЦИЯ

- Изменяемые файлы:
  - `core/config.py` (`PROXY_POOL_MAX_LATENCY_MS=200`, добавить `PROXY_POOL_SOFT_QUARANTINE_SEC=240.0`, `PROXY_POOL_RUNTIME_DEGRADE_MS=600.0`, `PROXY_POOL_RUNTIME_FAIL_THRESHOLD=2`)
  - `client/http_client.py` (безопасная обертка `_BorrowedTransport` без закрытия общего транспорта при выходе из `AsyncClient`, вызов `await coord.acquire(...)` для динамического прокси)
  - `core/proxy_pool.py` (порог `200` мс, реалистичный контроль деградации рантайма, дедупликация активного пула по IP-хосту, распределение трафика по всем активным слотам, раздельный мягкий/жесткий карантин с гарантированным возвратом прокси в повторную проверку после истечения TTL)
  - `client/api/poker.py` (точная классификация списания по состоянию покера и красных фишек вместо слепой тревоги по внешнему балансу)
  - Профильный бэкенд-роутер ручной игры в покер (`web/routers/` - найти эндпоинт ручной игры `/api/v1/poker/*`: проверка `soap >= 5` по слепку/профилю без `GameGuard` и без спама `ERROR`/`WARNING` в логи)
  - Профильный JS-модуль покера (`web/static/js/` - найти рендер кнопки «Сыграть за 5 мыла»: блокировка `disabled` при `soap < 5` из слепка профиля + понятное уведомление)
  - Тесты: `tests/test_sprint2_2_proxy_pool.py`, тесты покера (`tests/test_poker*.py` или профильный файл тестов покера)
  - `RELEASE_NOTES.md` (`<!-- bump: patch -->`, нейтральный текст без запрещенных слов)

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Исправление закрытия общего транспорта и троттлинга в `client/http_client.py`

1. **Обертка `_BorrowedTransport(httpx.AsyncBaseTransport)`:**
   - Реализовать легкую обертку вокруг переиспользуемого `httpx.AsyncHTTPTransport`:
     ```python
     class _BorrowedTransport(httpx.AsyncBaseTransport):
         def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
             self._inner = inner

         async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
             return await self._inner.handle_async_request(request)

         async def aclose(self) -> None:
             # Общий транспорт принадлежит ProxyTransportCoordinator и закрывается только через evict_proxy()
             return None
     ```
   - В `_send_via_dynamic_proxy()` передавать `transport=_BorrowedTransport(transport)` в `async with httpx.AsyncClient(...) as dyn_client:`.
   - Это сохраняет 100% изоляцию `CookieJar` между аккаунтами и запросами, сохраняет keep-alive пул внутри `ProxyTransportCoordinator`, и полностью устраняет падение на закрытом транспорте.
2. **Per-proxy троттлинг (защита прокси от само-DDOS):**
   - В `_send_via_dynamic_proxy()` передавать `endpoint_group: str` и перед выполнением `dyn_client.request(...)` вызывать:
     ```python
     await coord.acquire(
         endpoint_group=endpoint_group,
         use_rate_limiter=(self._rate_limiter is not None),
     )
     ```
   - Если `resp.status_code == 429`, дополнительно фиксировать backoff на координаторе этого прокси (`coord.record_429(resp.headers.get("Retry-After"), endpoint_group=endpoint_group)`), а при успехе `< 500` - `coord.record_success(endpoint_group=endpoint_group)`.
   - Если `resp.status_code in (407, 429, 502, 503, 504)` или произошло исключение транспорта - по-прежнему возвращать `None` (мгновенный `fail-open` на `direct`) и вызывать `await proxy_pool_manager.report_failure(dynamic_proxy, reason=..., is_rate_limit=(resp.status_code == 429))`.

### 3.2. Стабилизация и оптимизация `core/proxy_pool.py` и `core/config.py`

1. **Порог задержки `200` мс:**
   - В `core/config.py` установить `PROXY_POOL_MAX_LATENCY_MS: int = 200` (и использовать `200` как дефолт в `core/proxy_pool.py`).
   - В `_tcp_prefilter_candidate` оставить таймаут `PROXY_POOL_TCP_TIMEOUT_SEC = 0.25` с, но отсекать по `tcp_ms > max_lat` (`200` мс).
2. **Разделение чекер-пинга и рантайм-деградации (`report_success`):**
   - В `report_success(proxy_url, latency_ms)`:
     - Сбрасывать `ent.runtime_fail_streak = 0`.
     - Обновлять `ent.latency_ms` сглаженно (`0.7 * old + 0.3 * new`), но **не выкидывать** прокси из-за ответа игрового API на `225-400` мс.
     - Порог рантайм-деградации задать как `degrade_limit = max(float(getattr(settings, "PROXY_POOL_RUNTIME_DEGRADE_MS", 600.0) or 600.0), max_lat * 3.0)`.
     - Выводить прокси из активного пула только если одновременно `ent.latency_ms > degrade_limit` и `lat_f > degrade_limit` на **`4` запросах подряд** (`ent.degraded_streak >= 4`), отправляя его в **мягкий** карантин (`PROXY_POOL_SOFT_QUARANTINE_SEC = 240.0`).
3. **Мягкий и жесткий карантин + гарантированный возврат в повторную проверку:**
   - В `_put_quarantine(self, proxy_url: str, *, ttl_sec: Optional[float] = None)`:
     - Мертвые при TCP/HTTPS проверке прокси получают стандартный `PROXY_POOL_QUARANTINE_SEC` (`1800` с = 30 минут).
     - Временные сбои в рантайме (`429`, таймаут, деградация) получают короткий `PROXY_POOL_SOFT_QUARANTINE_SEC` (`240` с = 4 минуты).
     - По истечении `expire_ts` запись автоматически удаляется `_cleanup_quarantine()`, и адрес снова участвует в выборке кандидатов (карантин никогда не является вечным).
   - В `report_failure(self, proxy_url: str, reason: str = "", *, is_rate_limit: bool = False)`:
     - Для жестких ошибок прокси (`http_407`, `http_502`, `http_503`, `http_504`) - немедленное выбытие в карантин и `evict_transport`.
     - Для `http_429`: выбытие в **мягкий** карантин (`240` с) и `evict_transport`, без 30-минутного бана рабочего IP.
     - Для разовых сетевых сбоев (таймаут/обрыв): инкрементировать `ent.runtime_fail_streak`; выводить в **мягкий** карантин (`240` с) только при достижении `PROXY_POOL_RUNTIME_FAIL_THRESHOLD` (`2` ошибки подряд), чтобы единичный сетевой лаг не уничтожал весь пул.
4. **Дедупликация активного пула по IP-хосту и честное распределение нагрузки:**
   - Добавить хелпер `_extract_proxy_host(proxy_url: str) -> str` (через `urllib.parse.urlsplit(proxy_url).hostname`).
   - В `run_check_cycle()` при добавлении прокси в `_active_proxies` проверять, нет ли уже активного прокси с тем же `host`. Если такой IP уже занят другим протоколом/портом (например, `46.232.249.209` уже есть как `socks5://`), второй дубль в `_active_proxies` не добавлять (или заменять существующий только если новый строго быстрее). Также учитывать это при восстановлении из `load_from_db()`.
   - В `acquire_proxy()` распределять round-robin по **всем** активным прокси в `_active_proxies` (отсортированным по качеству, без искусственного обрезания до `[:4]`), чтобы нагрузка делилась на все `8` уникальных IP.

### 3.3. Точная классификация списаний Авто-Покера (`client/api/poker.py`)

1. **Изучить реальный ответ `/api/poker/state` в проекте (включая `tests/` и роутеры покера):**
   - Определить точные поля состояния покера, отражающие количество красных фишек (`chips`) и счетчик платных игр за мыло сегодня (например `soapGamesToday` / `soapPlaysToday` / `paidGamesToday` / `soapGames` - проверить по коду проекта, какое поле приходит от игрового API).
2. **Обновить проверку в `play_free_poker_game()` при `allow_paid=False`:**
   - До запуска партии зафиксировать `chips_before = int(state.get("chips") or 0)`, `soap_games_before` (если поле присутствует в `state`), а также `soap_before`, `rubles_before`.
   - После `finish_game()` и получения `after_state = await poker_api.get_state()` зафиксировать `chips_after`, `soap_games_after`, `soap_after`, `rubles_after`.
   - Классификация списания платных ресурсов:
     - `soap_dropped = (soap_before is not None and soap_after is not None and soap_after < soap_before)`
     - `rubles_dropped = (rubles_before is not None and rubles_after is not None and rubles_after < rubles_before)`
     - `chip_consumed = (chips_after < chips_before)`
     - `paid_poker_counter_increased = (soap_games_before is not None and soap_games_after is not None and soap_games_after > soap_games_before)`
     - **Реальное нарушение Авто-Покера (`guard_tripped = True` + `logger.critical` + `trip_game_guard`):**
       - если `paid_poker_counter_increased` истинно (сервер покера явно засчитал платную игру за мыло во время бесплатного авто-запуска);
       - ИЛИ если `(soap_dropped or rubles_dropped)` И при этом **не** списалась бесплатная красная фишка (`not chip_consumed`).
     - **Внешнее изменение баланса (не вина Авто-Покера):**
       - если `(soap_dropped or rubles_dropped)`, НО при этом `chip_consumed` истинно И `not paid_poker_counter_increased`:
       - **не** ставить `guard_tripped = True`, **не** вызывать `trip_game_guard()`, **не** писать `logger.critical`; записать спокойный `logger.info(...)` с пометкой, что красная фишка списана штатно, а изменение мыла/рублей вызвано внешним действием игрока.
   - При `allow_paid=True` (ручная игра) `GameGuard` вообще не читается, не проверяется и не срабатывает.

### 3.4. Ручная кнопка «Сыграть за 5 мыла» (Бэкенд + Фронтенд)

1. **Бэкенд (роутер ручной игры в покер, `mode="soap"`):**
   - Перед вызовом игрового API проверять доступное мыло по актуальному слепку/профилю аккаунта (без лишних сетевых запросов, если баланс уже есть в кэше/слепке, с аккуратным fallback на профиль).
   - Если `soap < 5`: возвращать корректный ответ с понятным текстом `"Недостаточно мыла для игры (нужно 5 мыла)"` (например HTTP `400` или принятый в роутере формат ошибки) и логировать на уровне `DEBUG`/`INFO`, **без** `WARNING`/`ERROR` спама и без триггера `GameGuard`.
   - При `soap >= 5`: штатно выполнять ручную партию за мыло (`allow_paid=True`), без проверок списания и без предупреждений.
2. **Фронтенд (профильный модуль покера в `web/static/js/`, не раздувая `web/static/app.js`):**
   - Определять текущее количество мыла из слепка профиля в UI (`soap`).
   - Если `soap < 5` (или неизвестно / `< 5`): переводить кнопку «Сыграть за 5 мыла» в состояние `disabled` с понятным `title`/подсказкой (`Недостаточно мыла для игры (нужно 5)`), чтобы исключить спам кликами.
   - При попытке запуска или получении ответа о нехватке мыла показывать пользователю аккуратное уведомление (toast/status) без спама ошибками в консоль.

---

## 4. ТЕСТИРОВАНИЕ

Обязательные новые и регрессионные тесты:

1. **В `tests/test_sprint2_2_proxy_pool.py`:**
   - **Тест на `_BorrowedTransport`:** выполнить `3+` последовательных и параллельных запросов через `_send_via_dynamic_proxy` на одном и том же прокси - убедиться, что общий `transport` из `ProxyTransportCoordinator` **не закрывается** после первого запроса и все запросы проходят успешно (без ложного `report_failure`).
   - **Тест на порог `200` мс и рантайм-деградацию:** прокси с `warm_ms = 185` мс принимается в пул (`<= 200` мс); 3 успешных боевых запроса по `320` мс **не** выкидывают его из пула; `4` подряд запроса по `750` мс переводят его в мягкий карантин (`240` с).
   - **Тест на дедупликацию IP и round-robin по всем слотам:** при наличии `http://1.2.3.4:8080` и `socks5://1.2.3.4:1080` в активный пул попадает только один вариант этого IP; при 6 активных прокси `acquire_proxy()` распределяет запросы по всем 6, а не только по первым 4.
   - **Тест на истечение карантина и повторную проверку:** после истечения TTL (мягкого `240` с или жесткого `1800` с) прокси автоматически исчезает из карантина и снова попадает в выборку `_fetch_candidates()`.
2. **В тестах покера (найти и дополнить профильный файл `tests/test_poker*.py`):**
   - **Авто-покер + внешняя трата мыла:** `chips` уменьшились (`1 -> 0`), счетчик платных игр не вырос, но за время партии `soap` упало (`344 -> 69`) и `rubles` выросли (`610 -> 1239`) -> `guard_tripped=False`, `GameGuard` **не** блокируется, `CRITICAL` не логируется.
   - **Авто-покер + реальное платное списание:** `chips` не уменьшились (`1 -> 1`) при `soap 344 -> 339` (или вырос счетчик платных игр за мыло) -> `guard_tripped=True`, `trip_game_guard` вызывается.
   - **Ручная игра `mode="soap"`:** при `soap < 5` возвращает понятное сообщение без `GameGuard` и без `ERROR`-логов; при `soap >= 5` играет без триггера `GameGuard`.
3. **Проверка JS и полный прогон:**
   - `node --check` по всем JS-файлам + профильные тесты фронтенда/админки/версионирования.
   - Полный параллельный прогон `python -m pytest -n auto -q tests/` - `0 failed, 0 skipped`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] Изучить `client/http_client.py`, `core/proxy_pool.py`, `core/config.py`, `client/api/poker.py`, а также роутер и JS-модуль покера (убедиться в точных именах полей ответа `/api/poker/state` и баланса мыла в слепке).
- [ ] Исправить `_send_via_dynamic_proxy()` в `client/http_client.py`: внедрить `_BorrowedTransport` (без закрытия общего транспорта) и вызов `await coord.acquire(...)` + `record_429` / `record_success`.
- [ ] Обновить `core/config.py` (`PROXY_POOL_MAX_LATENCY_MS=200`, `PROXY_POOL_SOFT_QUARANTINE_SEC=240.0`, `PROXY_POOL_RUNTIME_DEGRADE_MS=600.0`, `PROXY_POOL_RUNTIME_FAIL_THRESHOLD=2`) и `core/proxy_pool.py` (порог `200` мс, мягкий/жесткий карантин с авто-истечением, дедупликация по IP-хосту, распределение по всем активным слотам, реалистичный контроль рантайм-деградации).
- [ ] Обновить `client/api/poker.py` (классификация внешнего изменения баланса vs реального платного списания авто-покера), роутер ручной игры в покер (проверка `soap >= 5` без `GameGuard` и без спама в логи) и профильный JS-модуль покера (блокировка кнопки «Сыграть за 5 мыла» при `soap < 5` по слепку профиля).
- [ ] Дополнить тесты в `tests/test_sprint2_2_proxy_pool.py` и профильном тесте покера; обновить `RELEASE_NOTES.md` (`<!-- bump: patch -->`, без запрещенных слов).
- [ ] Запустить проверки и полный прогон:

```bash
node --check web/static/app.js web/static/admin/admin.js web/static/js/*.js
python -m pytest tests/test_sprint2_2_proxy_pool.py tests/test_admin_observability.py tests/test_versioning.py -v
python -m pytest -n auto -q tests/
```

- [ ] Очистить временные кэши (`.pytest_cache`, `__pycache__`), проверить `git status -s` (`storage/` не затронут, `web/static/app.js` в рамках бюджета `< 1200` строк) и выдать финальный отчет строго по формату Verification Receipt из `AGENTS.md`.