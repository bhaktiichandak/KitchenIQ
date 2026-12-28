"""Tests for Phase 2 Uncertainty-Aware Planning (confidence labels, critical ratio, holdout eval, RBAC)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src import config
from src.api.main import create_app
from src.uncertainty.confidence import CONFIDENCE_WORDING, score_confidence_label
from src.uncertainty.config import DEFAULT_UNCERTAINTY_CONFIG
from src.uncertainty.newsvendor import compute_critical_ratio_suggestion, interpolate_quantile_clipped
from tests.auth_helpers import create_user_and_login


def test_confidence_label_boundaries_and_wording() -> None:
    # Low relative width + low recent error -> high
    hi = score_confidence_label(p10=45.0, p50=50.0, p90=55.0, recent_wape_pct=10.0)
    assert hi["confidence"] == "high"
    assert hi["drift_overlay_evaluated"] is False
    assert CONFIDENCE_WORDING in hi["rule_explanation"]

    # Very wide range + high recent error -> low
    lo = score_confidence_label(p10=10.0, p50=50.0, p90=100.0, recent_wape_pct=45.0)
    assert lo["confidence"] == "low"
    assert lo["drift_overlay_evaluated"] is False

    # Around median -> medium
    med = score_confidence_label(
        p10=33.0,
        p50=50.0,
        p90=67.1,
        recent_wape_pct=DEFAULT_UNCERTAINTY_CONFIG.med_recent_wape_pct,
    )
    assert med["confidence"] == "medium"


def test_critical_ratio_clipping_no_extrapolation_and_refusal() -> None:
    # 1. Very high margin -> raw CR > 0.90 -> clipped to 0.90 (P90), NO extrapolation!
    hi = compute_critical_ratio_suggestion(
        menu_item_id="M21",
        menu_item_name="Masala Chai",
        regular_price_inr=100.0,
        recipe_cost_inr=5.0,
        p10=20.0, p50=50.0, p90=80.0,
        limiting_shelf_life_days=7,
    )
    assert hi["raw_critical_ratio"] > 0.90
    assert hi["clipped"] is True
    assert hi["effective_quantile"] == pytest.approx(0.90)
    assert hi["clip_reason"] == "above_p90_clipped_no_extrapolation"
    assert hi["suggested_qty"] == pytest.approx(80.0)
    assert "CLIPPED" in hi["arithmetic"]

    # 2. Very low margin (with salvage=0) -> raw CR < 0.10 -> clipped to 0.10 (P10), NO extrapolation!
    lo = compute_critical_ratio_suggestion(
        menu_item_id="MX",
        menu_item_name="Low Margin Item",
        regular_price_inr=105.0,
        recipe_cost_inr=100.0,
        p10=20.0, p50=50.0, p90=80.0,
        limiting_shelf_life_days=7,
    )
    assert lo["raw_critical_ratio"] < 0.10
    assert lo["clipped"] is True
    assert lo["effective_quantile"] == pytest.approx(0.10)
    assert lo["clip_reason"] == "below_p10_clipped_no_extrapolation"
    assert lo["suggested_qty"] == pytest.approx(20.0)

    # 3. Hand-computed interior case: GM=75, cost=25 -> CR=0.75 -> midway+ between P50(50) & P90(90): 50 + (0.25/0.40)*40 = 75.0
    mid = compute_critical_ratio_suggestion(
        menu_item_id="M06",
        menu_item_name="Paneer Butter Masala",
        regular_price_inr=100.0,
        recipe_cost_inr=25.0,
        p10=20.0, p50=50.0, p90=90.0,
        limiting_shelf_life_days=7,
    )
    assert mid["clipped"] is False
    assert mid["raw_critical_ratio"] == pytest.approx(0.75)
    assert mid["suggested_qty"] == pytest.approx(75.0)

    # 4. Shelf-life cap binds when L_m * P50 < uncapped qty
    capped = compute_critical_ratio_suggestion(
        menu_item_id="M06",
        menu_item_name="Ultra Perishable Dish",
        regular_price_inr=100.0,
        recipe_cost_inr=25.0,
        p10=20.0, p50=50.0, p90=90.0,
        limiting_shelf_life_days=1,
        apply_shelf_life_cap=True,
    )
    assert capped["shelf_life_capped"] is True
    assert capped["shelf_life_cap_qty"] == pytest.approx(50.0)
    assert capped["suggested_qty"] == pytest.approx(50.0)

    # 5. Non-positive margin refused
    bad = compute_critical_ratio_suggestion(
        menu_item_id="MB",
        menu_item_name="Loss Item",
        regular_price_inr=50.0,
        recipe_cost_inr=60.0,
        p10=10.0, p50=20.0, p90=30.0,
        limiting_shelf_life_days=5,
    )
    assert bad["status"] == "not_computable"
    assert bad["suggested_qty"] is None

    # Helper invariant check
    val, q_eff, clp, _ = interpolate_quantile_clipped(q=0.99, p10=10.0, p50=20.0, p90=30.0)
    assert val == 30.0 and q_eff == 0.90 and clp is True


def test_phase2_eval_report_disjoint_origins_and_required_sections() -> None:
    p = config.PROJECT_ROOT / "reports" / "uncertainty" / "phase2_eval.json"
    assert p.exists()
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["config_commit"] == "1b8db3c"
    assert data["data_sources"]["disjoint_from_2024_2025_calibration"] is True
    assert data["data_sources"]["holdout_origins_26_to_50"].startswith("2026-")
    assert "0 real orders" in data["data_sources"]["real_qr_orders"]
    assert data["confidence_validation_origins_26_to_50"]["drift_fallback_in_evaluated_label"] is False
    for lbl in ("high", "medium", "low"):
        assert set(data["confidence_validation_origins_26_to_50"]["by_label_and_horizon"][lbl].keys()) == {f"h{i}" for i in range(1, 8)}
    assert set(data["newsvendor_all_50_with_shelf_cap"]["policies"].keys()) == {"P50", "P60", "P70", "P80", "critical_ratio"}
    assert "69.08%" in data["p90_undercoverage_caveat"]
    assert len(data["sensitivity_pre_registered"]) == 10


def test_uncertainty_api_rbac(tmp_path: Path) -> None:
    app = create_app(
        sqlite_path=tmp_path / "a.sqlite",
        ledger_db_path=tmp_path / "l.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "o.sqlite",
        intraday_db_path=tmp_path / "i.sqlite",
    )
    store = app.state.auth_store
    anon = TestClient(app)
    owner = TestClient(app)
    mgr_o2 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(mgr_o2, store, username="mgr2", role="manager", outlets=["OUT02"])
    create_user_and_login(staff_o1, store, username="stf1", role="staff", outlets=["OUT01"])

    assert anon.get("/api/uncertainty/plan?outlet_id=OUT01").status_code == 401
    assert mgr_o2.get("/api/uncertainty/plan?outlet_id=OUT01").status_code == 403
    assert staff_o1.get("/api/uncertainty/plan?outlet_id=OUT01").status_code == 200
    r = owner.get("/api/uncertainty/plan?outlet_id=OUT01")
    assert r.status_code == 200
    rj = r.json()
    assert rj["baseline_sS_unchanged"] is True
    assert CONFIDENCE_WORDING in rj["wording"]
    ev = owner.get("/api/uncertainty/eval")
    assert ev.status_code == 200
    assert ev.json()["available"] is True


def test_phase2_followup_report_contains_buffers_floor_worst_cases_and_gm_compression() -> None:
    p = config.PROJECT_ROOT / "reports" / "uncertainty" / "phase2_followup.json"
    assert p.exists()
    d = json.loads(p.read_text(encoding="utf-8"))
    vc = d["volume_confound_holdout_26_to_50"]
    assert "poisson_wape_floor_formula" in vc
    for band in ("low_volume", "mid_volume", "high_volume"):
        assert vc["bands"][band]["band_poisson_wape_floor_pct"] > 0
        for lbl in ("high", "medium", "low"):
            assert vc["bands"][band]["by_label"][lbl]["poisson_wape_floor_pct"] > 0
    cr = d["critical_ratio_analysis_all_50"]
    assert {"P50", "P50_plus_10pct", "P50_plus_20pct", "P80", "critical_ratio"} == set(cr["fixed_buffer_comparison"].keys())
    assert {"CR_minus_P50", "CR_minus_P80", "CR_minus_P50_plus_10pct", "CR_minus_P50_plus_20pct"} == set(cr["worst_cases_by_baseline"].keys())
    assert [g["gm_pct_of_current"] for g in cr["gross_margin_compression_sensitivity"]] == [30, 50, 70, 100]
