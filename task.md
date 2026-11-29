# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: ПОЛНОСТЬЮ АВТОНОМНОЕ АВТОПОВЫШЕНИЕ ВЕРСИЙ (SEMVER) ПРИ КАЖДОМ `GIT PUSH` ЧЕРЕЗ GITHUB ACTIONS И АННОТИРОВАННЫЕ GIT-ТЕГИ

Ты выступаешь в роли Senior DevOps & Full-Stack Python инженера (GitHub Actions / Git / SemVer / Python / FastAPI / Linux systemd). В проекте `PrisonBot` уже реализованы базовый файл `version.json` (`3.1.0`), модуль `core/version.py`, скрипт `scripts/bump_version.py`, эндпоинт `GET /api/v1/version`, динамический бейдж `#app-version-badge` с модалкой `#version-changelog-modal` в UI и пайплайн деплоя `.github/workflows/deploy.yml`.

Однако сейчас `.github/workflows/deploy.yml` вызывает только `scripts/bump_version.py --stamp-deploy`, из-за чего при последующих `git push` обновляются только `git_sha` и дата деплоя, а сама версия `vX.Y.Z` не растет автоматически.
Твоя задача - доработать механизм версионирования и `.github/workflows/deploy.yml` так, чтобы при **каждом** `git push` в ветку `main` версия вычислялась и повышалась **полностью автономно** без напоминаний, с хранением истории релизов в **аннотированных Git-тегах** (`v3.1.0`, `v3.1.1`, `v3.2.0`, `v4.0.0`) - строго без автокоммитов обратно в `main` (чтобы локальный `git push` пользователя никогда не падал с `non-fast-forward`), без риска зацикливания CI и без конфликтов `git pull` на VPS. Также необходимо вычистить временные скрипты, оставшиеся в корне репозитория после предыдущей сессии, проверить `.gitignore` и покрыть всю логику автотестами (включая интеграционный тест на временном реальном git-репозитории). **НЕ выполнять `git push` самостоятельно** - подготовить репозиторий к чистому коммиту и пушу пользователем.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Полная автономность версионирования на `git push` (Zero Manual Intervention)**:
   - После настройки пользователю и будущим ИИ-агентам больше не нужно вручную менять `version.json` или вспоминать про запуск `bump_version.py`.
   - При каждом `git push` в `main` GitHub Actions сам определяет масштаб изменений с последнего релиза и повышает нужный разряд SemVer:
     - **MAJOR (`X.0.0`)** - если в коммитах с прошлого тега есть `BREAKING CHANGE`, `!:`, `[major]` или `major:`;
     - **MINOR (`X.Y.0`)** - если есть `feat:`, `feature:`, `[minor]` ИЛИ добавлены новые функциональные модули (`workers/*.py`, `client/api/*.py`, `telegram/*.py`);
     - **PATCH (`X.Y.Z`)** - для фиксов, рефакторинга, правок UI/парсеров/тестов/конфигов (`fix:`, `perf:`, `refactor:`, `style:`, `docs:`, `test:`, `chore:`, `[patch]` или любых точечных изменений без явного префикса).
2. **Хранение версий в аннотированных Git-тегах (чистая ветка `main`)**:
   - CI **НЕ делает** обратных коммитов в ветку `main` - вместо этого после успешного деплоя на VPS создается и пушится аннотированный Git-тег `vX.Y.Z` (в теле аннотации хранятся тип bump и краткое описание релиза).
   - Это гарантирует:
     - отсутствие конфликтов `non-fast-forward` при следующем локальном `git push` пользователя;
     - невозможность зацикливания GitHub Actions (workflow срабатывает строго на `push` в ветку `main`, а не на теги);
     - идемпотентность: повторный запуск workflow (Re-run) на том же коммите, на котором уже стоит тег `vX.Y.Z`, **не накручивает** версию заново.
3. **Защита от конфликтов `git pull` на VPS (`storage/runtime_version.json`)**:
   - Отслеживаемый в git файл `version.json` остается неизменяемым seed-файлом в репозитории (чтобы `git pull` на VPS никогда не падал с ошибкой `Your local changes to version.json would be overwritten by merge`).
   - Во время CI-деплоя актуальные метаданные релиза (новая версия, `git_sha`, `deployed_at`, `last_bump_type`, `summary`, история последних 20 релизов из Git-тегов) записываются в gitignored-файл `storage/runtime_version.json`.
   - `core/version.py` (`get_version_info()`) в приоритетном порядке читает `storage/runtime_version.json` (с кэшированием по `mtime`) и при его отсутствии (например, при локальном запуске) плавно откатывается на `version.json`.
4. **Первый пуш без лишнего скачка версии**:
   - Поскольку текущий код уже имеет базовую версию `3.1.0` в `version.json`, а тегов `v*.*.*` в репозитории еще нет:
     - на **первом** пуше после этой настройки CI берет `3.1.0` как стартовую версию, генерирует `storage/runtime_version.json` для `3.1.0` и после успешного деплоя ставит базовый тег `v3.1.0`;
     - на **втором и всех последующих** пушах CI видит тег `v3.1.0`, анализирует коммиты `v3.1.0..HEAD` и автоматически выдает `3.1.1`, `3.2.0` или `4.0.0`, деплоит и ставит следующий тег!
5. **Подготовка чистого рабочего дерева к пушу пользователя**:
   - Проверить корень проекта и удалить временные файлы от предыдущего запуска (`cdp_dump_bosses.py`, `vps_exec.py`, `vps_deploy_and_verify.py`, `update_bosses_catalog.py`, `live_bosses.json` и иные одноразовые `diag_*.py` / `verify_*.py`), не трогая `vps.py`, `vps_audit.md` и `.env_server`.
   - Убедиться, что в `.gitignore` надежно исключены `storage/runtime_version.json`, `.env`, `.env_server`, `new_admin_token.txt`.
   - **Не сломать** ни один существующий тест, воркер или функцию (все 338+ тестов должны оставаться зелеными).

---

## 2. КОНФИГУРАЦИЯ

### Файлы проекта под анализ и доработку
- Конфигурация Git и CI/CD: `.gitignore`, `.github/workflows/deploy.yml`.
- Ядро и CLI версионирования: `version.json`, `core/version.py`, `scripts/bump_version.py`.
- Документация/правила: краткая секция в `docs/roadmap.md` (или `AGENTS.md`, если уже существует - проверить).
- Автотесты: `tests/test_versioning.py`, `tests/test_ci_workflow.py`.

### Ограничения безопасности
- **Не выполнять** `git commit` / `git push` и **не трогать** соседние Docker-контейнеры на VPS (`autoclip_service`, `crayfish_omni_hub`).
- **Не коммитить** и не светить секреты из `.env`, `.env_server`, `new_admin_token.txt`.

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Приоритет чтения версии (`core/version.py`)
- Добавить константу `RUNTIME_VERSION_FILE = PROJECT_ROOT / "storage" / "runtime_version.json"` рядом с `VERSION_FILE = PROJECT_ROOT / "version.json"`.
- Обновить `get_version_info(version_path=None, runtime_path=None) -> dict`:
  - если передан явный `version_path` (в unit-тестах) - читать его (100% обратная совместимость со старыми тестами);
  - иначе проверять наличие и валидность `storage/runtime_version.json` -> если существует, читать его (кэшируя по `(path, mtime_ns)`);
  - иначе читать `version.json`, и при его отсутствии возвращать fail-safe структуру `3.0.0`.
- Убедиться, что `classify_bump_level(commit_messages, changed_files, added_files=None)` корректно работает как с обычным списком измененных файлов (обратная совместимость), так и со списком именно **добавленных** (`A`) файлов из `git diff --name-status` (чтобы правка существующего файла в `workers/` давала `patch`, а добавление нового файла в `workers/` или `client/api/` давало `minor`!).

### 3.2. Режим CI-релиза по Git-тегам (`scripts/bump_version.py`)
- Добавить режим `--ci-release` (с параметрами `--output storage/runtime_version.json`, `--github-output <path>`, `--repo-dir <path>`):
  1. Считывает все SemVer-теги репозитория (`git tag --list "v*"`), парсит кортежи `(major, minor, patch)` через регулярное выражение `^v(\d+)\.(\d+)\.(\d+)$`, выбирает максимальный тег `latest_tag` (например, `v3.1.0`).
  2. Считывает seed-версию из `version.json` (`3.1.0`).
  3. **Сценарий A (тегов `v*.*.*` еще нет - первый запуск CI):**
     - `new_version = seed_version` (`3.1.0`);
     - `bump_type = seed.get("last_bump_type", "minor")`;
     - `tag_needed = True`;
     - `summary = seed.get("summary") or subject(HEAD)`.
  4. **Сценарий B (`latest_tag` существует и указывает ровно на `HEAD`):**
     - идемпотентный повторный деплой: `new_version = latest_tag_version`, `bump_type = "none"`, `tag_needed = False`;
     - обновляется только `deployed_at` и `history`.
  5. **Сценарий C (`latest_tag` существует и отличается от `HEAD`):**
     - собирает коммиты в диапазоне `<latest_tag>..HEAD` (`git log <latest_tag>..HEAD --format=%B%x1e`) и статус измененных файлов (`git diff --name-status <latest_tag>..HEAD`);
     - вычисляет `bump_type = classify_bump_level(...)`;
     - берет базу `max(latest_tag_version, seed_version)`:
       - если `seed_version > latest_tag_version` (кто-то вручную заранее поднял `version.json`) - использует `seed_version` без двойного скачка;
       - иначе вызывает `compute_next_version(latest_tag_version, bump_type)`;
     - формирует лаконичный `summary` из заголовка последнего коммита (или объединения до 3 осмысленных коммитов);
     - выставляет `tag_needed = True`.
  6. **Сборка живой истории релизов (`history`, до 20 записей):**
     - читает метаданные последних 20 SemVer-тегов (`git for-each-ref --sort=-version:refname --format=... refs/tags/v*`): `version`, `git_sha`, `date` (ISO UTC), `type` (из метаданных аннотации или `patch`/`minor`/`major`), `summary`;
     - если `tag_needed == True`, добавляет текущий релиз на вершину `history` (без дублирования версий);
     - при отсутствии тегов берет базовую историю из `version.json`.
  7. **Атомарная запись артефакта**:
     - создает родительскую директорию (`storage/`), записывает JSON в `--output` (`storage/runtime_version.json`) с `version`, `major`, `minor`, `patch`, `build_number` (число релизов/коммитов), `git_sha`, `git_branch`, `deployed_at`, `last_bump_type`, `summary`, `history`;
     - если передан `--github-output`, дописывает туда строки `version=...`, `tag=v...`, `bump_type=...`, `tag_needed=true|false`, `summary=...` (безопасно экранируя переносы строк).

### 3.3. Обновление `.github/workflows/deploy.yml` и `.gitignore`
- В `.gitignore` добавить `storage/runtime_version.json` и убедиться, что `.env`, `.env_server`, `new_admin_token.txt` также исключены.
- Проанализировать текущий `.github/workflows/deploy.yml` и аккуратно встроить автономный цикл версионирования, сохранив всю существующую логику тестирования и деплоя:
  1. Убедиться, что триггер `on.push` слушает строго ветку `main` (и НЕ слушает `tags`) - исключение бесконечного цикла CI.
  2. Добавить на уровне workflow или deploy-джобы права:
     ```yaml
     permissions:
       contents: write
     ```
  3. В шаге `actions/checkout` указать `fetch-depth: 0` (чтобы скрипт видел всю историю коммитов и все Git-теги `v*.*.*`).
  4. **После успешного прогона тестов (и перед выгрузкой/перезапуском на VPS)**:
     - выполнить на раннере:
       ```bash
       python scripts/bump_version.py --ci-release --output storage/runtime_version.json --github-output "$GITHUB_OUTPUT"
       ```
     - передать сгенерированный `storage/runtime_version.json` на VPS в `/opt/prisonbot/storage/runtime_version.json` (через `scp`/SSH stdin в существующий деплой-шаг; убрать старый `--stamp-deploy`, который изменял отслеживаемый `version.json` на VPS и мог мешать `git pull`!).
     - при обновлении кода на VPS через `git pull` предварительно подстраховаться от грязного `version.json` на сервере (например, `git checkout -- version.json 2>/dev/null || true` перед `git pull`), чтобы миграция со старого `--stamp-deploy` прошла с 1-го раза без ошибки!
  5. **После успешного рестарта `prisonbot.service` и проверки healthcheck (`GET /api/v1/version` вернул `200` и ожидаемую версию)**:
     - шаг создания и пуша аннотированного Git-тега (выполняется строго при `steps.version.outputs.tag_needed == 'true'`):
       ```bash
       git config user.name "github-actions[bot]"
       git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
       TAG="${{ steps.version.outputs.tag }}"
       if ! git rev-parse "$TAG" >/dev/null 2>&1; then
         git tag -a "$TAG" -m "Release $TAG (${{ steps.version.outputs.bump_type }}):${{ steps.version.outputs.summary }}"
         git push origin "$TAG"
       fi
       ```
  - Если тесты или деплой на VPS упали - шаг создания тега **не выполняется**, битая версия в историю тегов не попадает!

---

## 4. ТЕСТИРОВАНИЕ

Дополнить `tests/test_versioning.py` и `tests/test_ci_workflow.py`:

1. **Интеграционные тесты реального Git-цикла (`tests/test_versioning.py`)**:
   - На временном git-репозитории (`tmp_path`, `git init`) протестировать полный жизненный цикл `scripts/bump_version.py --ci-release`:
     - **Первый запуск без тегов** (при `version.json = 3.1.0`) -> выдает `3.1.0`, `tag_needed=true`, `tag=v3.1.0`, создает `storage/runtime_version.json`.
     - **Повторный запуск после создания тега `v3.1.0` на том же коммите** -> идемпотентность: `3.1.0`, `bump_type=none`, `tag_needed=false`.
     - **Новый коммит `fix: поправил парсер дропа`** -> выдает `3.1.1`, `bump_type=patch`, `tag_needed=true`, `history` содержит `3.1.1` и `3.1.0`.
     - **Новый коммит с добавлением нового файла `workers/new_feature_worker.py`** (даже без префикса `feat:`) -> выдает `3.2.0`, `bump_type=minor`, `tag_needed=true`.
     - **Новый коммит `feat!: смена архитектуры` / `BREAKING CHANGE`** -> выдает `4.0.0`, `bump_type=major`, `tag_needed=true`.
   - Тест приоритета `get_version_info()`: при наличии `storage/runtime_version.json` возвращается версия из него (а `version.json` в корне остается нетронутым), при отсутствии - fallback на `version.json`.
   - Тест `classify_bump_level`: правка существующего файла в `workers/` без `feat:` дает `patch`, а добавление нового файла (`added_files`) в `workers/` дает `minor`.
2. **Валидация CI-пайплайна (`tests/test_ci_workflow.py`)**:
   - Проверить в `.github/workflows/deploy.yml`:
     - наличие `permissions: contents: write`;
     - наличие `fetch-depth: 0` у `actions/checkout`;
     - отсутствие триггера на теги `v*` (защита от бесконечного цикла);
     - наличие вызова `scripts/bump_version.py --ci-release`, доставки `storage/runtime_version.json` на VPS, страховки `git checkout -- version.json` перед `git pull` и шага `git tag -a ... && git push origin ...` строго после деплоя.
3. **Полный регрессионный прогон**:
   - `node --check web/static/app.js`, `node --check web/static/sw.js` и `python -m pytest -q tests/` - 0 падений по всем 338+ тестам.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

- [ ] **Шаг 1. Аудит текущих файлов версионирования, `.github/workflows/deploy.yml`, `.gitignore` и уборка корня репозитория**:
  - Прочитать `core/version.py`, `scripts/bump_version.py`, `version.json`, `.github/workflows/deploy.yml`, `.gitignore`, `tests/test_versioning.py`, `tests/test_ci_workflow.py`.
  - Удалить оставшиеся временные скрипты/дампы в корне репозитория (`cdp_dump_bosses.py`, `vps_exec.py`, `vps_deploy_and_verify.py`, `update_bosses_catalog.py`, `live_bosses.json` и т.п.), не трогая `vps.py`, `vps_audit.md`, `.env_server` и `new_admin_token.txt`.
  - Убедиться, что `storage/runtime_version.json`, `.env`, `.env_server`, `new_admin_token.txt` добавлены в `.gitignore`.
- [ ] **Шаг 2. Доработка `core/version.py` и `scripts/bump_version.py`**:
  - Добавить поддержку приоритетного чтения `storage/runtime_version.json` (с кэшем по `mtime_ns` и fallback на `version.json`).
  - Разделить в `classify_bump_level` измененные и добавленные файлы (`added_files`), чтобы правки существующих воркеров считались `patch`, а новые модули - `minor`.
  - Реализовать режим `--ci-release` на базе аннотированных Git-тегов `vX.Y.Z` с идемпотентностью, автоматической сборкой `history` из тегов, записью `storage/runtime_version.json` и выводом параметров в `--github-output`.
- [ ] **Шаг 3. Обновление `.github/workflows/deploy.yml`**:
  - Настроить `permissions: contents: write`, `fetch-depth: 0`, строгий триггер на `main`.
  - Подключить шаг `scripts/bump_version.py --ci-release --output storage/runtime_version.json --github-output "$GITHUB_OUTPUT"` после тестов, передачу `storage/runtime_version.json` на VPS, защиту от грязного `version.json` перед `git pull` (вместо старого `--stamp-deploy`), проверку `/api/v1/version` после рестарта и финальный шаг создания + пуша аннотированного тега `vX.Y.Z` строго после успешного деплоя.
- [ ] **Шаг 4. Автотесты и финальная проверка чистоты `git status`**:
  - Добавить интеграционные тесты Git-тегов в `tests/test_versioning.py` и проверки workflow в `tests/test_ci_workflow.py`.
  - Прогнать `node --check` и весь `python -m pytest -q tests/` (подтвердить 0 падений).
  - Очистить локальные кэши `.pytest_cache` и `__pycache__`.
  - Выполнить `git status --short` и убедиться, что в рабочем дереве нет временных файлов, дампов или секретов - репозиторий полностью готов к коммиту и пушу пользователем (сам агент `git push` НЕ делает!).

### Команды верификации

```bash
node --check web/static/app.js
node --check web/static/sw.js
python -m pytest -v tests/test_versioning.py tests/test_ci_workflow.py
python -m pytest -q tests/
git status --short
```