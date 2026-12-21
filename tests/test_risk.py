"""Unit, conservation, monotonicity, reproducibility, and isolation tests for Stage 3."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src import config
from src.io_utils import read_csv_safe
from src.inventory.risk import (
    build_recipe_matrix,
    classify_risk,
    run_risk_estimation,
    sample_menu_and_ingredient_demand,
    simulate_fefo_inventory,
)


def _mini_fixture() -> tuple[list[pd.Timestamp], list[str], list[str], pd.DataFrame, pd.DataFrame]:
    dates = list(pd.date_range("2025-12-22", periods=3, freq="D"))
    outlets = ["OUT01"]
    ings = ["ING017"]
    ing_meta = pd.DataFrame(
        {
            "ingredient_id": ["ING017"],
            "ingredient_name": ["Paneer"],
            "unit": ["kg"],
            "shelf_life_days": [6],
        }
    )
    batches = pd.DataFrame(
        {
            "snapshot_origin": ["2025-12-21"],
            "outlet_id": ["OUT01"],
            "ingredient_id": ["ING017"],
            "batch_id": ["B1"],
            "available_qty": [20.0],
            "reserved_qty": [2.0],
            "available_to_use_qty": [18.0],
            "expiry_date": ["2025-12-25"],
        }
    )
    return dates, outlets, ings, ing_meta, batches


def test_degenerate_zero_variance_exact_0_or_1_and_hand_calc() -> None:
    """Zero demand variance + fixed delivery gives exact 0/1 probs matching hand calculation."""
    dates, outlets, ings, ing_meta, batches = _mini_fixture()
    # Day 0: start 18 + deliver 0 - dem 10 = 8
    # Day 1: 8 + deliver 5 - dem 10 = 3
    # Day 2: 3 + deliver 0 - dem 10 = 0 (shortage 7!)
    demand = np.zeros((20, 3, 1, 1))
    demand[:, :, 0, 0] = 10.0
    delivery = np.zeros((20, 3, 1, 1))
    delivery[:, 1, 0, 0] = 5.0

    summary, daily, diag = simulate_fefo_inventory(
        origin="2025-12-21",
        dates=dates,
        outlet_ids=outlets,
        ingredient_ids=ings,
        ingredient_meta=ing_meta,
        opening_batches=batches,
        demand_paths=demand,
        delivery_paths=delivery,
    )
    row = summary.iloc[0]
    assert row["stockout_prob_horizon"] == 1.0
    assert row["expected_shortage_qty"] == pytest.approx(7.0, abs=1e-12)
    assert row["expected_end_stock"] == pytest.approx(0.0, abs=1e-12)
    assert row["earliest_likely_stockout_date"] == "2025-12-24"
    assert daily["stockout_prob_day"].tolist() == [0.0, 0.0, 1.0]
    assert diag["max_conservation_error"] < 1e-12

    # Now give enough opening stock so zero stock-out occurs -> exact 0.0
    rich_batches = batches.assign(available_qty=40.0, reserved_qty=2.0, available_to_use_qty=38.0)
    summary_ok, daily_ok, diag_ok = simulate_fefo_inventory(
        origin="2025-12-21",
        dates=dates,
        outlet_ids=outlets,
        ingredient_ids=ings,
        ingredient_meta=ing_meta,
        opening_batches=rich_batches,
        demand_paths=demand,
        delivery_paths=delivery,
    )
    assert summary_ok.iloc[0]["stockout_prob_horizon"] == 0.0
    assert summary_ok.iloc[0]["expected_end_stock"] == pytest.approx(13.0, abs=1e-12)
    assert daily_ok["stockout_prob_day"].tolist() == [0.0, 0.0, 0.0]
    assert diag_ok["max_conservation_error"] < 1e-12


def test_monotonicity_demand_and_opening_stock() -> None:
    """Higher demand never lowers stock-out prob; higher opening stock never raises it."""
    dates, outlets, ings, ing_meta, batches = _mini_fixture()
    rng = np.random.default_rng(123)
    base_dem = np.maximum(0.0, rng.normal(7.0, 3.0, size=(200, 3, 1, 1)))
    high_dem = base_dem + 4.0
    zero_deliv = np.zeros_like(base_dem)

    s_base, _, _ = simulate_fefo_inventory(
        origin="2025-12-21", dates=dates, outlet_ids=outlets, ingredient_ids=ings,
        ingredient_meta=ing_meta, opening_batches=batches, demand_paths=base_dem, delivery_paths=zero_deliv,
    )
    s_high_dem, _, _ = simulate_fefo_inventory(
        origin="2025-12-21", dates=dates, outlet_ids=outlets, ingredient_ids=ings,
        ingredient_meta=ing_meta, opening_batches=batches, demand_paths=high_dem, delivery_paths=zero_deliv,
    )
    big_batches = batches.assign(available_qty=32.0, reserved_qty=2.0, available_to_use_qty=30.0)
    s_big_stock, _, _ = simulate_fefo_inventory(
        origin="2025-12-21", dates=dates, outlet_ids=outlets, ingredient_ids=ings,
        ingredient_meta=ing_meta, opening_batches=big_batches, demand_paths=base_dem, delivery_paths=zero_deliv,
    )

    assert s_high_dem.iloc[0]["stockout_prob_horizon"] >= s_base.iloc[0]["stockout_prob_horizon"]
    assert s_big_stock.iloc[0]["stockout_prob_horizon"] <= s_base.iloc[0]["stockout_prob_horizon"]


def test_conservation_non_negativity_and_expiry() -> None:
    """Conservation holds exactly even with expiring batches; stock and shortage stay >= 0."""
    dates, outlets, ings, ing_meta, _ = _mini_fixture()
    # Batch 1 expires on day 1 (expiry_date 2025-12-22 < 2025-12-23!)
    batches = pd.DataFrame(
        {
            "snapshot_origin": ["2025-12-21", "2025-12-21"],
            "outlet_id": ["OUT01", "OUT01"],
            "ingredient_id": ["ING017", "ING017"],
            "batch_id": ["OLD", "NEW"],
            "available_qty": [10.0, 10.0],
            "reserved_qty": [0.0, 0.0],
            "available_to_use_qty": [10.0, 10.0],
            "expiry_date": ["2025-12-22", "2025-12-28"],
        }
    )
    dem = np.zeros((50, 3, 1, 1))
    dem[:, 0, 0, 0] = 4.0  # 6.0 left of OLD expires at start of day 1!
    dem[:, 1, 0, 0] = 8.0
    dem[:, 2, 0, 0] = 5.0
    deliv = np.zeros_like(dem)

    summary, _, diag = simulate_fefo_inventory(
        origin="2025-12-21", dates=dates, outlet_ids=outlets, ingredient_ids=ings,
        ingredient_meta=ing_meta, opening_batches=batches, demand_paths=dem, delivery_paths=deliv,
    )
    assert diag["max_conservation_error"] < 1e-12
    assert diag["min_stock_seen"] >= 0.0
    assert diag["min_shortage_seen"] >= 0.0
    assert summary.iloc[0]["expected_expiry_wastage"] == pytest.approx(6.0, abs=1e-12)
    assert summary.iloc[0]["expected_shortage_qty"] == pytest.approx(3.0, abs=1e-12)
    assert summary.iloc[0]["expected_end_stock"] == pytest.approx(0.0, abs=1e-12)


def test_deterministic_paneer_conversion_inside_risk_sampler() -> None:
    """50 servings of Paneer Butter Masala -> 7.5 kg Paneer inside simulation sampler."""
    recipes = read_csv_safe(config.RECIPES_CSV)
    pbm_id = recipes.loc[recipes["menu_item_name"] == "Paneer Butter Masala", "menu_item_id"].iloc[0]
    menu_ids = [pbm_id]
    ing_ids = ["ING017"]  # Paneer
    recipe_mat = build_recipe_matrix(recipes, menu_ids, ing_ids)

    base_p50 = np.array([[[50.0]]])  # (H=1, O=1, M=1)
    active = np.array([[[True]]])
    dummy_res = np.zeros((1, 1, 1))
    _, ing_paths = sample_menu_and_ingredient_demand(
        base_p50, active, dummy_res, recipe_mat,
        n_sims=10, rng=np.random.default_rng(0), deterministic=True,
    )
    assert np.allclose(ing_paths, 7.5, atol=1e-12)


def test_reproducibility_same_vs_different_seed() -> None:
    """Same seed produces identical risk outputs; different seed produces different values."""
    s1, _, _ = run_risk_estimation(n_sims=200, seed=42, write_outputs=False)
    s2, _, _ = run_risk_estimation(n_sims=200, seed=42, write_outputs=False)
    s3, _, _ = run_risk_estimation(n_sims=200, seed=99, write_outputs=False)
    pd.testing.assert_frame_equal(s1, s2)
    assert not s1["expected_shortage_qty"].equals(s3["expected_shortage_qty"])


def test_saved_risk_outputs_valid_and_non_negative() -> None:
    """Persisted Stage 3 CSVs have expected dimensions, bounds, and risk classes."""
    risk = read_csv_safe(config.STOCKOUT_RISK_CSV)
    daily = read_csv_safe(config.STOCKOUT_RISK_DAILY_CSV)
    assert len(risk) == 620
    assert len(daily) == 620 * 7
    assert ((risk["stockout_prob_horizon"] >= 0.0) & (risk["stockout_prob_horizon"] <= 1.0)).all()
    assert (risk["expected_shortage_qty"] >= 0.0).all()
    assert (risk["expected_end_stock"] >= 0.0).all()
    assert (risk["expected_expiry_wastage"] >= 0.0).all()
    assert set(risk["risk_class"]).issubset({"critical", "high", "medium", "low"})
    # Verify risk classification combines probability and shortage size
    assert classify_risk(0.30, 0.15) == "critical"
    assert classify_risk(0.30, 0.02) == "high"
    assert classify_risk(0.01, 0.03) == "medium"
    assert classify_risk(0.01, 0.005) == "low"
