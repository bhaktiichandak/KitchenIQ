"""Tests for Town Dashboard, network_manager role, safe auth migration, DEMO seed, and parity."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.auth import cli as auth_cli
from src.auth.store import AuthStore
from src.ledger.stock_ledger import StockLedger
from src.town.seed_town_demo import seed_town_demo_ledger
from tests.auth_helpers import create_user_and_login


def _make_town_clients(tmp_path: Path):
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
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(net_mgr, store, username="netlead", role="network_manager")
    create_user_and_login(mgr_o1, store, username="mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(staff_o1, store, username="stf1", role="staff", outlets=["OUT01"])
    return app, anon, owner, net_mgr, mgr_o1, staff_o1


def test_legacy_auth_db_migration_backs_up_and_preserves_users_and_hashes(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_auth.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE users (
                user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('owner', 'manager', 'staff')),
                outlets_json TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            );
            CREATE TABLE sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at_utc TEXT NOT NULL,
                expires_at_utc TEXT NOT NULL,
                revoked_at_utc TEXT
            );
            CREATE TABLE login_attempts (
                attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE,
                client_ip TEXT NOT NULL,
                succeeded INTEGER NOT NULL,
                attempted_at_utc TEXT NOT NULL
            );
            INSERT INTO users VALUES (1, 'orig_owner', 'Owner', '$argon2id$fakehash1', 'owner', '["*"]', 1, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
            INSERT INTO users VALUES (2, 'orig_mgr', 'Mgr', '$argon2id$fakehash2', 'manager', '["OUT01"]', 1, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
            INSERT INTO sessions VALUES ('tokhash123', 1, '2026-01-01T00:00:00+00:00', '2027-01-01T00:00:00+00:00', NULL);
            INSERT INTO login_attempts VALUES (1, 'orig_mgr', '127.0.0.1', 1, '2026-01-01T00:00:00+00:00');
            """
        )
        conn.commit()

    store = AuthStore(db_path)
    backups = list(tmp_path.glob("legacy_auth.sqlite.bak.*"))
    assert len(backups) == 1, "Expected backup file created BEFORE migration"

    with sqlite3.connect(db_path) as conn:
        users = conn.execute("SELECT user_id, username, password_hash, role, outlets_json FROM users ORDER BY user_id").fetchall()
        sessions = conn.execute("SELECT token_hash, user_id FROM sessions").fetchall()
        attempts = conn.execute("SELECT username, succeeded FROM login_attempts").fetchall()

    assert users == [
        (1, "orig_owner", "$argon2id$fakehash1", "owner", '["*"]'),
        (2, "orig_mgr", "$argon2id$fakehash2", "manager", '["OUT01"]'),
    ]
    assert sessions == [("tokhash123", 1)]
    assert attempts == [("orig_mgr", 1)]

    # Creating a network_manager user now succeeds cleanly
    nm = store.create_user(username="region_nm", display_name="Region NM", password="StrongPassword#1", role="network_manager")
    assert nm.role == "network_manager"
    assert nm.allowed_outlets_list() == ["OUT01", "OUT02", "OUT03", "OUT04", "OUT05"]


def test_cli_create_network_manager(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "cli_auth.sqlite"
    monkeypatch.setattr(auth_cli, "_prompt_password", lambda: "StrongPass#2026")
    rc = auth_cli.main(["--db", str(db_path), "create-network-manager", "--username", "townlead", "--display-name", "Town Lead"])
    assert rc == 0
    store = AuthStore(db_path)
    u = store.get_user_by_username("townlead")
    assert u is not None
    assert u.role == "network_manager"
    assert u.can_access_outlet("OUT05") is True


def test_town_rbac_and_network_manager_strictly_read_only(tmp_path: Path, frozen_today: date) -> None:
    app, anon, owner, net_mgr, mgr_o1, staff_o1 = _make_town_clients(tmp_path)

    # GET /api/town/overview role matrix
    assert anon.get("/api/town/overview").status_code == 401
    assert staff_o1.get("/api/town/overview").status_code == 403
    assert mgr_o1.get("/api/town/overview").status_code == 403
    assert net_mgr.get("/api/town/overview").status_code == 200
    assert owner.get("/api/town/overview").status_code == 200

    # Outlet manager/staff strictly confined to their own outlet
    assert mgr_o1.get("/api/ledger?outlet_id=OUT02").status_code == 403
    assert staff_o1.get("/api/ledger?outlet_id=OUT02").status_code == 403
    assert net_mgr.get("/api/ledger?outlet_id=OUT05").status_code == 200
    assert net_mgr.get("/api/cafe/insights?outlet_id=OUT01").status_code == 200

    # Every mutating route must reject network_manager with 403
    assert net_mgr.post("/api/town/seed-demo", json={"confirm": True}).status_code == 403
    assert net_mgr.post("/api/ledger/event", json={"event_type": "waste", "outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 1.0}).status_code == 403
    assert net_mgr.post("/api/ledger/batches/1/waste", json={"qty": 1.0}).status_code == 403
    assert net_mgr.post("/api/cafe/customer-orders/ORD1/status", json={"status": "preparing"}).status_code == 403
    assert net_mgr.post("/api/cafe/customer-orders/ORD1/bill", json={"payment_method": "cash"}).status_code == 403
    assert net_mgr.post("/api/cafe/notifications/mark-read", json={"outlet_id": "OUT01"}).status_code == 403
    assert net_mgr.post("/api/cafe/upload-sales", json={"csv_text": "date,outlet_id"}).status_code == 403
    assert net_mgr.post("/api/emails/draft", json={
        "outlet_id": "OUT01", "ingredient_id": "ING017", "ingredient_name": "Paneer",
        "supplier_id": "SUP02", "supplier_name": "Deccan", "quantity": 10.0,
        "unit": "kg", "unit_price": 350.0, "expected_arrival_date": (frozen_today + timedelta(days=2)).isoformat(),
    }).status_code == 403


def test_seed_town_demo_requires_confirm_backs_up_and_protects_real_data(tmp_path: Path, frozen_today: date) -> None:
    app, _, owner, net_mgr, mgr_o1, staff_o1 = _make_town_clients(tmp_path)
    ledger: StockLedger = app.state.ledger

    # Confirmation required + owner-only
    assert owner.post("/api/town/seed-demo", json={"confirm": False}).status_code == 400
    assert net_mgr.post("/api/town/seed-demo", json={"confirm": True}).status_code == 403
    assert mgr_o1.post("/api/town/seed-demo", json={"confirm": True}).status_code == 403
    assert staff_o1.post("/api/town/seed-demo", json={"confirm": True}).status_code == 403

    with pytest.raises(ValueError):
        seed_town_demo_ledger(ledger, confirm=False)

    # First real non-demo row blocks DEMO seed completely (HTTP 409)
    ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date=frozen_today.isoformat(),
        outlet_id="OUT01",
        ingredient_id="ING017",
        qty=25.0,
        expiry_date=(frozen_today + timedelta(days=5)).isoformat(),
        actor="real_mgr",
        note="Real stock count",
        is_demo=False,
    )
    blocked = owner.post("/api/town/seed-demo", json={"confirm": True})
    assert blocked.status_code == 409
    assert "non-demo" in blocked.json()["detail"].lower()

    # Fresh temp ledger allows confirmed seed and creates backup first
    fresh_path = tmp_path / "fresh_ledger.sqlite"
    fresh_ledger = StockLedger(fresh_path)
    res = seed_town_demo_ledger(fresh_ledger, confirm=True)
    assert res["status"] == "seeded_demo_town"
    assert res["is_demo"] is True
    assert res["backup_path"] is not None
    assert Path(res["backup_path"]).exists()
    assert len(res["outlets"]) == 5
    for oid in ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05"):
        assert fresh_ledger.has_stock_data(oid) is True


def test_town_overview_exact_parity_with_single_outlet_screens_and_missing_data(tmp_path: Path) -> None:
    app, anon, owner, _, _, _ = _make_town_clients(tmp_path)

    # Before seeding: all 5 outlets report has_stock_data=False and red missing-data alerts cleanly
    empty_res = owner.get("/api/town/overview?mode=synthetic")
    assert empty_res.status_code == 200
    eb = empty_res.json()
    assert all(not o["has_stock_data"] for o in eb["outlets"])
    assert any(a["type"] == "missing_data" and a["outlet_id"] == "OUT05" for a in eb["priority_alerts"])

    # Seed DEMO town stock across all 5 outlets in isolated temp DB
    s_res = owner.post("/api/town/seed-demo", json={"confirm": True})
    assert s_res.status_code == 200

    town = owner.get("/api/town/overview?mode=synthetic").json()
    assert town["read_only"] is True
    assert "not evidence that stock sharing reduces waste" in town["disclaimer"].lower()

    # Every KPI card has source, date, and demo/synthetic badge
    assert len(town["kpis"]) == 5
    for k in town["kpis"]:
        assert k["data_source"]
        assert k["as_of_date"]
        assert k["badge"]

    # Every status rule text present for hover tooltips
    for rk in ("sales_vs_forecast", "stock_value", "waste_7d", "shortage_count", "expiry_risk", "overall"):
        assert town["status_rules"][rk]

    # Exact parity check against single-outlet endpoints (MUST FAIL if any number differs!)
    sum_exp = 0.0
    sum_sold = 0.0
    sum_near_exp = 0.0
    sum_waste = 0.0
    for o in town["outlets"]:
        oid = o["outlet_id"]
        sp = owner.get(f"/api/cafe/sales-progress?outlet_id={oid}&mode=synthetic").json()
        act = owner.get(f"/api/cafe/actions?outlet_id={oid}&mode=synthetic").json()
        ins = owner.get(f"/api/cafe/insights?outlet_id={oid}&mode=synthetic").json()

        assert o["expected_sales_today_inr"] == pytest.approx(float(sp["forecast_revenue_p50_inr"]), abs=0.01)
        assert o["sold_so_far_today_inr"] == pytest.approx(float(sp["sold_net_revenue_inr"]), abs=0.01)
        assert o["shortage_count"] == len(act["actions_to_order"])
        assert o["expired_value_inr"] == pytest.approx(float(ins["waste_summary"]["expired_value_inr"]), abs=0.01)
        assert len(o["sales_7d_series"]) == 7
        assert len(o["waste_7d_series"]) == 7

        sum_exp += o["expected_sales_today_inr"]
        sum_sold += o["sold_so_far_today_inr"]
        sum_near_exp += o["near_expiry_value_inr"]
        sum_waste += o["waste_7d_inr"]

    kpi_map = {k["key"]: k for k in town["kpis"]}
    assert kpi_map["expected_sales_today"]["value_inr"] == pytest.approx(sum_exp, abs=0.02)
    assert kpi_map["sold_so_far_today"]["value_inr"] == pytest.approx(sum_sold, abs=0.02)
    assert kpi_map["near_expiry_value"]["value_inr"] == pytest.approx(sum_near_exp, abs=0.02)
    assert kpi_map["waste_7d"]["value_inr"] == pytest.approx(sum_waste, abs=0.02)

    # Priority alerts sorted by severity (red before amber) and descending impact_inr
    sort_keys = [(0 if a["severity"] == "red" else 1, -float(a["impact_inr"])) for a in town["priority_alerts"]]
    assert sort_keys == sorted(sort_keys)

    # Ingredient matrix shows both shortage and surplus/near-expiry imbalances across outlets
    assert any(r["is_imbalanced"] for r in town["ingredient_matrix"])

    # Public customer menu stays free of town, cost, waste, stock, and manager data
    cust = anon.get("/api/customer/menu?outlet_id=OUT01")
    assert cust.status_code == 200
    blob = json.dumps(cust.json()).lower()
    for forbidden in ("waste_7d", "stock_value", "recipe_cost", "priority_alerts", "shortage_count", "town_overview"):
        assert forbidden not in blob
