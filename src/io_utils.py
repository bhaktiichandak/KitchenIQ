"""Safe I/O and logging utilities for KitchenIQ.

The safe CSV reader disables pandas' default NA parsing so literal string values
such as ``"None"`` (used extensively in ``restaurant_sales.csv`` and
``forecast_features.csv``) are preserved verbatim instead of silently becoming ``NaN``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pandas as pd


def get_logger(name: str = "kitcheniq", level: int = logging.INFO) -> logging.Logger:
    """Return a configured stream logger without adding duplicate handlers."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
        )
        logger.addHandler(handler)
    logger.setLevel(level)
    return logger


def read_csv_safe(
    path: str | Path,
    *,
    parse_dates: list[str] | bool | None = None,
    usecols: list[str] | None = None,
    dtype: dict[str, Any] | None = None,
    **kwargs: Any,
) -> pd.DataFrame:
    """Read a CSV file preserving literal ``'None'`` strings as text.

    Uses ``keep_default_na=False`` and ``na_values=['']`` so only genuinely empty
    fields become ``NaN``.
    """
    csv_path = Path(path)
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    # Enforce safe NA handling unless explicitly overridden.
    read_kwargs: dict[str, Any] = {
        "keep_default_na": False,
        "na_values": [""],
    }
    if parse_dates is not None:
        read_kwargs["parse_dates"] = parse_dates
    if usecols is not None:
        read_kwargs["usecols"] = usecols
    if dtype is not None:
        read_kwargs["dtype"] = dtype
    read_kwargs.update(kwargs)

    return pd.read_csv(csv_path, **read_kwargs)


def write_json(data: dict[str, Any], path: str | Path) -> Path:
    """Write a dictionary as UTF-8 formatted JSON, creating parent directories."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out_path
