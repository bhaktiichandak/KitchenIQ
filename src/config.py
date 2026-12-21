"""Centralized configuration and project-relative paths for KitchenIQ.

All notebooks and modules should import paths, seeds, and disclaimers from here
instead of hard-coding paths or ad-hoc ``Path.cwd()`` lookups.
"""

from __future__ import annotations

from pathlib import Path

# Project root resolved relative to this file: <root>/src/config.py -> <root>
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent

# Directories
DATA_DIR: Path = PROJECT_ROOT / "data"
RAW_DATA_DIR: Path = DATA_DIR / "raw"
PROCESSED_DATA_DIR: Path = DATA_DIR / "processed"
SIMULATED_DATA_DIR: Path = DATA_DIR / "simulated"
MODELS_DIR: Path = PROJECT_ROOT / "models"
OPTIMIZED_MODELS_DIR: Path = MODELS_DIR / "optimized"
NOTEBOOKS_DIR: Path = PROJECT_ROOT / "notebooks"
REPORTS_DIR: Path = PROJECT_ROOT / "reports"
TESTS_DIR: Path = PROJECT_ROOT / "tests"

# Raw and upstream forecast files (read-only validated inputs)
RAW_SALES_CSV: Path = RAW_DATA_DIR / "restaurant_sales.csv"
FORECAST_FEATURES_CSV: Path = PROCESSED_DATA_DIR / "forecast_features.csv"
FEATURE_METADATA_JSON: Path = PROCESSED_DATA_DIR / "feature_metadata.json"
RECURSIVE_BACKTEST_CSV: Path = PROCESSED_DATA_DIR / "recursive_forecast_backtest.csv"
RECURSIVE_METRICS_CSV: Path = PROCESSED_DATA_DIR / "recursive_forecast_metrics.csv"

# Existing v1 recipe & ingredient outputs (preserved read-only for comparison)
INGREDIENTS_CSV: Path = PROCESSED_DATA_DIR / "ingredients.csv"
RECIPES_CSV: Path = PROCESSED_DATA_DIR / "recipes.csv"
INGREDIENT_DEMAND_DAILY_V1_CSV: Path = PROCESSED_DATA_DIR / "ingredient_demand_daily.csv"
INGREDIENT_DEMAND_WEEKLY_V1_CSV: Path = PROCESSED_DATA_DIR / "ingredient_demand_weekly.csv"
RECIPE_PLANNING_V1_SQLITE: Path = PROCESSED_DATA_DIR / "recipe_planning.sqlite"

# New Stage 1 v2 outputs (never overwrite v1 outputs)
INGREDIENT_DEMAND_DAILY_V2_CSV: Path = PROCESSED_DATA_DIR / "ingredient_demand_daily_v2.csv"
INGREDIENT_DEMAND_WEEKLY_V2_CSV: Path = PROCESSED_DATA_DIR / "ingredient_demand_weekly_v2.csv"
RECIPE_TAG_COMPARISON_V2_CSV: Path = PROCESSED_DATA_DIR / "recipe_tag_comparison_v2.csv"
INGREDIENT_DEMAND_METADATA_V2_JSON: Path = PROCESSED_DATA_DIR / "ingredient_demand_metadata_v2.json"
RECIPE_PLANNING_V2_SQLITE: Path = PROCESSED_DATA_DIR / "recipe_planning_v2.sqlite"

# Stage 2 synthetic operational simulation outputs (historical replay only)
SIMULATED_SQLITE_PATH: Path = SIMULATED_DATA_DIR / "kitcheniq_simulation.sqlite"
SIMULATED_METADATA_JSON: Path = SIMULATED_DATA_DIR / "simulation_metadata.json"
DATABASE_SCHEMA_REPORT: Path = REPORTS_DIR / "database_schema.md"

# Stage 3 probabilistic stock-out risk outputs (synthetic backtest replay)
STOCKOUT_RISK_CSV: Path = PROCESSED_DATA_DIR / "stockout_risk_v1.csv"
STOCKOUT_RISK_DAILY_CSV: Path = PROCESSED_DATA_DIR / "stockout_risk_daily_v1.csv"
RESIDUAL_ANALYSIS_JSON: Path = PROCESSED_DATA_DIR / "residual_analysis_v1.json"
STOCKOUT_RISK_METADATA_JSON: Path = PROCESSED_DATA_DIR / "stockout_risk_metadata_v1.json"
RISK_EVALUATION_JSON: Path = PROCESSED_DATA_DIR / "risk_evaluation_v1.json"
RISK_RELIABILITY_CSV: Path = PROCESSED_DATA_DIR / "risk_reliability_v1.csv"
RISK_BY_SCENARIO_CSV: Path = PROCESSED_DATA_DIR / "risk_by_scenario_v1.csv"
RISK_ASSUMPTIONS_REPORT: Path = REPORTS_DIR / "risk_assumptions.md"

# Reproducibility and domain constants
RANDOM_SEED: int = 42
EXPECTED_OUTLET_COUNT: int = 5
EXPECTED_MENU_ITEM_COUNT: int = 25
EXPECTED_INGREDIENT_COUNT: int = 31
ALLOWED_INGREDIENT_UNITS: frozenset[str] = frozenset({"kg", "L"})

# Historical backtest origins and window covered by recursive_forecast_backtest.csv
FORECAST_ORIGINS: tuple[str, ...] = (
    "2025-11-30",
    "2025-12-07",
    "2025-12-14",
    "2025-12-21",
)
BACKTEST_START_DATE: str = "2025-12-01"
BACKTEST_END_DATE: str = "2025-12-28"

# Standard disclaimers (carry through to notebooks, tables, metadata, and UI)
SYNTHETIC_DATA_NOTE: str = (
    "Synthetic proof-of-concept data only; not validated production data or real-world savings."
)
HISTORICAL_BACKTEST_NOTE: str = (
    "Historical retrospective backtest covering 2025-12-01 to 2025-12-28 only "
    "(Dec 29-31 are not extrapolated); never treat as live inventory or live predictions."
)
REALIZED_WEATHER_NOTE: str = (
    "uses realized weather, so results are optimistic"
)
SCENARIO_AGGREGATION_NOTE: str = (
    "scenario_low, scenario_central, and scenario_high are summed menu-level planning scenarios, "
    "not calibrated joint ingredient quantiles."
)
RECIPE_ASSUMPTION_NOTE: str = (
    "Recipes in recipes.csv are standardized assumptions, not learned from data. "
    "Validate with a domain expert before real use."
)
