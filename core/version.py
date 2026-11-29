import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
}


def classify_bump_level(
    commit_messages: List[str],
    changed_files: Optional[List[str]] = None,
    added_files: Optional[List[str]] = None,
) -> str:
    """
    Классифицирует масштаб изменений для SemVer:
    - 'major': BREAKING CHANGE, '!:', '[major]', 'major:'
    - 'minor': 'feat:', 'feature:', '[minor]', или добавление новых функциональных модулей
               в workers/*.py, client/api/*.py, telegram/*.py (при отсутствии явного fix:/chore:)
    - 'patch': fix:, perf:, refactor:, style:, docs:, test:, chore:, [patch] или точечные правки
    """
    msgs = [str(m or "").strip() for m in (commit_messages or []) if str(m or "").strip()]
    files = [str(f or "").replace("\\", "/").strip() for f in (changed_files or []) if str(f or "").strip()]
    added = (
        [str(f or "").replace("\\", "/").strip() for f in added_files if str(f or "").strip()]
        if added_files is not None
        else files
    )

    if not msgs and not files and not added:
        return "none"

    for m in msgs:
        low = m.lower()
        if "breaking change" in low or "[major]" in low or re.search(r"^[a-z0-9_-]+(?:\([^)]*\))?!:", low) or low.startswith("major:"):
            return "major"

    has_explicit_minor = False
    has_only_patch_prefixes = bool(msgs)
    for m in msgs:
        low = m.lower()
        if re.match(r"^(?:feat|feature)(?:\([^)]*\))?:", low) or "[minor]" in low or low.startswith("minor:"):
            has_explicit_minor = True
            has_only_patch_prefixes = False
        elif not re.match(r"^(?:fix|perf|refactor|style|docs|test|chore|ci|build)(?:\([^)]*\))?:", low) and "[patch]" not in low:
            has_only_patch_prefixes = False

    if has_explicit_minor:
        return "minor"

    if not has_only_patch_prefixes:
        for f in added:
            if f.startswith("workers/") or f.startswith("client/api/") or f.startswith("telegram/"):
                if f.endswith(".py") and not f.endswith("__init__.py"):
                    return "minor"

    return "patch"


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
        return info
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
    global _VERSION_CACHE
    _VERSION_CACHE = None
