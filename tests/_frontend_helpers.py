"""Shared helpers for reading modularized frontend JS files in tests."""

from __future__ import annotations

from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "web" / "static"
JS_MODULES_DIR = STATIC_DIR / "js"


def iter_frontend_js_files() -> List[Path]:
    """Return core app.js and all thematic modules under web/static/js/."""
    files: List[Path] = []
    app_js = STATIC_DIR / "app.js"
    if app_js.exists():
        files.append(app_js)
    if JS_MODULES_DIR.is_dir():
        files.extend(sorted(JS_MODULES_DIR.glob("*.js")))
    return files


def read_all_frontend_js() -> str:
    """Return concatenated UTF-8 source of app.js and all web/static/js/*.js modules."""
    return "\n".join(p.read_text(encoding="utf-8") for p in iter_frontend_js_files())
