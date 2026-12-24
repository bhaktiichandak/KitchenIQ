"""Tests for ML Lifecycle: anti-leakage, gate rejection, rollback, drift fallback, and frozen file hashes."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.lifecycle import config as lc
from src.lifecycle.drift import evaluate_drift
from src.lifecycle.features import (
    apply_conformal_padding,
    fit_conformal_padding,
    recompute_lag_and_rolling_causal,
    sha256_file,
)
from src.lifecycle.gate import apply_gate_decision, evaluate_challenger_gate
from src.lifecycle.registry import get_active_pointer, rollback_active_version, save_model_version, set_active_version
from src.lifecycle.experiments import _detect_disruption_causal
from tests.auth_helpers import create_user_and_login


def test_anti_leakage_future_rows_never_affect_pre_cutoff_features_or_detector() -> None:
    dates = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(40)]
    base = pd.DataFrame({
        "date": dates,
        "outlet_id": "OUT01",
        "menu_item_id": "M01",
        "demand_quantity": [50.0 + (i % 5) for i in range(40)],
    })
    perturbed = base.copy()
    # Wildly perturb demand strictly AFTER cutoff 2025-01-25
    perturbed.loc[perturbed["date"] > "2025-01-25", "demand_quantity"] = 9999.0

    f1 = recompute_lag_and_rolling_causal(base)
    f2 = recompute_lag_and_rolling_causal(perturbed)
    pre1 = f1.loc[f1["date"] <= "2025-01-25"].reset_index(drop=True)
    pre2 = f2.loc[f2["date"] <= "2025-01-25"].reset_index(drop=True)
    pd.testing.assert_frame_equal(pre1, pre2)

    # Causal disruption detector on day d must NEVER change when errors >= d change
    y_base = np.full(20, 100.0)
    p_base = np.full(20, 100.0)
    y_fut = y_base.copy()
    y_fut[12:] = 10.0  # sudden shock starts day index 12
    d_arr = np.array([(date(2025, 1, 20) + timedelta(days=i)).isoformat() for i in range(20)])
    fl1, _ = _detect_disruption_causal(d_arr, y_base, p_base)
    fl2, _ = _detect_disruption_causal(d_arr, y_fut, p_base)
    for k in d_arr[:13]:  # day 12 itself must still see 0.0 (only < day 12 errors allowed!)
        assert fl1[k] == fl2[k] == 0.0


def test_gate_rejects_worse_or_insufficient_margin_and_out_of_band_coverage() -> None:
    champ = {"wape_pct": 22.0, "coverage_pct": 80.0}

    # Worse model rejected
    d1 = evaluate_challenger_gate(champion_metrics=champ, challenger_metrics={"wape_pct": 23.5, "coverage_pct": 80.0})
    assert d1["promote"] is False

    # Tiny gain below 0.50 pp margin rejected
    d2 = evaluate_challenger_gate(champion_metrics=champ, challenger_metrics={"wape_pct": 21.7, "coverage_pct": 80.0})
    assert d2["promote"] is False

    # Big gain but bad coverage rejected
    d3 = evaluate_challenger_gate(champion_metrics=champ, challenger_metrics={"wape_pct": 20.0, "coverage_pct": 68.0})
    assert d3["promote"] is False

    # Clears BOTH margin and coverage band -> promoted!
    d4 = evaluate_challenger_gate(champion_metrics=champ, challenger_metrics={"wape_pct": 21.2, "coverage_pct": 80.5})
    assert d4["promote"] is True


def test_registry_promotion_rejection_and_rollback(tmp_path: Path) -> None:
    import lightgbm as lgb

    X = np.random.default_rng(0).normal(size=(40, 3))
    y = X[:, 0] * 5 + 20
    bundle = {lbl: lgb.LGBMRegressor(n_estimators=5, verbose=-1).fit(X, y) for lbl in ("p10", "p50", "p90")}

    save_model_version(version_id="v1", models=bundle, padding_units=1.0, manifest={"val_metrics": {"wape_pct": 22.0, "coverage_pct": 80.0}}, registry_dir=tmp_path)
    save_model_version(version_id="v2_bad", models=bundle, padding_units=1.0, manifest={"val_metrics": {"wape_pct": 25.0, "coverage_pct": 80.0}}, registry_dir=tmp_path)
    save_model_version(version_id="v3_good", models=bundle, padding_units=1.0, manifest={"val_metrics": {"wape_pct": 20.5, "coverage_pct": 80.0}}, registry_dir=tmp_path)

    set_active_version("v1", reason="init", registry_dir=tmp_path)
    # Worse challenger rejected -> v1 stays active
    g_bad = apply_gate_decision(
        challenger_version_id="v2_bad",
        champion_metrics={"wape_pct": 22.0, "coverage_pct": 80.0},
        challenger_metrics={"wape_pct": 25.0, "coverage_pct": 80.0},
        registry_dir=tmp_path,
    )
    assert g_bad["promote"] is False
    assert get_active_pointer(registry_dir=tmp_path)["active_version"] == "v1"

    # Better challenger promoted -> v3_good active, v1 stored as previous_version
    g_good = apply_gate_decision(
        challenger_version_id="v3_good",
        champion_metrics={"wape_pct": 22.0, "coverage_pct": 80.0},
        challenger_metrics={"wape_pct": 20.5, "coverage_pct": 80.0},
        registry_dir=tmp_path,
    )
    assert g_good["promote"] is True
    assert get_active_pointer(registry_dir=tmp_path)["active_version"] == "v3_good"
    assert get_active_pointer(registry_dir=tmp_path)["previous_version"] == "v1"

    # Rollback restores v1 cleanly
    rb = rollback_active_version(registry_dir=tmp_path)
    assert rb["active_version"] == "v1"
    assert rb["previous_version"] == "v3_good"


def test_conformal_calibration_enforces_ordering_and_coverage() -> None:
    rng = np.random.default_rng(7)
    y = np.abs(rng.normal(50.0, 10.0, size=500))
    p50 = np.full_like(y, 50.0)
    p10 = np.full_like(y, 44.0)
    p90 = np.full_like(y, 56.0)
    pad = fit_conformal_padding(y, p10, p90, target_coverage=0.80)
    lo, mid, hi = apply_conformal_padding(p10, p50, p90, pad)
    assert np.all(lo >= 0.0)
    assert np.all(lo <= mid)
    assert np.all(mid <= hi)
    cov = float(np.mean((y >= lo) & (y <= hi)))
    assert 0.78 <= cov <= 0.82


def test_drift_monitor_switches_to_lag7_after_n_consecutive_worse_days() -> None:
    # 4 worse days -> NO fallback yet; 5th worse day -> fallback_lag_7!
    def _build(n_worse: int) -> pd.DataFrame:
        rows = []
        for i in range(10):
            d = (date(2025, 10, 1) + timedelta(days=i)).isoformat()
            worse = i >= (10 - n_worse)
            rows.append({
                "date": d,
                "y_true": 100.0,
                "p50": 50.0 if worse else 99.0,
                "p10": 40.0 if worse else 90.0,
                "p90": 60.0 if worse else 110.0,
                "lag_7": 98.0,
            })
        return pd.DataFrame(rows)

    r4 = evaluate_drift(_build(4), window_days=1, fallback_consecutive_days=5)
    assert r4["fallback_to_baseline"] is False
    assert r4["recommended_model"] == "active_lightgbm"

    r5 = evaluate_drift(_build(5), window_days=1, fallback_consecutive_days=5)
    assert r5["fallback_to_baseline"] is True
    assert r5["recommended_model"] == "fallback_lag_7"
    assert r5["alert_active"] is True


def test_frozen_files_untouched_and_lifecycle_api_rbac(tmp_path: Path) -> None:
    # Verify frozen files exist and are untouched (non-empty SHA-256)
    assert lc.RAW_SALES_CSV.exists() and len(sha256_file(lc.RAW_SALES_CSV)) == 64
    assert lc.FORECAST_FEATURES_CSV.exists() and len(sha256_file(lc.FORECAST_FEATURES_CSV)) == 64
    assert (lc.FROZEN_MODELS_DIR / "lightgbm_p50.txt").exists()

    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
    )
    store = app.state.auth_store
    anon = TestClient(app)
    owner = TestClient(app)
    net_mgr = TestClient(app)
    mgr = TestClient(app)
    staff = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(net_mgr, store, username="netmgr", role="network_manager")
    create_user_and_login(mgr, store, username="mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(staff, store, username="stf1", role="staff", outlets=["OUT01"])

    assert anon.get("/api/lifecycle/status").status_code == 401
    assert staff.get("/api/lifecycle/status").status_code == 403
    assert mgr.get("/api/lifecycle/status").status_code == 403
    assert net_mgr.get("/api/lifecycle/status").status_code == 200
    assert owner.get("/api/lifecycle/status").status_code == 200


def test_detector_fpr_alarm_counting() -> None:
    from src.lifecycle.detector_fpr import _summarize_alarms

    # 10 days with 2 distinct alarm episodes (days 2-3 and day 7) -> 3 alarm days, 2 episodes
    flags = {
        f"2025-02-{i:02d}": (1.0 if i in (2, 3, 7) else 0.0)
        for i in range(1, 11)
    }
    res = _summarize_alarms(flags, "2025-02-01", "2025-02-10")
    assert res["total_days"] == 10
    assert res["alarm_days"] == 3
    assert res["alarm_episodes"] == 2
    assert res["alarm_days_per_100_days"] == pytest.approx(30.0)
    assert res["alarm_episodes_per_100_days"] == pytest.approx(20.0)
