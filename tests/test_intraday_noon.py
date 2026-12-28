"""Tests for Phase 1b Scenario-Based Noon View, caching, gating, and pre-registered eval output."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from src import config
from src.api.main import create_app
from src.auth.store import AuthStore
from src.intraday.config import DEFAULT_CONFIG
from src.intraday.noon_preregister_config import (
    CANDIDATE_GRID,
    OPENING_STOCK_MULTIPLIERS,
    SAME_DAY_UNMODELLED_NOTE,
    SHOCK_MIXES,
)
from src.intraday.scenarios import PHASE1B_EVAL_PATH
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.ledger.stock_ledger import StockLedger


def _make_client(tmp_path: Path, *, seed_stock: bool = True) -> tuple[TestClient, Path]:
    auth_path = tmp_path / "auth.sqlite"
    ledger_path = tmp_path / "ledger.sqlite"
    intraday_path = tmp_path / "intraday.sqlite"
    auth = AuthStore(auth_path)
    auth.create_user(
        username="noon_owner",
        display_name="Noon Owner",
        password="NoonPassword123!",
        role="owner",
        outlets=["OUT01"],
    )
    ledger = StockLedger(ledger_path)
    if seed_stock:
        seed_demo_opening_count(ledger, outlet_id="OUT01")
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=ledger_path,
        auth_db_path=auth_path,
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=intraday_path,
    )
    client = TestClient(app)
    r = client.post("/api/auth/login", json={"username": "noon_owner", "password": "NoonPassword123!"})
    assert r.status_code == 200
    return client, intraday_path


def test_hard_detector_frozen_unchanged() -> None:
    assert DEFAULT_CONFIG.consecutive_hours_required == 6
    assert DEFAULT_CONFIG.outlier_pct_threshold == 0.25
    assert DEFAULT_CONFIG.service_open_hour == 10
    assert DEFAULT_CONFIG.service_close_hour == 22


def test_phase1b_eval_json_complete_and_valid() -> None:
    assert PHASE1B_EVAL_PATH.exists(), "phase1b_noon_eval.json must exist"
    data = json.loads(PHASE1B_EVAL_PATH.read_text(encoding="utf-8"))
    assert data["hard_alert_rule_unchanged"] == "a_current_consec6_or"
    assert data["hard_alert_consecutive_hours_unchanged"] == 6
    assert data["decision_outcome"]["default_display_mode"] in ("two_scenarios_equal", "corrected_default")
    assert data["real_qr_orders_separate"]["served_or_billed"] == 0
    assert data["same_day_unmodelled_note"] == SAME_DAY_UNMODELLED_NOTE

    # Check config commit timestamp is strictly earlier than evaluation completion
    cfg_ts = data["preregistered_config_commit"]["timestamp"]
    eval_ts = data["evaluation_completed_at"]
    assert cfg_ts < eval_ts, f"Config commit {cfg_ts} must precede eval {eval_ts}"

    expected_mixes = {m[0] for m in SHOCK_MIXES}
    expected_stocks = {f"{s:.2f}" for s in OPENING_STOCK_MULTIPLIERS}
    assert len(CANDIDATE_GRID) == 16

    for seed_key in ("seed_a_calibrate", "seed_b_holdout", "seed_c_new_holdout"):
        cands = data[seed_key]["candidates"]
        assert len(cands) == 16
        for cid, c in cands.items():
            assert set(c["primary_1400"]["mixes"].keys()) == expected_mixes
            assert set(c["by_opening_stock"].keys()) == expected_stocks
            for sm in expected_stocks:
                st = c["by_opening_stock"][sm]
                assert "false_warnings_ever_per_100_normal_no_ro" in st
                assert "false_warnings_1400_per_100_normal_no_ro" in st
                assert "precision_pct" in st and "recall_pct" in st
                assert "missed_never_named_pct" in st and "named_after_runout_pct" in st
                lg = st["lead_gain_vs_hard_alert"]
                assert lg["check_sum_equals_true_runouts"] is True, f"a+b+c+d mismatch on {seed_key}/{cid}/{sm}"
                assert (
                    lg["a_both_fired_count"]
                    + lg["b_scenario_only_count"]
                    + lg["c_hard_alert_only_count"]
                    + lg["d_neither_count"]
                    == st["true_runout_days_total"]
                )


def test_noon_scenarios_inactive_with_zero_orders(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    resp = client.get("/api/intraday/replan?outlet_id=OUT01&mode=synthetic&source=real")
    assert resp.status_code == 200
    body = resp.json()
    ns = body["noon_scenarios"]
    assert ns["active"] is False
    assert "No served/billed orders" in ns["inactive_reason"]
    assert ns["pace_continues"]["multiplier"] == 1.0
    assert ns["costly_actions_unlocked_by_hard_alert"] is False


def test_noon_scenarios_active_at_1400_equal_prominence_and_gated(tmp_path: Path) -> None:
    client, intraday_path = _make_client(tmp_path)
    # Seed busy day ONLY through hour 13 (10:00-13:59 -> 4 completed hours, BEFORE 6h hard alert!)
    s = client.post(
        "/api/intraday/demo/seed",
        json={"outlet_id": "OUT01", "scenario": "busy_day", "through_hour": 13, "mode": "synthetic", "confirm": True},
    )
    assert s.status_code == 200

    # Snapshot anomaly row count & verify no real DB writes
    with sqlite3.connect(intraday_path) as conn:
        anom_before = int(conn.execute("SELECT COUNT(*) FROM intraday_anomaly_logs").fetchone()[0])

    resp = client.get("/api/intraday/replan?outlet_id=OUT01&mode=synthetic&source=demo")
    assert resp.status_code == 200
    body = resp.json()
    assert body["is_outlier"] is False, "6h hard alert must NOT fire with only 4 completed hours"
    assert body["completed_hours"] == 4

    ns = body["noon_scenarios"]
    assert ns["active"] is True
    assert ns["hard_alert_active"] is False
    assert ns["costly_actions_unlocked_by_hard_alert"] is False
    assert ns["costly_actions_gate_reason"] is not None
    assert ns["back_to_normal"]["is_assumption"] is False
    assert ns["pace_continues"]["is_assumption"] is True
    assert "ASSUMPTION" in ns["pace_continues"]["badge"]
    assert "NOT a forecast" in ns["pace_continues"]["badge"]
    assert ns["same_day_unmodelled_note"] == SAME_DAY_UNMODELLED_NOTE
    assert "limited within one day" in ns["honesty_note"]
    assert "No real QR orders" in ns["honesty_note"]

    # If any shortage cannot arrive today, exact wording must be attached
    for card_key in ("back_to_normal", "pace_continues"):
        for sh in ns[card_key]["shortages"]:
            if not sh["can_arrive_today"]:
                assert sh["same_day_note"] == SAME_DAY_UNMODELLED_NOTE

    # Soft view must not log a hard-alert anomaly row
    with sqlite3.connect(intraday_path) as conn:
        anom_after = int(conn.execute("SELECT COUNT(*) FROM intraday_anomaly_logs").fetchone()[0])
    assert anom_after == anom_before


def test_noon_scenarios_inactive_with_one_completed_hour(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    s = client.post(
        "/api/intraday/demo/seed",
        json={"outlet_id": "OUT01", "scenario": "busy_day", "through_hour": 10, "mode": "synthetic", "confirm": True},
    )
    assert s.status_code == 200
    body = client.get("/api/intraday/replan?outlet_id=OUT01&mode=synthetic&source=demo").json()
    assert body["completed_hours"] == 1
    assert body["noon_scenarios"]["active"] is False
    assert "at least 2 completed" in body["noon_scenarios"]["inactive_reason"]


def test_replan_cache_invalidates_on_demo_seed_and_clear(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    # Initial demo query (no rows yet)
    r1 = client.get("/api/intraday/replan?outlet_id=OUT01&mode=synthetic&source=demo").json()
    assert r1["noon_scenarios"]["active"] is False

    # Seed busy day -> cache MUST invalidate immediately
    client.post(
        "/api/intraday/demo/seed",
        json={"outlet_id": "OUT01", "scenario": "busy_day", "through_hour": 13, "mode": "synthetic", "confirm": True},
    ).raise_for_status()
    r2 = client.get("/api/intraday/replan?outlet_id=OUT01&mode=synthetic&source=demo").json()
    assert r2["noon_scenarios"]["active"] is True
    assert r2["demo_scenario"] == "busy_day"

    # Clear demo -> cache MUST invalidate immediately
    client.post("/api/intraday/demo/clear", json={"outlet_id": "OUT01"}).raise_for_status()
    r3 = client.get("/api/intraday/replan?outlet_id=OUT01&mode=synthetic&source=demo").json()
    assert r3["noon_scenarios"]["active"] is False
    assert r3["order_count_used"] == 0


def test_noon_eval_endpoint_serves_report(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    r = client.get("/api/intraday/noon-eval")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["decision_outcome"]["qualifying_candidates_count"] == 0
    assert body["decision_outcome"]["default_display_mode"] == "two_scenarios_equal"


def test_phase1b_extension_1200_1300_checkpoints_valid() -> None:
    ext_path = config.PROJECT_ROOT / "reports" / "intraday" / "phase1b_noon_checkpoints.json"
    assert ext_path.exists(), "phase1b_noon_checkpoints.json must exist"
    data = json.loads(ext_path.read_text(encoding="utf-8"))
    assert data["hard_alert_rule_unchanged"] == "a_current_consec6_or"
    assert data["hard_alert_consecutive_hours_unchanged"] == 6
    assert data["preregistered_config_commit"]["timestamp"] < data["evaluation_completed_at"]

    expected_stocks = {f"{s:.2f}" for s in OPENING_STOCK_MULTIPLIERS}
    for sk in ("seed_a_calibrate", "seed_b_holdout", "seed_c_new_holdout"):
        cps = data[sk]["checkpoints"]
        assert set(cps.keys()) == {"1200", "1300"}
        for cp_tag, exp_h, exp_cnt in (("1200", 11, 2), ("1300", 12, 3)):
            cp = cps[cp_tag]
            assert cp["last_completed_hour"] == exp_h
            assert cp["completed_hours"] == exp_cnt
            assert set(cp["by_shrinkage_k"].keys()) == {"k015", "k030", "k060", "k100"}
            for k_tag, item in cp["by_shrinkage_k"].items():
                assert set(item["by_opening_stock"].keys()) == expected_stocks
                for sm in expected_stocks:
                    st = item["by_opening_stock"][sm]
                    assert "false_warnings_snapshot_per_100_normal_no_ro" in st
                    assert "precision_pct" in st and "recall_pct" in st
                    lg = st["lead_gain_vs_hard_alert"]
                    assert lg["check_sum_equals_true_runouts"] is True
                    assert (
                        lg["a_both_fired_count"]
                        + lg["b_scenario_only_count"]
                        + lg["c_hard_alert_only_count"]
                        + lg["d_neither_count"]
                        == st["true_runout_days_total"]
                    )


def test_kpi_label_hides_hard_mult_when_alert_not_fired() -> None:
    tsx_path = config.PROJECT_ROOT / "frontend" / "src" / "components" / "IntradayReplanPanel.tsx"
    text = tsx_path.read_text(encoding="utf-8")
    assert "export function formatDayEstimateKpi" in text
    assert 'title: "Day estimate so far"' in text
    assert 'subtitle: "actual so far + morning forecast for the rest"' in text
    assert "showHardMultiplier: false" in text
    assert 'title: "Morning → Hard-Alert Day"' in text
    assert "Hard mult.: ×${data.applied_multiplier ?? 1}" in text
    assert 'data-testid="kpi-day-estimate"' in text

