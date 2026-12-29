"""Tests for QR deep links, printable table QRs, real_daily_sales aggregation, midnight TZ & sales progress."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.forecasting.live_engine import load_combined_sales_history
from src.orders.qr import (
    TABLE_LABELS,
    build_table_url,
    is_localhost_url,
    render_qr_svg,
    slug_to_table_label,
    table_label_to_slug,
    validate_outlet_id,
)
from src.orders.sales_progress import compute_sales_progress, order_created_date_local
from src.orders.store import CustomerOrderStore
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


def test_deep_link_slug_helpers_and_qr_svg() -> None:
    assert table_label_to_slug("Table 5") == "table-5"
    assert slug_to_table_label("table-5") == "Table 5"
    assert slug_to_table_label("walk-in") == "Walk-in"
    assert slug_to_table_label("takeaway") == "Takeaway"
    assert validate_outlet_id("out01") == "OUT01"

    with pytest.raises(ValueError):
        validate_outlet_id("OUT99")

    url = build_table_url("http://192.168.1.42:5173/", "OUT01", "Table 5")
    assert url == "http://192.168.1.42:5173/menu/OUT01/table-5"
    assert is_localhost_url("http://127.0.0.1:5173") is True
    assert is_localhost_url("http://localhost:5173") is True
    assert is_localhost_url("http://192.168.1.42:5173") is False

    svg = render_qr_svg(url)
    assert "<svg" in svg and "</svg>" in svg


def test_qr_tables_endpoint_rbac_base_url_and_privacy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, anon, owner, mgr_o1, mgr_o2, staff_o1 = _make_clients(tmp_path)

    # RBAC & outlet scoping
    assert anon.get("/api/cafe/qr-tables?outlet_id=OUT01").status_code == 401
    assert staff_o1.get("/api/cafe/qr-tables?outlet_id=OUT01").status_code == 403
    assert mgr_o2.get("/api/cafe/qr-tables?outlet_id=OUT01").status_code == 403

    # Default localhost flags is_localhost=True with warning
    monkeypatch.delenv("KITCHENIQ_PUBLIC_BASE_URL", raising=False)
    r_local = mgr_o1.get("/api/cafe/qr-tables?outlet_id=OUT01")
    assert r_local.status_code == 200
    body_local = r_local.json()
    assert body_local["is_localhost"] is True
    assert body_local["base_url"] == "http://127.0.0.1:5173"
    assert body_local["localhost_warning"] is not None

    # Env LAN base URL -> public URLs only (zero private tokens/names/prices/internal fields)
    monkeypatch.setenv("KITCHENIQ_PUBLIC_BASE_URL", "http://192.168.1.55:5173")
    r_lan = owner.get("/api/cafe/qr-tables?outlet_id=OUT01")
    assert r_lan.status_code == 200
    body = r_lan.json()
    assert body["is_localhost"] is False
    assert body["localhost_warning"] is None
    assert len(body["tables"]) == len(TABLE_LABELS)

    for tbl in body["tables"]:
        expected_url = f"http://192.168.1.55:5173/menu/OUT01/{tbl['table_slug']}"
        assert tbl["url"] == expected_url
        assert "?" not in tbl["url"]
        for forbidden in ("token", "price", "cost", "expiry", "margin", "ingredient", "email"):
            assert forbidden not in tbl["url"].lower()
        assert "<svg" in tbl["svg"]


def test_real_daily_sales_counted_once_and_excludes_cancelled_and_open(tmp_path: Path) -> None:
    app, anon, owner, mgr_o1, _mgr_o2, staff_o1 = _make_clients(tmp_path)
    orders_db_path = tmp_path / "orders.sqlite"

    # 1. Placed order (stays open -> MUST NOT count)
    o_open = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 1", "items": [{"menu_item_name": "Dal Makhani", "qty": 2}]},
    ).json()

    # 2. Cancelled order (MUST NOT count)
    o_cancel = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 2", "items": [{"menu_item_name": "Dal Makhani", "qty": 3}]},
    ).json()
    assert mgr_o1.post(f"/api/cafe/customer-orders/{o_cancel['order_id']}/status", json={"status": "cancelled"}).status_code == 200

    # 3. Served -> billed order (MUST count EXACTLY ONCE even after billing & repeated syncs!)
    o_ok1 = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 3", "items": [{"menu_item_name": "Dal Makhani", "qty": 2}, {"menu_item_name": "Butter Naan", "qty": 4}]},
    ).json()
    assert staff_o1.post(f"/api/cafe/customer-orders/{o_ok1['order_id']}/status", json={"status": "preparing"}).status_code == 200
    assert staff_o1.post(f"/api/cafe/customer-orders/{o_ok1['order_id']}/status", json={"status": "ready"}).status_code == 200
    assert staff_o1.post(f"/api/cafe/customer-orders/{o_ok1['order_id']}/status", json={"status": "served"}).status_code == 200

    # Move served -> billed and run explicit sync twice
    assert staff_o1.post(f"/api/cafe/customer-orders/{o_ok1['order_id']}/bill", json={"payment_method": "upi"}).status_code == 200
    assert owner.post("/api/cafe/real-sales/sync").json()["synced_orders"] == 0
    assert owner.post("/api/cafe/real-sales/sync").json()["synced_orders"] == 0

    # 4. Second served order on same day/dish -> sums cleanly
    o_ok2 = anon.post(
        "/api/customer/orders",
        json={"outlet_id": "OUT01", "table_label": "Table 5", "items": [{"menu_item_name": "Dal Makhani", "qty": 1}]},
    ).json()
    assert staff_o1.post(f"/api/cafe/customer-orders/{o_ok2['order_id']}/status", json={"status": "ready"}).status_code == 200
    assert staff_o1.post(f"/api/cafe/customer-orders/{o_ok2['order_id']}/status", json={"status": "served"}).status_code == 200

    rs = mgr_o1.get("/api/cafe/real-sales?outlet_id=OUT01").json()
    assert rs["data_source"] == "real_qr_orders"
    assert rs["is_synthetic"] is False
    assert "lag_1" in rs["sparse_day_lag_warning"]

    by_dish = {r["menu_item_name"]: r for r in rs["rows"]}
    assert by_dish["Dal Makhani"]["qty_sold"] == 3  # 2 (o_ok1) + 1 (o_ok2); excludes open (2) & cancelled (3)!
    assert by_dish["Dal Makhani"]["order_count"] == 2
    assert by_dish["Butter Naan"]["qty_sold"] == 4
    assert by_dish["Butter Naan"]["order_count"] == 1
    assert all(r["data_source"] == "real_qr_orders" and r["is_synthetic"] is False for r in rs["rows"])

    # Opt-in forecast switch: OFF by default, explicit when True
    _, _, info_default = load_combined_sales_history(mode="synthetic")
    assert info_default["include_real_orders"] is False
    assert "real_qr_orders" not in info_default["data_source"]

    _, _, info_optin = load_combined_sales_history(
        mode="synthetic", include_real_orders=True, orders_db_path=orders_db_path
    )
    assert info_optin["include_real_orders"] is True
    assert "real_qr_orders" in info_optin["data_source"]
    assert "Sparse days break" in info_optin["sparse_day_lag_warning"]

    # Confirm public order lookup still exposes zero internal/real_daily_sales fields
    pub = anon.get(f"/api/customer/orders/{o_open['order_id']}?token={o_open['order_token']}").json()
    blob = json.dumps(pub).lower()
    for term in ("real_daily_sales", "cost", "margin", "expiry", "batch", "forecast", "order_token"):
        assert term not in blob


def test_real_daily_sales_uses_order_creation_date_before_midnight_ist(tmp_path: Path) -> None:
    """Order placed at 23:58 IST (18:28 UTC) and served at 00:15 IST next day MUST count on creation date."""
    orders_db = tmp_path / "orders.sqlite"
    store = CustomerOrderStore(sqlite_path=orders_db)

    placed = store.place_order(
        outlet_id="OUT01",
        outlet_name="KitchenIQ OUT01",
        table_label="Table 5",
        customer_name="Late Guest",
        priced_items=[
            {
                "menu_item_id": "M01",
                "menu_item_name": "Dal Makhani",
                "qty": 2,
                "unit_regular_price_inr": 270.0,
                "unit_final_price_inr": 270.0,
                "offer_id": None,
                "offer_label": None,
            }
        ],
    )
    oid = placed["order_id"]

    # Backdate created_at_utc to 2026-12-22 18:28 UTC (= 2026-12-22 23:58 IST)
    created_utc = "2026-12-22T18:28:00+00:00"
    assert order_created_date_local(created_utc, tz_name="Asia/Kolkata") == "2026-12-22"

    # Mark served AFTER midnight IST: 2026-12-22 18:45 UTC (= 2026-12-23 00:15 IST)
    with sqlite3.connect(orders_db) as conn:
        conn.execute(
            "UPDATE customer_orders SET created_at_utc = ?, status = 'served', updated_at_utc = ? WHERE order_id = ?",
            (created_utc, "2026-12-22T18:45:00+00:00", oid),
        )
        conn.commit()

    sync_res = store.sync_real_daily_sales(tz_name="Asia/Kolkata")
    assert sync_res["synced_orders"] == 1
    assert sync_res["timezone"] == "Asia/Kolkata"

    rows_22 = store.get_real_daily_sales(outlet_id="OUT01", sale_date="2026-12-22")
    rows_23 = store.get_real_daily_sales(outlet_id="OUT01", sale_date="2026-12-23")
    assert len(rows_22) == 1 and rows_22[0]["qty_sold"] == 2
    assert rows_23 == []


def test_sales_progress_hides_pace_until_order_exists_and_uses_configurable_curve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 0 orders today -> pace note & tick MUST be hidden completely!
    empty_prog = compute_sales_progress(
        outlet_id="OUT01",
        real_rows_today=[],
        real_order_count_today=0,
        open_orders_count=1,
        open_orders_units=3,
        forecast_units_p50=100.0,
        forecast_revenue_p50_inr=20000.0,
        now_utc=datetime(2026, 12, 23, 8, 30, tzinfo=timezone.utc),  # 14:00 IST
        tz_name="Asia/Kolkata",
    )
    assert empty_prog["show_pace"] is False
    assert empty_prog["pace_note"] is None
    assert empty_prog["assumed_pace_pct_by_now"] is None
    assert empty_prog["open_orders_count"] == 1

    # Custom hourly curve via env var (all demand between 12:00 and 14:00 -> 100% by 14:00)
    monkeypatch.setenv("KITCHENIQ_HOURLY_CURVE_JSON", json.dumps({"12": 0.5, "13": 0.5}))
    with_order = compute_sales_progress(
        outlet_id="OUT01",
        real_rows_today=[{"qty_sold": 25, "net_revenue_inr": 5000.0, "gross_revenue_inr": 5000.0, "discount_inr": 0.0}],
        real_order_count_today=2,
        open_orders_count=0,
        open_orders_units=0,
        forecast_units_p50=100.0,
        forecast_revenue_p50_inr=20000.0,
        now_utc=datetime(2026, 12, 23, 8, 30, tzinfo=timezone.utc),  # 14:00 IST
        tz_name="Asia/Kolkata",
    )
    assert with_order["show_pace"] is True
    assert with_order["assumed_pace_pct_by_now"] == 100.0
    assert with_order["expected_units_by_now_assumed"] == 100.0
    assert "assumed hourly pace" in with_order["pace_note"].lower()
    assert "no cause is claimed" in with_order["pace_note"].lower()
    assert with_order["sold_units_so_far"] == 25
    assert with_order["pct_of_full_day_units"] == 25.0

    # API smoke check on empty DB
    _, _anon, _owner, mgr_o1, _mgr_o2, _staff = _make_clients(tmp_path)
    api_empty = mgr_o1.get("/api/cafe/sales-progress?outlet_id=OUT01").json()
    assert api_empty["show_pace"] is False
    assert api_empty["pace_note"] is None
    assert api_empty["data_source"] == "real_qr_orders"
    assert api_empty["is_synthetic"] is False


def test_today_local_str_and_date_at_midnight_and_differing_machine_tz(monkeypatch: pytest.MonkeyPatch) -> None:
    """Injected-clock boundary tests at 23:59:30 and 00:00:30 plus differing machine vs business TZ."""
    from datetime import date
    from src.orders.sales_progress import today_local_date, today_local_str

    # 1. Default business TZ (Asia/Kolkata, UTC+05:30)
    monkeypatch.delenv("KITCHENIQ_TIMEZONE", raising=False)
    t_before_midnight_ist = datetime(2026, 12, 29, 18, 29, 30, tzinfo=timezone.utc)  # 23:59:30 IST
    t_after_midnight_ist = datetime(2026, 12, 29, 18, 30, 30, tzinfo=timezone.utc)   # 00:00:30 IST (+1 day)

    assert today_local_str(now_utc=t_before_midnight_ist) == "2026-12-29"
    assert today_local_date(now_utc=t_before_midnight_ist) == date(2026, 12, 29)
    assert today_local_str(now_utc=t_after_midnight_ist) == "2026-12-30"
    assert today_local_date(now_utc=t_after_midnight_ist) == date(2026, 12, 30)

    # 2. Differing machine/UTC date: at 18:30:30Z, UTC is still 2026-12-29 while Asia/Kolkata is 2026-12-30
    assert t_after_midnight_ist.date() == date(2026, 12, 29)
    assert today_local_date(now_utc=t_after_midnight_ist, tz_name="UTC") == date(2026, 12, 29)
    assert today_local_date(now_utc=t_after_midnight_ist, tz_name="Asia/Kolkata") == date(2026, 12, 30)

    # 3. Configured KITCHENIQ_TIMEZONE differs from Asia/Kolkata (America/New_York, UTC-05:00 in Dec)
    monkeypatch.setenv("KITCHENIQ_TIMEZONE", "America/New_York")
    t_before_midnight_est = datetime(2026, 12, 30, 4, 59, 30, tzinfo=timezone.utc)   # 23:59:30 EST
    t_after_midnight_est = datetime(2026, 12, 30, 5, 0, 30, tzinfo=timezone.utc)     # 00:00:30 EST (+1 day)
    assert today_local_str(now_utc=t_after_midnight_ist) == "2026-12-29"  # NY vs IST at 18:30:30Z
    assert today_local_str(now_utc=t_before_midnight_est) == "2026-12-29"
    assert today_local_date(now_utc=t_before_midnight_est) == date(2026, 12, 29)
    assert today_local_str(now_utc=t_after_midnight_est) == "2026-12-30"
    assert today_local_date(now_utc=t_after_midnight_est) == date(2026, 12, 30)

    # 4. Simulated differing machine TZ env var does NOT alter KITCHENIQ_TIMEZONE result
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setenv("KITCHENIQ_TIMEZONE", "Asia/Kolkata")
    assert today_local_str(now_utc=t_after_midnight_ist) == "2026-12-30"
    assert today_local_date(now_utc=t_after_midnight_ist) == date(2026, 12, 30)
