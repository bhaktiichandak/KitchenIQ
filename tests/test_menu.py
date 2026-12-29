"""Phase 1 tests for Cafe Menu, Customer whitelist endpoint, offer lifecycle, and server guards."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd
from fastapi.testclient import TestClient

from src.api.main import create_app
from tests.auth_helpers import create_user_and_login
from src.forecasting.expiry_offers import record_offer_decision
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.menu import build_cafe_menu, build_customer_menu
from src.io_utils import read_csv_safe
from src.ledger.stock_ledger import StockLedger

FORBIDDEN_CUSTOMER_TERMS = (
    "expiry",
    "expired",
    "expiring",
    "ingredient",
    "leftover",
    "uplift",
    "cost",
    "benefit",
    "forecast",
    "p50",
    "p10",
    "p90",
    "limiting",
    "max_servings",
    "stock_qty",
    "reason",
    "offer_id",
    "menu_item_id",
    "pending_offer",
    "data_gaps",
)


def _sample_forecast(today: date) -> pd.DataFrame:
    fc = read_csv_safe(EXTENDED_SYNTH_DIR / "live_forecast_today.csv")
    out = fc.loc[fc["outlet_id"] == "OUT01"].copy()
    first_date = sorted(out["date"].astype(str).unique())[0]
    out = out.loc[out["date"].astype(str) == first_date].copy()
    out["date"] = today.isoformat()
    return out


def _collect_strings_and_keys(obj: Any) -> tuple[list[str], list[str]]:
    keys: list[str] = []
    vals: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.append(str(k).lower())
            sk, sv = _collect_strings_and_keys(v)
            keys.extend(sk)
            vals.extend(sv)
    elif isinstance(obj, list):
        for item in obj:
            sk, sv = _collect_strings_and_keys(item)
            keys.extend(sk)
            vals.extend(sv)
    elif isinstance(obj, str):
        vals.append(obj.lower())
    return keys, vals


def test_menu_returns_all_25_dishes_and_latest_prices() -> None:
    today = date(2026, 12, 22)
    fc = _sample_forecast(today)
    res = build_cafe_menu(
        outlet_id="OUT01",
        outlet_name="Main Cafe",
        today_date=today,
        forecast_df=fc,
        ledger_balances=None,
        expiry_offers_payload={"offers": [], "uplift_assumption_pct": 30.0},
    )
    assert res["dish_count"] == 25
    assert res["category_count"] == 6
    assert res["stock_loaded"] is False
    assert res["availability_counts"]["unknown"] == 25

    all_dishes = {d["menu_item_id"]: d for c in res["categories"] for d in c["dishes"]}
    # Dal Makhani changed from Rs 240 (early 2024) to Rs 270 (latest regular_price)
    assert all_dishes["M08"]["regular_price_inr"] == 270.0


def test_menu_availability_states_from_stock_ledger() -> None:
    today = date(2026, 12, 22)
    fc = _sample_forecast(today)
    ing_ids = read_csv_safe("data/processed/recipes.csv")["ingredient_id"].astype(str).unique()
    balances = []
    for iid in ing_ids:
        qty = 500.0
        if iid == "ING017":  # Paneer -> makes Paneer dishes Unavailable
            qty = 0.0
        elif iid == "ING004":  # Cabbage -> limited servings (e.g. Veg Manchurian)
            qty = 0.25
        balances.append({"ingredient_id": iid, "estimated_stock_qty": qty})

    res = build_cafe_menu(
        outlet_id="OUT01",
        outlet_name="Main Cafe",
        today_date=today,
        forecast_df=fc,
        ledger_balances=balances,
        expiry_offers_payload={"offers": [], "uplift_assumption_pct": 30.0},
    )
    all_dishes = {d["menu_item_id"]: d for c in res["categories"] for d in c["dishes"]}
    assert all_dishes["M01"]["availability"]["status"] == "unavailable"
    assert all_dishes["M01"]["availability"]["limiting_ingredient"] == "Paneer"
    assert all_dishes["M05"]["availability"]["status"] == "limited"
    assert all_dishes["M24"]["availability"]["status"] == "available"


def test_menu_offer_lifecycle_including_out_of_stock_and_non_mutating_forecast() -> None:
    today = date(2026, 12, 22)
    fc = _sample_forecast(today)
    m08_row = fc.loc[fc["menu_item_id"] == "M08"].iloc[0]
    m08_p50 = float(m08_row["p50"])
    m08_rev = float(m08_row["revenue_p50_inr"])
    base_units_sum = round(float(fc["p50"].astype(float).sum()), 1)
    base_rev_sum = round(float(fc["revenue_p50_inr"].astype(float).sum()), 2)

    ing_ids = read_csv_safe("data/processed/recipes.csv")["ingredient_id"].astype(str).unique()
    # Make Chicken (ING010) 0 so approved offer on Butter Chicken (M10) MUST disappear as out-of-stock!
    balances = [
        {"ingredient_id": str(iid), "estimated_stock_qty": 0.0 if str(iid) == "ING006" else 500.0}
        for iid in ing_ids
    ]

    offers_payload = {
        "uplift_assumption_pct": 30.0,
        "offers": [
            {
                "offer_id": "OFF_APPROVED_M08",
                "dish_id": "M08",
                "ingredient_name": "Cream",
                "unit": "L",
                "expiry_date": (today + timedelta(days=2)).isoformat(),
                "days_left": 2,
                "leftover_qty": 80.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                # Even if payload had wrong discounted price, server recalculates from reg_price * (1 - 0.15)
                "discounted_price_inr": 1.0,
                "normal_plates_before_expiry": m08_p50 * 3,
                "extra_plates_needed": m08_p50 * 0.9,
                "leftover_cleared_pct": 2.5,
                "estimated_rupees_saved_inr": 1200.0,
                "customer_label": "Limited Time",
                "status": "approved",
            },
            {
                "offer_id": "OFF_APPROVED_OOS_M10",
                "dish_id": "M10",
                "ingredient_name": "Chicken",
                "unit": "kg",
                "expiry_date": (today + timedelta(days=2)).isoformat(),
                "days_left": 2,
                "leftover_qty": 5.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                "status": "approved",
            },
            {
                "offer_id": "OFF_REJECTED_M09",
                "dish_id": "M09",
                "ingredient_name": "Butter",
                "unit": "kg",
                "expiry_date": (today + timedelta(days=2)).isoformat(),
                "days_left": 2,
                "leftover_qty": 5.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                "status": "rejected",
            },
            {
                "offer_id": "OFF_EXPIRED_M06",
                "dish_id": "M06",
                "ingredient_name": "Cream",
                "unit": "L",
                "expiry_date": (today - timedelta(days=1)).isoformat(),
                "days_left": -1,
                "leftover_qty": 10.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                "status": "approved",
            },
            {
                "offer_id": "OFF_PROPOSED_M07",
                "dish_id": "M07",
                "ingredient_name": "Bell pepper",
                "unit": "kg",
                "expiry_date": (today + timedelta(days=2)).isoformat(),
                "days_left": 2,
                "leftover_qty": 4.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                "status": "proposed",
            },
        ],
    }

    res = build_cafe_menu(
        outlet_id="OUT01",
        outlet_name="Main Cafe",
        today_date=today,
        forecast_df=fc,
        ledger_balances=balances,
        expiry_offers_payload=offers_payload,
    )
    all_dishes = {d["menu_item_id"]: d for c in res["categories"] for d in c["dishes"]}

    # Approved, unexpired, in-stock offer uses server-derived price (270 * 0.85 = 229.50, NOT 1.0!)
    m08_offer = all_dishes["M08"]["active_offer"]
    assert m08_offer is not None
    assert m08_offer["original_price_inr"] == 270.0
    assert m08_offer["new_price_inr"] == 229.5
    assert m08_offer["customer_label"] == "Limited Time"
    assert m08_offer["limited_tag"] is True
    assert m08_offer["valid_until"] == (today + timedelta(days=2)).isoformat()
    assert "Limited Time" in m08_offer["customer_message"]
    assert len(res["active_offers"]) == 1

    # Out-of-stock (M10), rejected (M09), and expired (M06) offers strictly disappear
    assert all_dishes["M10"]["availability"]["status"] == "unavailable"
    assert all_dishes["M10"]["active_offer"] is None
    assert all_dishes["M09"]["active_offer"] is None
    assert all_dishes["M09"]["pending_offer"] is None
    assert all_dishes["M06"]["active_offer"] is None
    assert all_dishes["M06"]["pending_offer"] is None

    # Proposed offer never shows as active customer discount
    assert all_dishes["M07"]["active_offer"] is None
    assert all_dishes["M07"]["pending_offer"] is not None

    # Base forecast numbers are NEVER mutated
    comp = res["offer_comparison"]
    assert comp["approved_offer_count"] == 1
    assert comp["normal_units_p50"] == base_units_sum
    assert comp["normal_revenue_p50_inr"] == base_rev_sum
    assert all_dishes["M08"]["forecast_today_p50"] == round(m08_p50, 1)
    assert all_dishes["M08"]["forecast_today_revenue_inr"] == round(m08_rev, 2)
    assert comp["with_offer_units_p50"] > comp["normal_units_p50"]

    # Strict zero-leak check on build_customer_menu
    cust = build_customer_menu(res)
    assert len(cust["specials"]) == 1
    assert cust["specials"][0]["menu_item_name"] == "Dal Makhani"
    keys, vals = _collect_strings_and_keys(cust)
    for term in FORBIDDEN_CUSTOMER_TERMS:
        assert not any(term in k for k in keys), f"Forbidden key containing '{term}' in customer menu"
        assert not any(term in v for v in vals), f"Forbidden value containing '{term}' in customer menu"


def test_menu_and_customer_endpoints_plus_failure_cases(tmp_path, frozen_today: date) -> None:
    approvals_db = tmp_path / "approvals.sqlite"
    ledger_db = tmp_path / "ledger.sqlite"
    ledger = StockLedger(ledger_db)
    today = frozen_today

    # Seed generous unexpired stock for all ingredients + surplus Cream expiring in 2d + expired Milk batch
    ing_ids = read_csv_safe("data/processed/recipes.csv")["ingredient_id"].astype(str).unique()
    for iid in ing_ids:
        iid_s = str(iid)
        exp = (today + timedelta(days=2)).isoformat() if iid_s == "ING009" else (today + timedelta(days=10)).isoformat()
        qty = 200.0 if iid_s == "ING009" else 500.0
        ledger.add_opening_or_delivery(
            event_type="opening_count",
            event_date=today.isoformat(),
            outlet_id="OUT01",
            ingredient_id=iid_s,
            qty=qty,
            expiry_date=exp,
            actor="test",
            note="phase1 test",
        )
    # Expired batch MUST NOT make dishes available or appear on customer menu
    ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date=(today - timedelta(days=5)).isoformat(),
        outlet_id="OUT01",
        ingredient_id="ING012",
        qty=50.0,
        expiry_date=(today - timedelta(days=1)).isoformat(),
        actor="test",
        note="expired milk",
    )

    app = create_app(
        sqlite_path=approvals_db,
        ledger_db_path=ledger_db,
        auth_db_path=tmp_path / "auth.sqlite",
    )
    public_client = TestClient(app)

    # Unknown outlet -> 404 (customer menu stays public without login!)
    assert public_client.get("/api/customer/menu?outlet_id=OUT99").status_code == 404

    # Manager endpoint requires login -> 401 when unauthenticated
    assert public_client.get("/api/cafe/menu?outlet_id=OUT01").status_code == 401

    client = TestClient(app)
    create_user_and_login(client, app.state.auth_store, username="owner1", role="owner")
    assert client.get("/api/cafe/menu?outlet_id=OUT99").status_code == 404

    # Before approval, customer menu MUST have 0 specials (nothing published automatically!)
    offers_resp = client.get("/api/cafe/expiry-offers?outlet_id=OUT01")
    assert offers_resp.status_code == 200
    cream_offers = [o for o in offers_resp.json()["offers"] if o["action_type"] == "offer"]
    assert len(cream_offers) >= 1
    offer_id = cream_offers[0]["offer_id"]

    cust_before = public_client.get("/api/customer/menu?outlet_id=OUT01").json()
    assert cust_before["specials"] == []

    # Invalid customer label -> 400
    bad_lbl = client.put(
        f"/api/cafe/expiry-offers/{offer_id}/label",
        json={"label": "Super Cheap Sale", "actor": "Manager"},
    )
    assert bad_lbl.status_code == 400

    # Browser trying to inject price override -> 422 (extra='forbid')
    price_inject = client.put(
        f"/api/cafe/expiry-offers/{offer_id}/label",
        json={"label": "Limited Time", "actor": "Manager", "new_price_inr": 1.0},
    )
    assert price_inject.status_code == 422

    # Valid label update -> 200
    ok_lbl = client.put(
        f"/api/cafe/expiry-offers/{offer_id}/label",
        json={"label": "Reduce Food Waste", "actor": "Manager"},
    )
    assert ok_lbl.status_code == 200
    assert ok_lbl.json()["customer_label"] == "Reduce Food Waste"

    # Approve offer -> now published to customer menu with server price & chosen label
    record_offer_decision(
        offer_id=offer_id,
        outlet_id="OUT01",
        ingredient_id=cream_offers[0]["ingredient_id"],
        decision="approved",
        actor="Manager",
        reason="Test approval",
        sqlite_path=approvals_db,
    )
    # Double decision -> HTTP 409
    dup = client.post(
        f"/api/cafe/expiry-offers/{offer_id}/approve",
        json={"actor": "Manager", "reason": "Duplicate"},
    )
    assert dup.status_code == 409

    cust_after = public_client.get("/api/customer/menu?outlet_id=OUT01").json()
    assert len(cust_after["specials"]) == 1
    assert cust_after["specials"][0]["label"] == "Reduce Food Waste"
    assert cust_after["specials"][0]["limited_tag"] is True

    # Recursive privacy check over live API JSON
    keys, vals = _collect_strings_and_keys(cust_after)
    for term in FORBIDDEN_CUSTOMER_TERMS:
        assert not any(term in k for k in keys), f"Forbidden key '{term}' leaked in /api/customer/menu"
        assert not any(term in v for v in vals), f"Forbidden value '{term}' leaked in /api/customer/menu"
