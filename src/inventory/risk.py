"""Stochastic Monte Carlo stock-out risk estimation (Stage 3).

IMPORTANT DISCLAIMERS:
- All probabilities and quantities are **simulations on synthetic data**, NOT
  validated real-world stock-out probabilities (the raw dataset has 0 historical stock-outs).
- Recipes in ``recipes.csv`` are standardized assumptions, not learned from data.
- Upstream menu-item forecasts **use realized weather, so results are optimistic**.
- This module NEVER reads ``scenario_labels`` or realized demand inside any planning week.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe, write_json
from src.inventory import risk_config as rc

logger = get_logger("kitcheniq.risk")


def _parse_bool(series: pd.Series) -> pd.Series:
    return series.astype(str).str.lower().map(
        {"true": True, "false": False, "1": True, "0": False}
    ).astype(bool)


def load_validation_and_test_residuals() -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Measure multi-horizon vs 1-step joint residual vectors (actual - forecast).

    Returns
    -------
    val_residuals:
        Signed 1-step residuals from optimized ``p50`` model on validation split
        (``2025-10-01`` to ``2025-11-30``, strictly BEFORE December replay).
    bt_residuals:
        Multi-horizon residuals from ``recursive_forecast_backtest.csv`` (4 origins,
        diagnostic measurement ONLY — never used as direct bootstrap pool).
    analysis:
        Dictionary of sample counts, biases, dispersions, correlations, and ratios.
    """
    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])
    bt_act = bt.loc[bt["is_active"]].copy()
    bt_act["resid_p50"] = bt_act["demand_quantity"].astype(float) - bt_act["p50"].astype(float)
    bt_act["resid_point"] = bt_act["demand_quantity"].astype(float) - bt_act["point"].astype(float)

    meta = json.loads(config.FEATURE_METADATA_JSON.read_text(encoding="utf-8"))
    feats = meta["features"]
    ff = read_csv_safe(config.FORECAST_FEATURES_CSV, parse_dates=["date"])
    for col in meta["categorical_features"]:
        levels = meta["category_levels"][col]
        vals = ff[col].astype("string").fillna("Unknown")
        ff[col] = pd.Categorical(vals.where(vals.isin(levels), "Unknown"), categories=levels)
    for col in meta["numeric_features"]:
        ff[col] = pd.to_numeric(ff[col], errors="raise")
    ff["is_active"] = _parse_bool(ff["is_active"])

    model_p50 = joblib.load(config.OPTIMIZED_MODELS_DIR / "lightgbm_p50.pkl")
    model_pt = joblib.load(config.OPTIMIZED_MODELS_DIR / "lightgbm_point.pkl")

    def _score_split(mask: pd.Series) -> pd.DataFrame:
        sub = ff.loc[mask].copy()
        sub["p50"] = np.maximum(0.0, model_p50.predict(sub[feats]))
        sub["point"] = np.maximum(0.0, model_pt.predict(sub[feats]))
        sub["resid_p50"] = sub["demand_quantity"].astype(float) - sub["p50"]
        sub["resid_point"] = sub["demand_quantity"].astype(float) - sub["point"]
        return sub[["date", "outlet_id", "menu_item_id", "demand_quantity", "p50", "point", "resid_p50", "resid_point"]]

    val_res = _score_split(ff["is_active"] & ff["split"].eq("validation"))
    test_res = _score_split(ff["is_active"] & ff["split"].eq("test"))
    vt_res = pd.concat([val_res, test_res], ignore_index=True)

    std_val = float(val_res["resid_p50"].std())
    std_vt = float(vt_res["resid_p50"].std())
    std_h1 = float(bt_act.loc[bt_act["horizon"] == 1, "resid_p50"].std())

    horizon_stats: list[dict[str, Any]] = []
    for h, grp in bt_act.groupby("horizon"):
        r50 = grp["resid_p50"]
        rp = grp["resid_point"]
        sh = float(r50.std())
        horizon_stats.append(
            {
                "horizon": int(h),
                "rows": int(len(grp)),
                "distinct_joint_vectors_dates": int(grp["date"].nunique()),
                "distinct_origins": int(grp["origin"].nunique()),
                "resid_p50_mean_signed": round(float(r50.mean()), 4),
                "resid_p50_std": round(sh, 4),
                "resid_p50_iqr": round(float(r50.quantile(0.75) - r50.quantile(0.25)), 4),
                "resid_point_mean_signed": round(float(rp.mean()), 4),
                "resid_point_std": round(float(rp.std()), 4),
                "ratio_vs_val_1step_std": round(sh / std_val, 4),
                "ratio_vs_valtest_1step_std": round(sh / std_vt, 4),
                "ratio_vs_h1_std": round(sh / std_h1, 4),
            }
        )

    piv = vt_res.pivot_table(index="date", columns=["outlet_id", "menu_item_id"], values="resid_p50")
    corr = piv.corr().to_numpy()
    off = corr[np.triu_indices_from(corr, k=1)]
    off = off[np.isfinite(off)]
    daily_agg = vt_res.groupby("date")["resid_p50"].mean().sort_index()

    min_direct = min(row["distinct_joint_vectors_dates"] for row in horizon_stats)
    analysis: dict[str, Any] = {
        "min_joint_vectors_threshold": rc.MIN_JOINT_VECTORS_DIRECT,
        "min_joint_vectors_found_per_horizon": int(min_direct),
        "direct_multi_horizon_bootstrap_rejected": bool(min_direct < rc.MIN_JOINT_VECTORS_DIRECT),
        "chosen_method": (
            "7-day moving-block bootstrap of signed 1-step joint residual vectors "
            "(actual - p50) from the validation split (2025-10-01 to 2025-11-30, "
            "61 dates -> 55 contiguous 7-day blocks across all 5 outlets x 25 items), "
            "scaled by horizon dispersion ratios measured against validation 1-step std."
        ),
        "one_step_stats": {
            "validation": {
                "rows": int(len(val_res)),
                "distinct_dates": int(val_res["date"].nunique()),
                "contiguous_7d_blocks": int(max(0, val_res["date"].nunique() - rc.BLOCK_LENGTH_DAYS + 1)),
                "resid_p50_mean_signed": round(float(val_res["resid_p50"].mean()), 4),
                "resid_p50_std": round(std_val, 4),
                "resid_point_mean_signed": round(float(val_res["resid_point"].mean()), 4),
            },
            "test_diagnostic_only": {
                "rows": int(len(test_res)),
                "distinct_dates": int(test_res["date"].nunique()),
                "resid_p50_mean_signed": round(float(test_res["resid_p50"].mean()), 4),
                "resid_p50_std": round(float(test_res["resid_p50"].std()), 4),
                "resid_point_mean_signed": round(float(test_res["resid_point"].mean()), 4),
            },
            "val_plus_test_diagnostic": {
                "rows": int(len(vt_res)),
                "distinct_dates": int(vt_res["date"].nunique()),
                "resid_p50_mean_signed": round(float(vt_res["resid_p50"].mean()), 4),
                "resid_p50_std": round(std_vt, 4),
                "cross_item_corr_mean": round(float(off.mean()), 4),
                "cross_item_corr_p90": round(float(np.quantile(off, 0.90)), 4),
                "cross_item_corr_max": round(float(off.max()), 4),
                "daily_mean_resid_lag1_autocorr": round(float(daily_agg.autocorr(1)), 4),
                "daily_mean_resid_lag2_autocorr": round(float(daily_agg.autocorr(2)), 4),
                "daily_mean_resid_lag7_autocorr": round(float(daily_agg.autocorr(7)), 4),
            },
        },
        "multi_horizon_backtest": horizon_stats,
        "weather_note": config.REALIZED_WEATHER_NOTE,
    }
    return val_res, bt_act, analysis


def build_residual_tensor(
    residuals_df: pd.DataFrame,
    outlet_ids: list[str],
    menu_item_ids: list[str],
    value_col: str = "resid_p50",
) -> tuple[np.ndarray, list[pd.Timestamp]]:
    """Build dense ``(n_dates, n_outlets, n_items)`` signed residual tensor.

    Missing/inactive ``(date, outlet, item)`` entries are filled with ``0.0``
    so active-item masks control participation cleanly.
    """
    dates = sorted(pd.to_datetime(residuals_df["date"]).unique().tolist())
    d_idx = {d: i for i, d in enumerate(dates)}
    o_idx = {o: i for i, o in enumerate(outlet_ids)}
    m_idx = {m: i for i, m in enumerate(menu_item_ids)}

    tensor = np.zeros((len(dates), len(outlet_ids), len(menu_item_ids)), dtype=np.float64)
    for row in residuals_df[["date", "outlet_id", "menu_item_id", value_col]].itertuples(index=False):
        di = d_idx.get(pd.Timestamp(row.date))
        oi = o_idx.get(str(row.outlet_id))
        mi = m_idx.get(str(row.menu_item_id))
        if di is not None and oi is not None and mi is not None:
            tensor[di, oi, mi] = float(row[3])
    return tensor, dates


def build_recipe_matrix(
    recipes: pd.DataFrame,
    menu_item_ids: list[str],
    ingredient_ids: list[str],
) -> np.ndarray:
    """Build dense ``(n_menu_items, n_ingredients)`` matrix in kg or L per serving."""
    m_idx = {m: i for i, m in enumerate(menu_item_ids)}
    i_idx = {ig: i for i, ig in enumerate(ingredient_ids)}
    mat = np.zeros((len(menu_item_ids), len(ingredient_ids)), dtype=np.float64)
    for row in recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]].itertuples(index=False):
        mi = m_idx.get(str(row.menu_item_id))
        ii = i_idx.get(str(row.ingredient_id))
        if mi is not None and ii is not None:
            mat[mi, ii] = float(row.qty_per_serving)
    return mat


def sample_menu_and_ingredient_demand(
    base_p50: np.ndarray,
    active_mask: np.ndarray,
    residual_tensor: np.ndarray,
    recipe_matrix: np.ndarray,
    *,
    n_sims: int,
    rng: np.random.Generator,
    horizon_scales: np.ndarray | None = None,
    deterministic: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Sample correlated menu-item demand paths and convert to ingredients via recipes.

    Parameters
    ----------
    base_p50:
        Shape ``(H, O, M)`` — base forecast median demand per horizon day, outlet, menu item.
    active_mask:
        Shape ``(H, O, M)`` bool — ``False`` forces demand to exactly ``0.0``.
    residual_tensor:
        Shape ``(D, O, M)`` — signed validation residuals (``actual - p50``).
    recipe_matrix:
        Shape ``(M, I)`` — standardized illustrative recipe qty per serving (kg or L).
    deterministic:
        If ``True``, adds zero residual noise (degenerate test / deterministic replay).

    Returns
    -------
    item_paths: ``(n_sims, H, O, M)`` non-negative menu-item demand servings.
    ing_paths: ``(n_sims, H, O, I)`` non-negative ingredient demand (kg or L).
    """
    h_days, n_outlets, n_items = base_p50.shape
    if deterministic:
        item_paths = np.broadcast_to(
            np.where(active_mask, np.maximum(0.0, base_p50), 0.0)[None, ...],
            (n_sims, h_days, n_outlets, n_items),
        ).copy()
    else:
        n_dates = residual_tensor.shape[0]
        if n_dates < h_days:
            raise ValueError(
                f"Residual tensor has {n_dates} dates, fewer than horizon={h_days}."
            )
        max_start = n_dates - h_days + 1
        starts = rng.integers(0, max_start, size=n_sims)
        offsets = np.arange(h_days)[None, :]
        idx = starts[:, None] + offsets  # (n_sims, H)
        sampled_res = residual_tensor[idx]  # (n_sims, H, O, M)
        if horizon_scales is not None:
            sampled_res = sampled_res * horizon_scales[None, :, None, None]
        raw_paths = base_p50[None, :, :, :] + sampled_res
        item_paths = np.where(active_mask[None, :, :, :], np.maximum(0.0, raw_paths), 0.0)

    # Convert menu-item demand -> ingredient demand through recipes (preserves correlation!).
    ing_paths = np.einsum("shom,mi->shoi", item_paths, recipe_matrix, optimize=True)
    ing_paths = np.maximum(0.0, ing_paths)
    return item_paths, ing_paths


def sample_delivery_arrivals(
    scheduled_deliveries: pd.DataFrame,
    supplier_items: pd.DataFrame,
    *,
    origin: str,
    dates: list[pd.Timestamp],
    outlet_ids: list[str],
    ingredient_ids: list[str],
    n_sims: int,
    rng: np.random.Generator,
    deterministic: bool = False,
) -> np.ndarray:
    """Sample incoming delivery arrivals ``(n_sims, H, O, I)`` for one origin."""
    h_days = len(dates)
    arrivals = np.zeros((n_sims, h_days, len(outlet_ids), len(ingredient_ids)), dtype=np.float64)
    if scheduled_deliveries.empty:
        return arrivals

    origin_deliv = scheduled_deliveries.loc[scheduled_deliveries["snapshot_origin"] == origin].copy()
    if origin_deliv.empty:
        return arrivals

    si_lookup = supplier_items.set_index(["supplier_id", "outlet_id", "ingredient_id"])[
        ["lead_time_days_sd", "reliability"]
    ].to_dict("index")
    o_idx = {o: i for i, o in enumerate(outlet_ids)}
    i_idx = {ig: i for i, ig in enumerate(ingredient_ids)}
    start_ts = dates[0]

    for row in origin_deliv.itertuples(index=False):
        oi = o_idx.get(str(row.outlet_id))
        ii = i_idx.get(str(row.ingredient_id))
        if oi is None or ii is None:
            continue
        base_qty = float(row.expected_qty)
        sched_ts = pd.Timestamp(row.scheduled_date)
        base_offset = int((sched_ts - start_ts).days)

        if deterministic:
            if 0 <= base_offset < h_days:
                arrivals[:, base_offset, oi, ii] += base_qty
            continue

        sup_meta = si_lookup.get(
            (str(row.supplier_id), str(row.outlet_id), str(row.ingredient_id)),
            {"lead_time_days_sd": 0.5, "reliability": 0.90},
        )
        lt_sd = float(sup_meta["lead_time_days_sd"])
        reliability = float(sup_meta["reliability"])

        # Lead-time jitter rounded to whole calendar days.
        jitter = np.rint(rng.normal(0.0, lt_sd, size=n_sims)).astype(int)
        # Unreliable event: extra delay (missed/late delivery) or partial delivery.
        unreliable = rng.random(size=n_sims) > reliability
        extra_delay = np.where(
            unreliable,
            rng.integers(
                rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[0],
                rc.MISSED_DELIVERY_EXTRA_DELAY_RANGE[1] + 1,
                size=n_sims,
            ),
            0,
        )
        day_offsets = np.maximum(0, base_offset + jitter + extra_delay)

        partial_flag = unreliable & (rng.random(size=n_sims) < rc.PARTIAL_FILL_PROB_WHEN_UNRELIABLE)
        fill_frac = np.where(
            partial_flag,
            rng.uniform(*rc.PARTIAL_FILL_FRACTION_RANGE, size=n_sims),
            1.0,
        )
        qty_sim = base_qty * fill_frac

        in_window = (day_offsets >= 0) & (day_offsets < h_days)
        if np.any(in_window):
            sims_in = np.nonzero(in_window)[0]
            np.add.at(arrivals, (sims_in, day_offsets[in_window], oi, ii), qty_sim[in_window])

    return arrivals


def classify_risk(
    stockout_prob: float,
    shortage_ratio: float,
    thresholds: dict[str, dict[str, float]] = rc.RISK_CLASS_THRESHOLDS,
) -> str:
    """Assign risk class using BOTH stock-out probability and relative shortage size."""
    crit = thresholds["critical"]
    high = thresholds["high"]
    med = thresholds["medium"]
    if stockout_prob >= crit["prob_only"] or (
        stockout_prob >= crit["prob_with_size"] and shortage_ratio >= crit["size_ratio"]
    ):
        return "critical"
    if stockout_prob >= high["prob_only"] or (
        stockout_prob >= high["prob_with_size"] and shortage_ratio >= high["size_ratio"]
    ):
        return "high"
    if stockout_prob >= med["prob_only"] or shortage_ratio >= med["size_ratio_only"]:
        return "medium"
    return "low"


def simulate_fefo_inventory(
    *,
    origin: str,
    dates: list[pd.Timestamp],
    outlet_ids: list[str],
    ingredient_ids: list[str],
    ingredient_meta: pd.DataFrame,
    opening_batches: pd.DataFrame,
    demand_paths: np.ndarray,
    delivery_paths: np.ndarray,
    incoming_transfers: pd.DataFrame | None = None,
    stockout_tolerance: float = rc.STOCKOUT_TOLERANCE,
    excess_cover_days: float = rc.EXCESS_COVER_DAYS,
    thresholds: dict[str, dict[str, float]] = rc.RISK_CLASS_THRESHOLDS,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, float]]:
    """Run vectorized FEFO daily projection across ``n_sims`` paths for one origin.

    Daily order of events:
      1. Scheduled deliveries (and optional incoming transfers) arrive as fresh batches.
      2. Expired batches (remaining life < 0 on current date) are removed and tracked.
      3. Demand is served strictly FEFO from usable stock (``available - reserved``).
      4. Physical usable stock never goes negative; unmet demand is tracked separately.

    Conservation identity for EVERY simulated path:
      ``end_usable = start_usable + arrivals - served_demand - expired_qty``.
    """
    n_sims, h_days, n_outlets, n_ings = demand_paths.shape
    start_ts = dates[0]
    shelf_life_map = dict(zip(ingredient_meta["ingredient_id"], ingredient_meta["shelf_life_days"].astype(int)))
    name_map = dict(zip(ingredient_meta["ingredient_id"], ingredient_meta["ingredient_name"]))
    unit_map = dict(zip(ingredient_meta["ingredient_id"], ingredient_meta["unit"]))

    # Optional future transfers hook (Stage 4 ready; empty in Stage 3).
    transfer_arrivals = np.zeros_like(delivery_paths)
    if incoming_transfers is not None and not incoming_transfers.empty:
        o_idx = {o: i for i, o in enumerate(outlet_ids)}
        i_idx = {ig: i for i, ig in enumerate(ingredient_ids)}
        for tr in incoming_transfers.itertuples(index=False):
            if str(tr.origin) != origin:
                continue
            day_off = int((pd.Timestamp(tr.arrival_date) - start_ts).days)
            oi = o_idx.get(str(tr.to_outlet_id))
            ii = i_idx.get(str(tr.ingredient_id))
            if oi is not None and ii is not None and 0 <= day_off < h_days:
                transfer_arrivals[:, day_off, oi, ii] += float(tr.qty)

    total_arrivals = delivery_paths + transfer_arrivals

    # Pre-index opening batches by (outlet_id, ingredient_id).
    origin_batches = opening_batches.loc[opening_batches["snapshot_origin"] == origin].copy()
    origin_batches["expiry_ts"] = pd.to_datetime(origin_batches["expiry_date"])
    grouped_batches: dict[tuple[str, str], pd.DataFrame] = {
        (str(o), str(ig)): grp.sort_values("expiry_ts")
        for (o, ig), grp in origin_batches.groupby(["outlet_id", "ingredient_id"])
    }

    summary_rows: list[dict[str, Any]] = []
    daily_rows: list[dict[str, Any]] = []

    max_conservation_err = 0.0
    min_stock_seen = 0.0
    min_shortage_seen = 0.0

    for oi, outlet_id in enumerate(outlet_ids):
        for ii, ing_id in enumerate(ingredient_ids):
            b_df = grouped_batches.get((outlet_id, ing_id))
            shelf_life = int(shelf_life_map[ing_id])

            if b_df is not None and not b_df.empty:
                open_avail = float(b_df["available_qty"].sum())
                open_res = float(b_df["reserved_qty"].sum())
                open_usable = float(b_df["available_to_use_qty"].sum())
                init_qtys = b_df["available_to_use_qty"].to_numpy(dtype=np.float64)
                init_exp_offsets = (b_df["expiry_ts"] - start_ts).dt.days.to_numpy(dtype=int)
            else:
                open_avail = 0.0
                open_res = 0.0
                open_usable = 0.0
                init_qtys = np.zeros(0, dtype=np.float64)
                init_exp_offsets = np.zeros(0, dtype=int)

            # Build per-sim batch matrix: (n_sims, n_init_batches + h_days)
            n_init = len(init_qtys)
            n_slots = n_init + h_days
            stock = np.zeros((n_sims, n_slots), dtype=np.float64)
            exp_offsets = np.empty(n_slots, dtype=int)
            if n_init > 0:
                stock[:, :n_init] = init_qtys[None, :]
                exp_offsets[:n_init] = init_exp_offsets
            for h in range(h_days):
                exp_offsets[n_init + h] = h + shelf_life

            # Sort columns once by expiry date ascending (strict FEFO order).
            fefo_order = np.argsort(exp_offsets, kind="stable")
            exp_sorted = exp_offsets[fefo_order]
            stock_sorted = stock[:, fefo_order]
            arrival_slot_map = [int(np.nonzero(fefo_order == (n_init + h))[0][0]) for h in range(h_days)]

            dem = demand_paths[:, :, oi, ii]          # (n_sims, H)
            arr = total_arrivals[:, :, oi, ii]        # (n_sims, H)
            served_total = np.zeros(n_sims, dtype=np.float64)
            expired_total = np.zeros(n_sims, dtype=np.float64)
            shortage_daily = np.zeros((n_sims, h_days), dtype=np.float64)
            stockout_daily = np.zeros((n_sims, h_days), dtype=bool)

            for h in range(h_days):
                # 1. Start-of-day deliveries & transfers arrive.
                stock_sorted[:, arrival_slot_map[h]] += arr[:, h]

                # 2. Remove expired batches (expiry_date < current date).
                exp_mask = exp_sorted < h
                if np.any(exp_mask):
                    exp_qty = stock_sorted[:, exp_mask].sum(axis=1)
                    expired_total += exp_qty
                    stock_sorted[:, exp_mask] = 0.0
                else:
                    exp_qty = np.zeros(n_sims, dtype=np.float64)

                # 3. Serve demand strictly FEFO.
                remaining = dem[:, h].copy()
                for col in range(n_slots):
                    if not np.any(remaining > 0.0):
                        break
                    avail_col = stock_sorted[:, col]
                    take = np.minimum(avail_col, remaining)
                    stock_sorted[:, col] = avail_col - take
                    remaining -= take

                # Enforce numeric floor >= 0.
                remaining = np.maximum(0.0, remaining)
                served_day = dem[:, h] - remaining
                served_total += served_day
                shortage_daily[:, h] = remaining
                stockout_daily[:, h] = remaining > stockout_tolerance

                end_day_stock = stock_sorted.sum(axis=1)
                daily_rows.append(
                    {
                        "origin": origin,
                        "outlet_id": outlet_id,
                        "ingredient_id": ing_id,
                        "ingredient_name": name_map[ing_id],
                        "unit": unit_map[ing_id],
                        "date": dates[h].strftime("%Y-%m-%d"),
                        "horizon": h + 1,
                        "stockout_prob_day": float(stockout_daily[:, h].mean()),
                        "expected_shortage_day": float(remaining.mean()),
                        "expected_end_stock_day": float(end_day_stock.mean()),
                        "expected_expiry_day": float(exp_qty.mean()),
                    }
                )

            end_usable = stock_sorted.sum(axis=1)
            # Conservation check across every single simulated path.
            expected_end = open_usable + arr.sum(axis=1) - served_total - expired_total
            cons_err = float(np.max(np.abs(end_usable - expected_end)))
            max_conservation_err = max(max_conservation_err, cons_err)
            min_stock_seen = min(min_stock_seen, float(stock_sorted.min()))
            min_shortage_seen = min(min_shortage_seen, float(shortage_daily.min()))

            any_so = stockout_daily.any(axis=1)
            prob_horizon = float(any_so.mean())
            total_shortage = shortage_daily.sum(axis=1)
            exp_shortage = float(total_shortage.mean())
            p90_shortage = float(np.quantile(total_shortage, 0.90))

            if np.any(any_so):
                first_idx = np.argmax(stockout_daily[any_so], axis=1)  # 0..H-1
                med_idx = int(np.median(first_idx))
                earliest_date = dates[med_idx].strftime("%Y-%m-%d")
            else:
                earliest_date = ""

            exp_7d_dem = float(dem.sum(axis=1).mean())
            exp_daily_dem = exp_7d_dem / float(h_days)
            shortage_ratio = exp_shortage / exp_7d_dem if exp_7d_dem > 0.0 else 0.0
            excess_threshold = excess_cover_days * exp_daily_dem
            exp_excess = float(np.maximum(0.0, end_usable - excess_threshold).mean())
            exp_days_cover = float(open_usable / exp_daily_dem) if exp_daily_dem > 0.0 else 0.0
            risk_class = classify_risk(prob_horizon, shortage_ratio, thresholds=thresholds)

            summary_rows.append(
                {
                    "origin": origin,
                    "outlet_id": outlet_id,
                    "ingredient_id": ing_id,
                    "ingredient_name": name_map[ing_id],
                    "unit": unit_map[ing_id],
                    "opening_available_qty": round(open_avail, 4),
                    "opening_reserved_qty": round(open_res, 4),
                    "opening_usable_qty": round(open_usable, 4),
                    "expected_7d_demand": round(exp_7d_dem, 4),
                    "stockout_prob_horizon": round(prob_horizon, 6),
                    "prob_earliest_in_horizon": round(prob_horizon, 6),
                    "earliest_likely_stockout_date": earliest_date,
                    "expected_shortage_qty": round(exp_shortage, 4),
                    "shortage_p90_qty": round(p90_shortage, 4),
                    "expected_shortage_ratio": round(shortage_ratio, 6),
                    "expected_end_stock": round(float(end_usable.mean()), 4),
                    "expected_excess_stock": round(exp_excess, 4),
                    "expected_expiry_wastage": round(float(expired_total.mean()), 4),
                    "expected_days_of_cover": round(exp_days_cover, 4),
                    "risk_class": risk_class,
                    "is_synthetic": 1,
                }
            )

    diagnostics = {
        "max_conservation_error": max_conservation_err,
        "min_stock_seen": min_stock_seen,
        "min_shortage_seen": min_shortage_seen,
    }
    return pd.DataFrame(summary_rows), pd.DataFrame(daily_rows), diagnostics


def run_risk_estimation(
    *,
    n_sims: int = rc.DEFAULT_N_SIMS,
    seed: int = rc.DEFAULT_SEED,
    use_horizon_scaling: bool = rc.USE_HORIZON_SCALING,
    write_outputs: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Run Stage 3 probabilistic stock-out risk estimation across all 4 origins.

    NEVER reads ``scenario_labels`` or realized planning-week demand.
    """
    rng = np.random.default_rng(seed)

    # Residual analysis (uses validation pool for sampling; backtest only for diagnostics/scaling).
    val_res, _, residual_analysis = load_validation_and_test_residuals()

    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])
    # Explicitly drop actual demand column so risk code NEVER sees planning-week actuals.
    bt = bt.drop(columns=["demand_quantity"], errors="ignore")

    recipes = read_csv_safe(config.RECIPES_CSV)
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    batches = read_csv_safe(config.SIMULATED_DATA_DIR / "inventory_batches.csv")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    deliveries = read_csv_safe(config.SIMULATED_DATA_DIR / "scheduled_deliveries.csv")

    outlet_ids = sorted(bt["outlet_id"].unique().tolist())
    menu_item_ids = sorted(bt["menu_item_id"].unique().tolist())
    ingredient_ids = sorted(ing_meta["ingredient_id"].unique().tolist())

    res_tensor, _ = build_residual_tensor(val_res, outlet_ids, menu_item_ids, value_col="resid_p50")
    recipe_matrix = build_recipe_matrix(recipes, menu_item_ids, ingredient_ids)
    horizon_scales = (
        np.array(rc.MEASURED_HORIZON_DISPERSION_RATIOS, dtype=np.float64)
        if use_horizon_scaling
        else None
    )

    all_summaries: list[pd.DataFrame] = []
    all_daily: list[pd.DataFrame] = []
    diag_list: list[dict[str, float]] = []

    for origin in config.FORECAST_ORIGINS:
        sub = bt.loc[bt["origin"] == pd.Timestamp(origin)].sort_values(["date", "outlet_id", "menu_item_id"])
        dates = sorted(sub["date"].unique().tolist())
        assert len(dates) == rc.HORIZON_DAYS, f"Expected 7 dates for origin {origin}, got {len(dates)}"

        base_p50 = sub["p50"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        active_mask = sub["is_active"].to_numpy(dtype=bool).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))

        _, ing_paths = sample_menu_and_ingredient_demand(
            base_p50,
            active_mask,
            res_tensor,
            recipe_matrix,
            n_sims=n_sims,
            rng=rng,
            horizon_scales=horizon_scales,
            deterministic=False,
        )
        deliv_paths = sample_delivery_arrivals(
            deliveries,
            supplier_items,
            origin=origin,
            dates=dates,
            outlet_ids=outlet_ids,
            ingredient_ids=ingredient_ids,
            n_sims=n_sims,
            rng=rng,
            deterministic=False,
        )
        s_df, d_df, diag = simulate_fefo_inventory(
            origin=origin,
            dates=dates,
            outlet_ids=outlet_ids,
            ingredient_ids=ingredient_ids,
            ingredient_meta=ing_meta,
            opening_batches=batches,
            demand_paths=ing_paths,
            delivery_paths=deliv_paths,
            incoming_transfers=None,
        )
        all_summaries.append(s_df)
        all_daily.append(d_df)
        diag_list.append(diag)

    summary_df = pd.concat(all_summaries, ignore_index=True)
    daily_df = pd.concat(all_daily, ignore_index=True)

    max_err = max(d["max_conservation_error"] for d in diag_list)
    min_stock = min(d["min_stock_seen"] for d in diag_list)
    min_short = min(d["min_shortage_seen"] for d in diag_list)

    metadata: dict[str, Any] = {
        "stage": "Stage 3 — Probabilistic Stock-Out Risk Estimation",
        "seed": seed,
        "n_sims": n_sims,
        "use_horizon_scaling": use_horizon_scaling,
        "horizon_dispersion_ratios": list(rc.MEASURED_HORIZON_DISPERSION_RATIOS) if use_horizon_scaling else [1.0] * rc.HORIZON_DAYS,
        "excess_cover_days": rc.EXCESS_COVER_DAYS,
        "stockout_tolerance": rc.STOCKOUT_TOLERANCE,
        "risk_class_thresholds": rc.RISK_CLASS_THRESHOLDS,
        "row_counts": {
            "stockout_risk_v1": int(len(summary_df)),
            "stockout_risk_daily_v1": int(len(daily_df)),
        },
        "risk_class_counts": {k: int(v) for k, v in summary_df["risk_class"].value_counts().to_dict().items()},
        "simulation_diagnostics": {
            "max_conservation_error": max_err,
            "min_stock_seen": min_stock,
            "min_shortage_seen": min_short,
        },
        "residual_analysis": residual_analysis,
        "disclaimers": [
            config.SYNTHETIC_DATA_NOTE,
            config.HISTORICAL_BACKTEST_NOTE,
            config.REALIZED_WEATHER_NOTE,
            config.RECIPE_ASSUMPTION_NOTE,
            "Stock-out probabilities are simulations on synthetic data, NOT validated real-world probabilities (0 historical stock-outs exist in raw data).",
        ],
    }

    if write_outputs:
        summary_df.to_csv(config.STOCKOUT_RISK_CSV, index=False)
        daily_df.to_csv(config.STOCKOUT_RISK_DAILY_CSV, index=False)
        write_json(residual_analysis, config.RESIDUAL_ANALYSIS_JSON)
        write_json(metadata, config.STOCKOUT_RISK_METADATA_JSON)

        with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
            summary_df.to_sql("stockout_risk_v1", conn, if_exists="replace", index=False)
            daily_df.to_sql("stockout_risk_daily_v1", conn, if_exists="replace", index=False)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_risk_origin_class ON stockout_risk_v1 (origin, risk_class);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_risk_daily_origin_date ON stockout_risk_daily_v1 (origin, date);"
            )
            conn.commit()

        logger.info(
            "Stage 3 risk estimation complete: %d rows, %d daily rows | max_cons_err=%.2e | classes=%s",
            len(summary_df),
            len(daily_df),
            max_err,
            metadata["risk_class_counts"],
        )

    return summary_df, daily_df, metadata


if __name__ == "__main__":
    _, _, meta = run_risk_estimation()
    print("Risk class counts:", meta["risk_class_counts"])
    print("Diagnostics:", meta["simulation_diagnostics"])
