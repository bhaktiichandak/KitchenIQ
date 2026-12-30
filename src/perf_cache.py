"""Thread-safe mtime/size-keyed caches that ALWAYS return copies (never shared mutable objects)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pandas as pd

from src.io_utils import read_csv_safe

_LOCK = threading.Lock()
_CSV_CACHE: dict[tuple[str, int, int], pd.DataFrame] = {}
_MAX_CSV_CACHE = 32


def file_sig(path: Path) -> tuple[str, int, int]:
    """Return ``(resolved_path, mtime_ns, size)`` or ``(str(path), -1, -1)`` if missing."""
    try:
        resolved = str(path.resolve())
        st = path.stat()
        return (resolved, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (str(path), -1, -1)


def read_csv_cached(path: str | Path) -> pd.DataFrame:
    """Read a CSV via ``read_csv_safe``, cached by ``(path, mtime_ns, size)``.

    ALWAYS returns ``df.copy()`` so caller mutations never corrupt the cached copy.
    """
    p = Path(path)
    sig = file_sig(p)
    if sig[1] < 0:
        return read_csv_safe(p)
    with _LOCK:
        cached = _CSV_CACHE.get(sig)
    if cached is not None:
        return cached.copy()
    df = read_csv_safe(p)
    with _LOCK:
        if len(_CSV_CACHE) >= _MAX_CSV_CACHE:
            _CSV_CACHE.clear()
        _CSV_CACHE[sig] = df
    return df.copy()


def clear_perf_caches() -> None:
    """Clear all in-memory performance caches (used by tests)."""
    with _LOCK:
        _CSV_CACHE.clear()
