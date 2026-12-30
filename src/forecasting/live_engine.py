"""Recursive live forecast engine (today + next 7 days) & 2026 backtest vs lag_7 baseline.

STRICT SEPARATION:
- ``mode="synthetic"`` reads ``raw 2024-2025`` + ``data/extended/synthetic/restaurant_sales_2026_synthetic.csv``
  and writes ONLY to ``data/extended/synthetic/``.
- ``mode="uploaded"`` reads ``raw 2024-2025`` + ``data/extended/uploaded/uploaded_sales.csv`` (ADDED to history,
  never used alone!) and writes ONLY to ``data/extended/uploaded/``.
- ``today`` always comes from the system clock (``date.today()``) unless explicitly injected in tests.
- If ``max_sales_date < yesterday``, NEVER silently fills missing days: reports
  ``"data stale, upload sales till <yesterday>"``.
- NEVER reads future sales (``date >= today``) when forecasting.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

import joblib
import numpy as np
import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR, EXTENDED_SYNTH_SALES_CSV, FIXED_HOLIDAYS
from src.forecasting.features import build_feature_row_batch, load_model_feature_metadata
from src.forecasting.weather import fetch_nagpur_weather_forecast
from src.io_utils import get_logger, read_csv_safe, write_json

logger = get_logger("kitcheniq.live_engine")

EXTENDED_UPLOADED_DIR: Path = config.PROJECT_ROOT / "data" / "extended" / "uploaded"
UPLOADED_SALES_CSV: Path = EXTENDED_UPLOADED_DIR / "uploaded_sales.csv"
UPLOADED_STOCK_CSV: Path = EXTENDED_UPLOADED_DIR / "uploaded_stock.csv"
OPTIONAL_CALENDAR_CSV: Path = config.PROJECT_ROOT / "data" / "extended" / "optional_calendar_events.csv"


def _load_models_and_calibration(
    *,
    registry_dir: Path | None = None,
    use_registry: bool = True,
) -> tuple[dict[str, Any], float, dict[str, Any]]:
    """Load the ACTIVE registry version first; fall back to frozen models/optimized/ if absent."""
    if use_registry:
        from src.lifecycle import config as lc
        from src.lifecycle.registry import get_active_pointer, load_model_version

        rdir = Path(registry_dir) if registry_dir is not None else lc.REGISTRY_DIR
        ptr = get_active_pointer(registry_dir=rdir)
        active_ver = ptr.get("active_version")
        if active_ver and (rdir / str(active_ver) / "manifest.json").exists():
            boosters, pad, manifest = load_model_version(str(active_ver), registry_dir=rdir)
            return boosters, float(pad), {
                "model_version": str(active_ver),
                "model_algorithm": str(manifest.get("algorithm") or "lightgbm"),
                "model_source": f"registry:{active_ver}",
            }

    models = {
        "point": joblib.load(config.OPTIMIZED_MODELS_DIR / "lightgbm_point.pkl"),
        "p10": joblib.load(config.OPTIMIZED_MODELS_DIR / "lightgbm_p10.pkl"),
        "p50": joblib.load(config.OPTIMIZED_MODELS_DIR / "lightgbm_p50.pkl"),
        "p90": joblib.load(config.OPTIMIZED_MODELS_DIR / "lightgbm_p90.pkl"),
    }
    cal = json.loads((config.OPTIMIZED_MODELS_DIR / "calibration.json").read_text(encoding="utf-8"))
    return models, float(cal["padding_units"]), {
        "model_version": "optimized_fallback",
        "model_algorithm": "lightgbm",
        "model_source": "models/optimized/",
    }


def _load_optional_calendar(path: Path = OPTIONAL_CALENDAR_CSV) -> dict[str, dict[tuple[str, str], dict[str, Any]]]:
    """Load optional upcoming festivals/events/promotions CSV keyed by date -> (outlet, item)."""
    if not path.exists():
        return {}
    df = read_csv_safe(path)
    if df.empty or "date" not in df.columns:
        return {}
    out: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for row in df.to_dict("records"):
        ds = pd.Timestamp(row["date"]).strftime("%Y-%m-%d")
        oid = str(row.get("outlet_id") or "ALL").strip() or "ALL"
        mid = str(row.get("menu_item_id") or "ALL").strip() or "ALL"
        out.setdefault(ds, {})[(oid, mid)] = row
    return out


_COMBINED_HISTORY_CACHE: dict[tuple[Any, ...], tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]] = {}


def load_combined_sales_history(
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    *,
    include_real_orders: bool = False,
    orders_db_path: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Load ``raw 2024-2025`` combined with either synthetic 2026 continuation OR uploaded sales.

    Real QR orders (``real_daily_sales``) are NEVER mixed silently into forecasts:
    they are overlaid ONLY when ``include_real_orders=True`` is explicitly passed.

    Cached by input file signatures (returns copies so callers can never mutate cached state).
    """
    from src.perf_cache import file_sig

    ext_path = EXTENDED_SYNTH_SALES_CSV if mode == "synthetic" else UPLOADED_SALES_CSV
    o_path = Path(orders_db_path) if orders_db_path is not None else (config.SIMULATED_DATA_DIR / "customer_orders_v1.sqlite")
    cache_key = (
        str(mode),
        bool(include_real_orders),
        file_sig(config.RAW_SALES_CSV),
        file_sig(ext_path),
        file_sig(o_path) if include_real_orders else ("skip", -1, -1),
        file_sig(Path(f"{o_path}-wal")) if include_real_orders else ("skip", -1, -1),
    )
    cached = _COMBINED_HISTORY_CACHE.get(cache_key)
    if cached is not None:
        return cached[0].copy(), cached[1].copy(), dict(cached[2])

    raw = read_csv_safe(config.RAW_SALES_CSV)
    meta_cols = [
        "outlet_id", "outlet_name", "city", "location", "location_type", "seating_capacity",
        "outlet_opening_date", "menu_item_id", "menu_item_name", "category", "cuisine",
        "dietary_type", "meal_type", "ingredient_tags", "launch_date", "is_seasonal",
        "regular_price", "delivery_available", "dine_in_available",
    ]
    pairs_df = (
        raw.sort_values("date")
        .drop_duplicates(["outlet_id", "menu_item_id"], keep="last")[meta_cols]
        .sort_values(["outlet_id", "menu_item_id"])
        .reset_index(drop=True)
    )
    open_mask = raw["is_outlet_open"].astype(str).str.lower().isin(["true", "1", "yes"])
    op_map = raw.loc[open_mask].groupby("outlet_id")["operating_hours"].apply(lambda s: float(s.astype(float).median())).to_dict()
    pairs_df["operating_hours"] = pairs_df["outlet_id"].map(op_map).fillna(12.0)

    if mode == "synthetic":
        if not EXTENDED_SYNTH_SALES_CSV.exists():
            raise FileNotFoundError(f"Missing synthetic 2026 continuation CSV: {EXTENDED_SYNTH_SALES_CSV}")
        ext = read_csv_safe(EXTENDED_SYNTH_SALES_CSV)
        combined = pd.concat(
            [raw[["date", "outlet_id", "menu_item_id", "demand_quantity", "is_available"]],
             ext[["date", "outlet_id", "menu_item_id", "demand_quantity", "is_available"]]],
            ignore_index=True,
        )
        source_info = {
            "mode": "synthetic",
            "data_source": "raw_2024_2025 + synthetic_continuation_v1",
            "is_synthetic": True,
            "extra_rows": int(len(ext)),
            "include_real_orders": False,
        }
    elif mode == "uploaded":
        if not UPLOADED_SALES_CSV.exists():
            raise FileNotFoundError(f"No uploaded sales file found: {UPLOADED_SALES_CSV}")
        up = read_csv_safe(UPLOADED_SALES_CSV)
        # Uploaded rows are ADDED to history (never used alone!); deduplicate preferring uploaded
        raw_base = raw[["date", "outlet_id", "menu_item_id", "demand_quantity", "is_available"]].copy()
        up_base = up[["date", "outlet_id", "menu_item_id", "demand_quantity"]].copy()
        up_base["is_available"] = True
        combined = (
            pd.concat([raw_base, up_base], ignore_index=True)
            .drop_duplicates(["date", "outlet_id", "menu_item_id"], keep="last")
            .sort_values(["date", "outlet_id", "menu_item_id"])
            .reset_index(drop=True)
        )
        source_info = {
            "mode": "uploaded",
            "data_source": "raw_2024_2025 + uploaded_sales_csv",
            "is_synthetic": False,
            "extra_rows": int(len(up)),
            "include_real_orders": False,
        }
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    combined["date"] = pd.to_datetime(combined["date"]).dt.strftime("%Y-%m-%d")
    combined["demand_quantity"] = combined["demand_quantity"].astype(float)

    if include_real_orders:
        from src.orders.store import DEFAULT_ORDERS_DB, CustomerOrderStore

        o_store = CustomerOrderStore(sqlite_path=orders_db_path or DEFAULT_ORDERS_DB)
        o_store.sync_real_daily_sales()
        real_rows = o_store.get_real_daily_sales()
        if real_rows:
            real_df = pd.DataFrame([
                {
                    "date": str(r["sale_date"]),
                    "outlet_id": str(r["outlet_id"]),
                    "menu_item_id": str(r["menu_item_id"]),
                    "demand_quantity": float(r["qty_sold"]),
                    "is_available": True,
                }
                for r in real_rows
            ])
            combined = (
                pd.concat([combined, real_df], ignore_index=True)
                .drop_duplicates(["date", "outlet_id", "menu_item_id"], keep="last")
                .sort_values(["date", "outlet_id", "menu_item_id"])
                .reset_index(drop=True)
            )
            real_days = sorted({str(r["sale_date"]) for r in real_rows})
            source_info["include_real_orders"] = True
            source_info["real_order_rows"] = int(len(real_df))
            source_info["real_order_days"] = len(real_days)
            source_info["data_source"] = f"{source_info['data_source']} + real_qr_orders (EXPLICIT OPT-IN)"
            source_info["sparse_day_lag_warning"] = (
                f"Real QR orders cover only {len(real_days)} day(s). "
                "Sparse days break lag_1/lag_7/lag_14/lag_28 and rolling-mean features until continuous daily history exists."
            )
    if len(_COMBINED_HISTORY_CACHE) >= 4:
        _COMBINED_HISTORY_CACHE.clear()
    _COMBINED_HISTORY_CACHE[cache_key] = (combined, pairs_df, dict(source_info))
    return combined.copy(), pairs_df.copy(), dict(source_info)


def _build_history_demand_dict(
    combined_df: pd.DataFrame,
    *,
    cutoff_exclusive: pd.Timestamp,
) -> dict[tuple[str, str], dict[pd.Timestamp, float]]:
    """Build dict[(outlet, item)][date] = demand strictly for ``date < cutoff_exclusive``."""
    cutoff_iso = cutoff_exclusive.strftime("%Y-%m-%d")
    min_iso = (cutoff_exclusive - pd.Timedelta(days=45)).strftime("%Y-%m-%d")
    date_col = combined_df["date"].astype(str)
    sub = combined_df.loc[(date_col >= min_iso) & (date_col < cutoff_iso)].copy()
    sub["dt"] = pd.to_datetime(sub["date"])
    hist: dict[tuple[str, str], dict[pd.Timestamp, float]] = {}
    for row in sub.itertuples(index=False):
        hist.setdefault((str(row.outlet_id), str(row.menu_item_id)), {})[row.dt] = float(row.demand_quantity)
    return hist


def _predict_calibrated(models: dict[str, Any], X: pd.DataFrame, pad: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    pt = np.maximum(0.0, np.asarray(models["point"].predict(X), dtype=np.float64))
    raw_q = np.column_stack([
        np.asarray(models["p10"].predict(X), dtype=np.float64),
        np.asarray(models["p50"].predict(X), dtype=np.float64),
        np.asarray(models["p90"].predict(X), dtype=np.float64),
    ])
    raw_q.sort(axis=1)
    p10 = np.maximum(0.0, raw_q[:, 0] - pad)
    p50 = np.maximum(0.0, raw_q[:, 1])
    p90 = np.maximum(p50, raw_q[:, 2] + pad)
    return pt, p10, p50, p90


def run_live_forecast(
    *,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
    force_weather_fallback: bool = False,
    calendar_path: Path = OPTIONAL_CALENDAR_CSV,
    write_outputs: bool = True,
    registry_dir: Path | None = None,
    use_registry: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Generate recursive LightGBM forecast for ``today`` + next 7 days (8 days total)."""
    from src.orders import sales_progress
    today_d = today if today is not None else sales_progress.today_local_date()
    yesterday_d = today_d - timedelta(days=1)
    today_ts = pd.Timestamp(today_d)

    combined, pairs_df, source_info = load_combined_sales_history(mode=mode)
    # Anti-leakage: strictly ignore any sales on or after today!
    max_sales_str = str(combined.loc[pd.to_datetime(combined["date"]) < today_ts, "date"].max())
    max_sales_d = date.fromisoformat(max_sales_str)

    is_stale = max_sales_d < yesterday_d
    stale_message = (
        f"data stale, upload sales till {yesterday_d.isoformat()}" if is_stale else ""
    )

    out_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    target_dates = [today_d + timedelta(days=h) for h in range(8)]  # today (h=0) + next 7 days (h=1..7)
    weather_map, weather_meta = fetch_nagpur_weather_forecast(
        target_dates, force_fallback=force_weather_fallback
    )
    cal_ov_by_date = _load_optional_calendar(calendar_path)

    models, pad, model_info = _load_models_and_calibration(registry_dir=registry_dir, use_registry=use_registry)
    feature_meta = load_model_feature_metadata()
    hist_dem = _build_history_demand_dict(combined, cutoff_exclusive=today_ts)

    # Check if stale: still do NOT fabricate missing history rows! Forecast runs honestly on available lags.
    forecast_rows: list[dict[str, Any]] = []
    for h_idx, dt_d in enumerate(target_dates):
        dt_ts = pd.Timestamp(dt_d)
        ds = dt_d.isoformat()
        fest_def = FIXED_HOLIDAYS.get((dt_d.month, dt_d.day), "None")
        X = build_feature_row_batch(
            target_date=dt_ts,
            pairs_df=pairs_df,
            history_demand=hist_dem,
            weather_day=weather_map[ds],
            calendar_override=cal_ov_by_date.get(ds),
            feature_meta=feature_meta,
            festival_default=fest_def,
            is_holiday_default=(fest_def != "None"),
        )
        pt, p10, p50, p90 = _predict_calibrated(models, X, pad)

        for i, p in enumerate(pairs_df.itertuples(index=False)):
            oid = str(p.outlet_id)
            mid = str(p.menu_item_id)
            reg_p = float(p.regular_price)
            forecast_rows.append({
                "date": ds,
                "horizon_from_today": h_idx,
                "outlet_id": oid,
                "outlet_name": str(p.outlet_name),
                "menu_item_id": mid,
                "menu_item_name": str(p.menu_item_name),
                "category": str(p.category),
                "regular_price": reg_p,
                "point": round(float(pt[i]), 2),
                "p10": round(float(p10[i]), 2),
                "p50": round(float(p50[i]), 2),
                "p90": round(float(p90[i]), 2),
                "revenue_p10_inr": round(float(p10[i]) * reg_p, 2),
                "revenue_p50_inr": round(float(p50[i]) * reg_p, 2),
                "revenue_p90_inr": round(float(p90[i]) * reg_p, 2),
                "weather_condition": weather_map[ds]["weather_condition"],
                "temperature_c": weather_map[ds]["temperature_c"],
                "rainfall_mm": weather_map[ds]["rainfall_mm"],
                "weather_source": weather_meta["weather_source"],
                "is_synthetic_history": bool(source_info["is_synthetic"]),
                "data_source": source_info["data_source"],
            })
            # Feed p50 recursively for subsequent days (zero future sales used!)
            hist_dem.setdefault((oid, mid), {})[dt_ts] = float(p50[i])

    fc_df = pd.DataFrame(forecast_rows)
    meta = {
        "mode": mode,
        "today": today_d.isoformat(),
        "yesterday": yesterday_d.isoformat(),
        "max_sales_date": max_sales_str,
        "is_stale": is_stale,
        "stale_message": stale_message,
        "horizon_dates": [d.isoformat() for d in target_dates],
        "rows": int(len(fc_df)),
        "source": source_info,
        "weather": weather_meta,
        "optional_calendar_loaded": bool(cal_ov_by_date),
        "optional_calendar_dates_count": len(cal_ov_by_date),
        "calibration_padding_units": pad,
        **model_info,
        "notes": [
            f"Forecast uses {model_info['model_source']} ({model_info['model_algorithm']}) recursively; no retraining.",
            "Future promos/events default to None/0 unless provided via data/extended/optional_calendar_events.csv.",
            "LightGBM splits flat beyond training time_index max (2025-09-30).",
            "Total day/revenue low-high range is a summed band across dishes, not a calibrated outlet interval.",
        ],
    }

    if write_outputs:
        fc_df.to_csv(out_dir / "live_forecast_today.csv", index=False)
        write_json(meta, out_dir / "live_forecast_metadata.json")
        logger.info(
            "Saved live forecast (%s, today=%s, stale=%s, weather=%s): %d rows",
            mode, today_d, is_stale, weather_meta["weather_source"], len(fc_df),
        )
    return fc_df, meta


def run_2026_backtest_vs_lag7(
    *,
    write_outputs: bool = True,
) -> dict[str, Any]:
    """Rolling weekly recursive backtest on synthetic 2026 continuation vs same-weekday-last-week (lag_7)."""
    combined, pairs_df, source_info = load_combined_sales_history(mode="synthetic")
    ext = read_csv_safe(EXTENDED_SYNTH_SALES_CSV)
    ext["dt"] = pd.to_datetime(ext["date"])
    ext_max = ext["dt"].max()
    # Weather lookup directly from synthetic 2026 file (for apples-to-apples backtest comparison)
    w_rows = ext[["date", "weather_condition", "temperature_c", "rainfall_mm", "humidity_pct", "festival_name", "is_public_holiday"]].drop_duplicates("date")
    w_map = w_rows.set_index("date").to_dict("index")

    # Actual lookup for evaluation ONLY
    act_map = {
        (str(r.date), str(r.outlet_id), str(r.menu_item_id)): float(r.demand_quantity)
        for r in ext.itertuples(index=False)
    }

    models, pad, _model_info = _load_models_and_calibration()
    feature_meta = load_model_feature_metadata()

    # Origins every 7 days across 2026 so each origin has a full 7-day target window inside 2026
    origin_dates = list(pd.date_range("2026-01-04", ext_max - pd.Timedelta(days=7), freq="7D"))
    bt_rows: list[dict[str, Any]] = []

    for orig_ts in origin_dates:
        # Strictly pre-origin history (< orig_ts + 1d)
        hist_dem = _build_history_demand_dict(combined, cutoff_exclusive=orig_ts + pd.Timedelta(days=1))
        for h in range(1, 8):
            tgt_ts = orig_ts + pd.Timedelta(days=h)
            ds = tgt_ts.strftime("%Y-%m-%d")
            wm = w_map[ds]
            X = build_feature_row_batch(
                target_date=tgt_ts,
                pairs_df=pairs_df,
                history_demand=hist_dem,
                weather_day={
                    "weather_condition": str(wm["weather_condition"]),
                    "temperature_c": float(wm["temperature_c"]),
                    "rainfall_mm": float(wm["rainfall_mm"]),
                    "humidity_pct": float(wm["humidity_pct"]),
                },
                calendar_override=None,
                feature_meta=feature_meta,
                festival_default=str(wm["festival_name"]),
                is_holiday_default=str(wm["is_public_holiday"]).lower() in ("true", "1"),
            )
            _, p10, p50, p90 = _predict_calibrated(models, X, pad)
            lag7_vals = X["lag_7"].to_numpy(dtype=np.float64)

            for i, p in enumerate(pairs_df.itertuples(index=False)):
                oid = str(p.outlet_id)
                mid = str(p.menu_item_id)
                act = act_map[(ds, oid, mid)]
                # Naive same-weekday-last-week baseline uses strictly known actual lag_7 (at horizon 1..7!)
                # Wait: since h in 1..7, tgt_ts - 7d is ALWAYS <= orig_ts (strictly known at origin!).
                bt_rows.append({
                    "origin": orig_ts.strftime("%Y-%m-%d"),
                    "date": ds,
                    "horizon": h,
                    "outlet_id": oid,
                    "menu_item_id": mid,
                    "actual": act,
                    "lgbm_p10": round(float(p10[i]), 4),
                    "lgbm_p50": round(float(p50[i]), 4),
                    "lgbm_p90": round(float(p90[i]), 4),
                    "lag7_baseline": round(float(max(0.0, lag7_vals[i])), 4) if not np.isnan(lag7_vals[i]) else 0.0,
                })
                # Recursive step uses predicted p50 (NEVER actual!)
                hist_dem.setdefault((oid, mid), {})[tgt_ts] = float(p50[i])

    bt_df = pd.DataFrame(bt_rows)
    act_a = bt_df["actual"].to_numpy(float)
    lgb_a = bt_df["lgbm_p50"].to_numpy(float)
    l7_a = bt_df["lag7_baseline"].to_numpy(float)

    def _metrics(pred: np.ndarray) -> dict[str, float]:
        err = pred - act_a
        ae = np.abs(err)
        return {
            "MAE": round(float(ae.mean()), 2),
            "WAPE_pct": round(float(100.0 * ae.sum() / max(act_a.sum(), 1e-9)), 2),
            "bias_pred_minus_act": round(float(err.mean()), 2),
        }

    lgb_m = _metrics(lgb_a)
    l7_m = _metrics(l7_a)
    cov = float(100.0 * ((act_a >= bt_df["lgbm_p10"].to_numpy(float)) & (act_a <= bt_df["lgbm_p90"].to_numpy(float))).mean())
    lgb_m["p10_p90_coverage_pct"] = round(cov, 2)

    by_h = []
    for h in range(1, 8):
        sub = bt_df.loc[bt_df["horizon"] == h]
        a_h = sub["actual"].to_numpy(float)
        p_h = sub["lgbm_p50"].to_numpy(float)
        b_h = sub["lag7_baseline"].to_numpy(float)
        by_h.append({
            "horizon": h,
            "rows": int(len(sub)),
            "lgbm_MAE": round(float(np.abs(p_h - a_h).mean()), 2),
            "lgbm_WAPE_pct": round(float(100.0 * np.abs(p_h - a_h).sum() / max(a_h.sum(), 1e-9)), 2),
            "lag7_MAE": round(float(np.abs(b_h - a_h).mean()), 2),
            "lag7_WAPE_pct": round(float(100.0 * np.abs(b_h - a_h).sum() / max(a_h.sum(), 1e-9)), 2),
        })

    winner = "LightGBM" if lgb_m["WAPE_pct"] < l7_m["WAPE_pct"] else "same_weekday_last_week"
    summary = {
        "data_source": source_info["data_source"],
        "is_synthetic_backtest": True,
        "disclaimer": (
            "Backtest runs on the NEW synthetic 2026 continuation (NOT real cafe sales and NOT the original generator). "
            "Uses realized synthetic weather inside 2026."
        ),
        "n_origins": int(len(origin_dates)),
        "first_origin": origin_dates[0].strftime("%Y-%m-%d"),
        "last_origin": origin_dates[-1].strftime("%Y-%m-%d"),
        "rows": int(len(bt_df)),
        "mean_actual_units": round(float(act_a.mean()), 2),
        "lightgbm_p50": lgb_m,
        "same_weekday_last_week_lag7": l7_m,
        "winner_by_wape": winner,
        "by_horizon": by_h,
    }

    if write_outputs:
        EXTENDED_SYNTH_DIR.mkdir(parents=True, exist_ok=True)
        bt_df.to_csv(EXTENDED_SYNTH_DIR / "backtest_2026_daily.csv", index=False)
        write_json(summary, EXTENDED_SYNTH_DIR / "backtest_2026_metrics.json")
        logger.info(
            "2026 backtest complete (%d origins): LightGBM WAPE=%.2f%% vs lag7 WAPE=%.2f%% -> winner=%s",
            len(origin_dates), lgb_m["WAPE_pct"], l7_m["WAPE_pct"], winner,
        )
    return summary


def compute_live_staleness(
    meta: dict[str, Any] | None = None,
    *,
    mode: Literal["synthetic", "uploaded"] = "synthetic",
    today: date | None = None,
) -> dict[str, Any]:
    """Recompute staleness dynamically against the current local date (or injected ``today``)."""
    from src.orders.sales_progress import today_local_str

    actual_today = today if today is not None else date.fromisoformat(today_local_str())
    expected_yesterday = actual_today - timedelta(days=1)
    m = meta
    if m is None:
        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        meta_path = src_dir / "live_forecast_metadata.json"
        if meta_path.exists():
            import json as _json
            m = _json.loads(meta_path.read_text(encoding="utf-8"))
        else:
            m = {}
    max_s = str(m.get("max_sales_date") or "").strip()[:10]
    fc_today = str(m.get("today") or "").strip()[:10]
    if not max_s:
        return {
            "is_stale": True,
            "max_sales_date": "",
            "forecast_date": fc_today,
            "system_today": actual_today.isoformat(),
            "expected_yesterday": expected_yesterday.isoformat(),
            "stale_message": f"No forecast sales date available; today is {actual_today.day} {actual_today.strftime('%b')}. Upload sales or refresh the data.",
        }
    max_d = date.fromisoformat(max_s)
    is_stale = max_d < expected_yesterday
    msg = (
        f"Forecast uses data through {max_d.day} {max_d.strftime('%b')}; "
        f"today is {actual_today.day} {actual_today.strftime('%b')}. "
        "Upload sales or refresh the data."
        if is_stale
        else ""
    )
    return {
        "is_stale": is_stale,
        "max_sales_date": max_s,
        "forecast_date": fc_today,
        "system_today": actual_today.isoformat(),
        "expected_yesterday": expected_yesterday.isoformat(),
        "stale_message": msg,
    }


if __name__ == "__main__":
    _, fc_meta = run_live_forecast(mode="synthetic", write_outputs=True)
    print("Live forecast meta:", {k: v for k, v in fc_meta.items() if k != "notes"})
    bt_sum = run_2026_backtest_vs_lag7(write_outputs=True)
    print("2026 backtest:", {k: v for k, v in bt_sum.items() if k != "by_horizon"})
