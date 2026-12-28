"""Pre-registered extension config for Phase 1b 12:00 and 13:00 checkpoints.

COMMITTED ALONE BEFORE WRITING OR RUNNING ``src/intraday/noon_checkpoints_eval.py``.
Does NOT modify ``src/intraday/noon_preregister_config.py``, ``src/intraday/config.py``,
or any existing report. Reuses all frozen seeds, shocks, mixes, stock multipliers,
and decision rule verbatim.
"""

from __future__ import annotations

from src.intraday.noon_preregister_config import (
    BASE_BAND_Z,
    BASE_CORRECTION_MAX,
    BASE_CORRECTION_MIN,
    BASE_MIN_EXPECTED_FOR_PCT_CHECK,
    BASE_OUTLIER_PCT_THRESHOLD,
    BASE_OVERDISPERSION_PHI,
    BOOTSTRAP_CI_LEVEL,
    BOOTSTRAP_N_RESAMPLES,
    BOOTSTRAP_SEED,
    CANDIDATE_GRID,
    DECISION_RULE_MIN_WAPE_GAIN_PP,
    HARD_ALERT_CONSECUTIVE_HOURS,
    HARD_ALERT_RULE_ID,
    N_NORMAL_DAYS,
    N_SCENARIO_DAYS,
    OPENING_STOCK_MULTIPLIERS,
    PERSISTENT_SHOCK_MULTIPLIERS,
    SEED_A_CALIBRATE,
    SEED_B_HOLDOUT,
    SEED_C_NEW_HOLDOUT,
    SHOCK_MIXES,
    SOFT_VIEW_DEFAULT_SHRINKAGE_K,
    TRANSIENT_RAIN_MULTIPLIER,
    TRANSIENT_RUSH_MULTIPLIER,
    TRANSIENT_SHOCK_HOURS,
)

# Extension checkpoints:
#   completed_hour=11 -> 12:00 clock time (2 completed hours: 10:00-11:59; remaining: 12..21)
#   completed_hour=12 -> 13:00 clock time (3 completed hours: 10:00-12:59; remaining: 13..21)
EXTENSION_CHECKPOINTS: tuple[tuple[str, int, int], ...] = (
    ("1200", 11, 2),
    ("1300", 12, 3),
)

# Candidate shrinkage strengths evaluated identically at both 12:00 and 13:00 snapshots
# (matches the 4 shrinkage priors of the frozen Phase 1b grid; hard alert cannot fire before 16:00).
EXTENSION_SHRINKAGE_K_VALUES: tuple[float, ...] = (0.15, 0.30, 0.60, 1.00)

EXTENSION_OUTPUT_FILENAME: str = "phase1b_noon_checkpoints.json"
