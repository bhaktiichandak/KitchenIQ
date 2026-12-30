"""Stage 8 Step 4: Offline Manager Q&A — Expected Plates & LightGBM Feature Contributions.

STRICT HONESTY & PHRASING RULES:
- **No customer/footfall data exists** in ``restaurant_sales.csv`` or the 2026 continuation;
  all outputs report **expected plates only**.
- Uses native LightGBM ``booster_.predict(X, pred_contrib=True)`` (exact TreeSHAP — zero extra
  dependencies) combined with deterministic comparisons vs ``lag_1``, ``lag_7``, and
  ``rolling_mean_28``.
- Always says **"higher/lower than usual because the model weighs these inputs"**.
- **NEVER claims the true real-world cause** — model contributions are NOT causal proof.
- Works 100% offline (``mock_offline``); every number comes directly from the model and data.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, Literal

import joblib
import numpy as np
import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR, FIXED_HOLIDAYS
from src.forecasting.features import build_feature_row_batch, load_model_feature_metadata
from src.forecasting.live_engine import (
    EXTENDED_UPLOADED_DIR,
    OPTIONAL_CALENDAR_CSV,
    _build_history_demand_dict,
    _load_optional_calendar,
    load_combined_sales_history,
)
from src.io_utils import read_csv_safe


FEATURE_LABELS: dict[str, str] = {
    "lag_1": "Yesterday's plates (lag_1)",
    "lag_7": "Same weekday last week (lag_7)",
    "lag_14": "Two weeks ago same weekday (lag_14)",
    "lag_28": "Four weeks ago same weekday (lag_28)",
    "rolling_mean_7": "7-day average plates",
    "rolling_mean_14": "14-day average plates",
    "rolling_mean_28": "28-day average plates",
    "rolling_std_7": "Recent 7-day volatility",
    "rolling_std_14": "Recent 14-day volatility",
    "rolling_std_28": "Recent 28-day volatility",
    "day_of_week": "Day of week",
    "is_weekend": "Weekend flag",
    "month": "Month of year",
    "week_of_year": "Week of year",
    "day_of_month": "Day of month",
    "day_of_year": "Day of year",
    "quarter": "Quarter",
    "is_month_start": "Start of month",
    "is_month_end": "End of month",
    "sin_dow": "Weekly seasonality (sin)",
    "cos_dow": "Weekly seasonality (cos)",
    "sin_doy": "Yearly seasonality (sin)",
    "cos_doy": "Yearly seasonality (cos)",
    "temperature_c": "Forecast temperature (°C)",
    "rainfall_mm": "Forecast rainfall (mm)",
    "humidity_pct": "Forecast humidity (%)",
    "weather_condition": "Weather condition",
    "festival_name": "Festival / holiday label",
    "is_public_holiday": "Public holiday flag",
    "menu_item_id": "Dish identity",
    "outlet_id": "Outlet identity",
    "regular_price": "Menu price",
    "discount_pct": "Discount (%)",
    "effective_price": "Effective price",
    "time_index": "Training time index",
}


def _pretty_feature(feat: str) -> str:
    if feat in FEATURE_LABELS:
        return FEATURE_LABELS[feat]
    return feat.replace("_", " ").capitalize()


_EXPLAIN_MODEL_CACHE: dict[tuple[Any, ...], tuple[Any, str]] = {}


def _get_cached_explain_p50_model() -> tuple[Any, str]:
    """Load active p50 booster (registry ``active.json`` first, fallback to ``models/optimized``).

    Cached by ``(active.json sig, model_file sig)`` so promote/rollback reloads immediately.
    """
    from src.lifecycle import config as lc
    from src.lifecycle.registry import get_active_pointer, load_model_version
    from src.perf_cache import file_sig

    ptr_sig = file_sig(lc.ACTIVE_POINTER_JSON)
    ptr = get_active_pointer(registry_dir=lc.REGISTRY_DIR)
    active_ver = ptr.get("active_version")
    if active_ver and (lc.REGISTRY_DIR / str(active_ver) / "manifest.json").exists():
        vdir = lc.REGISTRY_DIR / str(active_ver)
        m_sig = file_sig(vdir / "lightgbm_p50.txt")
        key = ("registry", str(active_ver), ptr_sig, m_sig)
        cached = _EXPLAIN_MODEL_CACHE.get(key)
        if cached is not None:
            return cached
        boosters, _pad, _mf = load_model_version(str(active_ver), registry_dir=lc.REGISTRY_DIR)
        entry = (boosters["p50"], str(active_ver))
        _EXPLAIN_MODEL_CACHE.clear()
        _EXPLAIN_MODEL_CACHE[key] = entry
        return entry

    pkl_path = config.OPTIMIZED_MODELS_DIR / "lightgbm_p50.pkl"
    key = ("optimized_pkl", "", ptr_sig, file_sig(pkl_path))
    cached = _EXPLAIN_MODEL_CACHE.get(key)
    if cached is not None:
        return cached
    model = joblib.load(pkl_path)
    booster = model.booster_ if hasattr(model, "booster_") else model
    entry = (booster, "optimized_pkl")
    _EXPLAIN_MODEL_CACHE.clear()
    _EXPLAIN_MODEL_CACHE[key] = entry
    return entry


def _load_today_context(
    *,
    outlet_id: str,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
) -> dict[str, Any]:
    from src.perf_cache import read_csv_cached

    src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
    fc_path = src_dir / "live_forecast_today.csv"
    meta_path = src_dir / "live_forecast_metadata.json"
    if not fc_path.exists() or not meta_path.exists():
        raise FileNotFoundError(f"Live forecast files missing for mode='{mode}' in {src_dir}")

    fc_df = read_csv_cached(fc_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    today_d = today if today is not None else date.fromisoformat(str(meta["today"]))
    today_str = today_d.isoformat()
    today_ts = pd.Timestamp(today_d)

    # Filter saved forecast rows for (today, outlet_id)
    fc_today = fc_df.loc[
        (fc_df["date"].astype(str) == today_str) & (fc_df["outlet_id"].astype(str) == outlet_id)
    ].copy()
    if fc_today.empty:
        raise ValueError(f"No forecast rows found for outlet={outlet_id}, date={today_str}")

    combined, pairs_df, source_info = load_combined_sales_history(mode=mode)
    pairs_o = pairs_df.loc[pairs_df["outlet_id"] == outlet_id].sort_values("menu_item_id").reset_index(drop=True)
    hist_dem = _build_history_demand_dict(combined, cutoff_exclusive=today_ts)

    # Use the exact weather saved in live_forecast_today.csv for today
    w_row = fc_today.iloc[0]
    weather_day = {
        "weather_condition": str(w_row["weather_condition"]),
        "temperature_c": float(w_row["temperature_c"]),
        "rainfall_mm": float(w_row["rainfall_mm"]),
        "humidity_pct": 55.0,
    }
    cal_ov = _load_optional_calendar(OPTIONAL_CALENDAR_CSV).get(today_str)
    fest_def = FIXED_HOLIDAYS.get((today_d.month, today_d.day), "None")
    feature_meta = load_model_feature_metadata()

    X_today = build_feature_row_batch(
        target_date=today_ts,
        pairs_df=pairs_o,
        history_demand=hist_dem,
        weather_day=weather_day,
        calendar_override=cal_ov,
        feature_meta=feature_meta,
        festival_default=fest_def,
        is_holiday_default=(fest_def != "None"),
    )

    model_p50, model_ver = _get_cached_explain_p50_model()
    booster = model_p50.booster_ if hasattr(model_p50, "booster_") else model_p50
    contribs = np.asarray(booster.predict(X_today, pred_contrib=True), dtype=np.float64)
    raw_preds = np.asarray(booster.predict(X_today), dtype=np.float64)
    feat_names = list(X_today.columns)

    # Exact TreeSHAP additivity check: sum(feature contribs + bias) == raw model prediction
    max_add_err = float(np.max(np.abs(contribs.sum(axis=1) - raw_preds)))

    return {
        "today": today_str,
        "outlet_id": outlet_id,
        "mode": mode,
        "model_version": model_ver,
        "weather_day": weather_day,
        "weather_source": str(meta.get("weather", {}).get("weather_source", "unknown")),
        "data_source": str(source_info["data_source"]),
        "pairs_o": pairs_o,
        "fc_today": fc_today.sort_values("menu_item_id").reset_index(drop=True),
        "X_today": X_today,
        "feat_names": feat_names,
        "contribs": contribs,  # shape (n_dishes, n_features + 1); last col is base bias
        "raw_preds": raw_preds,
        "max_additivity_error": max_add_err,
    }


def explain_today_forecast(
    *,
    outlet_id: str = "OUT01",
    menu_item_id: str | None = None,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
    top_k: int = 6,
) -> dict[str, Any]:
    """Return deterministic comparisons vs lags + exact LightGBM TreeSHAP feature contributions."""
    ctx = _load_today_context(outlet_id=outlet_id, mode=mode, today=today)
    fc = ctx["fc_today"]
    X = ctx["X_today"]
    feat_names = ctx["feat_names"]
    contribs = ctx["contribs"]

    if menu_item_id:
        mask = fc["menu_item_id"].astype(str) == menu_item_id
        if not mask.any():
            raise ValueError(f"Unknown menu_item_id '{menu_item_id}' for outlet '{outlet_id}'")
        idxs = np.where(mask.to_numpy())[0]
        scope_label = f"{fc.iloc[idxs[0]]['menu_item_name']} ({menu_item_id})"
    else:
        idxs = np.arange(len(fc))
        scope_label = f"Outlet total ({outlet_id}, {len(idxs)} dishes)"

    p10_tot = float(fc.iloc[idxs]["p10"].astype(float).sum())
    p50_tot = float(fc.iloc[idxs]["p50"].astype(float).sum())
    p90_tot = float(fc.iloc[idxs]["p90"].astype(float).sum())
    raw_pred_tot = float(ctx["raw_preds"][idxs].sum())
    base_val_tot = float(contribs[idxs, -1].sum())

    def _safe_sum(col: str) -> float | None:
        if col not in X.columns:
            return None
        s = pd.to_numeric(X.iloc[idxs][col], errors="coerce")
        if s.isna().all():
            return None
        return float(s.fillna(0.0).sum())

    lag1 = _safe_sum("lag_1")
    lag7 = _safe_sum("lag_7")
    rm28 = _safe_sum("rolling_mean_28")

    def _cmp(ref: float | None, label: str) -> dict[str, Any]:
        if ref is None or ref <= 0:
            return {"label": label, "ref_plates": None, "delta_plates": None, "delta_pct": None}
        d = p50_tot - ref
        return {
            "label": label,
            "ref_plates": round(ref, 1),
            "delta_plates": round(d, 1),
            "delta_pct": round(100.0 * d / ref, 1),
        }

    cmp_lag1 = _cmp(lag1, "Yesterday (lag_1)")
    cmp_lag7 = _cmp(lag7, "Same weekday last week (lag_7)")
    cmp_rm28 = _cmp(rm28, "28-day average (rolling_mean_28)")

    # Sum exact TreeSHAP feature contributions across selected rows
    feat_sum = contribs[idxs, :-1].sum(axis=0)
    ranked_pos_neg = sorted(
        [(feat_names[j], float(feat_sum[j])) for j in range(len(feat_names))],
        key=lambda t: abs(t[1]),
        reverse=True,
    )
    top_features = []
    for fn, val in ranked_pos_neg[:top_k]:
        raw_v: Any = None
        if len(idxs) == 1:
            rv = X.iloc[idxs[0]][fn]
            raw_v = float(rv) if isinstance(rv, (int, float, np.number)) else str(rv)
        elif fn in ("weather_condition", "festival_name"):
            raw_v = str(X.iloc[idxs[0]][fn])
        elif fn in ("temperature_c", "rainfall_mm", "is_weekend", "is_public_holiday", "day_of_week"):
            raw_v = float(X.iloc[idxs[0]][fn])
        top_features.append({
            "feature": fn,
            "label": _pretty_feature(fn),
            "raw_value": raw_v,
            "contribution_plates": round(val, 2),
            "direction": "up" if val >= 0 else "down",
        })

    # Direction vs 28-day average (fallback lag_7) using MANDATORY phrasing
    ref_pct = cmp_rm28["delta_pct"] if cmp_rm28["delta_pct"] is not None else cmp_lag7["delta_pct"]
    if ref_pct is not None and ref_pct >= 3.0:
        direction_word = "higher"
    elif ref_pct is not None and ref_pct <= -3.0:
        direction_word = "lower"
    else:
        direction_word = "close to"

    if direction_word == "close to":
        headline = f"{scope_label} on {ctx['today']} is close to usual because the model weighs these inputs:"
    else:
        headline = f"{scope_label} on {ctx['today']} is {direction_word} than usual because the model weighs these inputs:"

    return {
        "outlet_id": outlet_id,
        "menu_item_id": menu_item_id,
        "scope_label": scope_label,
        "today": ctx["today"],
        "mode": mode,
        "data_source": ctx["data_source"],
        "weather_day": ctx["weather_day"],
        "weather_source": ctx["weather_source"],
        "metric": "expected_plates_only",
        "no_customer_data_note": (
            "No customer/footfall count data exists in the dataset. All figures below are expected plates only."
        ),
        "expected_plates": {
            "p10": round(p10_tot, 1),
            "p50": round(p50_tot, 1),
            "p90": round(p90_tot, 1),
            "raw_model_p50_sum": round(raw_pred_tot, 2),
            "model_baseline_sum": round(base_val_tot, 2),
        },
        "comparisons": {
            "yesterday_lag1": cmp_lag1,
            "last_week_lag7": cmp_lag7,
            "avg_28d": cmp_rm28,
        },
        "direction_vs_usual": direction_word,
        "headline": headline,
        "top_model_contributions": top_features,
        "max_additivity_error": ctx["max_additivity_error"],
        "causal_disclaimer": (
            "These are LightGBM feature contributions (TreeSHAP via pred_contrib=True) showing what inputs "
            "the model weighs — they are NOT proven real-world causes."
        ),
    }


def answer_manager_qa(
    question: str,
    *,
    outlet_id: str = "OUT01",
    mode: Literal["synthetic", "uploaded"] = "synthetic",
) -> dict[str, Any]:
    """Offline rule-based Manager Q&A backed strictly by forecast numbers & LightGBM contributions."""
    q = (question or "").strip()
    if not q:
        raise ValueError("question cannot be empty.")
    ql = q.lower()

    # Detect dish name or menu_item_id inside the question
    fc_path = (EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR) / "live_forecast_today.csv"
    matched_mid: str | None = None
    if fc_path.exists():
        fc_df = read_csv_safe(fc_path)
        items = fc_df[["menu_item_id", "menu_item_name"]].drop_duplicates()
        m_id = re.search(r"\b(M\d{2})\b", q.upper())
        if m_id and m_id.group(1) in set(items["menu_item_id"].astype(str)):
            matched_mid = m_id.group(1)
        else:
            for r in items.itertuples(index=False):
                nm = str(r.menu_item_name).lower()
                if nm in ql:
                    matched_mid = str(r.menu_item_id)
                    break

    asked_customers = any(w in ql for w in ("customer", "customers", "footfall", "visitors", "guests", "covers"))
    exp = explain_today_forecast(outlet_id=outlet_id, menu_item_id=matched_mid, mode=mode, top_k=6)

    lines: list[str] = []
    if asked_customers:
        lines.append(
            "KitchenIQ does NOT have customer/footfall count data, so I cannot estimate customer counts. "
            "Showing expected plates instead:"
        )
    ep = exp["expected_plates"]
    lines.append(
        f"Expected plates for {exp['scope_label']} on {exp['today']}: "
        f"{ep['p50']:.1f} plates (Low P10: {ep['p10']:.1f} | High P90: {ep['p90']:.1f})."
    )

    c1 = exp["comparisons"]["yesterday_lag1"]
    c7 = exp["comparisons"]["last_week_lag7"]
    c28 = exp["comparisons"]["avg_28d"]
    cmp_bits = []
    for c in (c1, c7, c28):
        if c["ref_plates"] is not None:
            sign = "+" if c["delta_plates"] >= 0 else ""
            cmp_bits.append(f"{c['label']}: {c['ref_plates']:.1f} ({sign}{c['delta_plates']:.1f}, {sign}{c['delta_pct']:.1f}%)")
    if cmp_bits:
        lines.append("Comparisons — " + " | ".join(cmp_bits))

    lines.append("")
    lines.append(exp["headline"])
    for f in exp["top_model_contributions"]:
        sign = "+" if f["contribution_plates"] >= 0 else ""
        rv_part = f" [value={f['raw_value']}]" if f["raw_value"] is not None else ""
        lines.append(f"• {f['label']}{rv_part}: {sign}{f['contribution_plates']:.2f} plates")

    lines.append("")
    lines.append(f"Note: {exp['causal_disclaimer']}")
    lines.append(f"Data note: {exp['no_customer_data_note']}")

    return {
        "question": q,
        "mode": "mock_offline_manager_qa",
        "asked_customers": asked_customers,
        "answer": "\n".join(lines),
        "explanation": exp,
        "citations": [
            f"{mode}:live_forecast_today.csv ({exp['today']}, {outlet_id})",
            "models/optimized/lightgbm_p50.pkl (booster_.predict pred_contrib=True)",
        ],
    }
