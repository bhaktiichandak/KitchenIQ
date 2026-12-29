"""Phase 5 tests: Customer Menu selection, live manager notifications, ordering, FEFO depletion & GST billing."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from src import config
from src.api.main import create_app
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger
from tests.auth_helpers import create_user_and_login

FORBIDDEN_CUSTOMER_ORDER_TERMS = (
    "expiry",
    "expires",
    "recipe",
    "ingredient",
    "margin",
    "batch",
    "forecast",
    "menu_item_id",
    "stock_depleted",
    "handled_by",
    "billed_by",
    "order_token",
    "cost",
)


def _collect_keys_and_values(obj: Any) -> tuple[list[str], list[str]]:
    keys: list[str] = []
    vals: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.append(str(k).lower())
            sk, sv = _collect_keys_and_values(v)
            keys.extend(sk)
            vals.extend(sv)
    elif isinstance(obj, list):
        for item in obj:
            sk, sv = _collect_keys_and_values(item)
            keys.extend(sk)
            vals.extend(sv)
    elif isinstance(obj, str):
        vals.append(obj.lower())
    return keys, vals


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
    mgr_o1 = TestClient(app)
    mgr_o2 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(mgr_o1, store, username="mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(mgr_o2, store, username="mgr2", role="manager", outlets=["OUT02"])
    create_user_and_login(staff_o1, store, username="stf1", role="staff", outlets=["OUT01"])
    return app, anon, owner, mgr_o1, mgr_o2, staff_o1


def test_customer_select_order_lifecycle_gst_billing_and_privacy(tmp_path: Path) -> None:
    _, anon, _owner, mgr_o1, mgr_o2, staff_o1 = _make_clients(tmp_path)

    # 1. Server rejects browser-supplied prices/totals (extra="forbid")
    bad_sel = anon.post(
        "/api/customer/select-item",
        json={
            "outlet_id": "OUT01",
            "session_id": "sess_abc123",
            "table_label": "Table 3",
            "menu_item_name": "Dal Makhani",
            "price": 1.0,
        },
    )
    assert bad_sel.status_code == 422

    bad_ord = anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 3",
            "items": [{"menu_item_name": "Dal Makhani", "qty": 2, "unit_price": 1.0}],
        },
    )
    assert bad_ord.status_code == 422

    # 2. Customer selects Dal Makhani -> manager notified immediately, rapid repeat debounced
    sel1 = anon.post(
        "/api/customer/select-item",
        json={
            "outlet_id": "OUT01",
            "session_id": "sess_abc123",
            "table_label": "Table 3",
            "menu_item_name": "Dal Makhani",
            "action": "selected",
            "qty": 1,
        },
    )
    assert sel1.status_code == 200
    assert sel1.json()["notified"] is True

    sel2 = anon.post(
        "/api/customer/select-item",
        json={
            "outlet_id": "OUT01",
            "session_id": "sess_abc123",
            "table_label": "Table 3",
            "menu_item_name": "Dal Makhani",
            "action": "selected",
            "qty": 2,
        },
    )
    assert sel2.status_code == 200
    assert sel2.json()["notified"] is False  # debounced within 10s

    # Notification visible to OUT01 manager/staff, blocked for anon (401) and OUT02 manager (403)
    assert anon.get("/api/cafe/notifications?outlet_id=OUT01").status_code == 401
    assert mgr_o2.get("/api/cafe/notifications?outlet_id=OUT01").status_code == 403
    notifs = mgr_o1.get("/api/cafe/notifications?outlet_id=OUT01").json()
    assert notifs["unread_count"] == 1
    assert "Table 3 selected Dal Makhani" in notifs["notifications"][0]["title"]

    # 3. Customer places order -> server computes price & 5% GST (2.5% CGST + 2.5% SGST)
    fc = read_csv_safe("data/extended/synthetic/live_forecast_today.csv")
    dal_price = float(
        fc.loc[(fc["outlet_id"] == "OUT01") & (fc["menu_item_name"] == "Dal Makhani")]["regular_price"].iloc[0]
    )
    placed = anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 3",
            "customer_name": "Rohan",
            "items": [{"menu_item_name": "Dal Makhani", "qty": 2}],
        },
    )
    assert placed.status_code == 200
    p = placed.json()
    oid = p["order_id"]
    token = p["order_token"]
    assert p["order_number"] == "ORD-0001"
    expected_sub = round(dal_price * 2, 2)
    expected_half = round(expected_sub * 0.025, 2)
    expected_total = round(expected_sub + expected_half + expected_half, 2)
    assert p["billing"]["subtotal_inr"] == expected_sub
    assert p["billing"]["cgst_inr"] == expected_half
    assert p["billing"]["sgst_inr"] == expected_half
    assert p["billing"]["grand_total_inr"] == expected_total
    assert p["billing"]["payment_status"] == "unpaid"

    # 4. Token-gated public lookup & strict whitelist privacy check
    assert anon.get(f"/api/customer/orders/{oid}?token=wrong").status_code == 403
    pub = anon.get(f"/api/customer/orders/{oid}?token={token}")
    assert pub.status_code == 200
    keys, vals = _collect_keys_and_values(pub.json())
    for term in FORBIDDEN_CUSTOMER_ORDER_TERMS:
        assert all(term not in k for k in keys), f"Forbidden key '{term}' leaked in customer order view"
        assert all(term not in v for v in vals), f"Forbidden value '{term}' leaked in customer order view"

    # 5. RBAC & outlet scoping on manager/staff order routes
    assert anon.get("/api/cafe/customer-orders?outlet_id=OUT01").status_code == 401
    assert mgr_o2.get("/api/cafe/customer-orders?outlet_id=OUT01").status_code == 403
    assert mgr_o2.post(f"/api/cafe/customer-orders/{oid}/status", json={"status": "preparing"}).status_code == 403
    assert mgr_o2.post(f"/api/cafe/customer-orders/{oid}/bill", json={"payment_method": "upi"}).status_code == 403

    # Cannot bill before served (409)
    assert mgr_o1.post(f"/api/cafe/customer-orders/{oid}/bill", json={"payment_method": "upi"}).status_code == 409

    # Valid status lifecycle: placed -> preparing -> ready -> served -> billed
    assert staff_o1.post(f"/api/cafe/customer-orders/{oid}/status", json={"status": "preparing"}).status_code == 200
    assert staff_o1.post(f"/api/cafe/customer-orders/{oid}/status", json={"status": "ready"}).status_code == 200
    srv = staff_o1.post(f"/api/cafe/customer-orders/{oid}/status", json={"status": "served"})
    assert srv.status_code == 200
    assert srv.json()["handled_by"] == "stf1"

    # Cannot jump back to preparing after served (409)
    assert staff_o1.post(f"/api/cafe/customer-orders/{oid}/status", json={"status": "preparing"}).status_code == 409

    # Bill & mark paid
    billed = staff_o1.post(f"/api/cafe/customer-orders/{oid}/bill", json={"payment_method": "upi"})
    assert billed.status_code == 200
    b = billed.json()
    assert b["status"] == "billed"
    assert b["bill"]["invoice_number"] == "INV-0001"
    assert b["bill"]["payment_method"] == "upi"
    assert b["bill"]["billed_by"] == "stf1"

    # Double bill blocked (409)
    assert mgr_o1.post(f"/api/cafe/customer-orders/{oid}/bill", json={"payment_method": "cash"}).status_code == 409

    # Mark all notifications read
    notifs2 = mgr_o1.get("/api/cafe/notifications?outlet_id=OUT01").json()
    assert notifs2["unread_count"] == 3  # selected + placed + bill_paid
    mr = mgr_o1.post("/api/cafe/notifications/mark-read", json={"outlet_id": "OUT01"})
    assert mr.status_code == 200
    assert mr.json()["unread_count"] == 0


def test_customer_order_fefo_depletion_excludes_expired_and_blocks_unavailable(tmp_path: Path, frozen_today: date) -> None:
    ledger_path = tmp_path / "ledger.sqlite"
    ledger = StockLedger(sqlite_path=ledger_path)
    today = frozen_today
    past = (today - timedelta(days=2)).isoformat()
    soon = (today + timedelta(days=1)).isoformat()
    later = (today + timedelta(days=6)).isoformat()

    # Load ALL ingredients required for Butter Naan (M22) with ample unexpired stock,
    # except add an EXPIRED batch + soon batch + later batch for the first ingredient to test FEFO
    recipes = read_csv_safe(config.RECIPES_CSV)
    bn_reqs = recipes.loc[recipes["menu_item_name"] == "Butter Naan"]
    assert not bn_reqs.empty
    first_iid = str(bn_reqs.iloc[0]["ingredient_id"])
    first_need_per = float(bn_reqs.iloc[0]["qty_per_serving"])

    for r in bn_reqs.itertuples(index=False):
        iid = str(r.ingredient_id)
        if iid == first_iid:
            ledger.add_opening_or_delivery(
                event_type="opening_count", event_date=past, outlet_id="OUT01",
                ingredient_id=iid, qty=50.0, expiry_date=past, batch_code="EXP-OLD",
            )
            ledger.add_opening_or_delivery(
                event_type="opening_count", event_date=today.isoformat(), outlet_id="OUT01",
                ingredient_id=iid, qty=10.0, expiry_date=soon, batch_code="SOON-1",
            )
            ledger.add_opening_or_delivery(
                event_type="opening_count", event_date=today.isoformat(), outlet_id="OUT01",
                ingredient_id=iid, qty=20.0, expiry_date=later, batch_code="LATER-2",
            )
        else:
            ledger.add_opening_or_delivery(
                event_type="opening_count", event_date=today.isoformat(), outlet_id="OUT01",
                ingredient_id=iid, qty=50.0, expiry_date=later,
            )

    app, anon, _owner, mgr_o1, _mgr_o2, _staff = _make_clients(tmp_path)

    # Dish missing stock (Paneer Butter Masala has zero Paneer loaded) -> 409 on select & order
    assert anon.post(
        "/api/customer/select-item",
        json={
            "outlet_id": "OUT01", "session_id": "sess_xyz",
            "table_label": "Table 1", "menu_item_name": "Paneer Butter Masala",
        },
    ).status_code == 409
    assert anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 1", "items": [{"menu_item_name": "Paneer Butter Masala", "qty": 1}]},
    ).status_code == 409

    # Order 4 Butter Naan -> preparing -> served triggers FEFO depletion on SOON-1 (NOT EXP-OLD!)
    placed = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 2", "items": [{"menu_item_name": "Butter Naan", "qty": 4}]},
    )
    assert placed.status_code == 200
    oid = placed.json()["order_id"]

    assert mgr_o1.post(f"/api/cafe/customer-orders/{oid}/status", json={"status": "preparing"}).status_code == 200
    srv = mgr_o1.post(f"/api/cafe/customer-orders/{oid}/status", json={"status": "served"})
    assert srv.status_code == 200
    assert srv.json()["stock_depleted"] == 1

    batches = ledger.get_batches_for_outlet("OUT01", as_of_date=today.isoformat())
    by_code = {b["batch_label"]: b for b in batches[first_iid]}
    assert by_code["EXP-OLD"]["remaining_qty"] == 50.0  # untouched!
    assert round(by_code["SOON-1"]["remaining_qty"], 4) == round(10.0 - 4 * first_need_per, 4)
    assert by_code["LATER-2"]["remaining_qty"] == 20.0  # untouched!
