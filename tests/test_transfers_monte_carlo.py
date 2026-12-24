"""Tests for Monte Carlo inter-outlet transfer benefit evaluation."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.transfers.monte_carlo import run_monte_carlo_transfer_eval
from tests.auth_helpers import create_user_and_login


def test_monte_carlo_reproducible_ordered_percentiles_and_net_identity() -> None:
    r1 = run_monte_carlo_transfer_eval(n_draws=40, seed=42)
    r2 = run_monte_carlo_transfer_eval(n_draws=40, seed=42)
    r3 = run_monte_carlo_transfer_eval(n_draws=40, seed=99)

    assert r1 == r2, "Same seed must produce identical Monte Carlo results"
    assert r1["metrics"] != r3["metrics"] or r1["avg_transfers_per_draw"] != r3["avg_transfers_per_draw"] or r1["seed"] != r3["seed"]

    assert r1["is_synthetic"] is True
    assert "baseline_sS" in r1["opening_stock_policy"]
    assert "expiry_buffer_days" in r1["waste_explanation"]
    assert 0.0 <= r1["share_of_draws_helped"] <= 1.0
    assert r1["residual_vector_count"] > 0

    for k, m in r1["metrics"].items():
        assert m["p10"] <= m["median"] <= m["p90"], f"Percentiles disordered for {k}: {m}"

    # Mean net benefit identity: GM avoided + waste saved - transport cost
    ms = r1["metrics"]
    expected_net_mean = (
        ms["stockouts_avoided_gross_margin_inr"]["mean"]
        + ms["waste_saved_inr"]["mean"]
        - ms["transport_cost_inr"]["mean"]
    )
    assert ms["net_benefit_inr"]["mean"] == pytest.approx(expected_net_mean, abs=0.05)


def test_monte_carlo_api_rbac(tmp_path: Path) -> None:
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

    assert anon.get("/api/transfers/monte-carlo?n_draws=20").status_code == 401
    assert staff.get("/api/transfers/monte-carlo?n_draws=20").status_code == 403
    assert mgr.get("/api/transfers/monte-carlo?n_draws=20").status_code == 403
    assert net_mgr.get("/api/transfers/monte-carlo?n_draws=20").status_code == 200
    r = owner.get("/api/transfers/monte-carlo?n_draws=20&seed=42")
    assert r.status_code == 200
    assert r.json()["is_synthetic"] is True
