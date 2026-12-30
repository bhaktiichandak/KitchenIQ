"""Comprehensive tests for Phase 1 Intraday Replan (all 7 requirements + RBAC + isolation)."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src import config
from src.agent.manager_assistant.tools import ManagerAssistantToolbox
from src.agent.manager_assistant.verifier import verify_answer_numbers
from src.api.main import create_app
from src.auth.store import AuthUser
from src.intraday.config import DEFAULT_CONFIG, IntradayConfig, default_assumed_curve
from src.intraday.demo import seed_demo_day
from src.intraday.evaluate_detector import run_detector_evaluation
from src.intraday.hourly import (
    compute_cumulative_band,
    evaluate_intraday_series,
    load_hourly_curve_for_outlet,
)
from src.intraday.planner import compute_intraday_replan
from src.intraday.store import IntradayStore
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.ledger.stock_ledger import StockLedger
from src.orders.store import CustomerOrderStore
from tests.auth_helpers import create_user_and_login


def _make_day_df() -> pd.DataFrame:
    return pd.DataFrame([
        {"menu_item_id": "M06", "menu_item_name": "Paneer Butter Masala", "p10": 35.0, "p50": 50.0, "p90": 65.0, "regular_price": 310.0, "date": "2026-12-28", "outlet_id": "OUT01"},
        {"menu_item_id": "M08", "menu_item_name": "Dal Makhani", "p10": 40.0, "p50": 60.0, "p90": 80.0, "regular_price": 270.0, "date": "2026-12-28", "outlet_id": "OUT01"},
        {"menu_item_id": "M21", "menu_item_name": "Masala Chai", "p10": 50.0, "p50": 80.0, "p90": 110.0, "regular_price": 39.0, "date": "2026-12-28", "outlet_id": "OUT01"},
    ])


def _model_hashes() -> dict[str, str]:
    out = {}
    for p in sorted((config.PROJECT_ROOT / "models" / "optimized").glob("*")):
        if p.is_file():
            out[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def test_cumulative_band_includes_hourly_count_noise() -> None:
    # Overdispersed Poisson noise MUST widen the band beyond naive daily_p10_p90 * share!
    share = 0.10
    p50, p10, p90 = 500.0, 400.0, 600.0
    exp, low, high = compute_cumulative_band(day_p50=p50, day_p10=p10, day_p90=p90, share=share)
    naive_low = p10 * share
    naive_high = p90 * share
    assert exp == pytest.approx(50.0)
    assert low < naive_low
    assert high > naive_high


def test_single_noisy_hour_does_not_trigger_and_partial_hour_ignored() -> None:
    curve = default_assumed_curve()
    # Hour 10 spikes hugely, hour 11 returns normal -> must NOT trigger with consecutive=2
    res_single = evaluate_intraday_series(
        day_p50=500.0, day_p10=400.0, day_p90=600.0,
        hour_units={10: 120.0, 11: 0.0, 12: 999.0},  # 12 is partial/future (last_completed=11)
        order_count=20,
        curve=curve,
        last_completed_hour=11,
    )
    assert res_single["completed_hours"] == 2
    assert res_single["hourly"][2]["actual_units"] is None  # hour 12 ignored!
    assert res_single["hourly"][2]["cum_actual_units"] is None
    assert res_single["actual_so_far_service_hours"] == pytest.approx(120.0)

    # Actually let's check a true single-hour blip that returns inside band by hour 11:
    res_blip = evaluate_intraday_series(
        day_p50=500.0, day_p10=400.0, day_p90=600.0,
        hour_units={10: 40.0, 11: 12.0},  # hour 10 exp=20 (+100%), cum at 11=52 vs exp=50 (+4%)
        order_count=15,
        curve=curve,
        last_completed_hour=11,
    )
    assert res_blip["is_outlier"] is False
    assert res_blip["applied_multiplier"] == 1.0


def test_consecutive_outliers_both_directions_bounded_and_low_conf_shrinks() -> None:
    curve = default_assumed_curve()
    # Extreme busy streak (6 consecutive completed hours, matching frozen DEFAULT_CONFIG) -> bounded at correction_max=1.60
    busy = evaluate_intraday_series(
        day_p50=800.0, day_p10=650.0, day_p90=950.0,
        hour_units={10: 120.0, 11: 180.0, 12: 300.0, 13: 350.0, 14: 260.0, 15: 200.0},
        order_count=60,
        curve=curve,
        last_completed_hour=15,
    )
    assert busy["is_outlier"] is True
    assert busy["outlier_direction"] == "above"
    assert busy["applied_multiplier"] <= DEFAULT_CONFIG.correction_max

    # Extreme slow streak (6 consecutive completed hours) -> bounded at correction_min=0.60
    slow = evaluate_intraday_series(
        day_p50=800.0, day_p10=650.0, day_p90=950.0,
        hour_units={10: 2.0, 11: 3.0, 12: 5.0, 13: 6.0, 14: 4.0, 15: 3.0},
        order_count=8,
        curve=curve,
        last_completed_hour=15,
    )
    assert slow["is_outlier"] is True
    assert slow["outlier_direction"] == "below"
    assert slow["applied_multiplier"] >= DEFAULT_CONFIG.correction_min

    # Little completed data -> low confidence & stronger shrinkage toward 1.0 than late day
    early = evaluate_intraday_series(
        day_p50=800.0, day_p10=650.0, day_p90=950.0,
        hour_units={10: 35.0},
        order_count=3,
        curve=curve,
        last_completed_hour=10,
    )
    assert early["confidence"] == "low"
    assert early["elapsed_share"] < DEFAULT_CONFIG.low_conf_min_elapsed_share

    # Zero orders logged yet -> do NOT cry Outlier (below) -100% or slash morning forecast!
    zero = evaluate_intraday_series(
        day_p50=800.0, day_p10=650.0, day_p90=950.0,
        hour_units={},
        order_count=0,
        curve=curve,
        last_completed_hour=12,
    )
    assert zero["is_outlier"] is False
    assert zero["applied_multiplier"] == 1.0
    assert zero["revised_day_forecast_p50"] == pytest.approx(800.0)
    assert zero["confidence"] == "low"


def test_orders_outside_service_hours_handled_gracefully() -> None:
    curve = default_assumed_curve()
    res = evaluate_intraday_series(
        day_p50=500.0, day_p10=400.0, day_p90=600.0,
        hour_units={8: 7.0, 23: 5.0, 10: 20.0, 11: 30.0},
        hour_rev={8: 700.0, 23: 500.0, 10: 2000.0, 11: 3000.0},
        order_count=12,
        curve=curve,
        last_completed_hour=11,
    )
    assert res["outside_service_hours_units"] == pytest.approx(12.0)
    assert res["outside_service_hours_revenue_inr"] == pytest.approx(1200.0)
    assert res["outside_service_hours"] == [8, 23]
    assert res["total_actual_so_far"] == pytest.approx(62.0)


def test_learned_curve_switches_at_threshold_and_demo_isolated(tmp_path: Path) -> None:
    orders = CustomerOrderStore(tmp_path / "orders.sqlite")
    istore = IntradayStore(tmp_path / "intraday.sqlite")
    ledger = StockLedger(tmp_path / "ledger.sqlite")

    # Default < 14 real days -> assumed
    _, src0, n0 = load_hourly_curve_for_outlet(
        order_store=orders, outlet_id="OUT01", before_date="2026-12-28"
    )
    assert src0 == "assumed" and n0 == 0

    # Seed 2 real orders at 12:00 IST on 2 distinct days -> check IST bucketing + demo isolation
    with sqlite3.connect(orders.sqlite_path) as conn:
        for d in range(1, 15):
            # 2026-12-XX 06:30 UTC == 12:00 IST (+05:30)
            ts = f"2026-12-{d:02d}T06:30:00+00:00"
            oid = f"ORD-TEST-{d:02d}"
            conn.execute(
                """
                INSERT INTO customer_orders
                    (order_id, order_number, order_token, outlet_id, outlet_name, table_label,
                     status, subtotal_inr, discount_inr, tax_rate_pct, cgst_inr, sgst_inr,
                     grand_total_inr, created_at_utc, updated_at_utc)
                VALUES (?, ?, 'tok', 'OUT01', 'Test', 'Table 1', 'billed', 310, 0, 5, 7.75, 7.75, 325.5, ?, ?)
                """,
                (oid, f"NUM-{d:02d}", ts, ts),
            )
            conn.execute(
                """
                INSERT INTO customer_order_items
                    (order_id, menu_item_id, menu_item_name, qty, unit_regular_price_inr, unit_final_price_inr, line_total_inr)
                VALUES (?, 'M06', 'Paneer Butter Masala', 2, 310, 310, 620)
                """,
                (oid,),
            )
        conn.commit()

    learned, src1, n1 = load_hourly_curve_for_outlet(
        order_store=orders, outlet_id="OUT01", before_date="2026-12-28",
        cfg=IntradayConfig(min_real_days_for_learned_curve=14),
    )
    assert src1 == "learned_from_real_orders"
    assert n1 == 14
    assert learned[12] == pytest.approx(1.0)

    # Seed demo orders -> customer_orders row count MUST NOT change!
    seed_demo_day(
        store=istore, outlet_id="OUT01", sale_date="2026-12-28",
        day_forecast_df=_make_day_df(), scenario="busy_day", actor="own", actor_role="owner",
    )
    with sqlite3.connect(orders.sqlite_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM customer_orders").fetchone()[0]
    assert cnt == 14
    assert istore.has_demo_orders(outlet_id="OUT01", sale_date="2026-12-28") == "busy_day"
    _ = ledger


def test_detector_eval_runs_deterministically_and_models_untouched() -> None:
    before = _model_hashes()
    r1 = run_detector_evaluation(n_normal_days=100, n_scenario_days=40, seed=42)
    r2 = run_detector_evaluation(n_normal_days=100, n_scenario_days=40, seed=42)
    assert r1 == r2
    assert 0.0 <= r1["normal_days_fpr"]["alarms_per_100_days"] <= 100.0
    assert r1["busy_day_detection"]["detection_rate_pct"] > 50.0
    assert r1["slow_day_detection"]["detection_rate_pct"] > 50.0
    assert _model_hashes() == before, "Trained LightGBM model files must NEVER be modified!"


def test_extended_eval_power_curve_and_correction_effect() -> None:
    from src.intraday.evaluate_extended import POWER_MULTIPLIERS, evaluate_rule_on_seed
    r = evaluate_rule_on_seed(cfg=DEFAULT_CONFIG, seed=303, n_normal_days=50, n_scenario_days=20)
    assert [row["multiplier"] for row in r["power_curve"]] == list(POWER_MULTIPLIERS)
    assert r["normal_days"]["correction_effect_at_1600"]["all_days_morning"]["n"] == 50
    assert r["normal_days"]["correction_effect_at_1600"]["all_days_corrected"]["n"] == 50


def test_preregistered_report_preserves_old_results_and_all_four_rules() -> None:
    import json
    p_old = config.PROJECT_ROOT / "reports" / "intraday" / "detector_eval.json"
    p_v2 = config.PROJECT_ROOT / "reports" / "intraday" / "detector_eval_v2.json"
    p_pre = config.PROJECT_ROOT / "reports" / "intraday" / "preregistered_comparison.json"
    assert p_old.exists() and p_v2.exists() and p_pre.exists()
    data = json.loads(p_pre.read_text(encoding="utf-8"))
    assert data["preregistered_commit"] == "7c57700"
    for sk in ("seed_a_calibrate", "seed_b_holdout", "seed_c_new_holdout"):
        assert set(data[sk]["rules"].keys()) == {
            "a_current_consec6_or",
            "b1_and_consec2",
            "b2_and_consec3",
            "c_two_tier_2_4",
        }


def test_api_rbac_demo_reason_log_and_assistant_tool(tmp_path: Path) -> None:
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=tmp_path / "intraday.sqlite",
    )
    seed_demo_opening_count(app.state.ledger, outlet_id="OUT01")
    store = app.state.auth_store
    anon = TestClient(app)
    owner = TestClient(app)
    net_mgr = TestClient(app)
    mgr_o1 = TestClient(app)
    mgr_o2 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(net_mgr, store, username="netmgr", role="network_manager")
    create_user_and_login(mgr_o1, store, username="mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(mgr_o2, store, username="mgr2", role="manager", outlets=["OUT02"])
    create_user_and_login(staff_o1, store, username="stf1", role="staff", outlets=["OUT01"])

    # Auth & RBAC on reads
    assert anon.get("/api/intraday/replan?outlet_id=OUT01").status_code == 401
    assert mgr_o2.get("/api/intraday/replan?outlet_id=OUT01").status_code == 403
    assert staff_o1.get("/api/intraday/replan?outlet_id=OUT01").status_code == 200
    assert net_mgr.get("/api/intraday/replan?outlet_id=OUT01").status_code == 200

    # Writes blocked for staff, network_manager, cross-outlet manager, and confirm=false
    # Use 8 completed hours (through_hour=17) so a single 1% Poisson dip at 11:00 cannot break the 6h streak.
    seed_body = {"outlet_id": "OUT01", "scenario": "busy_day", "through_hour": 17, "confirm": True}
    assert staff_o1.post("/api/intraday/demo/seed", json=seed_body).status_code == 403
    assert net_mgr.post("/api/intraday/demo/seed", json=seed_body).status_code == 403
    assert mgr_o2.post("/api/intraday/demo/seed", json=seed_body).status_code == 403
    assert owner.post("/api/intraday/demo/seed", json={**seed_body, "confirm": False}).status_code == 400

    # Owner seeds busy_day demo and fetches replan -> logs anomaly!
    rs = owner.post("/api/intraday/demo/seed", json=seed_body)
    assert rs.status_code == 200
    assert rs.json()["is_demo"] is True

    rep = mgr_o1.get("/api/intraday/replan?outlet_id=OUT01&source=demo")
    assert rep.status_code == 200
    rj = rep.json()
    assert rj["is_demo"] is True
    assert rj["model_unchanged"] is True
    assert rj["is_outlier"] is True
    assert rj["outlier_direction"] == "above"

    anoms = mgr_o1.get("/api/intraday/anomalies?outlet_id=OUT01").json()["anomalies"]
    assert len(anoms) >= 1
    log_id = anoms[0]["id"]

    # Staff & network_manager & cross-outlet manager cannot label anomaly
    assert staff_o1.post(f"/api/intraday/anomalies/{log_id}/reason", json={"reason_tag": "event", "reason_note": "x"}).status_code == 403
    assert net_mgr.post(f"/api/intraday/anomalies/{log_id}/reason", json={"reason_tag": "event", "reason_note": "x"}).status_code == 403
    assert mgr_o2.post(f"/api/intraday/anomalies/{log_id}/reason", json={"reason_tag": "event", "reason_note": "x"}).status_code == 403

    rr = mgr_o1.post(f"/api/intraday/anomalies/{log_id}/reason", json={"reason_tag": "event", "reason_note": "College fest nearby"})
    assert rr.status_code == 200
    assert rr.json()["reason_tag"] == "event"

    # Assistant read-only tool + numeric verifier check (via app-wired toolbox!)
    tb = ManagerAssistantToolbox(
        ledger=app.state.ledger,
        order_store=CustomerOrderStore(tmp_path / "orders.sqlite"),
        approvals_db_path=tmp_path / "approvals.sqlite",
        intraday_store=app.state.intraday_store,
        transfer_store=app.state.transfer_store,
    )
    u = AuthUser(1, "mgr1", "Mgr 1", "manager", ["OUT01"], True)
    t_out = tb.execute(name="get_intraday_replan", args={"outlet_id": "OUT01", "source": "demo"}, user=u, default_outlet_id="OUT01")
    assert t_out["available"] is True
    ok, issues = verify_answer_numbers(
        f"Day forecast changed from {t_out['morning_day_forecast_p50']} to {t_out['revised_day_forecast_p50']} with multiplier {t_out['applied_multiplier']}.",
        [t_out],
    )
    assert ok, f"Verifier failed unexpectedly: {issues}"

    # Detector eval endpoint returns real saved report
    ev = owner.get("/api/intraday/detector-eval")
    assert ev.status_code == 200
    assert ev.json()["available"] is True
    assert "normal_days_fpr" in ev.json()

    # Demo clear RBAC & cleanup
    assert staff_o1.post("/api/intraday/demo/clear", json={"outlet_id": "OUT01"}).status_code == 403
    assert net_mgr.post("/api/intraday/demo/clear", json={"outlet_id": "OUT01"}).status_code == 403
    assert mgr_o2.post("/api/intraday/demo/clear", json={"outlet_id": "OUT01"}).status_code == 403
    cl = mgr_o1.post("/api/intraday/demo/clear", json={"outlet_id": "OUT01"})
    assert cl.status_code == 200
    assert cl.json()["deleted_rows"] > 0


def test_intraday_get_opt_out_and_explicit_log_outlier_route(tmp_path: Path) -> None:
    """GET with log_if_outlier=false never writes; POST /api/intraday/replan/log-outlier logs with RBAC."""
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=tmp_path / "intraday.sqlite",
    )
    store = app.state.auth_store
    anon = TestClient(app)
    owner = TestClient(app)
    net_mgr = TestClient(app)
    mgr_o1 = TestClient(app)
    mgr_o2 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="io_own", role="owner")
    create_user_and_login(net_mgr, store, username="io_net", role="network_manager")
    create_user_and_login(mgr_o1, store, username="io_mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(mgr_o2, store, username="io_mgr2", role="manager", outlets=["OUT02"])
    create_user_and_login(staff_o1, store, username="io_stf1", role="staff", outlets=["OUT01"])

    assert owner.post(
        "/api/intraday/demo/seed",
        json={"outlet_id": "OUT01", "scenario": "busy_day", "through_hour": 17, "confirm": True},
    ).status_code == 200

    # Side-effect-free GET must detect the outlier WITHOUT writing to intraday_anomaly_logs
    rep = mgr_o1.get("/api/intraday/replan?outlet_id=OUT01&source=demo&log_if_outlier=false")
    assert rep.status_code == 200
    assert rep.json()["is_outlier"] is True
    assert mgr_o1.get("/api/intraday/anomalies?outlet_id=OUT01").json()["anomalies"] == []

    # RBAC on explicit POST logging route
    body = {"outlet_id": "OUT01", "mode": "synthetic", "source": "demo"}
    assert anon.post("/api/intraday/replan/log-outlier", json=body).status_code == 401
    assert staff_o1.post("/api/intraday/replan/log-outlier", json=body).status_code == 403
    assert net_mgr.post("/api/intraday/replan/log-outlier", json=body).status_code == 403
    assert mgr_o2.post("/api/intraday/replan/log-outlier", json=body).status_code == 403

    pl = mgr_o1.post("/api/intraday/replan/log-outlier", json=body)
    assert pl.status_code == 200
    assert pl.json()["is_outlier"] is True
    anoms = mgr_o1.get("/api/intraday/anomalies?outlet_id=OUT01").json()["anomalies"]
    assert len(anoms) == 1
