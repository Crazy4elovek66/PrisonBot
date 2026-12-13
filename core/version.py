import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MSK_TZ = timezone(timedelta(hours=3))

KNOWN_RELEASE_SUMMARIES: Dict[str, str] = {
    "3.0.0": "Базовая версия автономного клиента PrisonBot",
    "3.1.0": "Добавлен режим боев с боссами «В одного», точные награды по каждому режиму и автоматический учет версий",
    "3.1.1": "Исправлен выбор зоны и мастера, поправлена отрисовка комплекта «Разрушитель», добавлено автообновление счетчика друзей и полный показ наград с боссов",
    "3.1.2": "Добавлена примерка отдельной выпавшей вещи из уведомлений, убраны повторы в названиях наград и усилена отправка уведомлений в Telegram",
    "3.2.0": "Обновлена основа веб-интерфейса и ускорена загрузка игровых иконок",
    "3.2.1": "Добавлена обновленная визуальная тема оформления и улучшено кэширование графики",
    "3.2.2": "Улучшена стабильность оформления и обновлены элементы интерфейса",
}


_LEGACY_MSK_RE = re.compile(
    r"^(\d{2})[,.](\d{2})[,.](\d{4})\s+(\d{2})[.:](\d{2})(?:[.:]\d{2})?(?:\s*МСК)?$"
)


def format_version_date_msk(iso_str: Optional[str]) -> str:
    """Конвертирует ISO-дату или legacy MSK-строку в часовой пояс МСК (UTC+3) формата ДД.ММ.ГГГГ ЧЧ:ММ МСК."""
    raw = str(iso_str or "").strip()
    if not raw:
        return "—"
    m_legacy = _LEGACY_MSK_RE.match(raw)
    if m_legacy:
        dd, mm, yyyy, hh, mi = m_legacy.groups()
        return f"{dd}.{mm}.{yyyy} {hh}:{mi} МСК"
    try:
        norm = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        msk = dt.astimezone(MSK_TZ)
        return msk.strftime("%d.%m.%Y %H:%M МСК")
    except Exception:
        return raw


def normalize_version_payload(info: Dict[str, Any]) -> Dict[str, Any]:
    """Нормализует поля дат (deployed_at_msk, history[].date_msk, beta_updated_at_msk) к формату ДД.ММ.ГГГГ ЧЧ:ММ МСК."""
    out = dict(info or {})
    deployed_src = out.get("deployed_at") or out.get("deployed_at_msk")
    out["deployed_at_msk"] = format_version_date_msk(deployed_src)
    out["beta_build"] = int(out.get("beta_build") or 0)
    beta_src = out.get("beta_updated_at") or out.get("beta_updated_at_msk")
    out["beta_updated_at_msk"] = format_version_date_msk(beta_src) if beta_src and str(beta_src).strip() != "—" else "—"
    out["beta_note"] = str(out.get("beta_note") or "")
    norm_hist: List[Dict[str, Any]] = []
    for item in list(out.get("history") or []):
        if not isinstance(item, dict):
            continue
        h = dict(item)
        h_src = h.get("date") or h.get("date_msk")
        h["date_msk"] = format_version_date_msk(h_src)
        norm_hist.append(h)
    out["history"] = norm_hist
    return out


_TECH_RELEASE_RE = re.compile(
    r"(?:админ|postgresql|postgres|sqlite|vps|fastapi|sqlalchemy|pytest|playwright|httpx|docker|nginx|uvicorn|"
    r"\bsse\b|\bapi\b|\bdom\b|\bcss\b|\bhttp\b|\bjs\b|рефакторинг|воркер|планировщик|песочниц|кэш|миграц|роутер|эндпоинт|деплой|"
    r"баз[аыуе]\s+данных|\bбд\b|\bтест(?:ов|ы|а|ирован)?\b)",
    re.IGNORECASE,
)


def humanize_release_summary(
    raw_summary: str,
    version: str = "",
    changed_files: Optional[List[str]] = None,
) -> str:
    """Нормализует техническое описание релиза в понятный игрокам русский текст без технического жаргона."""
    clean_ver = str(version or "").lstrip("vV").strip()
    if clean_ver in KNOWN_RELEASE_SUMMARIES:
        return KNOWN_RELEASE_SUMMARIES[clean_ver]

    parts = [p.strip() for p in str(raw_summary or "").split("|") if p.strip()]
    kept: List[str] = []
    for part in parts:
        low = part.lower()
        if (
            "update task.md" in low
            or low.startswith("auto:")
            or low.startswith("merge ")
            or re.match(r"^(?:test|ci|chore|build)(?:\([^)]*\))?:", low)
            or _TECH_RELEASE_RE.search(part)
        ):
            continue
        cleaned = re.sub(r"^(?:feat|feature|fix|perf|refactor|style|docs)(?:\([^)]*\))?:\s*", "", part, flags=re.I)
        cleaned = cleaned.replace("—", "-").strip()
        if cleaned and re.search(r"[а-яА-ЯёЁ]", cleaned) and not re.search(r"^[a-zA-Z0-9_./:-]+\s", cleaned):
            kept.append(cleaned)

    if kept:
        return "; ".join(kept[:3])

    files = [str(f or "").replace("\\", "/").lower() for f in (changed_files or [])]
    raw_low = str(raw_summary or "").lower()
    domains: List[str] = []
    if any("boss" in f for f in files) or "boss" in raw_low:
        domains.append("Улучшена работа с боссами и наградами")
    if any(k in f for f in files for k in ("app.js", "web/static/js/", "styles.css", "theme_concrete_copper.css", "index.html")) or any(
        k in raw_low for k in ("ui", "theme", "css", "icon", "modal", "button")
    ):
        domains.append("Обновлен интерфейс и улучшено отображение разделов")
    if any("social" in f for f in files) or "friend" in raw_low:
        domains.append("Улучшена работа с корешами и заявками")
    if any("prison" in f for f in files) or "prison" in raw_low:
        domains.append("Улучшена работа ходок и мастеров")
    if any("notifier" in f or "bot/" in f for f in files) or "telegram" in raw_low:
        domains.append("Улучшены уведомления и работа Telegram-бота")
    if any("routine" in f or "player" in f for f in files) or "delta" in raw_low or "wardrobe" in raw_low:
        domains.append("Улучшен сбор ресурсов и работа профиля")

    if domains:
        return ", ".join(dict.fromkeys(domains))
    return "Обновление интерфейса и стабильности работы"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = PROJECT_ROOT / "version.json"
RUNTIME_VERSION_FILE = PROJECT_ROOT / "storage" / "runtime_version.json"

_VERSION_CACHE: Optional[Tuple[str, int, Dict[str, Any]]] = None

DEFAULT_VERSION_INFO: Dict[str, Any] = {
    "version": "3.0.0",
    "major": 3,
    "minor": 0,
    "patch": 0,
    "build_number": 0,
    "git_sha": "",
    "git_branch": "main",
    "deployed_at": "",
    "last_bump_type": "patch",
    "summary": "Автономный клиент PrisonBot",
    "history": [],
    "beta_build": 0,
    "beta_updated_at": "",
    "beta_updated_at_msk": "—",
    "beta_note": "",
}


_BUMP_TAG_RE = re.compile(r"<!--\s*bump\s*:\s*(major|minor|patch|beta)\s*-->", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")

_RU_MAJOR_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"глобальн\w*\s+обновлен",
        r"крупн\w*\s+переработк",
        r"полн\w*\s+редизайн",
        r"нов\w*\s+архитектур",
        r"переработан\w*\s+архитектур",
        r"масштабн\w*\s+обновлен",
        r"кардинальн\w*\s+изменен",
        r"переход\s+на\s+нов\w*\s+верс",
        r"крупн\w*\s+релиз",
    )
]

_RU_MINOR_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bдобавлен[аоы]?\b",
        r"\bдобавить\b",
        r"\bдобавил[аи]?\b",
        r"\bреализован[аоы]?\b",
        r"\bвнедрен[аоы]?\b",
        r"\bнов(?:ый|ая|ое|ые)\s+(?:раздел|вкладк|функц|режим|иконк|механик|система|инструмент|виджет|модал|фильтр|тем[аы]|классификатор)",
        r"\bобновлен[аоы]?\s+(?:игров\w*\s+иконк|интерфейс|дизайн|версионирован)",
        r"\bподдержк[ауи]",
        r"\bинтеграц",
        r"\bавтоматизац",
        r"\bавтосинхронизац",
        r"\bавтоповышен",
        r"\bавтоклассификат",
        r"\bавто-классификат",
        r"\bпримерк[ауи]",
        r"\bпереключател",
    )
]

_FIX_ONLY_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^(?:fix|bugfix|hotfix)(?:\([^)]*\))?:",
        r"исправлен",
        r"поправлен",
        r"\bфикс",
        r"устранен",
        r"ошибк",
        r"\bбаг",
        r"сброс",
        r"убрано",
        r"удален",
    )
]


def parse_release_notes_meta(text: Optional[str]) -> Tuple[Optional[str], str]:
    """
    Извлекает скрытую метку <!-- bump: major|minor|patch|beta --> из RELEASE_NOTES.md
    и возвращает (explicit_bump_or_None, clean_text_without_html_comments).
    """
    raw = str(text or "")
    m = _BUMP_TAG_RE.search(raw)
    explicit = m.group(1).lower() if m else None
    cleaned = _HTML_COMMENT_RE.sub("", raw)
    cleaned_lines = [
        ln.strip().lstrip("-* ").strip()
        for ln in cleaned.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    clean_text = " ".join(cleaned_lines).replace("—", "-").strip()
    return explicit, clean_text


def _is_meta_or_service_file(path: str) -> bool:
    low = path.lower()
    if (
        low.startswith("tests/")
        or low.startswith("docs/")
        or low.startswith("scratch/")
        or low.endswith(".md")
    ):
        return True
    return low in {
        "task.md",
        "agents.md",
        "release_notes.md",
        "version.json",
        "storage/runtime_version.json",
        "pytest.ini",
        ".gitignore",
    }


def _is_large_catalog_or_dump(path: str) -> bool:
    low = path.lower()
    return (
        (low.startswith("storage/") and low.endswith(".json"))
        or low.startswith("parsed_js/")
        or low.startswith("raw_dump/")
        or low.startswith("reference_archive/")
    )


def _is_product_file(path: str) -> bool:
    if _is_meta_or_service_file(path) or _is_large_catalog_or_dump(path):
        return False
    low = path.lower()
    return (
        low.startswith(("workers/", "client/", "core/", "web/", "bot/", "telegram/", "scripts/"))
        or low == "main.py"
        or low.endswith((".py", ".js", ".css", ".html", ".webp", ".png", ".svg", ".ico"))
    )


def _file_domain(path: str) -> Optional[str]:
    low = path.lower()
    if low.startswith("workers/"):
        return "workers"
    if low.startswith("client/"):
        return "client_api"
    if low.startswith("core/"):
        return "core"
    if low in ("web/routes.py", "web/app.py", "web/auth.py", "web/deps.py") or low.startswith("web/routers/"):
        return "web_backend"
    if low.startswith("web/static/assets/"):
        return "web_assets"
    if low.startswith("web/static/") and low.endswith((".js", ".css", ".html")):
        return "web_frontend"
    if low.startswith(("bot/", "telegram/")):
        return "telegram_bot"
    if low.startswith((".github/", "scripts/")):
        return "ci_scripts"
    return None


def classify_bump_with_reason(
    commit_messages: List[str],
    changed_files: Optional[List[str]] = None,
    added_files: Optional[List[str]] = None,
    *,
    release_notes: Optional[str] = None,
    diff_stats: Optional[Dict[str, Tuple[int, int]]] = None,
) -> Tuple[str, str]:
    """
    Многослойный русскоязычный и структурный авто-классификатор SemVer.
    Возвращает (bump_level, reason).
    """
    raw_msgs = [str(m or "").strip() for m in (commit_messages or []) if str(m or "").strip()]
    msgs = [
        m for m in raw_msgs
        if not (
            "auto: update task.md" in m.lower()
            or m.lower().startswith("merge branch")
            or m.lower().startswith("merge pull request")
        )
    ]
    files = [str(f or "").replace("\\", "/").strip() for f in (changed_files or []) if str(f or "").strip()]
    added = (
        [str(f or "").replace("\\", "/").strip() for f in added_files if str(f or "").strip()]
        if added_files is not None
        else files
    )

    rn_explicit, rn_clean = parse_release_notes_meta(release_notes)

    if not raw_msgs and not files and not added and not rn_explicit and not rn_clean:
        return ("none", "empty")

    # Уровень 1: Явные маркеры в коммитах и RELEASE_NOTES.md
    for m in msgs:
        low = m.lower()
        if (
            "breaking change" in low
            or "[major]" in low
            or "[мажор]" in low
            or re.search(r"^[a-z0-9_-]+(?:\([^)]*\))?!:", low)
            or low.startswith("major:")
        ):
            return ("major", "explicit_commit_major")

    if rn_explicit in ("major", "minor", "patch", "beta"):
        return (rn_explicit, f"explicit_release_notes_{rn_explicit}")

    has_explicit_minor = False
    has_explicit_patch = False
    has_only_patch_prefixes = bool(msgs)
    for m in msgs:
        low = m.lower()
        if (
            re.match(r"^(?:feat|feature)(?:\([^)]*\))?:", low)
            or "[minor]" in low
            or "[минор]" in low
            or low.startswith("minor:")
        ):
            has_explicit_minor = True
            has_only_patch_prefixes = False
        elif "[patch]" in low or "[патч]" in low:
            has_explicit_patch = True
        elif not re.match(r"^(?:fix|perf|refactor|style|docs|test|chore|ci|build)(?:\([^)]*\))?:", low):
            has_only_patch_prefixes = False

    if has_explicit_minor:
        return ("minor", "explicit_commit_minor")
    if has_explicit_patch:
        return ("patch", "explicit_commit_patch")

    # Уровень 2: Guard на чисто тестовые/документационные изменения
    product_files = [f for f in files if _is_product_file(f)]
    if files and not product_files:
        return ("patch", "docs_and_tests_only")

    # Уровень 3: Русскоязычная и англоязычная семантика
    combined_text = "\n".join(msgs + ([rn_clean] if rn_clean else [])).lower()
    if any(pat.search(combined_text) for pat in _RU_MAJOR_PATTERNS):
        return ("major", "ru_keywords_major")

    if any(pat.search(combined_text) for pat in _RU_MINOR_PATTERNS):
        return ("minor", "ru_keywords_minor")

    fix_only = has_only_patch_prefixes or any(pat.search(combined_text) for pat in _FIX_ONLY_PATTERNS)

    # Уровень 4: Структурный анализ git diff (домены, новые модули, ассеты и масштаб строк кода)
    domains_touched = {d for f in product_files if (d := _file_domain(f)) is not None}
    product_code_files = [
        f for f in product_files
        if not f.lower().startswith("web/static/assets/")
    ]

    code_lines_changed = 0
    if isinstance(diff_stats, dict):
        for fpath, counts in diff_stats.items():
            norm_f = str(fpath or "").replace("\\", "/").strip()
            if _is_meta_or_service_file(norm_f) or _is_large_catalog_or_dump(norm_f):
                continue
            if isinstance(counts, (tuple, list)) and len(counts) >= 2:
                code_lines_changed += int(counts[0] or 0) + int(counts[1] or 0)

    if len(domains_touched) >= 4 and len(product_code_files) >= 15 and code_lines_changed >= 2000:
        return ("major", "diff_scale_major")

    if not has_only_patch_prefixes and not fix_only:
        for f in added:
            low = f.lower()
            if (
                (low.startswith(("workers/", "client/api/", "telegram/", "core/", "bot/")) and low.endswith(".py") and not low.endswith("__init__.py"))
                or (added_files is not None and low.startswith("web/static/") and low.endswith((".css", ".js")))
            ):
                return ("minor", "new_module_added")

    new_assets = [
        f for f in added
        if f.lower().startswith("web/static/assets/") and f.lower().endswith((".webp", ".png", ".svg", ".ico"))
    ]
    if len(new_assets) >= 3:
        return ("minor", "new_assets_added")

    has_backend = bool(domains_touched & {"core", "web_backend", "workers", "client_api"})
    has_frontend = "web_frontend" in domains_touched
    if not fix_only and has_backend and has_frontend and len(product_files) >= 4 and code_lines_changed >= 200:
        return ("minor", "cross_layer_feature_scale")

    return ("patch", "patch_default")


def classify_bump_level(
    commit_messages: List[str],
    changed_files: Optional[List[str]] = None,
    added_files: Optional[List[str]] = None,
    *,
    release_notes: Optional[str] = None,
    diff_stats: Optional[Dict[str, Tuple[int, int]]] = None,
) -> str:
    """Обратно совместимая обертка над classify_bump_with_reason."""
    level, _ = classify_bump_with_reason(
        commit_messages,
        changed_files=changed_files,
        added_files=added_files,
        release_notes=release_notes,
        diff_stats=diff_stats,
    )
    return level


def compute_next_version(current: Dict[str, Any], bump_level: str) -> Tuple[int, int, int]:
    """Вычисляет следующий кортеж (major, minor, patch) для заданного bump_level."""
    major = int(current.get("major", 3) or 0)
    minor = int(current.get("minor", 0) or 0)
    patch = int(current.get("patch", 0) or 0)

    lvl = str(bump_level or "none").lower().strip()
    if lvl == "major":
        return (major + 1, 0, 0)
    if lvl == "minor":
        return (major, minor + 1, 0)
    if lvl == "patch":
        return (major, minor, patch + 1)
    return (major, minor, patch)


def _read_version_json(target: Path) -> Optional[Dict[str, Any]]:
    try:
        if not target.exists():
            return None
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        info = dict(DEFAULT_VERSION_INFO)
        info.update(raw)
        info["major"] = int(info.get("major", 3) or 0)
        info["minor"] = int(info.get("minor", 0) or 0)
        info["patch"] = int(info.get("patch", 0) or 0)
        info["version"] = str(info.get("version") or f"{info['major']}.{info['minor']}.{info['patch']}")
        return normalize_version_payload(info)
    except Exception:
        return None


def get_version_info(
    version_file: Optional[Path] = None,
    runtime_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Читает метаданные версии:
    - при явном version_file читает его (обратная совместимость для тестов);
    - иначе приоритетно читает storage/runtime_version.json (кэшируя по (path, mtime_ns)),
      при его отсутствии откатывается на version.json, а затем на DEFAULT_VERSION_INFO.
    """
    global _VERSION_CACHE
    if version_file is not None:
        return _read_version_json(version_file) or dict(DEFAULT_VERSION_INFO)

    rt_path = runtime_file or RUNTIME_VERSION_FILE
    candidates = [rt_path, VERSION_FILE]
    for cand in candidates:
        if cand.exists():
            try:
                mtime_ns = cand.stat().st_mtime_ns
            except Exception:
                mtime_ns = 0
            cand_key = str(cand)
            if (
                runtime_file is None
                and _VERSION_CACHE is not None
                and _VERSION_CACHE[0] == cand_key
                and _VERSION_CACHE[1] == mtime_ns
            ):
                return dict(_VERSION_CACHE[2])
            parsed = _read_version_json(cand)
            if parsed is not None:
                if runtime_file is None:
                    _VERSION_CACHE = (cand_key, mtime_ns, parsed)
                return dict(parsed)

    return dict(DEFAULT_VERSION_INFO)


def invalidate_version_cache() -> None:
    global _VERSION_CACHE, _CLIENT_ASSET_VERSION_CACHE
    _VERSION_CACHE = None
    _CLIENT_ASSET_VERSION_CACHE = None


CLIENT_ASSET_VERSION = "20261207_03"
_CLIENT_ASSET_VERSION_CACHE: Optional[str] = None


def get_telethon_client_metadata() -> Dict[str, str]:
    """Возвращает метаданные устройства Telethon для Общак Бот с актуальной версией."""
    app_ver = "3.8.0"
    try:
        info = get_version_info()
        ver = str((info or {}).get("version") or "").strip().lstrip("vV")
        if ver:
            app_ver = ver
    except Exception:
        pass
    return {
        "device_model": "ObwakBot",
        "system_version": "Web",
        "app_version": app_ver,
    }


def get_client_asset_version() -> str:
    """Возвращает актуальную версию клиентских ассетов (ASSET_VERSION из web/static/app.js)."""
    global _CLIENT_ASSET_VERSION_CACHE
    if _CLIENT_ASSET_VERSION_CACHE:
        return _CLIENT_ASSET_VERSION_CACHE
    app_js = PROJECT_ROOT / "web" / "static" / "app.js"
    try:
        if app_js.exists():
            head = app_js.read_text(encoding="utf-8")[:1024]
            m = re.search(r'const\s+ASSET_VERSION\s*=\s*["\']([^"\']+)["\']', head)
            if m:
                _CLIENT_ASSET_VERSION_CACHE = m.group(1)
                return _CLIENT_ASSET_VERSION_CACHE
    except Exception:
        pass
    _CLIENT_ASSET_VERSION_CACHE = CLIENT_ASSET_VERSION
    return _CLIENT_ASSET_VERSION_CACHE


def _init_running_app_version() -> str:
    try:
        return str((get_version_info() or {}).get("version") or "3.0.0")
    except Exception:
        return "3.0.0"


RUNNING_APP_VERSION: str = _init_running_app_version()
_FRONTEND_HASH_CACHE: Optional[str] = None


def compute_frontend_hash(project_root: Optional[Path] = None) -> str:
    """
    Детерминированно вычисляет SHA-256 хэш (16 hex) пользовательского фронтенда WebApp:
    web/static/{index.html, app.js, styles.css, theme_*.css, sw.js, spine_room_player.js, js/*.js}.
    Строго исключает админ-панель (web/static/admin/*) и бэкенд-файлы.
    """
    import hashlib

    root = Path(project_root) if project_root is not None else PROJECT_ROOT
    static_dir = root / "web" / "static"
    if not static_dir.is_dir():
        return ""

    candidates: List[Path] = []
    for name in ("index.html", "app.js", "styles.css", "sw.js", "spine_room_player.js"):
        p = static_dir / name
        if p.is_file():
            candidates.append(p)
    for p in static_dir.glob("theme_*.css"):
        if p.is_file():
            candidates.append(p)
    js_dir = static_dir / "js"
    if js_dir.is_dir():
        for p in js_dir.glob("*.js"):
            if p.is_file():
                candidates.append(p)

    unique_sorted = sorted(
        {p.resolve(): p.relative_to(static_dir).as_posix() for p in candidates}.items(),
        key=lambda kv: kv[1],
    )
    if not unique_sorted:
        return ""

    h = hashlib.sha256()
    for path_obj, rel_posix in unique_sorted:
        h.update(rel_posix.encode("utf-8"))
        h.update(b"\n")
        try:
            h.update(path_obj.read_bytes())
        except OSError:
            pass
        h.update(b"\n")
    return h.hexdigest()[:16]


def get_frontend_hash(force: bool = False) -> str:
    """Возвращает закэшированный в RAM хэш пользовательского фронтенда (или пересчитывает при force=True)."""
    global _FRONTEND_HASH_CACHE
    if force or not _FRONTEND_HASH_CACHE:
        _FRONTEND_HASH_CACHE = compute_frontend_hash()
    return _FRONTEND_HASH_CACHE


def get_running_app_version() -> str:
    """Возвращает версию, зафиксированную в RAM при старте процесса (не перечитывает version.json с диска)."""
    return RUNNING_APP_VERSION
