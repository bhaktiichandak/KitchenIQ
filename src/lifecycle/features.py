"""Shared metrics, causal feature recomputation, and conformal P10-P90 calibration."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd

from src.io_utils import read_csv_safe
from src.lifecycle import config as lc


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_base_features() -> tuple[pd.DataFrame, list[str], list[str], dict[str, list[str]]]:
    """Load real 2024-2025 forecast_features.csv and metadata read-only."""
    meta = json.loads(lc.FEATURE_METADATA_JSON.read_text(encoding="utf-8"))
    df = read_csv_safe(lc.FORECAST_FEATURES_CSV)
    df["date"] = df["date"].astype(str).str[:10]
    df["demand_quantity"] = df["demand_quantity"].astype(float)
    cat_cols = list(meta["categorical_features"])
    num_cols = list(meta["numeric_features"])
    cat_levels = {k: list(v) for k, v in meta["category_levels"].items()}
    for c in num_cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    for c in cat_cols:
        levels = cat_levels.get(c, ["Unknown"])
        vals = df[c].astype(str)
        vals = vals.where(vals.isin(levels), "Unknown")
        df[c] = pd.Categorical(vals, categories=levels)
    df = df.sort_values(["outlet_id", "menu_item_id", "date"]).reset_index(drop=True)
    return df, cat_cols, num_cols, cat_levels


def recompute_lag_and_rolling_causal(df: pd.DataFrame) -> pd.DataFrame:
    """Recompute lag & rolling features strictly from past rows (shift(1) per outlet+item)."""
    out = df.sort_values(["outlet_id", "menu_item_id", "date"]).copy()
    grp = out.groupby(["outlet_id", "menu_item_id"], observed=False)["demand_quantity"]
    shifted = grp.shift(1)

    for k in (1, 2, 3, 7, 14, 21, 28):
        out[f"lag_{k}"] = grp.shift(k)

    # Compute rolling strictly on shift(1) series (never touches current row or future!)
    g_shift = out.assign(_sh=shifted).groupby(["outlet_id", "menu_item_id"], observed=False)["_sh"]
    for w in (7, 14, 28):
        out[f"rolling_mean_{w}"] = g_shift.transform(lambda s, _w=w: s.rolling(_w, min_periods=1).mean())
        out[f"rolling_std_{w}"] = g_shift.transform(lambda s, _w=w: s.rolling(_w, min_periods=2).std()).fillna(0.0)
        out[f"history_count_{w}"] = g_shift.transform(lambda s, _w=w: s.rolling(_w, min_periods=1).count())
    out["rolling_min_7"] = g_shift.transform(lambda s: s.rolling(7, min_periods=1).min())
    out["rolling_max_7"] = g_shift.transform(lambda s: s.rolling(7, min_periods=1).max())
    out["rolling_min_28"] = g_shift.transform(lambda s: s.rolling(28, min_periods=1).min())
    out["rolling_max_28"] = g_shift.transform(lambda s: s.rolling(28, min_periods=1).max())

    out["demand_trend_7_28"] = out["rolling_mean_7"] - out["rolling_mean_28"]
    out["demand_ratio_7_28"] = np.where(out["rolling_mean_28"] > 1e-6, out["rolling_mean_7"] / out["rolling_mean_28"], 1.0)
    out["demand_cv_28"] = np.where(out["rolling_mean_28"] > 1e-6, out["rolling_std_28"] / out["rolling_mean_28"], 0.0)
    out["recent_demand_change"] = out["lag_1"] - out["lag_7"]

    for col in out.columns:
        if col.startswith(("lag_", "rolling_", "demand_trend", "demand_ratio", "demand_cv", "recent_demand")):
            out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0.0)
    return out


def compute_metrics(
    y_true: np.ndarray,
    p50: np.ndarray,
    p10: np.ndarray | None = None,
    p90: np.ndarray | None = None,
) -> dict[str, float]:
    yt = np.asarray(y_true, dtype=np.float64)
    yp = np.asarray(p50, dtype=np.float64)
    denom = float(np.sum(np.abs(yt)))
    wape = (100.0 * float(np.sum(np.abs(yt - yp))) / denom) if denom > 1e-9 else 0.0
    mae = float(np.mean(np.abs(yt - yp))) if yt.size else 0.0
    bias = float(np.mean(yp - yt)) if yt.size else 0.0
    out = {
        "n_rows": int(yt.size),
        "wape_pct": round(wape, 2),
        "mae": round(mae, 3),
        "bias_plates": round(bias, 3),
    }
    if p10 is not None and p90 is not None and yt.size:
        lo = np.asarray(p10, dtype=np.float64)
        hi = np.asarray(p90, dtype=np.float64)
        cov = 100.0 * float(np.mean((yt >= lo) & (yt <= hi)))
        width = float(np.mean(hi - lo))
        out["coverage_pct"] = round(cov, 2)
        out["mean_width"] = round(width, 2)
    return out


def fit_quantile_bundle(
    train_df: pd.DataFrame,
    feature_cols: list[str],
    cat_cols: list[str],
    *,
    sample_weight: np.ndarray | None = None,
    n_estimators: int | None = None,
) -> dict[str, lgb.LGBMRegressor]:
    X = train_df[feature_cols]
    y = train_df["demand_quantity"].to_numpy(dtype=np.float64)
    cats = [c for c in cat_cols if c in feature_cols]
    params = dict(lc.LGBM_COMMON_PARAMS)
    if n_estimators is not None:
        params["n_estimators"] = int(n_estimators)

    models: dict[str, lgb.LGBMRegressor] = {}
    for label, alpha in (("p10", 0.10), ("p50", 0.50), ("p90", 0.90)):
        m = lgb.LGBMRegressor(objective="quantile", alpha=alpha, **params)
        m.fit(X, y, sample_weight=sample_weight, categorical_feature=cats)
        models[label] = m
    return models


def predict_raw_quantiles(models: dict[str, Any], df: pd.DataFrame, feature_cols: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    X = df[feature_cols]
    p10 = models["p10"].predict(X)
    p50 = models["p50"].predict(X)
    p90 = models["p90"].predict(X)
    stacked = np.sort(np.vstack([p10, p50, p90]), axis=0)
    return np.maximum(0.0, stacked[0]), np.maximum(0.0, stacked[1]), np.maximum(0.0, stacked[2])


def fit_conformal_padding(y_val: np.ndarray, p10: np.ndarray, p90: np.ndarray, target_coverage: float = lc.TARGET_COVERAGE) -> float:
    """Exact conformal widening padding matching models/optimized/calibration.json."""
    yt = np.asarray(y_val, dtype=np.float64)
    lo = np.asarray(p10, dtype=np.float64)
    hi = np.asarray(p90, dtype=np.float64)
    scores = np.maximum(lo - yt, yt - hi)
    pad = max(0.0, float(np.quantile(scores, target_coverage)))
    return round(pad, 6)


def apply_conformal_padding(p10: np.ndarray, p50: np.ndarray, p90: np.ndarray, padding: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    stacked = np.sort(np.vstack([p10, p50, p90]), axis=0)
    lo = np.maximum(0.0, stacked[0] - float(padding))
    mid = np.maximum(0.0, stacked[1])
    hi = np.maximum(mid, stacked[2] + float(padding))
    return lo, mid, hi
