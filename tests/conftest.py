"""Shared pytest fixtures for deterministic clock / date-anchored tests (Phase 6.2 Fix 4)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR


def _committed_forecast_start_date() -> date:
    meta_path = EXTENDED_SYNTH_DIR / "live_forecast_metadata.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        raw = str(meta.get("today") or "").strip()[:10]
        if raw:
            return date.fromisoformat(raw)
    return date(2026, 12, 21)


@pytest.fixture
def frozen_today(monkeypatch: pytest.MonkeyPatch) -> date:
    """Freeze app-level ``today_local_str`` to the loaded forecast start date (keeps real DB clocks intact)."""
    fixed = _committed_forecast_start_date()
    monkeypatch.setattr("src.orders.sales_progress.today_local_str", lambda now_utc=None, tz_name=None: fixed.isoformat())
    return fixed
