"""Frozen baseline (s, S) warm-up policy configuration for Stage 3b (v2).

COMMITTED BEFORE RUNNING ANY WARM-UP SIMULATION OR RISK ESTIMATION.
Do NOT tune these parameters after inspecting Stage 3b risk or Brier results.
Any technical change must be logged in PROGRESS.md with old value, new value, and reason.
"""

from __future__ import annotations

from src.config import RANDOM_SEED

# Warm-up window length (days strictly ending on each snapshot origin).
WARMUP_DAYS: int = 28

# Pre-warm-up lookback (days strictly before warm-up starts) used ONLY to initialize
# day-0 opening stock and initial demand rate without peeking inside the warm-up window.
PRE_WARMUP_LOOKBACK_DAYS: int = 28

# Continuous-review (s, S) target cycle coverage by perishability class (days).
# Capped at shelf_life_days * MAX_CYCLE_SHELF_LIFE_FRAC so highly perishable items
# (e.g. Milk, shelf life 4d) do not systematically expire during normal operation.
TARGET_CYCLE_DAYS_BY_PERISH: dict[str, float] = {
    "high": 2.5,
    "medium": 4.0,
    "low": 7.0,
}
MAX_CYCLE_SHELF_LIFE_FRAC: float = 0.50

# Causal stress-test perturbations applied strictly within/at the end of the warm-up
# window so each scenario arises from a physical/operational cause (never post-origin).
SHORTAGE_DEMAND_SHOCK_DAYS: int = 4
SHORTAGE_DEMAND_SHOCK_MULT: float = 1.65
SHORTAGE_EXTRA_DELAY_RANGE: tuple[int, int] = (3, 5)

DELAYED_PO_EXTRA_DAYS_RANGE: tuple[int, int] = (2, 4)

EXCESS_OVERORDER_DAYS_RANGE: tuple[float, float] = (3.5, 5.5)

NEAR_EXPIRY_DAYS_LEFT_RANGE: tuple[int, int] = (1, 2)

# Reservation fraction applied at the end of warm-up (same range as stress_test_v1).
RESERVED_FRACTION_RANGE: tuple[float, float] = (0.04, 0.14)

# Warm-up supplier uncertainty (reuses Stage 3 delivery uncertainty mechanics).
WARMUP_PARTIAL_FILL_PROB_WHEN_UNRELIABLE: float = 0.35
WARMUP_PARTIAL_FILL_FRACTION_RANGE: tuple[float, float] = (0.50, 0.85)
WARMUP_MISSED_EXTRA_DELAY_RANGE: tuple[int, int] = (2, 4)

# Easy vs uncertain probability thresholds for Stage 3b Brier/reliability split.
EASY_PROB_LOW: float = 0.05
EASY_PROB_HIGH: float = 0.95

# Single seed shared across the project.
DEFAULT_SEED: int = RANDOM_SEED
