"""Champion / Challenger promotion gate with coverage safety band & audit log."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.lifecycle import config as lc
from src.lifecycle.registry import get_active_pointer, set_active_version


def evaluate_challenger_gate(
    *,
    champion_metrics: dict[str, float],
    challenger_metrics: dict[str, float],
    min_wape_improvement_pp: float = lc.GATE_MIN_WAPE_IMPROVEMENT_PP,
    min_coverage_pct: float = lc.GATE_MIN_COVERAGE_PCT,
    max_coverage_pct: float = lc.GATE_MAX_COVERAGE_PCT,
) -> dict[str, Any]:
    """Return gate decision: promote ONLY if WAPE improves >= margin AND coverage is inside band."""
    c_wape = float(champion_metrics["wape_pct"])
    n_wape = float(challenger_metrics["wape_pct"])
    improvement_pp = round(c_wape - n_wape, 2)
    cov = float(challenger_metrics.get("coverage_pct", 0.0))

    reasons = []
    if improvement_pp < min_wape_improvement_pp:
        reasons.append(
            f"WAPE improvement {improvement_pp:+.2f} pp is below required margin +{min_wape_improvement_pp:.2f} pp "
            f"(champion {c_wape:.2f}% vs challenger {n_wape:.2f}%)."
        )
    if cov < min_coverage_pct or cov > max_coverage_pct:
        reasons.append(
            f"Challenger P10-P90 coverage {cov:.2f}% is outside allowed band [{min_coverage_pct:.1f}%, {max_coverage_pct:.1f}%]."
        )

    promote = len(reasons) == 0
    return {
        "promote": promote,
        "champion_wape_pct": c_wape,
        "challenger_wape_pct": n_wape,
        "wape_improvement_pp": improvement_pp,
        "challenger_coverage_pct": cov,
        "required_improvement_pp": min_wape_improvement_pp,
        "allowed_coverage_band_pct": [min_coverage_pct, max_coverage_pct],
        "reasons": reasons if reasons else ["Challenger cleared WAPE margin and coverage band."],
    }


def apply_gate_decision(
    *,
    challenger_version_id: str,
    champion_metrics: dict[str, float],
    challenger_metrics: dict[str, float],
    registry_dir: Path = lc.REGISTRY_DIR,
) -> dict[str, Any]:
    decision = evaluate_challenger_gate(
        champion_metrics=champion_metrics,
        challenger_metrics=challenger_metrics,
    )
    rdir = Path(registry_dir)
    rdir.mkdir(parents=True, exist_ok=True)
    log_path = rdir / "gate_log.json"
    cur_ptr = get_active_pointer(registry_dir=rdir)
    entry = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "champion_version": cur_ptr.get("active_version"),
        "challenger_version": challenger_version_id,
        **decision,
    }
    history = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []
    history.append(entry)
    log_path.write_text(json.dumps(history, indent=2), encoding="utf-8")

    if decision["promote"]:
        set_active_version(
            challenger_version_id,
            reason=f"Promoted by gate (+{decision['wape_improvement_pp']:.2f} pp WAPE)",
            registry_dir=rdir,
        )
    return entry
