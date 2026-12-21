"""Evaluation & sanity-check suite for Stage 3 stock-out risk estimation.

ISOLATION NOTICE:
- This module is the ONLY place in ``src/`` (besides the Stage 2 simulator/validator)
  permitted to read ``scenario_labels`` or planning-week realized demand for evaluation.
- All outputs are measured results on **synthetic data / historical backtest replay**.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.io_utils import get_logger, read_csv_safe, write_json
from src.inventory import risk_config as rc
from src.inventory.risk import (
    _parse_bool,
    build_recipe_matrix,
    build_residual_tensor,
    load_validation_and_test_residuals,
    sample_delivery_arrivals,
    sample_menu_and_ingredient_demand,
    simulate_fefo_inventory,
)

logger = get_logger("kitcheniq.risk_eval")


def _brier_score(y_true: np.ndarray, y_prob: np.ndarray) -> float:
    return float(np.mean((y_prob - y_true) ** 2))


def _classification_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, float]:
    tp = int(np.sum((y_true == 1) & (y_pred == 1)))
    fp = int(np.sum((y_true == 0) & (y_pred == 1)))
    fn = int(np.sum((y_true == 1) & (y_pred == 0)))
    tn = int(np.sum((y_true == 0) & (y_pred == 0)))
    acc = (tp + tn) / max(1, tp + tn + fp + fn)
    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = 2 * prec * rec / max(1e-12, prec + rec)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "accuracy": round(acc, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
    }


def _reliability_table(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    bin_edges: tuple[float, ...] = rc.RELIABILITY_BIN_EDGES,
) -> pd.DataFrame:
    bins = pd.cut(y_prob, bins=bin_edges, include_lowest=True, right=False)
    df = pd.DataFrame({"bin": bins, "y_true": y_true, "y_prob": y_prob})
    out = (
        df.groupby("bin", observed=False)
        .agg(
            count=("y_true", "size"),
            mean_predicted_prob=("y_prob", "mean"),
            observed_stockout_rate=("y_true", "mean"),
        )
        .reset_index()
    )
    out["bin"] = out["bin"].astype(str)
    out["calibration_gap_obs_minus_pred"] = out["observed_stockout_rate"] - out["mean_predicted_prob"]
    return out


def evaluate_risk_predictions(
    risk_summary: pd.DataFrame | None = None,
    risk_daily: pd.DataFrame | None = None,
    *,
    write_outputs: bool = True,
) -> tuple[dict[str, Any], pd.DataFrame, pd.DataFrame]:
    """Compare Stage 3 predicted probabilities against realized December replay."""
    if risk_summary is None:
        risk_summary = read_csv_safe(config.STOCKOUT_RISK_CSV)
    if risk_daily is None:
        risk_daily = read_csv_safe(config.STOCKOUT_RISK_DAILY_CSV)

    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])
    recipes = read_csv_safe(config.RECIPES_CSV)
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    batches = read_csv_safe(config.SIMULATED_DATA_DIR / "inventory_batches.csv")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    deliveries = read_csv_safe(config.SIMULATED_DATA_DIR / "scheduled_deliveries.csv")
    # scenario_labels read ONLY here for internal consistency sanity check.
    scenario_labels = read_csv_safe(config.SIMULATED_DATA_DIR / "scenario_labels.csv")

    outlet_ids = sorted(bt["outlet_id"].unique().tolist())
    menu_item_ids = sorted(bt["menu_item_id"].unique().tolist())
    ingredient_ids = sorted(ing_meta["ingredient_id"].unique().tolist())
    recipe_matrix = build_recipe_matrix(recipes, menu_item_ids, ingredient_ids)
    dummy_res = np.zeros((rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids)), dtype=np.float64)
    dummy_rng = np.random.default_rng(0)

    realized_summaries: list[pd.DataFrame] = []
    realized_dailies: list[pd.DataFrame] = []
    det_summaries: list[pd.DataFrame] = []

    for origin in config.FORECAST_ORIGINS:
        sub = bt.loc[bt["origin"] == pd.Timestamp(origin)].sort_values(["date", "outlet_id", "menu_item_id"])
        dates = sorted(sub["date"].unique().tolist())
        actual_dem = sub["demand_quantity"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        p50_dem = sub["p50"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        active_mask = sub["is_active"].to_numpy(dtype=bool).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))

        det_deliv = sample_delivery_arrivals(
            deliveries,
            supplier_items,
            origin=origin,
            dates=dates,
            outlet_ids=outlet_ids,
            ingredient_ids=ingredient_ids,
            n_sims=1,
            rng=dummy_rng,
            deterministic=True,
        )

        # Realized replay (actual demand + stored scheduled deliveries).
        _, real_ing = sample_menu_and_ingredient_demand(
            actual_dem, active_mask, dummy_res, recipe_matrix, n_sims=1, rng=dummy_rng, deterministic=True
        )
        r_sum, r_day, _ = simulate_fefo_inventory(
            origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            ingredient_meta=ing_meta, opening_batches=batches, demand_paths=real_ing, delivery_paths=det_deliv,
        )
        realized_summaries.append(r_sum)
        realized_dailies.append(r_day)

        # Simple deterministic p50 baseline (same scheduled deliveries, zero demand variance).
        _, p50_ing = sample_menu_and_ingredient_demand(
            p50_dem, active_mask, dummy_res, recipe_matrix, n_sims=1, rng=dummy_rng, deterministic=True
        )
        d_sum, _, _ = simulate_fefo_inventory(
            origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            ingredient_meta=ing_meta, opening_batches=batches, demand_paths=p50_ing, delivery_paths=det_deliv,
        )
        det_summaries.append(d_sum)

    real_df = pd.concat(realized_summaries, ignore_index=True)
    real_day_df = pd.concat(realized_dailies, ignore_index=True)
    det_df = pd.concat(det_summaries, ignore_index=True)

    # Merge MC predicted, deterministic baseline, and realized replay on (origin, outlet_id, ingredient_id).
    keys = ["origin", "outlet_id", "ingredient_id"]
    merged = (
        risk_summary[keys + ["stockout_prob_horizon", "expected_shortage_qty", "risk_class"]]
        .merge(
            real_df[keys + ["stockout_prob_horizon", "expected_shortage_qty"]].rename(
                columns={"stockout_prob_horizon": "observed_stockout", "expected_shortage_qty": "observed_shortage_qty"}
            ),
            on=keys,
            validate="one_to_one",
        )
        .merge(
            det_df[keys + ["stockout_prob_horizon", "expected_shortage_qty"]].rename(
                columns={"stockout_prob_horizon": "det_p50_stockout", "expected_shortage_qty": "det_p50_shortage_qty"}
            ),
            on=keys,
            validate="one_to_one",
        )
    )

    y_true = merged["observed_stockout"].to_numpy(dtype=float)
    y_mc = merged["stockout_prob_horizon"].to_numpy(dtype=float)
    y_det = merged["det_p50_stockout"].to_numpy(dtype=float)

    brier_mc = _brier_score(y_true, y_mc)
    brier_det = _brier_score(y_true, y_det)
    reliability_df = _reliability_table(y_true, y_mc)

    # Daily Brier scores across horizons 1..7.
    day_merged = risk_daily.merge(
        real_day_df[["origin", "outlet_id", "ingredient_id", "date", "stockout_prob_day"]].rename(
            columns={"stockout_prob_day": "observed_stockout_day"}
        ),
        on=["origin", "outlet_id", "ingredient_id", "date"],
        validate="one_to_one",
    )
    brier_by_horizon = {
        int(h): round(_brier_score(g["observed_stockout_day"].to_numpy(), g["stockout_prob_day"].to_numpy()), 4)
        for h, g in day_merged.groupby("horizon")
    }

    # Check simulated demand-interval bias & coverage against realized December backtest.
    val_res, _, _ = load_validation_and_test_residuals()
    res_tensor, _ = build_residual_tensor(val_res, outlet_ids, menu_item_ids, value_col="resid_p50")
    h_scales = np.array(rc.MEASURED_HORIZON_DISPERSION_RATIOS, dtype=np.float64)
    rng_cov = np.random.default_rng(rc.DEFAULT_SEED)
    cov_flags: list[np.ndarray] = []
    below_flags: list[np.ndarray] = []
    above_flags: list[np.ndarray] = []
    sim_biases: list[np.ndarray] = []
    for origin in config.FORECAST_ORIGINS:
        sub = bt.loc[bt["origin"] == pd.Timestamp(origin)].sort_values(["date", "outlet_id", "menu_item_id"])
        p50 = sub["p50"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        act = sub["demand_quantity"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        am = sub["is_active"].to_numpy(dtype=bool).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        ip, _ = sample_menu_and_ingredient_demand(
            p50, am, res_tensor, recipe_matrix, n_sims=500, rng=rng_cov, horizon_scales=h_scales
        )
        lo = np.quantile(ip, 0.10, axis=0)
        hi = np.quantile(ip, 0.90, axis=0)
        med = np.quantile(ip, 0.50, axis=0)
        cov_flags.append(((act >= lo) & (act <= hi))[am])
        below_flags.append((act < lo)[am])
        above_flags.append((act > hi)[am])
        sim_biases.append((med - act)[am])  # negative means sim under-predicts actual!

    cov_all = np.concatenate(cov_flags)
    below_all = np.concatenate(below_flags)
    above_all = np.concatenate(above_flags)
    bias_all = np.concatenate(sim_biases)

    # Sanity check by synthetic scenario_type (internal consistency check ONLY).
    by_scen = (
        merged.merge(
            scenario_labels.rename(columns={"snapshot_origin": "origin"})[keys + ["scenario_type"]],
            on=keys,
            validate="one_to_one",
        )
        .groupby("scenario_type", as_index=False)
        .agg(
            count=("origin", "size"),
            mean_predicted_prob=("stockout_prob_horizon", "mean"),
            observed_stockout_rate=("observed_stockout", "mean"),
            mean_predicted_shortage=("expected_shortage_qty", "mean"),
            mean_observed_shortage=("observed_shortage_qty", "mean"),
        )
        .sort_values("mean_predicted_prob", ascending=False)
    )

    obs_rate = float(y_true.mean())
    pred_mean = float(y_mc.mean())
    eval_summary: dict[str, Any] = {
        "n_cases": int(len(merged)),
        "observed_stockout_rate": round(obs_rate, 4),
        "mean_mc_predicted_prob": round(pred_mean, 4),
        "mean_prob_bias_pred_minus_obs": round(pred_mean - obs_rate, 4),
        "risk_underestimated": bool(pred_mean < obs_rate),
        "mean_mc_expected_shortage": round(float(merged["expected_shortage_qty"].mean()), 4),
        "mean_observed_shortage": round(float(merged["observed_shortage_qty"].mean()), 4),
        "brier_score_mc": round(brier_mc, 4),
        "brier_score_det_p50_baseline": round(brier_det, 4),
        "brier_score_by_horizon": brier_by_horizon,
        "mc_at_0_5_threshold": _classification_metrics(y_true, (y_mc >= 0.50).astype(float)),
        "mc_at_0_2_threshold": _classification_metrics(y_true, (y_mc >= 0.20).astype(float)),
        "det_p50_baseline": _classification_metrics(y_true, y_det),
        "simulated_item_p10_p90_vs_actual": {
            "coverage_pct": round(float(100.0 * cov_all.mean()), 2),
            "below_p10_pct": round(float(100.0 * below_all.mean()), 2),
            "above_p90_pct": round(float(100.0 * above_all.mean()), 2),
            "median_minus_actual_bias": round(float(bias_all.mean()), 4),
        },
        "disclaimers": [
            config.SYNTHETIC_DATA_NOTE,
            config.HISTORICAL_BACKTEST_NOTE,
            config.REALIZED_WEATHER_NOTE,
            config.RECIPE_ASSUMPTION_NOTE,
            "Scenario breakdown uses synthetic scenario_labels generated by design: checks internal consistency, NOT real-world validity.",
        ],
    }

    if write_outputs:
        write_json(eval_summary, config.RISK_EVALUATION_JSON)
        reliability_df.to_csv(config.RISK_RELIABILITY_CSV, index=False)
        by_scen.to_csv(config.RISK_BY_SCENARIO_CSV, index=False)
        logger.info(
            "Stage 3 eval complete: obs_rate=%.3f, pred_mean=%.3f, brier_mc=%.4f vs brier_det=%.4f",
            obs_rate, pred_mean, brier_mc, brier_det,
        )

    return eval_summary, reliability_df, by_scen


if __name__ == "__main__":
    summary, rel, scen = evaluate_risk_predictions()
    print("=== EVALUATION SUMMARY ===")
    for k, v in summary.items():
        if k != "disclaimers":
            print(f"  {k}: {v}")
    print("\n=== RELIABILITY TABLE ===")
    print(rel.to_string(index=False))
    print("\n=== BY SCENARIO (INTERNAL CONSISTENCY ONLY) ===")
    print(scen.to_string(index=False))
