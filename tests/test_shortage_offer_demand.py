"""Tests confirming approved expiry offers add extra ingredient demand ONCE in shortage checks."""

from __future__ import annotations

from datetime import date, timedelta

from src.forecasting.expiry_offers import record_offer_decision
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.io_utils import read_csv_safe
from src.ledger.shortage_risk import compute_shortage_risk_and_actions
from src.ledger.stock_ledger import StockLedger


def _seed_ledger_with_surplus_cream(tmp_path, today: date):
    ledger_db = tmp_path / "ledger.sqlite"
    approvals_db = tmp_path / "approvals.sqlite"
    ledger = StockLedger(ledger_db)
    recipes = read_csv_safe("data/processed/recipes.csv")
    for iid in recipes["ingredient_id"].astype(str).unique():
        exp = (today + timedelta(days=2)).isoformat() if iid == "ING009" else (today + timedelta(days=10)).isoformat()
        qty = 200.0 if iid == "ING009" else 500.0
        ledger.add_opening_or_delivery(
            event_type="opening_count",
            event_date=today.isoformat(),
            outlet_id="OUT01",
            ingredient_id=iid,
            qty=qty,
            expiry_date=exp,
            actor="test",
            note="surplus cream test",
        )
    fc = read_csv_safe(EXTENDED_SYNTH_DIR / "live_forecast_today.csv").copy()
    dates = sorted(fc["date"].astype(str).unique())
    date_map = {d: (today + timedelta(days=i)).isoformat() for i, d in enumerate(dates)}
    fc["date"] = fc["date"].astype(str).map(date_map)
    return ledger, approvals_db, fc, recipes


def test_shortage_check_counts_approved_offer_extra_demand_exactly_once(tmp_path) -> None:
    today = date(2026, 12, 22)
    ledger, approvals_db, fc, recipes = _seed_ledger_with_surplus_cream(tmp_path, today)

    # 1. Proposed (unapproved) offer -> ZERO extra ingredient demand added
    res_proposed = compute_shortage_risk_and_actions(
        outlet_id="OUT01",
        ledger=ledger,
        today=today,
        forecast_df=fc,
        approvals_db_path=approvals_db,
    )
    assert res_proposed["approved_offer_demand_included"] == 0
    cream_offers = [o for o in res_proposed["expiry_offers"]["offers"] if o["action_type"] == "offer"]
    assert len(cream_offers) >= 1
    off = cream_offers[0]
    base_by_ing = {it["ingredient_id"]: it for it in res_proposed["items"]}
    assert all(it["approved_offer_extra_need_horizon"] == 0.0 for it in res_proposed["items"])

    # 2. Approve offer -> extra demand added ONCE for expiring ingredient & partner ingredients
    record_offer_decision(
        offer_id=off["offer_id"],
        outlet_id="OUT01",
        ingredient_id=off["ingredient_id"],
        decision="approved",
        actor="Manager",
        reason="Count extra demand once",
        sqlite_path=approvals_db,
    )
    res_run1 = compute_shortage_risk_and_actions(
        outlet_id="OUT01",
        ledger=ledger,
        today=today,
        forecast_df=fc,
        approvals_db_path=approvals_db,
    )
    res_run2 = compute_shortage_risk_and_actions(
        outlet_id="OUT01",
        ledger=ledger,
        today=today,
        forecast_df=fc,
        approvals_db_path=approvals_db,
    )

    assert res_run1["approved_offer_demand_included"] == 1
    assert res_run1["approved_offer_dish_ids"] == [off["dish_id"]]

    run1_by_ing = {it["ingredient_id"]: it for it in res_run1["items"]}
    run2_by_ing = {it["ingredient_id"]: it for it in res_run2["items"]}

    dish_reqs = recipes.loc[recipes["menu_item_id"] == off["dish_id"]]
    horizon_days = len(fc["date"].unique())
    for req in dish_reqs.itertuples(index=False):
        iid = str(req.ingredient_id)
        extra_total = float(run1_by_ing[iid]["approved_offer_extra_need_horizon"])
        assert extra_total > 0.0
        # Calling twice MUST give identical demand (no accumulation / double count!)
        assert run1_by_ing[iid]["avg_daily_p50_need"] == run2_by_ing[iid]["avg_daily_p50_need"]
        assert run1_by_ing[iid]["approved_offer_extra_need_horizon"] == run2_by_ing[iid]["approved_offer_extra_need_horizon"]
        # Delta vs base equals extra_total / horizon_days within rounding tolerance
        expected_daily_delta = extra_total / horizon_days
        actual_daily_delta = run1_by_ing[iid]["avg_daily_p50_need"] - base_by_ing[iid]["avg_daily_p50_need"]
        assert abs(actual_daily_delta - expected_daily_delta) < 0.01


def test_shortage_check_adds_zero_extra_demand_for_rejected_offer(tmp_path) -> None:
    today = date(2026, 12, 22)
    ledger, approvals_db, fc, _ = _seed_ledger_with_surplus_cream(tmp_path, today)

    res0 = compute_shortage_risk_and_actions(
        outlet_id="OUT01",
        ledger=ledger,
        today=today,
        forecast_df=fc,
        approvals_db_path=approvals_db,
    )
    off = [o for o in res0["expiry_offers"]["offers"] if o["action_type"] == "offer"][0]

    record_offer_decision(
        offer_id=off["offer_id"],
        outlet_id="OUT01",
        ingredient_id=off["ingredient_id"],
        decision="rejected",
        actor="Manager",
        reason="Not running promo",
        sqlite_path=approvals_db,
    )
    res_rej = compute_shortage_risk_and_actions(
        outlet_id="OUT01",
        ledger=ledger,
        today=today,
        forecast_df=fc,
        approvals_db_path=approvals_db,
    )
    assert res_rej["approved_offer_demand_included"] == 0
    assert all(it["approved_offer_extra_need_horizon"] == 0.0 for it in res_rej["items"])
