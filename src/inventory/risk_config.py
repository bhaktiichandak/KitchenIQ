"""Centralized configuration for Stage 3 stochastic stock-out risk estimation."""

from __future__ import annotations

from src.config import RANDOM_SEED

# Monte Carlo simulation parameters
DEFAULT_N_SIMS: int = 2000
DEFAULT_SEED: int = RANDOM_SEED
HORIZON_DAYS: int = 7
STOCKOUT_TOLERANCE: float = 1e-6

# Minimum number of distinct joint residual vectors per horizon required before
# bootstrapping directly from multi-horizon backtest residuals.
MIN_JOINT_VECTORS_DIRECT: int = 30

# Moving-block bootstrap window length (matches planning horizon to preserve
# lag-1/lag-2 autocorrelation and cross-outlet/cross-item correlations).
BLOCK_LENGTH_DAYS: int = HORIZON_DAYS

# Measured dispersion ratios std(recursive h) / std(1-step validation p50)
# across horizons 1..7 from the 4-origin December 2025 backtest.
# Weakly supported (only 4 origins/horizon); documented as a known limitation.
MEASURED_HORIZON_DISPERSION_RATIOS: tuple[float, ...] = (
    1.028,
    1.138,
    1.217,
    1.197,
    1.145,
    1.283,
    1.108,
)
USE_HORIZON_SCALING: bool = True

# End-of-horizon excess stock threshold (days of expected daily demand).
EXCESS_COVER_DAYS: float = 5.0

# Supplier delivery uncertainty settings (synthetic stress-test assumptions).
# Applied on top of supplier_items lead_time_days_sd and reliability.
PARTIAL_FILL_PROB_WHEN_UNRELIABLE: float = 0.35
PARTIAL_FILL_FRACTION_RANGE: tuple[float, float] = (0.50, 0.85)
MISSED_DELIVERY_EXTRA_DELAY_RANGE: tuple[int, int] = (2, 5)

# Configurable risk classification thresholds combining probability AND shortage size.
# shortage_ratio = expected_shortage_qty / max(expected_7d_demand, 1e-9)
RISK_CLASS_THRESHOLDS: dict[str, dict[str, float]] = {
    "critical": {
        "prob_only": 0.50,
        "prob_with_size": 0.25,
        "size_ratio": 0.10,
    },
    "high": {
        "prob_only": 0.20,
        "prob_with_size": 0.10,
        "size_ratio": 0.05,
    },
    "medium": {
        "prob_only": 0.05,
        "size_ratio_only": 0.02,
    },
}

# Reliability diagram bin edges.
RELIABILITY_BIN_EDGES: tuple[float, ...] = (0.0, 0.1, 0.2, 0.3, 0.5, 0.7, 0.9, 1.0001)
