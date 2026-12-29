"""Phase 4 tests: server-validated PO draft qty editing, atomic CSV-to-ledger import, and Waste/Margin insights."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.main import create_app
from src.io_utils import read_csv_safe
from tests.auth_helpers import create_user_and_login


def _make_app_clients(tmp_path: Path):
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
    )
    store = app.state.auth_store
    anon = TestClient(app)
    owner = TestClient(app)
    mgr_o1 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(mgr_o1, store, username="mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(staff_o1, store, username="stf1", role="staff", outlets=["OUT01"])
    return app, anon, owner, mgr_o1, staff_o1


def test_po_draft_quantity_edit_server_validation_and_rbac(tmp_path: Path, frozen_today: date) -> None:
    _, anon, owner, mgr_o1, staff_o1 = _make_app_clients(tmp_path)
    exp_s = (frozen_today + timedelta(days=4)).isoformat()

    # Lookup real supplier constraints for OUT01 / ING017 (Paneer)
    si = read_csv_safe("data/simulated/supplier_items.csv")
    row = si.loc[(si["outlet_id"] == "OUT01") & (si["ingredient_id"] == "ING017")].sort_values(["unit_price", "supplier_id"]).iloc[0]
    sup_id = str(row["supplier_id"])
    unit_price = float(row["unit_price"])
    moq = float(row["min_order_qty"])
    pack = float(row["pack_size"])
    max_cap = float(row["max_supply_capacity"])

    d = mgr_o1.post(
        "/api/emails/draft",
        json={
            "outlet_id": "OUT01",
            "ingredient_id": "ING017",
            "ingredient_name": "Paneer",
            "supplier_id": sup_id,
            "supplier_name": "Test Supplier",
            "quantity": moq,
            "unit": "kg",
            "unit_price": unit_price,
            "expected_arrival_date": exp_s,
        },
    )
    assert d.status_code == 200
    did = d.json()["draft_id"]

    # Auth / RBAC checks
    assert anon.put(f"/api/emails/{did}/quantity", json={"quantity": moq}).status_code == 401
    assert staff_o1.put(f"/api/emails/{did}/quantity", json={"quantity": moq}).status_code == 403

    # Browser trying to pass unit_price or total_cost -> 422 (extra='forbid')
    assert mgr_o1.put(f"/api/emails/{did}/quantity", json={"quantity": moq, "unit_price": 1.0}).status_code == 422

    # Below MOQ -> 400
    if moq > pack:
        assert mgr_o1.put(f"/api/emails/{did}/quantity", json={"quantity": max(0.5, moq - pack)}).status_code == 400

    # Above max supply capacity -> 400
    assert mgr_o1.put(f"/api/emails/{did}/quantity", json={"quantity": max_cap + pack}).status_code == 400

    # Non-multiple of pack size -> 400
    if pack > 1.0:
        assert mgr_o1.put(f"/api/emails/{did}/quantity", json={"quantity": moq + 0.3}).status_code == 400

    # Valid edit recalculates total_cost strictly on server and updates email body + audit actor
    new_qty = moq + pack if (moq + pack) <= max_cap else moq
    ok = mgr_o1.put(f"/api/emails/{did}/quantity", json={"quantity": new_qty, "reason": "Weekend rush"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["quantity"] == new_qty
    assert body["total_cost"] == round(new_qty * unit_price, 2)
    assert f"{new_qty:.2f}" in body["body"]

    # Approve -> quantity edit MUST now return 409
    assert mgr_o1.post(f"/api/emails/{did}/approve", json={"reason": "Confirmed"}).status_code == 200
    assert mgr_o1.put(f"/api/emails/{did}/quantity", json={"quantity": new_qty}).status_code == 409

    audit = owner.get("/api/emails").json()["audit_log"]
    assert any(a["action"] == "quantity_edited" and a["actor"] == "mgr1" for a in audit)


def test_atomic_stock_csv_import_to_live_ledger(tmp_path: Path, monkeypatch, frozen_today: date) -> None:
    monkeypatch.setattr("src.forecasting.uploads.UPLOADED_STOCK_CSV", tmp_path / "up_stock.csv")
    _, anon, owner, mgr_o1, staff_o1 = _make_app_clients(tmp_path)
    today = frozen_today
    d1 = (today + timedelta(days=2)).isoformat()
    d2 = (today + timedelta(days=8)).isoformat()

    csv_ok = (
        "outlet_id,ingredient_id,available_qty,expiry_date,batch_id\n"
        f"OUT01,ING017,12,{d1},IMP-1\n"
        f"OUT01,ING017,30,{d2},IMP-2\n"
    )
    # Auth / RBAC checks
    assert anon.post("/api/ledger/import-csv", json={"csv_text": csv_ok}).status_code == 401
    assert staff_o1.post("/api/ledger/import-csv", json={"csv_text": csv_ok}).status_code == 403

    # Cross-outlet CSV blocked for OUT01 manager
    csv_o2 = f"outlet_id,ingredient_id,available_qty,expiry_date,batch_id\nOUT02,ING017,5,{d1},O2-1\n"
    assert mgr_o1.post("/api/ledger/import-csv", json={"csv_text": csv_o2}).status_code == 403

    # Valid import adds both batches
    r = mgr_o1.post("/api/ledger/import-csv", json={"csv_text": csv_ok})
    assert r.status_code == 200
    assert r.json()["batches_imported"] == 2
    bal = {b["ingredient_id"]: b for b in mgr_o1.get("/api/ledger?outlet_id=OUT01").json()["balances"]}["ING017"]
    assert bal["estimated_stock_qty"] == 42.0
    assert bal["batch_count"] == 2

    # Atomic rollback: second row collides with existing IMP-1 -> first row (IMP-NEW) MUST NOT be inserted!
    csv_collide = (
        "outlet_id,ingredient_id,available_qty,expiry_date,batch_id\n"
        f"OUT01,ING006,20,{d2},IMP-NEW\n"
        f"OUT01,ING017,5,{d1},IMP-1\n"
    )
    r_fail = owner.post("/api/ledger/import-csv", json={"csv_text": csv_collide})
    assert r_fail.status_code == 400
    chk_bal = {b["ingredient_id"]: b for b in owner.get("/api/ledger?outlet_id=OUT01").json()["balances"]}["ING006"]
    assert chk_bal["estimated_stock_qty"] == 0.0


def test_waste_and_margin_insights_math_and_rbac(tmp_path: Path) -> None:
    _, anon, owner, mgr_o1, staff_o1 = _make_app_clients(tmp_path)
    assert anon.get("/api/cafe/insights?outlet_id=OUT01").status_code == 401
    assert staff_o1.get("/api/cafe/insights?outlet_id=OUT01").status_code == 403
    assert mgr_o1.get("/api/cafe/insights?outlet_id=OUT02").status_code == 403

    assert owner.post("/api/ledger/seed-demo?outlet_id=OUT01").status_code == 200
    r = mgr_o1.get("/api/cafe/insights?outlet_id=OUT01")
    assert r.status_code == 200
    body = r.json()
    # Demo seed logs 2.0 kg Paneer waste + 3.5 L expired Milk
    assert body["waste_summary"]["waste_event_count"] >= 1
    assert body["waste_summary"]["total_waste_cost_inr"] > 0.0
    assert body["waste_summary"]["expired_value_inr"] > 0.0
    assert body["margin_summary"]["dish_count"] == 25
    assert body["margin_summary"]["avg_food_cost_pct"] > 0.0

    # Customer menu MUST stay strictly free of margin/waste info
    cust_json = anon.get("/api/customer/menu?outlet_id=OUT01").text.lower()
    for term in ("waste_summary", "recipe_cost", "gross_margin", "food_cost"):
        assert term not in cust_json
