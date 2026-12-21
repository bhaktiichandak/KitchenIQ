"""Recipe validation, tag auditing, and deterministic ingredient demand calculations.

All quantities in ``recipes.csv`` are illustrative synthetic assumptions (kg or L per
serving). ``scenario_low``, ``scenario_central``, and ``scenario_high`` represent summed
menu-item planning scenarios, NOT calibrated joint ingredient quantiles.
"""

from __future__ import annotations

from typing import Iterable

import numpy as np
import pandas as pd

from src.config import (
    ALLOWED_INGREDIENT_UNITS,
    BACKTEST_END_DATE,
    BACKTEST_START_DATE,
    EXPECTED_MENU_ITEM_COUNT,
)

# Canonical mapping from raw ``ingredient_tags`` tokens to recipe ingredient names.
# Used ONLY for diagnostic comparison against ``recipes.csv`` (finding D7).
# ``recipes.csv`` remains the single source of truth for demand calculations.
RAW_TAG_SYNONYMS: dict[str, set[str]] = {
    "basmati_rice": {"Rice"},
    "black_lentil": {"Black lentils"},
    "butter": {"Butter"},
    "cabbage": {"Cabbage"},
    "capsicum": {"Bell pepper"},
    "carrot": {"Carrot"},
    "chicken": {"Chicken"},
    "coffee": {"Coffee"},
    "corn_flour": {"Corn flour"},
    "cream": {"Cream"},
    "cumin": {"Cumin"},
    "curd": {"Yogurt"},
    "kidney_beans": {"Kidney beans"},
    "milk": {"Milk"},
    "milk_solids": {"Milk powder"},
    "noodles": {"Noodles"},
    "oil": {"Oil"},
    "onion": {"Onion"},
    "paneer": {"Paneer"},
    "potato": {"Potato"},
    "rice": {"Rice"},
    "soy_sauce": {"Soy sauce"},
    "spices": {"Spice mix"},
    "sugar": {"Sugar"},
    "tea_leaves": {"Tea"},
    "tomato": {"Tomato"},
    "toor_dal": {"Toor dal"},
    "wheat_flour": {"Wheat flour"},
    "yeast": {"Yeast"},
}

# Coarse tags in raw data that expand into multiple recipe ingredients (flagged explicitly).
COARSE_TAG_EXPANSIONS: dict[str, set[str]] = {
    "rice_batter": {"Rice", "Urad dal"},
    "mixed_vegetables": {"Carrot", "Peas", "Cabbage", "Tomato", "Onion"},
}


def validate_ingredients_master(
    ingredients: pd.DataFrame,
    allowed_units: Iterable[str] = ALLOWED_INGREDIENT_UNITS,
) -> pd.DataFrame:
    """Validate ingredient master table integrity.

    Checks required columns, non-null values, unique ``ingredient_id``,
    unique ``ingredient_name``, and allowed units (``kg`` or ``L``).
    """
    required = {"ingredient_id", "ingredient_name", "unit"}
    missing = required - set(ingredients.columns)
    if missing:
        raise ValueError(f"ingredients master missing columns: {sorted(missing)}")
    if ingredients.empty:
        raise ValueError("ingredients master is empty.")
    if ingredients[list(required)].isna().any().any():
        raise ValueError("ingredients master contains null values in required columns.")
    if not ingredients["ingredient_id"].is_unique:
        dups = ingredients.loc[ingredients["ingredient_id"].duplicated(), "ingredient_id"].tolist()
        raise ValueError(f"Duplicate ingredient_id values: {dups}")
    if not ingredients["ingredient_name"].is_unique:
        dups = ingredients.loc[
            ingredients["ingredient_name"].duplicated(), "ingredient_name"
        ].tolist()
        raise ValueError(f"Duplicate ingredient_name values: {dups}")

    allowed = set(allowed_units)
    bad_units = sorted(set(ingredients["unit"]) - allowed)
    if bad_units:
        raise ValueError(f"Invalid ingredient units {bad_units}; allowed={sorted(allowed)}")

    return ingredients.copy()


def validate_recipes(
    recipes: pd.DataFrame,
    menu: pd.DataFrame,
    ingredients: pd.DataFrame,
    expected_menu_count: int = EXPECTED_MENU_ITEM_COUNT,
) -> pd.DataFrame:
    """Validate recipe table against menu and ingredient master tables.

    Enforces:
    - All required columns present and non-null.
    - All menu items (expected ``25``) have at least one recipe ingredient.
    - No orphan ``menu_item_id`` or ``ingredient_id`` values.
    - Unique ``(menu_item_id, ingredient_id)`` pairs.
    - Strictly positive ``qty_per_serving``.
    - Unit consistency with ``ingredients`` master table.
    """
    required = {
        "menu_item_id",
        "menu_item_name",
        "ingredient_id",
        "ingredient_name",
        "qty_per_serving",
        "unit",
    }
    missing = required - set(recipes.columns)
    if missing:
        raise ValueError(f"recipes table missing columns: {sorted(missing)}")
    if recipes.empty:
        raise ValueError("recipes table is empty.")
    if recipes[list(required)].isna().any().any():
        raise ValueError("recipes table contains null values in required columns.")

    if not menu["menu_item_id"].is_unique:
        raise ValueError("menu table has duplicate menu_item_id values.")
    if len(menu) != expected_menu_count:
        raise ValueError(f"Expected {expected_menu_count} menu items, found {len(menu)}.")

    validate_ingredients_master(ingredients)

    menu_ids = set(menu["menu_item_id"])
    recipe_menu_ids = set(recipes["menu_item_id"])
    missing_items = sorted(menu_ids - recipe_menu_ids)
    extra_items = sorted(recipe_menu_ids - menu_ids)
    if missing_items:
        raise ValueError(f"Menu items missing recipes: {missing_items}")
    if extra_items:
        raise ValueError(f"Recipes reference unknown menu_item_id values: {extra_items}")

    if recipes.duplicated(["menu_item_id", "ingredient_id"]).any():
        dups = recipes.loc[
            recipes.duplicated(["menu_item_id", "ingredient_id"], keep=False),
            ["menu_item_id", "ingredient_id"],
        ].to_dict("records")
        raise ValueError(f"Duplicate (menu_item_id, ingredient_id) rows in recipes: {dups[:5]}")

    qty = pd.to_numeric(recipes["qty_per_serving"], errors="raise")
    if (qty <= 0).any() or not np.isfinite(qty).all():
        raise ValueError("recipes.qty_per_serving must be strictly positive and finite.")

    # Verify foreign keys and unit consistency against ingredient master.
    before_rows = len(recipes)
    checked = recipes.merge(
        ingredients[["ingredient_id", "ingredient_name", "unit"]],
        on="ingredient_id",
        how="left",
        validate="many_to_one",
        suffixes=("", "_master"),
    )
    if len(checked) != before_rows:
        raise AssertionError(
            f"Row count mismatch after merging recipes with ingredients: {before_rows} -> {len(checked)}"
        )
    if checked["unit_master"].isna().any():
        bad = sorted(checked.loc[checked["unit_master"].isna(), "ingredient_id"].unique().tolist())
        raise ValueError(f"Recipes reference unknown ingredient_id values: {bad}")
    if (checked["unit"] != checked["unit_master"]).any():
        bad_rows = checked.loc[
            checked["unit"] != checked["unit_master"],
            ["menu_item_id", "ingredient_id", "unit", "unit_master"],
        ].to_dict("records")
        raise ValueError(f"Unit mismatch between recipes and ingredients master: {bad_rows}")
    if (checked["ingredient_name"] != checked["ingredient_name_master"]).any():
        bad_rows = checked.loc[
            checked["ingredient_name"] != checked["ingredient_name_master"],
            ["menu_item_id", "ingredient_id", "ingredient_name", "ingredient_name_master"],
        ].to_dict("records")
        raise ValueError(
            f"ingredient_name mismatch between recipes and ingredients master: {bad_rows}"
        )

    # Verify menu_item_name consistency against menu master.
    checked_menu = recipes.merge(
        menu[["menu_item_id", "menu_item_name"]],
        on="menu_item_id",
        how="left",
        validate="many_to_one",
        suffixes=("", "_master"),
    )
    if len(checked_menu) != before_rows:
        raise AssertionError(
            f"Row count mismatch after merging recipes with menu: {before_rows} -> {len(checked_menu)}"
        )
    if (checked_menu["menu_item_name"] != checked_menu["menu_item_name_master"]).any():
        raise ValueError("menu_item_name mismatch between recipes and menu master.")

    out = recipes.copy()
    out["qty_per_serving"] = qty.astype(float)
    return out


def compare_recipes_to_ingredient_tags(
    recipes: pd.DataFrame,
    menu_with_tags: pd.DataFrame,
) -> pd.DataFrame:
    """Compare ``recipes.csv`` against raw ``ingredient_tags`` (finding D7).

    Returns one row per menu item listing raw tags, recipe ingredients, tags
    without a matching recipe ingredient, recipe ingredients without a matching
    raw tag, and coarse-tag expansions. Does NOT alter ``recipes.csv``.
    """
    required_tags = {"menu_item_id", "menu_item_name", "ingredient_tags"}
    missing = required_tags - set(menu_with_tags.columns)
    if missing:
        raise ValueError(f"menu_with_tags missing columns: {sorted(missing)}")

    tag_df = menu_with_tags[list(required_tags)].drop_duplicates().sort_values("menu_item_id")
    if not tag_df["menu_item_id"].is_unique:
        raise ValueError("menu_with_tags has multiple ingredient_tags for a single menu_item_id.")

    rows: list[dict[str, object]] = []
    for _, item in tag_df.iterrows():
        mid = str(item["menu_item_id"])
        mname = str(item["menu_item_name"])
        raw_tags = sorted(
            {tok.strip().lower() for tok in str(item["ingredient_tags"]).split(";") if tok.strip()}
        )
        recipe_ings = sorted(
            recipes.loc[recipes["menu_item_id"] == mid, "ingredient_name"].astype(str).unique()
        )
        recipe_set = set(recipe_ings)

        matched_recipe_ings: set[str] = set()
        unmatched_tags: list[str] = []
        coarse_notes: list[str] = []

        for tag in raw_tags:
            if tag in RAW_TAG_SYNONYMS:
                targets = RAW_TAG_SYNONYMS[tag]
                hits = targets & recipe_set
                if hits:
                    matched_recipe_ings |= hits
                else:
                    unmatched_tags.append(tag)
            elif tag in COARSE_TAG_EXPANSIONS:
                hits = COARSE_TAG_EXPANSIONS[tag] & recipe_set
                if hits:
                    matched_recipe_ings |= hits
                    coarse_notes.append(f"{tag}->{sorted(hits)}")
                else:
                    unmatched_tags.append(tag)
            else:
                unmatched_tags.append(tag)

        extra_recipe_ings = sorted(recipe_set - matched_recipe_ings)
        has_mismatch = bool(unmatched_tags or extra_recipe_ings or coarse_notes)
        status = "exact_synonym_match" if not has_mismatch else (
            "coarse_expansion_only"
            if (coarse_notes and not unmatched_tags and not extra_recipe_ings)
            else "mismatch"
        )

        rows.append(
            {
                "menu_item_id": mid,
                "menu_item_name": mname,
                "status": status,
                "raw_tags": "; ".join(raw_tags),
                "recipe_ingredients": "; ".join(recipe_ings),
                "raw_tags_missing_in_recipe": "; ".join(unmatched_tags),
                "recipe_ingredients_not_in_raw_tags": "; ".join(extra_recipe_ings),
                "coarse_tag_expansions": "; ".join(coarse_notes),
            }
        )

    result = pd.DataFrame(rows)
    if len(result) != len(tag_df):
        raise AssertionError(
            f"Comparison row count mismatch: expected {len(tag_df)}, got {len(result)}"
        )
    return result


def validate_forecasts(
    forecasts: pd.DataFrame,
    *,
    enforce_backtest_window: bool = False,
    expected_start: str = BACKTEST_START_DATE,
    expected_end: str = BACKTEST_END_DATE,
) -> pd.DataFrame:
    """Validate menu-item forecast table before converting to ingredient demand."""
    required = {"origin", "date", "outlet_id", "menu_item_id", "point", "p10", "p50", "p90"}
    missing = required - set(forecasts.columns)
    if missing:
        raise ValueError(f"forecasts missing required columns: {sorted(missing)}")
    if forecasts.empty:
        raise ValueError("forecasts DataFrame is empty.")

    out = forecasts.copy()
    out["origin"] = pd.to_datetime(out["origin"], errors="raise")
    out["date"] = pd.to_datetime(out["date"], errors="raise")

    if out[list(required)].isna().any().any():
        raise ValueError("forecasts contains null values in required columns.")
    if out.duplicated(["origin", "date", "outlet_id", "menu_item_id"]).any():
        raise ValueError("Duplicate keys on [origin, date, outlet_id, menu_item_id] in forecasts.")

    num_cols = ["point", "p10", "p50", "p90"]
    for col in num_cols:
        out[col] = pd.to_numeric(out[col], errors="raise").astype(float)
        if not np.isfinite(out[col]).all():
            raise ValueError(f"forecasts.{col} contains non-finite values.")
        if (out[col] < 0).any():
            raise ValueError(f"forecasts.{col} contains negative values.")

    if not ((out["p10"] <= out["p50"] + 1e-9) & (out["p50"] <= out["p90"] + 1e-9)).all():
        raise ValueError("Quantile crossing detected in forecasts (expected p10 <= p50 <= p90).")

    if "is_active" in out.columns:
        active_mask = out["is_active"].astype(str).str.lower().map(
            {"true": True, "false": False, "1": True, "0": False}
        )
        if active_mask.isna().any():
            raise ValueError("Invalid boolean values in forecasts.is_active.")
        out["is_active"] = active_mask.astype(bool)
        inactive_nonzero = (~out["is_active"]) & (out[num_cols] > 0).any(axis=1)
        if inactive_nonzero.any():
            raise ValueError(
                f"Found {int(inactive_nonzero.sum())} inactive forecast rows with non-zero demand."
            )

    if enforce_backtest_window:
        min_date = out["date"].min()
        max_date = out["date"].max()
        if min_date < pd.Timestamp(expected_start) or max_date > pd.Timestamp(expected_end):
            raise ValueError(
                f"Forecast dates [{min_date.date()}, {max_date.date()}] fall outside "
                f"expected backtest window [{expected_start}, {expected_end}]. "
                "Do not extrapolate Dec 29-31."
            )

    return out


def compute_ingredient_demand(
    forecasts: pd.DataFrame,
    recipes: pd.DataFrame,
    *,
    enforce_backtest_window: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Convert menu-item forecasts into daily and 7-day ingredient demand scenarios.

    Preserves ``origin`` throughout to prevent double-counting overlapping forecast
    horizons. Aggregated scenario columns are named ``scenario_low``,
    ``scenario_central``, and ``scenario_high`` (summed menu-level planning scenarios,
    NOT calibrated joint ingredient quantiles).

    Returns
    -------
    detail : pd.DataFrame
        Menu-item-by-ingredient expanded rows with exact merge row-count verification.
    daily : pd.DataFrame
        Daily demand by ``[origin, date, outlet_id, ingredient_id, ingredient_name, unit]``.
    weekly : pd.DataFrame
        7-day summed demand by ``[origin, outlet_id, ingredient_id, ingredient_name, unit]``
        for every forecast origin present in ``forecasts``.
    """
    fc = validate_forecasts(forecasts, enforce_backtest_window=enforce_backtest_window)

    req_rec = {"menu_item_id", "ingredient_id", "ingredient_name", "unit", "qty_per_serving"}
    missing_rec = req_rec - set(recipes.columns)
    if missing_rec:
        raise ValueError(f"recipes missing required columns: {sorted(missing_rec)}")
    if recipes.duplicated(["menu_item_id", "ingredient_id"]).any():
        raise ValueError("Duplicate (menu_item_id, ingredient_id) rows in recipes.")
    if (recipes["qty_per_serving"] <= 0).any():
        raise ValueError("recipes.qty_per_serving must be strictly positive.")

    unknown_items = sorted(set(fc["menu_item_id"]) - set(recipes["menu_item_id"]))
    if unknown_items:
        raise ValueError(f"Forecast references menu_item_id(s) with no recipe: {unknown_items}")

    # Compute exact expected post-merge row count BEFORE joining.
    ings_per_item = recipes.groupby("menu_item_id")["ingredient_id"].size()
    expected_detail_rows = int(fc["menu_item_id"].map(ings_per_item).sum())

    detail = fc.merge(
        recipes[["menu_item_id", "ingredient_id", "ingredient_name", "unit", "qty_per_serving"]],
        on="menu_item_id",
        how="inner",
        validate="many_to_many",
    )
    if len(detail) != expected_detail_rows:
        raise AssertionError(
            f"Merge row count mismatch in compute_ingredient_demand: "
            f"expected {expected_detail_rows}, got {len(detail)}"
        )

    col_map = [
        ("point", "point_qty"),
        ("p10", "scenario_low"),
        ("p50", "scenario_central"),
        ("p90", "scenario_high"),
    ]
    qty_cols = [dst for _, dst in col_map]
    for src, dst in col_map:
        detail[dst] = detail[src] * detail["qty_per_serving"]

    daily = (
        detail.groupby(
            ["origin", "date", "outlet_id", "ingredient_id", "ingredient_name", "unit"],
            as_index=False,
        )[qty_cols]
        .sum()
        .sort_values(["origin", "date", "outlet_id", "ingredient_id"])
        .reset_index(drop=True)
    )

    # Check expected daily group count = unique(origin, date, outlet_id) * active ingredients present
    present_ings = detail["ingredient_id"].nunique()
    unique_odo = fc[["origin", "date", "outlet_id"]].drop_duplicates()
    if len(daily) > len(unique_odo) * present_ings:
        raise AssertionError("Daily aggregation produced more rows than theoretical maximum.")
    if daily.duplicated(["origin", "date", "outlet_id", "ingredient_id"]).any():
        raise AssertionError("Duplicate keys in daily ingredient demand output.")

    weekly = (
        daily.groupby(
            ["origin", "outlet_id", "ingredient_id", "ingredient_name", "unit"],
            as_index=False,
        )[qty_cols]
        .sum()
        .sort_values(["origin", "outlet_id", "ingredient_id"])
        .reset_index(drop=True)
    )
    if weekly.duplicated(["origin", "outlet_id", "ingredient_id"]).any():
        raise AssertionError("Duplicate keys in weekly ingredient demand output.")

    # Enforce non-negativity, ordering, and conservation of total demand across aggregation.
    for label, frame in [("daily", daily), ("weekly", weekly)]:
        if frame[qty_cols].isna().any().any():
            raise AssertionError(f"NaN values in {label} ingredient demand.")
        if (frame[qty_cols] < 0).any().any():
            raise AssertionError(f"Negative quantities in {label} ingredient demand.")
        if not (frame["scenario_low"] <= frame["scenario_central"] + 1e-9).all():
            raise AssertionError(f"Ordering violation (low > central) in {label}.")
        if not (frame["scenario_central"] <= frame["scenario_high"] + 1e-9).all():
            raise AssertionError(f"Ordering violation (central > high) in {label}.")

    for col in qty_cols:
        if not np.isclose(detail[col].sum(), daily[col].sum(), rtol=1e-9, atol=1e-9):
            raise AssertionError(f"Conservation check failed between detail and daily for {col}.")
        if not np.isclose(daily[col].sum(), weekly[col].sum(), rtol=1e-9, atol=1e-9):
            raise AssertionError(f"Conservation check failed between daily and weekly for {col}.")

    return detail, daily, weekly
