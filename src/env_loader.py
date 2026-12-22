"""Minimal zero-dependency .env loader for local KitchenIQ settings.

- Reads ``<project_root>/.env`` if present (never committed; listed in ``.gitignore``).
- Never overrides environment variables that are already set in the process.
- Never prints or logs secret values.
"""

from __future__ import annotations

import os
from pathlib import Path

from src import config

_LOADED = False


def load_local_env(env_path: Path | None = None, *, force: bool = False) -> list[str]:
    """Load key=value pairs from .env into os.environ (without overwriting existing vars)."""
    global _LOADED
    if _LOADED and not force and env_path is None:
        return []
    path = Path(env_path) if env_path is not None else (config.PROJECT_ROOT / ".env")
    loaded_keys: list[str] = []
    if not path.exists():
        if env_path is None:
            _LOADED = True
        return loaded_keys

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].strip()
        if key not in os.environ:
            os.environ[key] = val
            loaded_keys.append(key)

    if env_path is None:
        _LOADED = True
    return loaded_keys
