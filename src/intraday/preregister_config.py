"""Pre-registered comparison config for Phase 1 intraday outlier rules.

COMMITTED BEFORE RUNNING ANY SIMULATION. Do NOT edit after seeing Seed B or Seed C results.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

# Alert budget parameter (per outlet).
# 7.0 false alarms / 100 normal days ≈ 0.49 alerts/week (~1 false alert every 2 weeks per outlet,
# or ~2.5 false alerts/week across a 5-outlet chain — tolerable without causing alert fatigue).
MAX_ALERTS_PER_100_NORMAL_DAYS: float = 7.0

# Fixed evaluation seeds (never change after commit).
SEED_A_CALIBRATE: int = 101
SEED_B_HOLDOUT: int = 202
SEED_C_NEW_HOLDOUT: int = 303

N_NORMAL_DAYS: int = 1000
N_SCENARIO_DAYS: int = 250

# Power-curve multipliers: 0.7 to 1.3 in steps of 0.1
POWER_MULTIPLIERS: tuple[float, ...] = (0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3)
PERSISTENT_ANOMALY_MULTIPLIERS: tuple[float, ...] = (0.7, 0.8, 1.2, 1.3)

# Second, non-persistent (transient) shock scenario:
# Morning rush or rain lasts 3 hours (10:00–13:00, hours 10, 11, 12), then returns to 1.00x normal (13..21).
TRANSIENT_SHOCK_HOURS: tuple[int, ...] = (10, 11, 12)
TRANSIENT_RUSH_MULTIPLIER: float = 1.50
TRANSIENT_RAIN_MULTIPLIER: float = 0.55

# Shared base detector parameters (frozen from src/intraday/config.py)
BASE_OUTLIER_PCT_THRESHOLD: float = 0.25
BASE_OVERDISPERSION_PHI: float = 1.5
BASE_BAND_Z: float = 1.2815515655446004  # 80% P10-P90 cumulative band
BASE_MIN_EXPECTED_FOR_PCT_CHECK: float = 15.0
BASE_SHRINKAGE_PRIOR_SHARE: float = 0.30
BASE_CORRECTION_MIN: float = 0.60
BASE_CORRECTION_MAX: float = 1.60


@dataclass(frozen=True)
class CandidateRule:
    rule_id: str
    label: str
    trigger_mode: Literal["or", "and"]
    alert_consecutive_hours: int
    soft_note_consecutive_hours: int | None = None  # two-tier: pace note only, NEVER changes plan

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


CANDIDATE_RULES: tuple[CandidateRule, ...] = (
    CandidateRule(
        rule_id="a_current_consec6_or",
        label="(a) Current rule: band OR 25%, consecutive=6",
        trigger_mode="or",
        alert_consecutive_hours=6,
    ),
    CandidateRule(
        rule_id="b1_and_consec2",
        label="(b1) band AND 25%, consecutive=2",
        trigger_mode="and",
        alert_consecutive_hours=2,
    ),
    CandidateRule(
        rule_id="b2_and_consec3",
        label="(b2) band AND 25%, consecutive=3",
        trigger_mode="and",
        alert_consecutive_hours=3,
    ),
    CandidateRule(
        rule_id="c_two_tier_2_4",
        label="(c) Two-tier OR: soft note @2h (no plan change), alert @4h",
        trigger_mode="or",
        alert_consecutive_hours=4,
        soft_note_consecutive_hours=2,
    ),
)
