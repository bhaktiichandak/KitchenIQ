r"""Measures the causal shock detector's false positive rate (alarms per 100 days).

Evaluates the exact ``_detect_disruption_causal`` detector (unchanged thresholds) on two
equal-length (120-day) UNSHOCKED periods from real 2024-2025 forecast_features.csv:
  1. Normal pre-shock period:  2024-10-04 to 2025-01-31 (120 days)
  2. No-shock control period:  2025-02-01 to 2025-05-31 (120 days; same dates as shock)

All predictions are strictly causal (monthly retraining using ONLY rows < month_start).

Usage:
    .\venv\Scripts\python.exe -m src.lifecycle.detector_fpr
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from src.lifecycle import config as lc
from src.lifecycle.experiments import _detect_disruption_causal
from src.lifecycle.features import (
    apply_conformal_padding,
    fit_conformal_padding,
    fit_quantile_bundle,
    load_base_features,
    predict_raw_quantiles,
)


def _predict_unshocked_window(
    df: pd.DataFrame,
    cat_cols: list[str],
    num_cols: list[str],
    *,
    start_date: str,
    end_date: str,
) -> pd.DataFrame:
    feature_cols = cat_cols + num_cols
    start_d = date.fromisoformat(start_date)
    end_d = date.fromisoformat(end_date)
    months = sorted({
        (start_d + timedelta(days=i)).strftime("%Y-%m")
        for i in range((end_d - start_d).days + 1)
    })
    parts = []
    for ym in months:
        m_start = f"{ym}-01"
        train_cut = (date.fromisoformat(m_start) - timedelta(days=1)).isoformat()
        tr = df.loc[df["date"] <= train_cut]
        te = df.loc[df["date"].str.startswith(ym) & (df["date"] >= start_date) & (df["date"] <= end_date)]
        if te.empty:
            continue
        cal_start = (date.fromisoformat(train_cut) - timedelta(days=27)).isoformat()
        tr_fit = tr.loc[tr["date"] < cal_start]
        tr_cal = tr.loc[tr["date"] >= cal_start]
        mods = fit_quantile_bundle(tr_fit, feature_cols, cat_cols, n_estimators=65)
        cp10, cp50, cp90 = predict_raw_quantiles(mods, tr_cal, feature_cols)
        pad = fit_conformal_padding(tr_cal["demand_quantity"].to_numpy(), cp10, cp90)
        tp10, tp50, tp90 = predict_raw_quantiles(mods, te, feature_cols)
        tp10, tp50, tp90 = apply_conformal_padding(tp10, tp50, tp90, pad)
        parts.append(pd.DataFrame({
            "date": te["date"].to_numpy(),
            "y": te["demand_quantity"].to_numpy(),
            "p50": tp50,
        }))
    return pd.concat(parts, ignore_index=True)


def _summarize_alarms(flag_map: dict[str, float], start_date: str, end_date: str) -> dict[str, Any]:
    ordered_dates = sorted(d for d in flag_map if start_date <= d <= end_date)
    total_days = len(ordered_dates)
    flags = [1 if flag_map[d] > 0 else 0 for d in ordered_dates]
    alarm_days = int(sum(flags))
    # Distinct alarm episodes: 0 -> 1 transitions
    episodes = sum(1 for i, f in enumerate(flags) if f == 1 and (i == 0 or flags[i - 1] == 0))
    alarm_dates = [d for d, f in zip(ordered_dates, flags) if f == 1]
    return {
        "start_date": start_date,
        "end_date": end_date,
        "total_days": total_days,
        "alarm_days": alarm_days,
        "alarm_episodes": episodes,
        "alarm_days_per_100_days": round(100.0 * alarm_days / max(1, total_days), 2),
        "alarm_episodes_per_100_days": round(100.0 * episodes / max(1, total_days), 2),
        "false_positive_rate_pct": round(100.0 * alarm_days / max(1, total_days), 2),
        "first_alarm_date": alarm_dates[0] if alarm_dates else None,
        "sample_alarm_dates": alarm_dates[:10],
    }


def measure_detector_fpr() -> dict[str, Any]:
    base_df, cat_cols, num_cols, _ = load_base_features()
    # Both windows are strictly 120 calendar days (matching shock 2025-02-01..2025-05-31)
    pre_start, pre_end = "2024-10-04", "2025-01-31"
    ctrl_start, ctrl_end = "2025-02-01", "2025-05-31"

    pre_preds = _predict_unshocked_window(base_df, cat_cols, num_cols, start_date=pre_start, end_date=pre_end)
    pre_flags, _ = _detect_disruption_causal(
        pre_preds["date"].to_numpy(), pre_preds["y"].to_numpy(), pre_preds["p50"].to_numpy()
    )
    pre_summary = _summarize_alarms(pre_flags, pre_start, pre_end)

    ctrl_preds = _predict_unshocked_window(base_df, cat_cols, num_cols, start_date=ctrl_start, end_date=ctrl_end)
    ctrl_flags, _ = _detect_disruption_causal(
        ctrl_preds["date"].to_numpy(), ctrl_preds["y"].to_numpy(), ctrl_preds["p50"].to_numpy()
    )
    ctrl_summary = _summarize_alarms(ctrl_flags, ctrl_start, ctrl_end)

    out = {
        "detector_thresholds": {
            "window_days": lc.DETECTOR_WINDOW_DAYS,
            "bias_drop_pct": lc.DETECTOR_BIAS_DROP_PCT,
            "wape_trigger_pct": lc.DETECTOR_WAPE_TRIGGER_PCT,
            "confirm_days": lc.DETECTOR_CONFIRM_DAYS,
        },
        "normal_pre_shock": pre_summary,
        "no_shock_control": ctrl_summary,
        "note": "Real unshocked 2024-2025 forecast_features.csv; strictly causal monthly retraining before each month.",
    }
    lc.LIFECYCLE_REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (lc.LIFECYCLE_REPORTS_DIR / "detector_fpr.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    print(json.dumps(measure_detector_fpr(), indent=2))
