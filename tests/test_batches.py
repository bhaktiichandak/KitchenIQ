"""Tests for multi-batch stock ledger, batch edit/discard, FEFO order, CSV validation, demo CSVs & offer batch attribution."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.forecasting.expiry_offers import compute_expiry_offers
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.make_demo_stock import (
    DEMO_STOCK_CSV,
    MULTIBATCH_DEMO_STOCK_CSV,
    SURPLUS_DEMO_STOCK_CSV,
)
from src.forecasting.uploads import validate_and_save_stock_csv
from src.io_utils import read_csv_safe
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.ledger.stock_ledger import StockLedger
from tests.auth_helpers import create_user_and_login


def test_batch_totals_equal_ingredient_totals_and_statuses(tmp_path: Path, frozen_today: date) -> None:
    ledger = StockLedger(tmp_path / "ledger.sqlite")
    today = frozen_today
    seed_demo_opening_count(ledger, outlet_id="OUT01", today=today)

    balances = ledger.get_estimated_balances("OUT01", as_of_date=today.isoformat())
    by_id = {b["ingredient_id"]: b for b in balances}

    # Exact invariant across ALL 31 ingredients
    for b in balances:
        batches = b["batches"]
        unexp_sum = round(sum(bt["remaining_qty"] for bt in batches if bt["status"] != "expired"), 3)
        exp_sum = round(sum(bt["remaining_qty"] for bt in batches if bt["status"] == "expired"), 3)
        assert abs(unexp_sum - b["estimated_stock_qty"]) < 1e-3, f"Unexpired mismatch on {b['ingredient_id']}"
        assert abs(exp_sum - b["expired_qty_excluded"]) < 1e-3, f"Expired mismatch on {b['ingredient_id']}"

    # Key ingredients have multiple batches in demo seed
    assert by_id["ING009"]["batch_count"] >= 2  # Cream
    assert by_id["ING012"]["expired_qty_excluded"] == 3.5
    assert any(bt["status"] == "expired" for bt in by_id["ING012"]["batches"])
    assert any(bt["status"] == "use_first" for bt in by_id["ING009"]["batches"])


def test_fefo_depletion_order_and_expired_exclusion(tmp_path: Path) -> None:
    ledger = StockLedger(tmp_path / "ledger.sqlite")
    today = date(2026, 12, 22)

    b_exp = ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date="2026-12-15",
        outlet_id="OUT01",
        ingredient_id="ING017",
        qty=5.0,
        expiry_date="2026-12-20",
        batch_code="PNR-EXP",
    )
    b_soon = ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date="2026-12-21",
        outlet_id="OUT01",
        ingredient_id="ING017",
        qty=10.0,
        expiry_date="2026-12-24",
        batch_code="PNR-SOON",
    )
    b_late = ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date="2026-12-21",
        outlet_id="OUT01",
        ingredient_id="ING017",
        qty=20.0,
        expiry_date="2026-12-30",
        batch_code="PNR-LATE",
    )

    # Generic waste deducts FEFO from unexpired only (PNR-EXP untouched, PNR-SOON takes 7, PNR-LATE untouched)
    ledger.record_waste(
        event_date=today.isoformat(),
        outlet_id="OUT01",
        ingredient_id="ING017",
        qty=7.0,
        actor="manager",
    )
    assert ledger.get_batch(b_exp["batch_id"])["remaining_qty"] == 5.0
    assert ledger.get_batch(b_soon["batch_id"])["remaining_qty"] == 3.0
    assert ledger.get_batch(b_late["batch_id"])["remaining_qty"] == 20.0

    # Usable balance excludes expired batch (3 + 20 = 23)
    bal = {b["ingredient_id"]: b for b in ledger.get_estimated_balances("OUT01", as_of_date=today.isoformat())}["ING017"]
    assert bal["estimated_stock_qty"] == 23.0
    assert bal["expired_qty_excluded"] == 5.0


def test_batch_api_add_edit_waste_rbac_and_errors(tmp_path: Path, frozen_today: date) -> None:
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
    )
    store = app.state.auth_store
    owner = TestClient(app)
    mgr_o1 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own", role="owner")
    create_user_and_login(mgr_o1, store, username="mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(staff_o1, store, username="stf1", role="staff", outlets=["OUT01"])

    today = frozen_today
    exp_ok = (today + timedelta(days=5)).isoformat()
    exp_old = (today - timedelta(days=2)).isoformat()

    # Staff blocked from adding a batch (403)
    assert staff_o1.post(
        "/api/ledger/batches",
        json={"outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 10.0, "expiry_date": exp_ok, "batch_id": "S1"},
    ).status_code == 403

    # Manager adds a batch on OUT01 -> 200
    r_add = mgr_o1.post(
        "/api/ledger/batches",
        json={"outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 15.0, "expiry_date": exp_ok, "batch_id": "PNR-X1"},
    )
    assert r_add.status_code == 200
    bid = r_add.json()["batch_id"]
    assert r_add.json()["batch_label"] == "PNR-X1"

    # Duplicate batch_id -> 400
    r_dup = mgr_o1.post(
        "/api/ledger/batches",
        json={"outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 5.0, "expiry_date": exp_ok, "batch_id": "PNR-X1"},
    )
    assert r_dup.status_code == 400
    assert "Duplicate batch_id" in r_dup.json()["detail"]

    # Cross-outlet add blocked -> 403
    assert mgr_o1.post(
        "/api/ledger/batches",
        json={"outlet_id": "OUT02", "ingredient_id": "ING017", "qty": 5.0, "expiry_date": exp_ok},
    ).status_code == 403

    # Edit batch qty (staff blocked 403, manager allowed 200)
    assert staff_o1.put(f"/api/ledger/batches/{bid}", json={"new_qty": 12.0}).status_code == 403
    r_edit = mgr_o1.put(f"/api/ledger/batches/{bid}", json={"new_qty": 12.0, "reason": "Shelf recount"})
    assert r_edit.status_code == 200
    assert r_edit.json()["new_qty"] == 12.0
    assert r_edit.json()["qty_delta"] == -3.0

    # Waste more than remaining -> 400
    assert staff_o1.post(f"/api/ledger/batches/{bid}/waste", json={"qty": 20.0}).status_code == 400

    # Staff can discard exact qty from one specific batch -> 200
    r_waste = staff_o1.post(f"/api/ledger/batches/{bid}/waste", json={"qty": 2.0, "note": "Torn pack"})
    assert r_waste.status_code == 200
    assert r_waste.json()["batch_label"] == "PNR-X1"
    bal = {b["ingredient_id"]: b for b in mgr_o1.get("/api/ledger?outlet_id=OUT01").json()["balances"]}["ING017"]
    assert bal["estimated_stock_qty"] == 10.0

    # Expired batch can be discarded directly by staff
    r_exp = owner.post(
        "/api/ledger/batches",
        json={"outlet_id": "OUT01", "ingredient_id": "ING012", "qty": 4.0, "expiry_date": exp_old, "batch_id": "MLK-OLD"},
    )
    assert r_exp.status_code == 200
    r_disc_exp = staff_o1.post(f"/api/ledger/batches/{r_exp.json()['batch_id']}/waste", json={"qty": 4.0, "note": "Expired"})
    assert r_disc_exp.status_code == 200


def test_stock_csv_upload_validation_rules(tmp_path: Path, frozen_today: date) -> None:
    today = frozen_today
    d1 = (today + timedelta(days=1)).isoformat()
    d2 = (today + timedelta(days=5)).isoformat()

    # Valid multi-batch CSV with optional batch_id
    ok_csv = (
        "outlet_id,ingredient_id,available_qty,expiry_date,batch_id\n"
        f"OUT01,ING017,10,{d1},PNR-1\n"
        f"OUT01,ING017,25,{d2},PNR-2\n"
    )
    res = validate_and_save_stock_csv(ok_csv, stock_out_path=tmp_path / "ok.csv")
    assert res["rows_saved"] == 2
    assert res["multi_batch_ingredients"] == 1

    # Duplicate batch_id rejected
    dup_id_csv = (
        "outlet_id,ingredient_id,available_qty,expiry_date,batch_id\n"
        f"OUT01,ING017,10,{d1},PNR-1\n"
        f"OUT01,ING017,25,{d2},PNR-1\n"
    )
    with pytest.raises(ValueError, match="Duplicate batch_id"):
        validate_and_save_stock_csv(dup_id_csv, stock_out_path=tmp_path / "dup1.csv")

    # Exact duplicate row without batch_id rejected
    dup_exact_csv = (
        "outlet_id,ingredient_id,available_qty,expiry_date\n"
        f"OUT01,ING017,10,{d1}\n"
        f"OUT01,ING017,10,{d1}\n"
    )
    with pytest.raises(ValueError, match="Exact duplicate batch row"):
        validate_and_save_stock_csv(dup_exact_csv, stock_out_path=tmp_path / "dup2.csv")

    # Negative quantity rejected
    neg_csv = f"outlet_id,ingredient_id,available_qty,expiry_date\nOUT01,ING017,-3,{d1}\n"
    with pytest.raises(ValueError, match="cannot be negative"):
        validate_and_save_stock_csv(neg_csv, stock_out_path=tmp_path / "neg.csv")

    # Unknown ingredient_id rejected
    bad_ing_csv = f"outlet_id,ingredient_id,available_qty,expiry_date\nOUT01,ING999,5,{d1}\n"
    with pytest.raises(ValueError, match="Unknown ingredient_id"):
        validate_and_save_stock_csv(bad_ing_csv, stock_out_path=tmp_path / "bading.csv")


@pytest.mark.parametrize(
    "csv_path",
    [DEMO_STOCK_CSV, SURPLUS_DEMO_STOCK_CSV, MULTIBATCH_DEMO_STOCK_CSV],
)
def test_all_three_demo_csvs_load_and_have_multi_batch_items(csv_path: Path, tmp_path: Path) -> None:
    assert csv_path.exists(), f"Missing demo CSV: {csv_path}"
    text = csv_path.read_text(encoding="utf-8")
    res = validate_and_save_stock_csv(text, stock_out_path=tmp_path / csv_path.name)
    assert res["rows_saved"] > 31
    assert res["multi_batch_ingredients"] >= 3


def test_expiry_offer_points_to_exact_expiring_batch_not_healthy_batch(tmp_path: Path) -> None:
    today = date(2026, 12, 22)
    fc = read_csv_safe(EXTENDED_SYNTH_DIR / "live_forecast_today.csv").copy()
    dates = sorted(fc["date"].astype(str).unique())
    date_map = {d: (today + timedelta(days=i)).isoformat() for i, d in enumerate(dates)}
    fc["date"] = fc["date"].astype(str).map(date_map)

    # Create stock CSV with healthy partner stock + 2 Cream batches:
    # CRM-SOON expires +2d (95 L surplus) vs CRM-HEALTHY expires +12d (200 L)
    lines = ["outlet_id,ingredient_id,available_qty,expiry_date,batch_id"]
    for iid in read_csv_safe("data/processed/recipes.csv")["ingredient_id"].astype(str).unique():
        lines.append(f"OUT01,{iid},250.0,{(today + timedelta(days=12)).isoformat()},{iid}-H")
    lines.append(f"OUT01,ING009,95.0,{(today + timedelta(days=2)).isoformat()},CRM-SOON")
    stock_path = tmp_path / "batch_offer.csv"
    stock_path.write_text("\n".join(lines), encoding="utf-8")

    res = compute_expiry_offers(
        outlet_id="OUT01",
        today=today,
        stock_path=stock_path,
        forecast_df=fc,
        sqlite_path=tmp_path / "approvals.sqlite",
    )
    cream_offers = [o for o in res["offers"] if o["ingredient_id"] == "ING009"]
    assert len(cream_offers) == 1
    co = cream_offers[0]
    assert co["expiry_date"] == (today + timedelta(days=2)).isoformat()
    assert co["batch_qty"] == 95.0
    assert co["batch_label"] == "CRM-SOON"
