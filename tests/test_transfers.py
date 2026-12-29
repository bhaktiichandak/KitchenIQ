"""Comprehensive tests for Outlet Stock Sharing (Transfers), migration safety & 3-layout simulation."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.ledger.stock_ledger import StockLedger
from src.town.seed_town_demo import seed_town_demo_ledger
from src.transfers.evaluate import run_benefit_simulations
from src.transfers.policy import TransferRoute
from src.transfers.store import TransferConflictError, TransferStore, TransferValidationError
from src.transfers.suggestions import generate_transfer_suggestions
from tests.auth_helpers import create_user_and_login


def _make_clients(tmp_path: Path):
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
    mgr_o1 = TestClient(app)
    mgr_o2 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(net_mgr, store, username="netlead", role="network_manager")
    create_user_and_login(mgr_o1, store, username="mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(mgr_o2, store, username="mgr2", role="manager", outlets=["OUT02"])
    create_user_and_login(staff_o1, store, username="stf1", role="staff", outlets=["OUT01"])
    return app, anon, owner, net_mgr, mgr_o1, mgr_o2, staff_o1


def test_legacy_ledger_migration_backs_up_and_preserves_every_row(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_ledger.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE stock_ledger_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL CHECK (event_type IN (
                    'opening_count', 'delivery', 'sales_depletion', 'waste', 'physical_count_correction'
                )),
                event_date TEXT NOT NULL,
                outlet_id TEXT NOT NULL,
                ingredient_id TEXT NOT NULL,
                qty_delta REAL NOT NULL,
                unit TEXT NOT NULL,
                expiry_date TEXT,
                variance_qty REAL,
                po_id TEXT,
                note TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL DEFAULT 'system',
                is_demo INTEGER NOT NULL DEFAULT 0,
                timestamp_utc TEXT NOT NULL
            );
            INSERT INTO stock_ledger_events VALUES
                (1, 'opening_count', '2026-12-20', 'OUT01', 'ING017', 50.0, 'kg', '2026-12-28', NULL, NULL, 'init', 'own', 0, '2026-12-20T00:00:00+00:00'),
                (2, 'waste', '2026-12-21', 'OUT01', 'ING017', -2.0, 'kg', '2026-12-28', NULL, NULL, 'spoil', 'mgr1', 0, '2026-12-21T00:00:00+00:00');
            """
        )
        conn.commit()

    StockLedger(db_path)
    backups = list(tmp_path.glob("legacy_ledger.sqlite.bak.*"))
    assert len(backups) == 1, "Expected timestamped backup BEFORE ledger migration"

    with sqlite3.connect(db_path) as conn:
        ddl = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='stock_ledger_events'").fetchone()[0]
        assert "'transfer_out'" in ddl and "'transfer_in'" in ddl and "'transfer_loss'" in ddl
        rows = conn.execute("SELECT event_id, event_type, outlet_id, ingredient_id, qty_delta, note, actor, is_demo FROM stock_ledger_events ORDER BY event_id").fetchall()

    assert rows == [
        (1, "opening_count", "OUT01", "ING017", 50.0, "init", "own", 0),
        (2, "waste", "OUT01", "ING017", -2.0, "spoil", "mgr1", 0),
    ]


def test_full_workflow_rbac_batch_expiry_and_town_integration(tmp_path: Path, frozen_today: date) -> None:
    app, anon, owner, net_mgr, mgr_o1, mgr_o2, staff_o1 = _make_clients(tmp_path)
    ledger: StockLedger = app.state.ledger
    today = frozen_today
    exp_s = (today + timedelta(days=7)).isoformat()

    # Donor OUT02 has 60 kg Paneer batch; receiver OUT01 has 0
    ledger.add_opening_or_delivery(
        event_type="opening_count", event_date=today.isoformat(), outlet_id="OUT02",
        ingredient_id="ING017", qty=60.0, expiry_date=exp_s, actor="own", note="Donor stock", batch_code="PNR-O2-01",
    )

    # RBAC checks on read endpoints
    assert anon.get("/api/transfers").status_code == 401
    assert staff_o1.get("/api/transfers").status_code == 403
    assert net_mgr.get("/api/transfers").status_code == 200
    assert net_mgr.get("/api/transfers/suggestions").status_code == 200
    assert net_mgr.get("/api/transfers/benefit-simulation").status_code == 200

    # Receiver OUT01 manager requests 15 kg from OUT02; network_manager & staff blocked
    req_body = {"from_outlet_id": "OUT02", "to_outlet_id": "OUT01", "ingredient_id": "ING017", "requested_qty": 15.0, "reason": "Evening rush"}
    assert net_mgr.post("/api/transfers/request", json=req_body).status_code == 403
    assert staff_o1.post("/api/transfers/request", json=req_body).status_code == 403
    assert mgr_o2.post("/api/transfers/request", json=req_body).status_code == 403  # donor cannot initiate for receiver OUT01

    r = mgr_o1.post("/api/transfers/request", json=req_body)
    assert r.status_code == 200
    tr = r.json()
    tid = tr["transfer_id"]
    assert tr["status"] == "requested"
    assert tr["requires_cold_chain"] is True
    assert tr["batches"][0]["batch_code"] == "PNR-O2-01"
    assert tr["batches"][0]["expiry_date"] == exp_s

    # Duplicate open request for same (OUT01, ING017) blocked (409)
    assert mgr_o1.post("/api/transfers/request", json=req_body).status_code == 409

    def _bal_qty(oid: str, iid: str) -> float:
        return next(b["estimated_stock_qty"] for b in ledger.get_estimated_balances(oid) if b["ingredient_id"] == iid)

    # Stock has NOT left donor yet at 'requested'
    assert _bal_qty("OUT02", "ING017") == pytest.approx(60.0)

    # Receiver cannot approve for donor; network_manager cannot approve
    assert mgr_o1.post(f"/api/transfers/{tid}/approve", json={}).status_code == 403
    assert net_mgr.post(f"/api/transfers/{tid}/approve", json={}).status_code == 403

    # Donor OUT02 approves
    ra = mgr_o2.post(f"/api/transfers/{tid}/approve", json={"reason": "OK to share"})
    assert ra.status_code == 200
    assert ra.json()["status"] == "approved"
    # Double approval blocked (409)
    assert mgr_o2.post(f"/api/transfers/{tid}/approve", json={}).status_code == 409
    # Stock STILL at donor until 'in_transit'
    assert _bal_qty("OUT02", "ING017") == pytest.approx(60.0)

    # Donor dispatches -> stock leaves donor HERE!
    rd = mgr_o2.post(f"/api/transfers/{tid}/dispatch", json={})
    assert rd.status_code == 200
    assert rd.json()["status"] == "in_transit"
    assert _bal_qty("OUT02", "ING017") == pytest.approx(45.0)
    assert not ledger.has_stock_data("OUT01")  # not entered receiver yet!

    # Town Dashboard shows in-transit transfer count
    town = owner.get("/api/town/overview").json()
    assert town["in_transit_transfers_count"] == 1
    assert town["open_transfer_requests_count"] == 0

    # Receiver confirms partial receipt (13.0 usable out of 15.0 shipped -> 2.0 transit loss)
    sbid = tr["batches"][0]["source_batch_id"]
    assert mgr_o2.post(f"/api/transfers/{tid}/receive", json={"receipts": [{"source_batch_id": sbid, "received_qty": 13.0}]}).status_code == 403
    rr = mgr_o1.post(f"/api/transfers/{tid}/receive", json={"receipts": [{"source_batch_id": sbid, "received_qty": 13.0}], "note": "2 kg damaged"})
    assert rr.status_code == 200
    done = rr.json()
    assert done["status"] == "received"
    assert done["received_qty"] == pytest.approx(13.0)
    assert done["loss_qty"] == pytest.approx(2.0)
    assert done["expired_on_arrival_qty"] == pytest.approx(0.0)
    assert len(done["audit_log"]) == 4  # requested, approved, in_transit, received

    # Receiver batch preserves original expiry_date & batch_code!
    r_batches = ledger.get_batches_df("OUT01")
    assert len(r_batches) == 1
    assert str(r_batches.iloc[0]["expiry_date"])[:10] == exp_s
    assert str(r_batches.iloc[0]["batch_label"]) == "PNR-O2-01"
    assert float(r_batches.iloc[0]["available_qty"]) == pytest.approx(13.0)

    # Double receipt blocked (409)
    assert mgr_o1.post(f"/api/transfers/{tid}/receive", json={"receipts": [{"source_batch_id": sbid, "received_qty": 13.0}]}).status_code == 409


def test_edge_cases_stock_changed_after_approval_cold_chain_and_expired_on_arrival(tmp_path: Path, frozen_today: date) -> None:
    ledger = StockLedger(tmp_path / "edge.sqlite")
    today = frozen_today
    exp_ok = (today + timedelta(days=5)).isoformat()

    # 1. Cold-chain blocked route fixture rejects chilled/frozen items
    blocked_routes = {
        ("OUT02", "OUT01"): TransferRoute("OUT02", "OUT01", 3.0, 4.0, 250.0, 0, cold_chain_allowed=False, is_synthetic=True)
    }
    ts_blocked = TransferStore(ledger, routes_override=blocked_routes)
    ledger.add_opening_or_delivery(
        event_type="opening_count", event_date=today.isoformat(), outlet_id="OUT02",
        ingredient_id="ING017", qty=30.0, expiry_date=exp_ok, actor="own", note="Cold item", batch_code="COLD-1",
    )
    with pytest.raises(TransferValidationError, match="cold chain"):
        ts_blocked.create_request(from_outlet_id="OUT02", to_outlet_id="OUT01", ingredient_id="ING017", requested_qty=10.0, actor="mgr1", actor_role="manager")

    # 2. Stock changed after approval -> dispatch fails cleanly (ConflictError, zero partial deduction)
    ts = TransferStore(ledger)
    tr = ts.create_request(from_outlet_id="OUT02", to_outlet_id="OUT01", ingredient_id="ING017", requested_qty=20.0, actor="mgr1", actor_role="manager", today=today)
    ts.approve(transfer_id=tr["transfer_id"], actor="mgr2", actor_role="manager")
    # Donor wastes 15 kg leaving only 15 kg (< 20 kg approved)
    ledger.record_waste(event_date=today.isoformat(), outlet_id="OUT02", ingredient_id="ING017", qty=15.0, actor="mgr2", note="spoilage")
    with pytest.raises(TransferConflictError, match="Stock changed after approval"):
        ts.dispatch(transfer_id=tr["transfer_id"], actor="mgr2", actor_role="manager", today=today)
    # Donor balance remains untouched at 15.0 kg!
    p_bal = next(b["estimated_stock_qty"] for b in ledger.get_estimated_balances("OUT02") if b["ingredient_id"] == "ING017")
    assert p_bal == pytest.approx(15.0)

    # 3. Quantity above remaining blocked
    with pytest.raises(TransferConflictError):
        ts.create_request(from_outlet_id="OUT02", to_outlet_id="OUT03", ingredient_id="ING017", requested_qty=99.0, actor="own", actor_role="owner", today=today)

    # 4. Expired on arrival -> NEVER enters usable receiver stock, recorded as waste!
    tr2 = ts.create_request(from_outlet_id="OUT02", to_outlet_id="OUT03", ingredient_id="ING017", requested_qty=10.0, actor="own", actor_role="owner", today=today)
    ts.approve(transfer_id=tr2["transfer_id"], actor="own", actor_role="owner")
    ts.dispatch(transfer_id=tr2["transfer_id"], actor="own", actor_role="owner", today=today)
    sbid = tr2["batches"][0]["source_batch_id"]
    late_arrival = date.fromisoformat(exp_ok) + timedelta(days=2)
    rec = ts.receive(transfer_id=tr2["transfer_id"], actor="own", actor_role="owner", receipts=[{"source_batch_id": sbid, "received_qty": 10.0}], receipt_date=late_arrival)
    assert rec["received_qty"] == pytest.approx(0.0)
    assert rec["expired_on_arrival_qty"] == pytest.approx(10.0)
    assert rec["loss_qty"] == pytest.approx(0.0)
    assert not ledger.has_stock_data("OUT03")  # ZERO usable batches entered receiver!
    waste_events = [e for e in ledger.get_events("OUT03") if e["event_type"] == "waste"]
    assert len(waste_events) == 1 and abs(float(waste_events[0]["qty_delta"])) == pytest.approx(10.0)


def test_suggestions_skip_open_duplicates_and_respect_cold_chain(tmp_path: Path) -> None:
    ledger = StockLedger(tmp_path / "sug_ledger.sqlite")
    seed_town_demo_ledger(ledger, confirm=True)
    ts = TransferStore(ledger)

    res1 = generate_transfer_suggestions(ledger=ledger, active_transfer_pairs=ts.active_pairs())
    assert len(res1["suggestions"]) > 0
    first = res1["suggestions"][0]
    assert "Donor " in first["arithmetic"] and "Synthetic transport cost" in first["arithmetic"]

    # Create open request for that exact (to_outlet_id, ingredient_id) -> MUST NOT be re-suggested!
    ts.create_request(
        from_outlet_id=first["from_outlet_id"], to_outlet_id=first["to_outlet_id"],
        ingredient_id=first["ingredient_id"], requested_qty=first["suggested_qty"],
        actor="own", actor_role="owner", source_type="suggestion",
    )
    res2 = generate_transfer_suggestions(ledger=ledger, active_transfer_pairs=ts.active_pairs())
    assert all(
        not (s["to_outlet_id"] == first["to_outlet_id"] and s["ingredient_id"] == first["ingredient_id"])
        for s in res2["suggestions"]
    )
    assert any(
        sk["to_outlet_id"] == first["to_outlet_id"] and sk["ingredient_id"] == first["ingredient_id"]
        for sk in res2["skipped_open_transfers"]
    )


def test_benefit_simulation_reports_all_three_layouts_deterministically() -> None:
    out1 = run_benefit_simulations()
    out2 = run_benefit_simulations()
    assert out1 == out2  # strictly deterministic
    assert out1["is_synthetic"] is True
    assert "hand-made" in out1["disclaimer"].lower()

    keys = [x["layout_key"] for x in out1["layouts"]]
    assert keys == ["primary_demo", "alt_demo", "balanced_no_imbalance"]
    for lay in out1["layouts"]:
        assert len(lay["per_outlet"]) == 5
        assert isinstance(lay["transport_cost_outweighs_savings"], bool)
        assert lay["verdict"]
    balanced = next(x for x in out1["layouts"] if x["layout_key"] == "balanced_no_imbalance")
    assert balanced["transfers_planned"] == 0
    assert balanced["transport_cost_inr"] == 0.0


def test_branch_outlet_scoping_and_main_outlet_full_view(tmp_path: Path, frozen_today: date) -> None:
    app, anon, owner, net_mgr, mgr_o1, mgr_o2, staff_o1 = _make_clients(tmp_path)
    ledger: StockLedger = app.state.ledger
    today = frozen_today
    exp_s = (today + timedelta(days=7)).isoformat()

    # Seed transfer OUT02 -> OUT03 (does NOT involve OUT01 or OUT04)
    ledger.add_opening_or_delivery(
        event_type="opening_count", event_date=today.isoformat(), outlet_id="OUT02",
        ingredient_id="ING017", qty=50.0, expiry_date=exp_s, actor="own", note="Donor stock", batch_code="PNR-O2-SC",
    )
    r_create = owner.post(
        "/api/transfers/request",
        json={"from_outlet_id": "OUT02", "to_outlet_id": "OUT03", "ingredient_id": "ING017", "requested_qty": 10.0, "reason": "Scope test"},
    )
    assert r_create.status_code == 200
    tid = r_create.json()["transfer_id"]

    # Anon & staff blocked
    assert anon.get("/api/transfers").status_code == 401
    assert anon.get("/api/transfers?outlet_id=OUT02").status_code == 401
    assert staff_o1.get("/api/transfers").status_code == 403
    assert staff_o1.get("/api/transfers?outlet_id=OUT01").status_code == 403
    assert staff_o1.get("/api/transfers/suggestions?outlet_id=OUT01").status_code == 403

    # Main outlet admin (owner) & read-only network_manager see full list when unfiltered
    assert [t["transfer_id"] for t in owner.get("/api/transfers").json()["transfers"]] == [tid]
    assert [t["transfer_id"] for t in net_mgr.get("/api/transfers").json()["transfers"]] == [tid]
    assert net_mgr.get("/api/transfers?outlet_id=OUT04").json()["transfers"] == []
    assert [t["transfer_id"] for t in net_mgr.get("/api/transfers?outlet_id=OUT02").json()["transfers"]] == [tid]

    # Branch outlet queries only return transfers involving that outlet
    assert [t["transfer_id"] for t in owner.get("/api/transfers?outlet_id=OUT02").json()["transfers"]] == [tid]
    assert [t["transfer_id"] for t in owner.get("/api/transfers?outlet_id=OUT03").json()["transfers"]] == [tid]
    assert owner.get("/api/transfers?outlet_id=OUT04").json()["transfers"] == []
    assert owner.get("/api/transfers?outlet_id=OUT05").json()["transfers"] == []

    # Branch managers only see their own outlet's transfers and get 403 for other outlets
    assert mgr_o1.get("/api/transfers").json()["transfers"] == []
    assert mgr_o1.get("/api/transfers?outlet_id=OUT02").status_code == 403
    assert [t["transfer_id"] for t in mgr_o2.get("/api/transfers").json()["transfers"]] == [tid]
    assert mgr_o2.get("/api/transfers?outlet_id=OUT01").status_code == 403
    assert mgr_o2.get("/api/transfers/suggestions?outlet_id=OUT01").status_code == 403

    # Suggestions filtered by outlet_id only include suggestions involving that outlet
    # Use a fresh ledger because seed_town_demo_ledger refuses to overwrite non-demo stock rows
    demo_dir = tmp_path / "demo_sub"
    demo_dir.mkdir(parents=True, exist_ok=True)
    demo_app, _, demo_owner, _, _, _, _ = _make_clients(demo_dir)
    seed_town_demo_ledger(demo_app.state.ledger, confirm=True)
    for oid in ("OUT02", "OUT03", "OUT04"):
        s_rows = demo_owner.get(f"/api/transfers/suggestions?outlet_id={oid}").json()["suggestions"]
        assert all(s["from_outlet_id"] == oid or s["to_outlet_id"] == oid for s in s_rows)
