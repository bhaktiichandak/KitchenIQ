"""Pre-registered configuration for Phase 1b Scenario-Based Noon View evaluation.

FROZEN & COMMITTED ALONE BEFORE WRITING OR RUNNING ``src/intraday/noon_eval.py``.
Do NOT edit any threshold, seed, shock mix, stock level, or decision margin after seeing results.

Hard detector parameters mirror ``src/intraday/config.py`` (``a_current_consec6_or``,
``consecutive_hours_required = 6``) and are NEVER modified by Phase 1b.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

# ---------------------------------------------------------------------------
# Seeds & sample sizes (matched to Phase 1 pre-registration; fixed before run)
# ---------------------------------------------------------------------------
SEED_A_CALIBRATE: int = 101
SEED_B_HOLDOUT: int = 202
SEED_C_NEW_HOLDOUT: int = 303

N_NORMAL_DAYS: int = 1000
N_SCENARIO_DAYS: int = 250  # per shock type/multiplier

# ---------------------------------------------------------------------------
# Shocks (persistent & transient tested separately, plus 3 sensitivity mixes)
# ---------------------------------------------------------------------------
PERSISTENT_SHOCK_MULTIPLIERS: tuple[float, ...] = (0.6, 0.7, 1.3, 1.45)

TRANSIENT_SHOCK_HOURS: tuple[int, ...] = (10, 11, 12)  # 10:00–13:00, then returns to 1.00x
TRANSIENT_RUSH_MULTIPLIER: float = 1.50
TRANSIENT_RAIN_MULTIPLIER: float = 0.55

# (mix_id, persistent_weight, transient_weight)
SHOCK_MIXES: tuple[tuple[str, float, float], ...] = (
    ("80_20", 0.80, 0.20),
    ("50_50", 0.50, 0.50),
    ("20_80", 0.20, 0.80),
)

# ---------------------------------------------------------------------------
# Simulated opening stock levels (multiples of mean outlet-day P50)
# Clearly a SIMULATED ASSUMPTION — reported at all 3 levels.
# ---------------------------------------------------------------------------
OPENING_STOCK_MULTIPLIERS: tuple[float, ...] = (1.05, 1.15, 1.30)

# ---------------------------------------------------------------------------
# Frozen hard detector parameters (read-only mirror of src/intraday/config.py)
# ---------------------------------------------------------------------------
HARD_ALERT_RULE_ID: str = "a_current_consec6_or"
HARD_ALERT_TRIGGER_MODE: Literal["or"] = "or"
HARD_ALERT_CONSECUTIVE_HOURS: int = 6
BASE_OUTLIER_PCT_THRESHOLD: float = 0.25
BASE_OVERDISPERSION_PHI: float = 1.5
BASE_BAND_Z: float = 1.2815515655446004  # 80% P10–P90 cumulative band
BASE_MIN_EXPECTED_FOR_PCT_CHECK: float = 15.0
BASE_CORRECTION_MIN: float = 0.60
BASE_CORRECTION_MAX: float = 1.60

# ---------------------------------------------------------------------------
# Checkpoints & decision rule
# ---------------------------------------------------------------------------
# Noon snapshot: completed hours 10, 11, 12, 13 -> evaluated at 14:00 (remaining: 14..21).
NOON_SNAPSHOT_LAST_COMPLETED_HOUR: int = 13
PRIMARY_EVAL_CHECKPOINT_HOUR: int = 13     # 14:00 clock time (primary noon decision rule)
SECONDARY_EVAL_CHECKPOINT_HOUR: int = 15   # 16:00 clock time (secondary late-afternoon check)

# Decision rule (Seed A only):
# A candidate beats the morning plan ONLY if its rest-of-day WAPE is lower by
# >= 1.0 percentage point on EVERY shock mix (80/20, 50/50, 20/80) AND on normal days,
# with a 95% paired bootstrap CI over days that excludes zero (lower_bound_pp > 0.0).
DECISION_RULE_MIN_WAPE_GAIN_PP: float = 1.0
BOOTSTRAP_N_RESAMPLES: int = 2000
BOOTSTRAP_SEED: int = 42
BOOTSTRAP_CI_LEVEL: float = 0.95

# Fallback default display mode when NO candidate satisfies the decision rule
DEFAULT_NO_WINNER_DISPLAY: str = "two_scenarios_equal"

# Fixed display shrinkage prior for the "pace continues" assumption scenario card
# when display_mode == "two_scenarios_equal" (matches existing config shrinkage_prior_share).
SOFT_VIEW_MIN_COMPLETED_HOURS: int = 2
SOFT_VIEW_DEFAULT_SHRINKAGE_K: float = 0.30

# Exact same-day feasibility wording required on screen and in README
SAME_DAY_UNMODELLED_NOTE: str = (
    "Cannot arrive today; same-day supply (local market, same-day delivery) is not modelled, "
    "so the realistic same-day actions are prep changes, offers, and transfers."
)

# ---------------------------------------------------------------------------
# Candidate grid: 4 start modes x 4 shrinkage strengths = 16 candidates
# ---------------------------------------------------------------------------
START_MODES: tuple[int | Literal["hard_alert_only"], ...] = (2, 3, 4, "hard_alert_only")
SHRINKAGE_K_VALUES: tuple[float, ...] = (0.15, 0.30, 0.60, 1.00)


@dataclass(frozen=True)
class NoonCandidate:
    candidate_id: str
    start_mode: int | Literal["hard_alert_only"]
    shrinkage_k: float
    label: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_candidate_grid() -> tuple[NoonCandidate, ...]:
    items: list[NoonCandidate] = []
    for sm in START_MODES:
        for k in SHRINKAGE_K_VALUES:
            k_tag = f"{int(round(k * 100)):03d}"
            if sm == "hard_alert_only":
                cid = f"hard_only_k{k_tag}"
                label = f"Hard alert only (6h) · k={k:.2f}"
            else:
                clock_h = 10 + int(sm)  # 2->12:00, 3->13:00, 4->14:00
                cid = f"start_{sm}h_k{k_tag}"
                label = f"Start after {sm}h ({clock_h:02d}:00) · k={k:.2f}"
            items.append(NoonCandidate(candidate_id=cid, start_mode=sm, shrinkage_k=k, label=label))
    return tuple(items)


CANDIDATE_GRID: tuple[NoonCandidate, ...] = build_candidate_grid()
