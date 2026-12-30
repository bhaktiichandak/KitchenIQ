"""Single config for ML lifecycle thresholds, shock schedule, gate margin & registry paths.

All outputs go to NEW directories (``models/registry/`` and ``reports/ml_lifecycle/``).
Existing ``models/optimized/``, ``data/raw/``, and ``data/processed/`` are NEVER overwritten.
"""

from __future__ import annotations

from pathlib import Path

from src import config as root_config

PROJECT_ROOT: Path = root_config.PROJECT_ROOT
FORECAST_FEATURES_CSV: Path = root_config.PROCESSED_DATA_DIR / "forecast_features.csv"
FEATURE_METADATA_JSON: Path = root_config.PROCESSED_DATA_DIR / "feature_metadata.json"
RAW_SALES_CSV: Path = root_config.RAW_SALES_CSV
FROZEN_MODELS_DIR: Path = PROJECT_ROOT / "models" / "optimized"

# New isolated output roots (never touch frozen files)
REGISTRY_DIR: Path = PROJECT_ROOT / "models" / "registry"
ACTIVE_POINTER_JSON: Path = REGISTRY_DIR / "active.json"
GATE_LOG_JSON: Path = REGISTRY_DIR / "gate_log.json"
MONTHLY_RETRAIN_LOG_JSON: Path = REGISTRY_DIR / "monthly_retrain_log.json"
LIFECYCLE_REPORTS_DIR: Path = PROJECT_ROOT / "reports" / "ml_lifecycle"

# Phase 4: proposal-only by default (owner must click Promote with confirmation)
AUTO_PROMOTE_ENABLED: bool = False
RETRAIN_MIN_VAL_DAYS: int = 14
NO_NEW_REAL_DAYS_REASON: str = "no new complete real days since the champion's training end"


def is_auto_promote_enabled() -> bool:
    import os
    raw = os.environ.get("KITCHENIQ_AUTO_PROMOTE", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return AUTO_PROMOTE_ENABLED

# Shock-year schedule (at least 1 full normal year first: 2024-01-01 .. 2025-01-31)
NORMAL_PRE_END = "2025-01-31"
SHOCK_START = "2025-02-01"
SHOCK_END = "2025-05-31"
RECOVERY_START = "2025-06-01"
RECOVERY_END = "2025-08-31"
POST_NORMAL_START = "2025-09-01"
POST_NORMAL_END = "2025-12-31"
SHOCK_DOWNWEIGHT = 0.25

# Causal online disruption detector thresholds (uses ONLY past days < forecast date!)
DETECTOR_WINDOW_DAYS = 7
DETECTOR_BIAS_DROP_PCT = -18.0   # rolling 7d (actual - pred) / pred < -18%
DETECTOR_WAPE_TRIGGER_PCT = 32.0 # OR rolling 7d WAPE > 32%
DETECTOR_CONFIRM_DAYS = 2        # consecutive days required before flipping flag on

# Drift monitor & fallback thresholds
DRIFT_ROLLING_WINDOW_DAYS = 28
ALERT_WAPE_PCT = 30.0
ALERT_ABS_BIAS_PLATES = 5.0
ALERT_MIN_COVERAGE_PCT = 70.0
FALLBACK_CONSECUTIVE_DAYS = 5    # model WAPE > lag_7 WAPE on same days for N consecutive days

# Champion / challenger promotion gate
GATE_MIN_WAPE_IMPROVEMENT_PP = 0.50
GATE_MIN_COVERAGE_PCT = 75.0
GATE_MAX_COVERAGE_PCT = 85.0
TARGET_COVERAGE = 0.80

# Lightweight deterministic LightGBM parameters for lifecycle studies
STUDY_SEED = 42
LGBM_COMMON_PARAMS = {
    "n_estimators": 140,
    "learning_rate": 0.06,
    "num_leaves": 31,
    "min_child_samples": 40,
    "subsample": 0.85,
    "colsample_bytree": 0.85,
    "random_state": STUDY_SEED,
    "n_jobs": -1,
    "verbose": -1,
}

# Lightweight deterministic XGBoost parameters (optional challenger)
XGB_COMMON_PARAMS = {
    "n_estimators": 140,
    "learning_rate": 0.06,
    "max_depth": 6,
    "min_child_weight": 20,
    "subsample": 0.85,
    "colsample_bytree": 0.85,
    "random_state": STUDY_SEED,
    "n_jobs": -1,
    "tree_method": "hist",
    "enable_categorical": True,
    "verbosity": 0,
}
