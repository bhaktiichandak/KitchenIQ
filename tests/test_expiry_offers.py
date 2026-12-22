"""Tests for Expiry Offers: FEFO allocation, 15% fixed discount, exact net benefit, and approvals."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from tests.auth_helpers import make_authenticated_client
from src.forecasting.expiry_offers import (
    FIXED_OFFER_DISCOUNT_PCT,
    OfferDecisionConflictError,
    SETUP_COST_INR,
    compute_expiry_offers,
    record_offer_decision,
)
from src.forecasting.make_demo_stock import generate_demo_stock_csv


def _synthetic_fc(today_d: date, p50_m01: float = 20.0, price_m01: float = 280.0) -> pd.DataFrame:
    """Minimal 4-day forecast fixture covering M01 (Paneer Tikka) at OUT01."""
    rows = []
    for h in range(4):
        ds = (today_d + timedelta(days=h)).isoformat()
        rows.append({
            "date": ds,
            "outlet_id": "OUT01",
            "menu_item_id": "M01",
            "menu_item_name": "Paneer Tikka",
            "p50": p50_m01,
            "regular_price": price_m01,
        })
    return pd.DataFrame(rows)


def test_expired_excluded_and_fefo_no_double_counting(tmp_path: Path) -> None:
    today_d = date(2026, 12, 21)
    # Build stock for ING017 (Paneer): 1 expired batch + 2 near-expiry batches (+0d, +1d)
    # M01 uses qty_per_serving from recipes.csv; check exact FEFO consumption on day 0
    from src.io_utils import read_csv_safe
    from src import config
    rec = read_csv_safe(config.RECIPES_CSV)
    q_pan = float(rec.loc[(rec["menu_item_id"] == "M01") & (rec["ingredient_id"] == "ING017"), "qty_per_serving"].iloc[0])
    # Day 0 demand = 20 * q_pan. Batch +0d = 15 * q_pan (consumed completely!), Batch +1d = 30 * q_pan.
    stock_df = pd.DataFrame([
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": 99.0, "expiry_date": (today_d - timedelta(days=1)).isoformat()},
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": round(15.0 * q_pan, 4), "expiry_date": today_d.isoformat()},
        {"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": round(30.0 * q_pan, 4), "expiry_date": (today_d + timedelta(days=1)).isoformat()},
    ])
    # Add ample partner ingredients
    for jid in rec.loc[rec["menu_item_id"] == "M01", "ingredient_id"].unique():
        if jid != "ING017":
            stock_df = pd.concat([stock_df, pd.DataFrame([{"outlet_id": "OUT01", "ingredient_id": jid, "available_qty": 500.0, "expiry_date": (today_d + timedelta(days=10)).isoformat()}])], ignore_index=True)
    sp = tmp_path / "stock.csv"
    stock_df.to_csv(sp, index=False)

    res = compute_expiry_offers(
        outlet_id="OUT01",
        today=today_d,
        stock_path=sp,
        forecast_df=_synthetic_fc(today_d, p50_m01=20.0),
        sqlite_path=tmp_path / "db.sqlite",
    )
    assert res["expired_excluded_count"] == 1
    assert res["expired_excluded"][0]["ingredient_id"] == "ING017"
    # Day 0 consumed all 15*q_pan of +0d batch and 5*q_pan of +1d batch; day 1 consumed 20*q_pan of +1d batch.
    # Remaining leftover on +1d batch = (30 - 5 - 20) * q_pan = 5 * q_pan! (NO double counting!)
    assert len(res["offers"]) == 1
    off = res["offers"][0]
    assert off["days_left"] == 1
    assert off["leftover_qty"] == pytest.approx(5.0 * q_pan, abs=1e-2)
    assert off["discount_pct"] in (0.0, FIXED_OFFER_DISCOUNT_PCT)


def test_exact_net_benefit_formula_and_no_sunk_cost_double_count(tmp_path: Path) -> None:
    """Hand-verify net benefit = extra * (disc_price - other_ing_cost) - normal * disc_amt - 250."""
    from src.io_utils import read_csv_safe
    from src import config

    today_d = date(2026, 12, 21)
    rec = read_csv_safe(config.RECIPES_CSV)
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").set_index("ingredient_id")["default_unit_cost"].astype(float).to_dict()
    m01_rec = rec.loc[rec["menu_item_id"] == "M01"]
    q_pan = float(m01_rec.loc[m01_rec["ingredient_id"] == "ING017", "qty_per_serving"].iloc[0])
    other_cost = sum(float(r.qty_per_serving) * ing[str(r.ingredient_id)] for r in m01_rec.itertuples(index=False) if str(r.ingredient_id) != "ING017")

    # 2 days (today + tomorrow), normal_plates = 40 (20/day), uplift cap = 12 plates.
    # Stock expiring tomorrow = 60 * q_pan -> leftover = 20 * q_pan -> extra_plates capped at 12.0!
    # Remaining leftover = 8 * q_pan!
    stock_rows = [{"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": round(60.0 * q_pan, 4), "expiry_date": (today_d + timedelta(days=1)).isoformat()}]
    for jid in m01_rec["ingredient_id"].unique():
        if jid != "ING017":
            stock_rows.append({"outlet_id": "OUT01", "ingredient_id": jid, "available_qty": 500.0, "expiry_date": (today_d + timedelta(days=10)).isoformat()})
    sp = tmp_path / "st2.csv"
    pd.DataFrame(stock_rows).to_csv(sp, index=False)

    res = compute_expiry_offers(
        outlet_id="OUT01",
        today=today_d,
        stock_path=sp,
        forecast_df=_synthetic_fc(today_d, p50_m01=20.0, price_m01=280.0),
        sqlite_path=tmp_path / "db2.sqlite",
    )
    off = res["offers"][0]
    disc_amt = 280.0 * 0.15
    disc_price = 280.0 - disc_amt
    expected_nb = 12.0 * (disc_price - other_cost) - 40.0 * disc_amt - SETUP_COST_INR
    assert off["extra_plates_needed"] == pytest.approx(12.0, abs=0.05)
    assert off["remaining_leftover_qty"] == pytest.approx(8.0 * q_pan, abs=0.05)
    assert off["estimated_rupees_saved_inr"] == pytest.approx(expected_nb, abs=0.5)
    # Must show "offer" iff net benefit > 0!
    assert (off["action_type"] == "offer") == (expected_nb > 0.0)


def test_partner_shortage_blocks_offer_and_demo_csv_uses_system_date(tmp_path: Path) -> None:
    today_d = date(2026, 12, 21)
    # Only ING017 in stock -> partner ingredients MISSING -> must NOT suggest "offer"!
    sp = tmp_path / "st3.csv"
    pd.DataFrame([{"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": 50.0, "expiry_date": (today_d + timedelta(days=2)).isoformat()}]).to_csv(sp, index=False)
    res = compute_expiry_offers(outlet_id="OUT01", today=today_d, stock_path=sp, forecast_df=_synthetic_fc(today_d), sqlite_path=tmp_path / "db3.sqlite")
    assert res["offers"][0]["action_type"] == "review"
    assert res["offers"][0]["discount_pct"] == 0.0

    # Demo stock CSV anchored dynamically to date.today()
    demo_df = generate_demo_stock_csv(today=today_d, out_path=tmp_path / "demo.csv")
    assert (demo_df["expiry_date"] == (today_d - timedelta(days=1)).isoformat()).any()


def test_offer_decision_conflict_blocked_and_api_works(tmp_path: Path) -> None:
    db = tmp_path / "db_off.sqlite"
    rec = record_offer_decision(offer_id="EXPOFF_1_OUT01_ING017_20261222", outlet_id="OUT01", ingredient_id="ING017", decision="approved", actor="Mgr", reason="ok", sqlite_path=db)
    assert rec["status"] == "approved"
    with pytest.raises(OfferDecisionConflictError):
        record_offer_decision(offer_id="EXPOFF_1_OUT01_ING017_20261222", outlet_id="OUT01", ingredient_id="ING017", decision="rejected", actor="Mgr", reason="changed", sqlite_path=db)

    client = make_authenticated_client(tmp_path, sqlite_path=db)
    r_get = client.get("/api/cafe/expiry-offers?outlet_id=OUT01&mode=synthetic")
    assert r_get.status_code == 200
    assert r_get.json()["discount_policy_pct"] == 15.0
    r_dup = client.post("/api/cafe/expiry-offers/EXPOFF_1_OUT01_ING017_20261222/reject", json={"actor": "Mgr", "reason": "dup"})
    assert r_dup.status_code == 409


def test_breakeven_uplift_and_low_clearance_warning(tmp_path: Path) -> None:
    """Break-even uplift sets net benefit = 0; <50% leftover cleared triggers warning."""
    from src import config
    from src.io_utils import read_csv_safe

    today_d = date(2026, 12, 21)
    rec = read_csv_safe(config.RECIPES_CSV)
    ing = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").set_index("ingredient_id")["default_unit_cost"].astype(float).to_dict()
    m01_rec = rec.loc[rec["menu_item_id"] == "M01"]
    q_pan = float(m01_rec.loc[m01_rec["ingredient_id"] == "ING017", "qty_per_serving"].iloc[0])
    other_cost = sum(float(r.qty_per_serving) * ing[str(r.ingredient_id)] for r in m01_rec.itertuples(index=False) if str(r.ingredient_id) != "ING017")

    # Large surplus: 100*q_pan expiring tomorrow vs 40 normal plates -> leftover = 60*q_pan, extra capped at 12 (20% cleared < 50%!)
    stock_rows = [{"outlet_id": "OUT01", "ingredient_id": "ING017", "available_qty": round(100.0 * q_pan, 4), "expiry_date": (today_d + timedelta(days=1)).isoformat()}]
    for jid in m01_rec["ingredient_id"].unique():
        if jid != "ING017":
            stock_rows.append({"outlet_id": "OUT01", "ingredient_id": jid, "available_qty": 500.0, "expiry_date": (today_d + timedelta(days=10)).isoformat()})
    sp = tmp_path / "st_be.csv"
    pd.DataFrame(stock_rows).to_csv(sp, index=False)

    res = compute_expiry_offers(
        outlet_id="OUT01",
        today=today_d,
        stock_path=sp,
        forecast_df=_synthetic_fc(today_d, p50_m01=20.0, price_m01=280.0),
        sqlite_path=tmp_path / "db_be.sqlite",
    )
    off = res["offers"][0]
    disc_amt = 280.0 * 0.15
    disc_price = 280.0 - disc_amt
    unit_margin = disc_price - other_cost
    expected_be_extra = (40.0 * disc_amt + SETUP_COST_INR) / unit_margin
    expected_be_pct = 100.0 * expected_be_extra / 40.0

    # Verify plug-in net benefit at break-even uplift equals 0
    assert (expected_be_extra * unit_margin - 40.0 * disc_amt - SETUP_COST_INR) == pytest.approx(0.0, abs=1e-6)
    assert off["breakeven_uplift_pct"] == pytest.approx(expected_be_pct, abs=0.1)
    assert off["leftover_cleared_pct"] == pytest.approx(20.0, abs=0.1)
    assert off["low_clearance_warning"] is True
