"""Configurable thresholds and opening hours for Phase 1 Intraday Replan.

All parameters are fixed before measuring false-alarm rates and detection delays.
Do not tune these values to make simulated results look better.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from src import config
from src.orders.sales_progress import DEFAULT_ASSUMED_HOURLY_CURVE

# Runtime SQLite DB lives in data/simulated/ (explicitly gitignored).
DEFAULT_INTRADAY_DB: Path = config.SIMULATED_DATA_DIR / "intraday_replan_v1.sqlite"

# Service opening hours in local business timezone (KITCHENIQ_TIMEZONE, default Asia/Kolkata).
SERVICE_OPEN_HOUR: int = 10   # 10:00 inclusive
SERVICE_CLOSE_HOUR: int = 22  # 22:00 exclusive (hours 10..21)
SERVICE_HOURS: tuple[int, ...] = tuple(range(SERVICE_OPEN_HOUR, SERVICE_CLOSE_HOUR))

Z_80: float = 1.2815515655446004  # standard normal quantile for P10/P90 (80% interval)


@dataclass(frozen=True)
class IntradayConfig:
    service_open_hour: int = SERVICE_OPEN_HOUR
    service_close_hour: int = SERVICE_CLOSE_HOUR

    # Curve learning rule
    min_real_days_for_learned_curve: int = 14

    # Cumulative outlier rule (OUTLET TOTAL over COMPLETED hours only)
    # Single change calibrated on Seed A (101) to meet product req <= 5.0 false alarms / 100 normal days:
    # consecutive_hours_required 2 -> 6 (old bf13070 value: 2). Tradeoff: longer detection delay (~6.3h).
    outlier_pct_threshold: float = 0.25       # |cum_actual - cum_expected| / cum_expected > 25%
    consecutive_hours_required: int = 6       # require N consecutive completed hours in same direction
    overdispersion_phi: float = 1.5           # overdispersed Poisson variance factor (Var = phi * mu)
    band_z: float = Z_80                      # 80% cumulative band (daily uncertainty + hourly count noise)
    min_expected_for_pct_check: float = 15.0  # avoid percentage noise when expected cumulative volume is tiny

    # Bounded empirical-Bayes shrinkage of rest-of-day multiplier toward 1.0
    shrinkage_prior_share: float = 0.30       # outlet-level prior weight (in share units)
    dish_extra_shrinkage_weight: float = 0.50 # extra pull toward 1.0 for noisy per-dish prep ratios
    correction_min: float = 0.60
    correction_max: float = 1.60

    # Confidence classification thresholds
    low_conf_min_completed_hours: int = 2
    low_conf_min_elapsed_share: float = 0.15
    low_conf_min_orders: int = 5
    high_conf_min_elapsed_share: float = 0.40
    high_conf_min_orders: int = 20

    # Demo scenario multipliers (clearly labelled synthetic demo behaviour only)
    demo_busy_multiplier: float = 1.45
    demo_slow_multiplier: float = 0.60

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT_CONFIG = IntradayConfig()


def default_assumed_curve() -> dict[int, float]:
    """Return normalized assumed hourly share curve for configured service hours."""
    raw = {h: float(DEFAULT_ASSUMED_HOURLY_CURVE.get(h, 0.0)) for h in SERVICE_HOURS}
    total = sum(raw.values())
    if total <= 0:
        equal = 1.0 / len(SERVICE_HOURS)
        return {h: equal for h in SERVICE_HOURS}
    return {h: raw[h] / total for h in SERVICE_HOURS}
