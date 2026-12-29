"""Security hardening tests: customer abuse limits, CSRF Origin check, owner-only global routes, outlet-scoped audit logs, RBAC matrix, and server-computed totals."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.main import create_app
from src.io_utils import read_csv_safe
from src.orders.store import (
    MAX_CUSTOMER_BODY_BYTES,
    RATE_ORDER_POST_PER_TABLE_10MIN,
    RATE_SELECT_PER_TABLE_MIN,
)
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
    mgr_o1 = TestClient(app)
    mgr_o2 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(mgr_o1, store, username="mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(mgr_o2, store, username="mgr2", role="manager", outlets=["OUT02"])
    create_user_and_login(staff_o1, store, username="stf1", role="staff", outlets=["OUT01"])
    return app, anon, owner, mgr_o1, mgr_o2, staff_o1


def test_public_customer_body_size_limit_returns_413(tmp_path: Path) -> None:
    _, anon, *_ = _make_clients(tmp_path)
    huge_name = "A" * (MAX_CUSTOMER_BODY_BYTES + 100)
    resp = anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 1",
            "customer_name": huge_name,
            "items": [{"menu_item_name": "Dal Makhani", "qty": 1}],
        },
    )
    assert resp.status_code == 413


def test_public_customer_order_caps_and_duplicate_rejection(tmp_path: Path) -> None:
    _, anon, owner, *_ = _make_clients(tmp_path)

    # Qty > 10 rejected (422)
    assert anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 1", "items": [{"menu_item_name": "Dal Makhani", "qty": 11}]},
    ).status_code == 422

    # Merged duplicate lines > 10 rejected (400)
    assert anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 1",
            "items": [
                {"menu_item_name": "Dal Makhani", "qty": 6},
                {"menu_item_name": "Dal Makhani", "qty": 6},
            ],
        },
    ).status_code == 400

    # > 15 distinct items rejected (422)
    fc = read_csv_safe("data/extended/synthetic/live_forecast_today.csv")
    dishes = sorted(fc.loc[fc["outlet_id"] == "OUT01"]["menu_item_name"].unique().tolist())
    assert anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 1",
            "items": [{"menu_item_name": d, "qty": 1} for d in dishes[:16]],
        },
    ).status_code == 422

    # > 25 total servings rejected (400)
    assert anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 1",
            "items": [
                {"menu_item_name": dishes[0], "qty": 10},
                {"menu_item_name": dishes[1], "qty": 10},
                {"menu_item_name": dishes[2], "qty": 6},
            ],
        },
    ).status_code == 400

    # Duplicate-submit checks on Table 4
    r1 = anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 4",
            "idempotency_key": "idem-key-1234",
            "items": [{"menu_item_name": "Dal Makhani", "qty": 1}],
        },
    )
    assert r1.status_code == 200

    dup_idem = anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 4",
            "idempotency_key": "idem-key-1234",
            "items": [{"menu_item_name": "Butter Naan", "qty": 1}],
        },
    )
    assert dup_idem.status_code == 409

    # Identical order within 15s (different idempotency_key) -> rejected (409)
    dup_fp = anon.post(
        "/api/customer/orders",
        json={
            "outlet_id": "OUT01",
            "table_label": "Table 4",
            "idempotency_key": "idem-key-9999",
            "items": [{"menu_item_name": "Dal Makhani", "qty": 1}],
        },
    )
    assert dup_fp.status_code == 409

    # Open-orders-per-table cap (limit 3) on Table 5
    o1 = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 5", "items": [{"menu_item_name": dishes[0], "qty": 1}]},
    )
    o2 = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 5", "items": [{"menu_item_name": dishes[1], "qty": 1}]},
    )
    o3 = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 5", "items": [{"menu_item_name": dishes[2], "qty": 1}]},
    )
    assert o1.status_code == 200 and o2.status_code == 200 and o3.status_code == 200
    o4 = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 5", "items": [{"menu_item_name": dishes[3], "qty": 1}]},
    )
    assert o4.status_code == 409  # 4th open order blocked

    # Cancel one on Table 5 -> frees a slot (5th attempt succeeds), 6th hits per-table 10-min rate limit (429)
    assert owner.post(f"/api/cafe/customer-orders/{o1.json()['order_id']}/status", json={"status": "cancelled"}).status_code == 200
    o5 = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 5", "items": [{"menu_item_name": dishes[4], "qty": 1}]},
    )
    assert o5.status_code == 200
    assert RATE_ORDER_POST_PER_TABLE_10MIN == 5
    o6 = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 5", "items": [{"menu_item_name": dishes[5], "qty": 1}]},
    )
    assert o6.status_code == 429
    assert int(o6.headers.get("retry-after", "0")) >= 1


def test_public_customer_select_item_rate_limit(tmp_path: Path) -> None:
    _, anon, *_ = _make_clients(tmp_path)
    for i in range(RATE_SELECT_PER_TABLE_MIN):
        r = anon.post(
            "/api/customer/select-item",
            json={
                "outlet_id": "OUT01",
                "session_id": f"sess_rl_{i}",
                "table_label": "Table 7",
                "menu_item_name": "Dal Makhani",
                "action": "selected",
                "qty": 1,
            },
        )
        assert r.status_code == 200
    blocked = anon.post(
        "/api/customer/select-item",
        json={
            "outlet_id": "OUT01",
            "session_id": "sess_rl_over",
            "table_label": "Table 7",
            "menu_item_name": "Dal Makhani",
            "action": "selected",
            "qty": 1,
        },
    )
    assert blocked.status_code == 429
    assert int(blocked.headers.get("retry-after", "0")) >= 1


def test_server_computes_order_totals_and_rejects_tampered_prices(tmp_path: Path) -> None:
    _, anon, *_ = _make_clients(tmp_path)
    fc = read_csv_safe("data/extended/synthetic/live_forecast_today.csv")
    dal_price = float(fc.loc[(fc["outlet_id"] == "OUT01") & (fc["menu_item_name"] == "Dal Makhani")]["regular_price"].iloc[0])

    for bad_item_extra in ({"unit_price": 0.01}, {"price": 1.0}, {"line_total_inr": 1.0}):
        r = anon.post(
            "/api/customer/orders",
            json={
                "outlet_id": "OUT01",
                "table_label": "Table 9",
                "items": [{"menu_item_name": "Dal Makhani", "qty": 2, **bad_item_extra}],
            },
        )
        assert r.status_code == 422

    for bad_top_extra in ({"subtotal_inr": 1.0}, {"discount_inr": 500.0}, {"tax_rate_pct": 0.0}, {"grand_total_inr": 1.0}):
        r = anon.post(
            "/api/customer/orders",
            json={
                "outlet_id": "OUT01",
                "table_label": "Table 9",
                "items": [{"menu_item_name": "Dal Makhani", "qty": 2}],
                **bad_top_extra,
            },
        )
        assert r.status_code == 422

    ok = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 9", "items": [{"menu_item_name": "Dal Makhani", "qty": 2}]},
    )
    assert ok.status_code == 200
    bill = ok.json()["billing"]
    exp_sub = round(dal_price * 2, 2)
    exp_half = round(exp_sub * 0.025, 2)
    assert bill["subtotal_inr"] == exp_sub
    assert bill["cgst_inr"] == exp_half
    assert bill["sgst_inr"] == exp_half
    assert bill["grand_total_inr"] == round(exp_sub + exp_half + exp_half, 2)


def test_missing_role_and_outlet_matrix_plus_audit_and_calendar_hardening(tmp_path: Path, monkeypatch, frozen_today: date) -> None:
    _, anon, owner, mgr_o1, mgr_o2, staff_o1 = _make_clients(tmp_path)
    today_s = frozen_today.isoformat()
    exp_s = (frozen_today + timedelta(days=4)).isoformat()

    # Keep upload tests strictly isolated from local data/extended/uploaded/
    monkeypatch.setattr(
        "src.api.main.validate_and_save_sales_csv",
        lambda csv_text: {"status": "ok", "rows_saved": 1},
    )
    monkeypatch.setattr(
        "src.api.main.validate_and_save_stock_csv",
        lambda csv_text: {"status": "ok", "rows_saved": 1},
    )
    monkeypatch.setattr(
        "src.api.main.validate_and_save_calendar_csv",
        lambda csv_text: {"status": "ok", "rows_saved": 1},
    )

    # 1. recommendations/{rec_id}/reject -> owner only
    recs = owner.get("/api/recommendations").json()["rows"]
    rec_id = recs[0]["id"]
    assert anon.post(f"/api/recommendations/{rec_id}/reject", json={"reason": "no"}).status_code == 401
    assert staff_o1.post(f"/api/recommendations/{rec_id}/reject", json={"reason": "no"}).status_code == 403
    assert mgr_o2.post(f"/api/recommendations/{rec_id}/reject", json={"reason": "no"}).status_code == 403
    assert mgr_o1.post(f"/api/recommendations/{rec_id}/reject", json={"reason": "no"}).status_code == 403
    assert owner.post(f"/api/recommendations/{rec_id}/reject", json={"reason": "owner reject"}).status_code == 200

    # 2. upload-sales -> owner/manager, outlet-scoped
    sales_csv_o1 = f"date,outlet_id,menu_item_id,demand_quantity\n{today_s},OUT01,M01,5\n"
    assert anon.post("/api/cafe/upload-sales", json={"filename": "s.csv", "csv_text": sales_csv_o1}).status_code == 401
    assert staff_o1.post("/api/cafe/upload-sales", json={"filename": "s.csv", "csv_text": sales_csv_o1}).status_code == 403
    assert mgr_o2.post("/api/cafe/upload-sales", json={"filename": "s.csv", "csv_text": sales_csv_o1}).status_code == 403
    assert mgr_o1.post("/api/cafe/upload-sales", json={"filename": "s.csv", "csv_text": sales_csv_o1}).status_code == 200
    assert owner.post("/api/cafe/upload-sales", json={"filename": "s.csv", "csv_text": sales_csv_o1}).status_code == 200

    # 3. upload-stock -> owner/manager, outlet-scoped
    stock_csv_o1 = f"outlet_id,ingredient_id,available_qty,expiry_date\nOUT01,ING017,5,{exp_s}\n"
    assert anon.post("/api/cafe/upload-stock", json={"filename": "st.csv", "csv_text": stock_csv_o1}).status_code == 401
    assert staff_o1.post("/api/cafe/upload-stock", json={"filename": "st.csv", "csv_text": stock_csv_o1}).status_code == 403
    assert mgr_o2.post("/api/cafe/upload-stock", json={"filename": "st.csv", "csv_text": stock_csv_o1}).status_code == 403
    assert mgr_o1.post("/api/cafe/upload-stock", json={"filename": "st.csv", "csv_text": stock_csv_o1}).status_code == 200
    assert owner.post("/api/cafe/upload-stock", json={"filename": "st.csv", "csv_text": stock_csv_o1}).status_code == 200

    # 4. upload-calendar -> OWNER ONLY (global across all outlets)
    cal_csv = f"date,event_name\n{today_s},Demo Festival\n"
    assert anon.post("/api/cafe/upload-calendar", json={"filename": "c.csv", "csv_text": cal_csv}).status_code == 401
    assert staff_o1.post("/api/cafe/upload-calendar", json={"filename": "c.csv", "csv_text": cal_csv}).status_code == 403
    assert mgr_o2.post("/api/cafe/upload-calendar", json={"filename": "c.csv", "csv_text": cal_csv}).status_code == 403
    assert mgr_o1.post("/api/cafe/upload-calendar", json={"filename": "c.csv", "csv_text": cal_csv}).status_code == 403
    assert owner.post("/api/cafe/upload-calendar", json={"filename": "c.csv", "csv_text": cal_csv}).status_code == 200

    # 5. po-pipeline -> owner/manager, outlet-scoped
    def _po_body(po_id: str):
        return {
            "po_id": po_id,
            "outlet_id": "OUT01",
            "ingredient_id": "ING017",
            "supplier_id": "SUP02",
            "quantity": 10.0,
            "unit": "kg",
            "unit_price": 350.0,
            "expected_arrival_date": exp_s,
        }

    assert anon.post("/api/ledger/po-pipeline", json=_po_body("PO-A")).status_code == 401
    assert staff_o1.post("/api/ledger/po-pipeline", json=_po_body("PO-B")).status_code == 403
    assert mgr_o2.post("/api/ledger/po-pipeline", json=_po_body("PO-C")).status_code == 403
    assert mgr_o1.post("/api/ledger/po-pipeline", json=_po_body("PO-M1")).status_code == 200
    assert owner.post("/api/ledger/po-pipeline", json=_po_body("PO-OWN")).status_code == 200

    # 6. GET /api/audit-log -> OWNER ONLY
    assert anon.get("/api/audit-log").status_code == 401
    assert staff_o1.get("/api/audit-log").status_code == 403
    assert mgr_o1.get("/api/audit-log").status_code == 403
    assert mgr_o2.get("/api/audit-log").status_code == 403
    assert owner.get("/api/audit-log").status_code == 200

    # 7. Email audit_log on /api/emails and /api/ledger filtered strictly to user's outlet(s)
    # Use ING009 (Cream) to avoid colliding with the open ING017 PO added in step 5 above.
    r_d1 = mgr_o1.post(
        "/api/emails/draft",
        json={
            "outlet_id": "OUT01", "ingredient_id": "ING009", "ingredient_name": "Cream",
            "supplier_id": "SUP02", "supplier_name": "Sup", "quantity": 10.0, "unit": "L",
            "unit_price": 220.0, "expected_arrival_date": exp_s,
        },
    )
    assert r_d1.status_code == 200
    d1 = r_d1.json()["draft_id"]
    r_d2 = mgr_o2.post(
        "/api/emails/draft",
        json={
            "outlet_id": "OUT02", "ingredient_id": "ING009", "ingredient_name": "Cream",
            "supplier_id": "SUP02", "supplier_name": "Sup", "quantity": 10.0, "unit": "L",
            "unit_price": 220.0, "expected_arrival_date": exp_s,
        },
    )
    assert r_d2.status_code == 200
    d2 = r_d2.json()["draft_id"]

    m1_audit_ids = {a["draft_id"] for a in mgr_o1.get("/api/emails").json()["audit_log"]}
    assert d1 in m1_audit_ids
    assert d2 not in m1_audit_ids

    m1_ledger_ids = {a["draft_id"] for a in mgr_o1.get("/api/ledger?outlet_id=OUT01").json()["email_audit_log"]}
    assert d1 in m1_ledger_ids
    assert d2 not in m1_ledger_ids

    owner_audit_ids = {a["draft_id"] for a in owner.get("/api/emails").json()["audit_log"]}
    assert d1 in owner_audit_ids and d2 in owner_audit_ids


def test_csrf_cross_site_requests_blocked(tmp_path: Path) -> None:
    _, anon, mgr_owner, *_ = _make_clients(tmp_path)

    for headers in (
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Referer": "https://evil.example/steal"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        r1 = mgr_owner.post("/api/assistant/ask", json={"question": "hi"}, headers=headers)
        assert r1.status_code == 403, f"Expected 403 for CSRF headers {headers}, got {r1.status_code}"
        r2 = anon.post(
            "/api/customer/select-item",
            json={"outlet_id": "OUT01", "session_id": "sess_csrf", "menu_item_name": "Dal Makhani"},
            headers=headers,
        )
        assert r2.status_code == 403

    # Allowed local Origin succeeds
    ok = mgr_owner.post(
        "/api/assistant/ask",
        json={"question": "What is the safety policy?"},
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    assert ok.status_code == 200
