"""Unit and integration tests for KitchenIQ recipe validation and demand conversion."""

from __future__ import annotations

import pandas as pd
import pytest

from src import config
from src.io_utils import read_csv_safe
from src.inventory.recipes import (
    compare_recipes_to_ingredient_tags,
    compute_ingredient_demand,
    validate_forecasts,
    validate_ingredients_master,
    validate_recipes,
)


def _load_masters() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    raw = read_csv_safe(
        config.RAW_SALES_CSV,
        usecols=["menu_item_id", "menu_item_name", "ingredient_tags"],
    )
    menu = raw[["menu_item_id", "menu_item_name", "ingredient_tags"]].drop_duplicates()
    ingredients = read_csv_safe(config.INGREDIENTS_CSV)
    recipes = read_csv_safe(config.RECIPES_CSV)
    return menu, ingredients, recipes


def test_paneer_butter_masala_deterministic_50_servings() -> None:
    """50 servings of Paneer Butter Masala must require exactly 7.5 kg paneer (150 g/serving)."""
    menu, ingredients, recipes = _load_masters()
    validate_recipes(recipes, menu[["menu_item_id", "menu_item_name"]], ingredients)

    pbm_id = menu.loc[menu["menu_item_name"] == "Paneer Butter Masala", "menu_item_id"].iloc[0]
    pbm_paneer_qty = recipes.loc[
        (recipes["menu_item_id"] == pbm_id) & (recipes["ingredient_name"] == "Paneer"),
        "qty_per_serving",
    ].iloc[0]
    assert pbm_paneer_qty == pytest.approx(0.150, abs=1e-12)

    forecasts = pd.DataFrame(
        {
            "origin": [pd.Timestamp("2025-12-21")],
            "date": [pd.Timestamp("2025-12-22")],
            "outlet_id": ["OUT01"],
            "menu_item_id": [pbm_id],
            "is_active": [True],
            "point": [50.0],
            "p10": [40.0],
            "p50": [50.0],
            "p90": [60.0],
        }
    )
    detail, daily, weekly = compute_ingredient_demand(
        forecasts, recipes, enforce_backtest_window=True
    )

    paneer_daily = daily.loc[daily["ingredient_name"] == "Paneer"].iloc[0]
    assert paneer_daily["unit"] == "kg"
    assert paneer_daily["point_qty"] == pytest.approx(7.5, abs=1e-12)
    assert paneer_daily["scenario_low"] == pytest.approx(6.0, abs=1e-12)
    assert paneer_daily["scenario_central"] == pytest.approx(7.5, abs=1e-12)
    assert paneer_daily["scenario_high"] == pytest.approx(9.0, abs=1e-12)

    paneer_weekly = weekly.loc[weekly["ingredient_name"] == "Paneer"].iloc[0]
    assert paneer_weekly["scenario_central"] == pytest.approx(7.5, abs=1e-12)
    assert len(detail) == len(recipes.loc[recipes["menu_item_id"] == pbm_id])


def test_real_masters_and_backtest_pass_validation() -> None:
    """Actual project CSVs pass all Stage 1 validation and backtest window checks."""
    menu, ingredients, recipes = _load_masters()
    valid_ing = validate_ingredients_master(ingredients)
    assert len(valid_ing) == 31
    assert valid_ing["ingredient_id"].is_unique

    valid_rec = validate_recipes(recipes, menu[["menu_item_id", "menu_item_name"]], valid_ing)
    assert valid_rec["menu_item_id"].nunique() == config.EXPECTED_MENU_ITEM_COUNT

    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    detail, daily, weekly = compute_ingredient_demand(
        bt, valid_rec, enforce_backtest_window=True
    )
    assert not daily.empty and not weekly.empty
    assert {"scenario_low", "scenario_central", "scenario_high"}.issubset(daily.columns)
    assert not {"p10", "p50", "p90"}.intersection(daily.columns)
    assert daily["date"].min() == pd.Timestamp(config.BACKTEST_START_DATE)
    assert daily["date"].max() == pd.Timestamp(config.BACKTEST_END_DATE)
    assert weekly["origin"].nunique() == 4
    assert len(detail) == 3500 * 5  # Check exact mean 5 ingredients/item = 125/25


def test_inactive_and_zero_demand_handling() -> None:
    """Inactive items with zero demand produce zero ingredient quantities without errors."""
    _, _, recipes = _load_masters()
    forecasts = pd.DataFrame(
        {
            "origin": [pd.Timestamp("2025-12-21")],
            "date": [pd.Timestamp("2025-12-22")],
            "outlet_id": ["OUT05"],
            "menu_item_id": ["M23"],
            "is_active": [False],
            "point": [0.0],
            "p10": [0.0],
            "p50": [0.0],
            "p90": [0.0],
        }
    )
    _, daily, weekly = compute_ingredient_demand(forecasts, recipes)
    assert (daily[["point_qty", "scenario_low", "scenario_central", "scenario_high"]] == 0.0).all().all()
    assert (weekly[["point_qty", "scenario_low", "scenario_central", "scenario_high"]] == 0.0).all().all()


def test_rejects_bad_inputs() -> None:
    """Validation rejects duplicate keys, negatives, quantile crossings, and out-of-window dates."""
    menu, ingredients, recipes = _load_masters()

    # Duplicate recipe pair
    dup_rec = pd.concat([recipes, recipes.iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError, match="Duplicate"):
        validate_recipes(dup_rec, menu[["menu_item_id", "menu_item_name"]], ingredients)

    # Quantile crossing
    bad_q = pd.DataFrame(
        {
            "origin": ["2025-12-21"],
            "date": ["2025-12-22"],
            "outlet_id": ["OUT01"],
            "menu_item_id": ["M01"],
            "point": [10.0],
            "p10": [15.0],
            "p50": [10.0],
            "p90": [20.0],
        }
    )
    with pytest.raises(ValueError, match="Quantile crossing"):
        validate_forecasts(bad_q)

    # Negative forecast
    bad_neg = bad_q.assign(p10=-1.0, p50=5.0, p90=10.0)
    with pytest.raises(ValueError, match="negative"):
        validate_forecasts(bad_neg)

    # Inactive row with non-zero forecast
    bad_inactive = bad_q.assign(p10=5.0, p50=10.0, p90=15.0, is_active=False)
    with pytest.raises(ValueError, match="inactive"):
        validate_forecasts(bad_inactive)

    # Date beyond 2025-12-28 (no extrapolation)
    bad_date = bad_q.assign(date="2025-12-29", p10=5.0, p50=10.0, p90=15.0)
    with pytest.raises(ValueError, match="outside expected backtest window"):
        validate_forecasts(bad_date, enforce_backtest_window=True)


def test_safe_csv_reader_preserves_none_literal() -> None:
    """Safe CSV reader preserves literal 'None' strings instead of turning them into NaN."""
    raw = read_csv_safe(
        config.RAW_SALES_CSV,
        usecols=["festival_name", "promotion_id", "event_name"],
    )
    assert raw["festival_name"].isna().sum() == 0
    assert (raw["festival_name"] == "None").sum() == 81000
    assert (raw["promotion_id"] == "None").sum() == 81802
    assert (raw["event_name"] == "None").sum() == 85575


def test_recipe_tag_comparison_covers_all_25_items() -> None:
    """D7 comparison produces exactly one diagnostic row per menu item."""
    menu, _, recipes = _load_masters()
    cmp_df = compare_recipes_to_ingredient_tags(recipes, menu)
    assert len(cmp_df) == config.EXPECTED_MENU_ITEM_COUNT
    assert cmp_df["menu_item_id"].is_unique
    assert (cmp_df["status"] == "mismatch").any()
