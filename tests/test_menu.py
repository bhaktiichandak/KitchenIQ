"""Tests for read-only Cafe Menu builder and GET /api/cafe/menu endpoint."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.menu import build_cafe_menu
from src.io_utils import read_csv_safe


def _sample_forecast(today: date) -> pd.DataFrame:
    fc = read_csv_safe(EXTENDED_SYNTH_DIR / "live_forecast_today.csv")
    out = fc.loc[fc["outlet_id"] == "OUT01"].copy()
    first_date = sorted(out["date"].astype(str).unique())[0]
    out = out.loc[out["date"].astype(str) == first_date].copy()
    out["date"] = today.isoformat()
    return out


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
    # Give abundant stock for everything except Paneer (ING017 = 0) and Cabbage (ING004 = 0.25)
    ing_ids = read_csv_safe("data/processed/recipes.csv")["ingredient_id"].astype(str).unique()
    balances = []
    for iid in ing_ids:
        qty = 500.0
        if iid == "ING017":  # Paneer -> makes Paneer dishes Unavailable
            qty = 0.0
        elif iid == "ING004":  # Cabbage -> limited servings (e.g. Hakka Noodles / Veg Manchurian)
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
    assert all_dishes["M01"]["availability"]["status"] == "unavailable"  # Paneer Tikka
    assert all_dishes["M01"]["availability"]["limiting_ingredient"] == "Paneer"
    assert all_dishes["M05"]["availability"]["status"] == "limited"  # Veg Manchurian (uses Cabbage)
    assert all_dishes["M24"]["availability"]["status"] == "available"  # Masala Chai


def test_menu_offer_filtering_and_non_mutating_with_offer_comparison() -> None:
    today = date(2026, 12, 22)
    fc = _sample_forecast(today)
    m08_row = fc.loc[fc["menu_item_id"] == "M08"].iloc[0]
    m08_p50 = float(m08_row["p50"])
    m08_rev = float(m08_row["revenue_p50_inr"])
    base_units_sum = round(float(fc["p50"].astype(float).sum()), 1)
    base_rev_sum = round(float(fc["revenue_p50_inr"].astype(float).sum()), 2)

    offers_payload = {
        "uplift_assumption_pct": 30.0,
        "offers": [
            {
                "offer_id": "OFF_APPROVED",
                "dish_id": "M08",
                "ingredient_name": "Cream",
                "unit": "L",
                "expiry_date": (today + timedelta(days=2)).isoformat(),
                "days_left": 2,
                "leftover_qty": 80.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                "discounted_price_inr": 229.5,
                "normal_plates_before_expiry": m08_p50 * 3,
                "extra_plates_needed": m08_p50 * 0.9,
                "leftover_cleared_pct": 2.5,
                "estimated_rupees_saved_inr": 1200.0,
                "status": "approved",
            },
            {
                "offer_id": "OFF_REJECTED",
                "dish_id": "M10",
                "ingredient_name": "Chicken",
                "unit": "kg",
                "expiry_date": (today + timedelta(days=2)).isoformat(),
                "days_left": 2,
                "leftover_qty": 5.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                "discounted_price_inr": 289.0,
                "status": "rejected",
            },
            {
                "offer_id": "OFF_EXPIRED",
                "dish_id": "M06",
                "ingredient_name": "Cream",
                "unit": "L",
                "expiry_date": (today - timedelta(days=1)).isoformat(),
                "days_left": -1,
                "leftover_qty": 10.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                "discounted_price_inr": 263.5,
                "status": "approved",
            },
            {
                "offer_id": "OFF_PROPOSED",
                "dish_id": "M07",
                "ingredient_name": "Bell pepper",
                "unit": "kg",
                "expiry_date": (today + timedelta(days=2)).isoformat(),
                "days_left": 2,
                "leftover_qty": 4.0,
                "action_type": "offer",
                "discount_pct": 15.0,
                "discounted_price_inr": 255.0,
                "status": "proposed",
            },
        ],
    }

    res = build_cafe_menu(
        outlet_id="OUT01",
        outlet_name="Main Cafe",
        today_date=today,
        forecast_df=fc,
        ledger_balances=None,
        expiry_offers_payload=offers_payload,
    )
    all_dishes = {d["menu_item_id"]: d for c in res["categories"] for d in c["dishes"]}

    # Approved unexpired offer is shown with old/new price, valid_until & customer message
    m08_offer = all_dishes["M08"]["active_offer"]
    assert m08_offer is not None
    assert m08_offer["original_price_inr"] == 270.0
    assert m08_offer["new_price_inr"] == 229.5
    assert m08_offer["valid_until"] == (today + timedelta(days=2)).isoformat()
    assert "Dal Makhani" in m08_offer["customer_message"]
    assert "229.50" in m08_offer["customer_message"]

    # Rejected & expired offers strictly disappear
    assert all_dishes["M10"]["active_offer"] is None
    assert all_dishes["M10"]["pending_offer"] is None
    assert all_dishes["M06"]["active_offer"] is None
    assert all_dishes["M06"]["pending_offer"] is None

    # Proposed offer never appears as active customer discount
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


def test_menu_api_endpoint_shape(tmp_path) -> None:
    app = create_app(sqlite_path=tmp_path / "approvals.sqlite", ledger_db_path=tmp_path / "ledger.sqlite")
    client = TestClient(app)
    resp = client.get("/api/cafe/menu?outlet_id=OUT01")
    assert resp.status_code == 200
    body = resp.json()
    assert body["dish_count"] == 25
    assert body["category_count"] == 6
    assert "offer_comparison" in body
    assert "categories" in body
