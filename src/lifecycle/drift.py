"""Drift monitor comparing rolling WAPE, bias, coverage & lag_7 baseline for automatic fallback.

RULES (all thresholds in src/lifecycle/config.py):
- Alert fires when rolling WAPE > ALERT_WAPE_PCT (30%), |bias| > ALERT_ABS_BIAS_PLATES (5.0),
  OR P10-P90 coverage < ALERT_MIN_COVERAGE_PCT (70%).
- **Baseline fallback:** switches ``recommended_model`` to ``fallback_lag_7`` when the model's
  rolling WAPE is worse than ``lag_7``'s rolling WAPE over the EXACT same days for
  ``FALLBACK_CONSECUTIVE_DAYS`` (5) consecutive days.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from src.lifecycle import config as lc


def evaluate_drift(
    eval_df: pd.DataFrame,
    *,
    window_days: int = lc.DRIFT_ROLLING_WINDOW_DAYS,
    alert_wape_pct: float = lc.ALERT_WAPE_PCT,
    alert_abs_bias: float = lc.ALERT_ABS_BIAS_PLATES,
    alert_min_coverage_pct: float = lc.ALERT_MIN_COVERAGE_PCT,
    fallback_consecutive_days: int = lc.FALLBACK_CONSECUTIVE_DAYS,
) -> dict[str, Any]:
    """Compute daily rolling WAPE, bias, coverage vs lag_7 baseline & fallback flag.

    ``eval_df`` must contain columns: date, y_true, p50, p10, p90, lag_7.
    """
    df = eval_df.copy()
    df["date"] = df["date"].astype(str).str[:10]
    for col in ("y_true", "p50", "p10", "p90", "lag_7"):
        df[col] = df[col].astype(float)

    df["abs_err"] = np.abs(df["y_true"] - df["p50"])
    df["err"] = df["p50"] - df["y_true"]
    df["lag7_abs_err"] = np.abs(df["y_true"] - df["lag_7"])
    df["covered"] = ((df["y_true"] >= df["p10"]) & (df["y_true"] <= df["p90"])).astype(float)
    df["abs_y"] = np.abs(df["y_true"])

    daily = df.groupby("date", as_index=False)[["abs_err", "err", "lag7_abs_err", "covered", "abs_y"]].agg(
        abs_err=("abs_err", "sum"),
        err_sum=("err", "sum"),
        err_n=("err", "count"),
        lag7_abs_err=("lag7_abs_err", "sum"),
        cov_sum=("covered", "sum"),
        abs_y=("abs_y", "sum"),
    ).sort_values("date").reset_index(drop=True)

    r_abs = daily["abs_err"].rolling(window_days, min_periods=1).sum()
    r_l7 = daily["lag7_abs_err"].rolling(window_days, min_periods=1).sum()
    r_y = daily["abs_y"].rolling(window_days, min_periods=1).sum()
    r_err = daily["err_sum"].rolling(window_days, min_periods=1).sum()
    r_n = daily["err_n"].rolling(window_days, min_periods=1).sum()
    r_cov = daily["cov_sum"].rolling(window_days, min_periods=1).sum()

    daily["rolling_wape_pct"] = np.where(r_y > 1e-9, 100.0 * r_abs / r_y, 0.0)
    daily["rolling_lag7_wape_pct"] = np.where(r_y > 1e-9, 100.0 * r_l7 / r_y, 0.0)
    daily["rolling_bias"] = np.where(r_n > 0, r_err / r_n, 0.0)
    daily["rolling_coverage_pct"] = np.where(r_n > 0, 100.0 * r_cov / r_n, 0.0)
    daily["worse_than_lag7"] = daily["rolling_wape_pct"] > daily["rolling_lag7_wape_pct"]

    # Track consecutive days where model rolling WAPE > lag_7 rolling WAPE
    consec = 0
    max_consec = 0
    consec_list = []
    for flag in daily["worse_than_lag7"].tolist():
        consec = consec + 1 if flag else 0
        if consec > max_consec:
            max_consec = consec
        consec_list.append(consec)
    daily["consecutive_worse_days"] = consec_list

    latest = daily.iloc[-1]
    latest_wape = round(float(latest["rolling_wape_pct"]), 2)
    latest_l7 = round(float(latest["rolling_lag7_wape_pct"]), 2)
    latest_bias = round(float(latest["rolling_bias"]), 3)
    latest_cov = round(float(latest["rolling_coverage_pct"]), 2)
    latest_consec = int(latest["consecutive_worse_days"])

    alert_reasons = []
    if latest_wape > alert_wape_pct:
        alert_reasons.append(f"Rolling {window_days}d WAPE {latest_wape:.2f}% > {alert_wape_pct:.1f}%")
    if abs(latest_bias) > alert_abs_bias:
        alert_reasons.append(f"Rolling {window_days}d |bias| {abs(latest_bias):.2f} > {alert_abs_bias:.1f} plates")
    if latest_cov < alert_min_coverage_pct:
        alert_reasons.append(f"Rolling {window_days}d coverage {latest_cov:.2f}% < {alert_min_coverage_pct:.1f}%")

    use_fallback = latest_consec >= fallback_consecutive_days
    if use_fallback:
        alert_reasons.append(
            f"Model rolling WAPE ({latest_wape:.2f}%) exceeded lag_7 baseline ({latest_l7:.2f}%) "
            f"for {latest_consec} consecutive days (>= {fallback_consecutive_days}d)."
        )

    series = [
        {
            "date": str(r.date),
            "rolling_wape_pct": round(float(r.rolling_wape_pct), 2),
            "rolling_lag7_wape_pct": round(float(r.rolling_lag7_wape_pct), 2),
            "rolling_bias": round(float(r.rolling_bias), 3),
            "rolling_coverage_pct": round(float(r.rolling_coverage_pct), 2),
            "worse_than_lag7": bool(r.worse_than_lag7),
            "consecutive_worse_days": int(r.consecutive_worse_days),
        }
        for r in daily.tail(45).itertuples(index=False)
    ]

    return {
        "as_of_date": str(latest["date"]),
        "window_days": window_days,
        "thresholds": {
            "alert_wape_pct": alert_wape_pct,
            "alert_abs_bias_plates": alert_abs_bias,
            "alert_min_coverage_pct": alert_min_coverage_pct,
            "fallback_consecutive_days": fallback_consecutive_days,
        },
        "latest": {
            "rolling_wape_pct": latest_wape,
            "rolling_lag7_wape_pct": latest_l7,
            "rolling_bias_plates": latest_bias,
            "rolling_coverage_pct": latest_cov,
            "consecutive_days_worse_than_lag7": latest_consec,
            "max_consecutive_worse_days": max_consec,
        },
        "alert_active": len(alert_reasons) > 0,
        "alert_reasons": alert_reasons,
        "fallback_to_baseline": use_fallback,
        "recommended_model": "fallback_lag_7" if use_fallback else "active_lightgbm",
        "series": series,
    }
