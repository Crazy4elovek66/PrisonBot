import sys
from typing import Any


def resolve_boss_worker_attr(attr_name: str, default: Any) -> Any:
    """Возвращает актуальный атрибут из workers.boss_worker (поддержка monkeypatch в тестах)."""
    mod = sys.modules.get("workers.boss_worker")
    if mod is not None and hasattr(mod, attr_name):
        return getattr(mod, attr_name)
    return default
