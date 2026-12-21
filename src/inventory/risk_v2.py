"""Stage 3b runner: execute unchanged Stage 3 risk engine on warm-up v2 state."""

from __future__ import annotations

import sqlite3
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

logger = get_logger("kitcheniq.risk_v2")


def run_risk_estimation_v2(
    *,
    n_sims: int = rc.DEFAULT_N_SIMS,
    seed: int = rc.DEFAULT_SEED,
    use_horizon_scaling: bool = rc.USE_HORIZON_SCALING,
    write_outputs: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Run exact same Stage 3 risk method & seed on Stage 3b warm-up v2 tables.

    NEVER reads ``scenario_labels_v2`` or realized planning-week demand.
    """
    rng = np.random.default_rng(seed)
    val_res, _, residual_analysis = load_validation_and_test_residuals()

    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    bt["is_active"] = _parse_bool(bt["is_active"])
    bt = bt.drop(columns=["demand_quantity"], errors="ignore")

    recipes = read_csv_safe(config.RECIPES_CSV)
    ing_meta = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").sort_values("ingredient_id")
    batches = read_csv_safe(config.SIMULATED_DATA_DIR / "inventory_batches_v2.csv")
    supplier_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    deliveries = read_csv_safe(config.SIMULATED_DATA_DIR / "scheduled_deliveries_v2.csv")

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
        base_p50 = sub["p50"].to_numpy(dtype=np.float64).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))
        active_mask = sub["is_active"].to_numpy(dtype=bool).reshape(rc.HORIZON_DAYS, len(outlet_ids), len(menu_item_ids))

        _, ing_paths = sample_menu_and_ingredient_demand(
            base_p50, active_mask, res_tensor, recipe_matrix,
            n_sims=n_sims, rng=rng, horizon_scales=horizon_scales, deterministic=False,
        )
        deliv_paths = sample_delivery_arrivals(
            deliveries, supplier_items, origin=origin, dates=dates,
            outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            n_sims=n_sims, rng=rng, deterministic=False,
        )
        s_df, d_df, diag = simulate_fefo_inventory(
            origin=origin, dates=dates, outlet_ids=outlet_ids, ingredient_ids=ingredient_ids,
            ingredient_meta=ing_meta, opening_batches=batches,
            demand_paths=ing_paths, delivery_paths=deliv_paths, incoming_transfers=None,
        )
        all_summaries.append(s_df)
        all_daily.append(d_df)
        diag_list.append(diag)

    summary_df = pd.concat(all_summaries, ignore_index=True)
    daily_df = pd.concat(all_daily, ignore_index=True)

    metadata: dict[str, Any] = {
        "stage": "Stage 3b — Probabilistic Stock-Out Risk Estimation on Warm-Up v2",
        "seed": seed,
        "n_sims": n_sims,
        "use_horizon_scaling": use_horizon_scaling,
        "row_counts": {
            "stockout_risk_v2": int(len(summary_df)),
            "stockout_risk_daily_v2": int(len(daily_df)),
        },
        "risk_class_counts": {k: int(v) for k, v in summary_df["risk_class"].value_counts().to_dict().items()},
        "simulation_diagnostics": {
            "max_conservation_error": max(d["max_conservation_error"] for d in diag_list),
            "min_stock_seen": min(d["min_stock_seen"] for d in diag_list),
            "min_shortage_seen": min(d["min_shortage_seen"] for d in diag_list),
        },
        "residual_method": residual_analysis["chosen_method"],
        "disclaimers": [
            config.SYNTHETIC_DATA_NOTE,
            config.HISTORICAL_BACKTEST_NOTE,
            config.REALIZED_WEATHER_NOTE,
            config.RECIPE_ASSUMPTION_NOTE,
            "v1 tables preserved untouched as stress_test_v1.",
        ],
    }

    if write_outputs:
        summary_df.to_csv(config.PROCESSED_DATA_DIR / "stockout_risk_v2.csv", index=False)
        daily_df.to_csv(config.PROCESSED_DATA_DIR / "stockout_risk_daily_v2.csv", index=False)
        write_json(metadata, config.PROCESSED_DATA_DIR / "stockout_risk_metadata_v2.json")
        with sqlite3.connect(config.SIMULATED_SQLITE_PATH) as conn:
            summary_df.to_sql("stockout_risk_v2", conn, if_exists="replace", index=False)
            daily_df.to_sql("stockout_risk_daily_v2", conn, if_exists="replace", index=False)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_risk_v2_origin_class ON stockout_risk_v2 (origin, risk_class);")
            conn.commit()
        logger.info(
            "Stage 3b risk v2 complete: %d rows | max_cons_err=%.2e | classes=%s",
            len(summary_df),
            metadata["simulation_diagnostics"]["max_conservation_error"],
            metadata["risk_class_counts"],
        )

    return summary_df, daily_df, metadata


if __name__ == "__main__":
    _, _, meta = run_risk_estimation_v2()
    print("Risk v2 class counts:", meta["risk_class_counts"])
    print("Diagnostics:", meta["simulation_diagnostics"])
