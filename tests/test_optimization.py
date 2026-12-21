"""Unit, constraint, hand-computed, tight-capacity, and anti-leakage tests for Stage 4."""

from __future__ import annotations

import pandas as pd
import pytest

from src import config
from src.io_utils import read_csv_safe
from src.optimization import opt_config as oc
from src.optimization.engine import evaluate_supplier_candidates, generate_recommendations


def _mini_world(
    *,
    cold_chain_allowed: int = 1,
    receiver_cap: float = 500.0,
    donor_qty: float = 80.0,
    donor_exp: str = "2025-12-30",
    supplier_lead_mean: float = 1.0,
    days_to_stockout_date: str = "2025-12-25",
    include_promo_batch: bool = False,
):
    origin = "2025-12-21"
    dates = pd.date_range("2025-12-22", periods=7, freq="D")
    ingredients = pd.DataFrame({
        "ingredient_id": ["ING017"],
        "ingredient_name": ["Paneer"],
        "unit": ["kg"],
        "storage_category": ["chilled"],
        "shelf_life_days": [6],
        "perishability_class": ["high"],
        "default_unit_cost": [380.0],
    })
    recipes = pd.DataFrame({
        "menu_item_id": ["M06"],
        "menu_item_name": ["Paneer Butter Masala"],
        "ingredient_id": ["ING017"],
        "ingredient_name": ["Paneer"],
        "qty_per_serving": [0.15],
        "unit": ["kg"],
    })
    raw_prices = pd.DataFrame({
        "date": [pd.Timestamp("2025-12-01")],
        "menu_item_id": ["M06"],
        "regular_price": [300.0],
    })
    storage_cap = pd.DataFrame({
        "outlet_id": ["OUT01", "OUT02"],
        "storage_category": ["chilled", "chilled"],
        "max_capacity_qty": [receiver_cap, 500.0],
    })
    transfer_costs = pd.DataFrame({
        "from_outlet_id": ["OUT02", "OUT01"],
        "to_outlet_id": ["OUT01", "OUT02"],
        "distance_km": [3.0, 3.0],
        "cost_per_unit": [4.0, 4.0],
        "fixed_cost": [100.0, 100.0],
        "lead_time_days": [0, 0],
        "cold_chain_allowed": [cold_chain_allowed, cold_chain_allowed],
    })
    supplier_items = pd.DataFrame({
        "supplier_id": ["SUP02"],
        "outlet_id": ["OUT01"],
        "ingredient_id": ["ING017"],
        "unit_price": [380.0],
        "unit": ["kg"],
        "min_order_qty": [6.0],
        "pack_size": [2.0],
        "lead_time_days_mean": [supplier_lead_mean],
        "lead_time_days_sd": [0.2],
        "reliability": [0.95],
        "delivery_days_of_week": ["Mon,Tue,Wed,Thu,Fri,Sat,Sun"],
        "max_supply_capacity": [100.0],
    })
    batches_rows = [
        {
            "snapshot_origin": origin, "outlet_id": "OUT01", "ingredient_id": "ING017", "batch_id": "R1",
            "available_qty": 10.0, "reserved_qty": 0.0, "available_to_use_qty": 10.0,
            "unit": "kg", "procurement_date": "2025-12-20", "expiry_date": "2025-12-26",
            "shelf_life_days": 6, "storage_category": "chilled", "reorder_point": 15.0,
            "safety_stock": 5.0, "max_storage_capacity": 100.0, "unit_cost": 380.0, "wastage_qty": 0.0,
        },
        {
            "snapshot_origin": origin, "outlet_id": "OUT02", "ingredient_id": "ING017", "batch_id": "D1",
            "available_qty": donor_qty, "reserved_qty": 0.0, "available_to_use_qty": donor_qty,
            "unit": "kg", "procurement_date": "2025-12-21", "expiry_date": donor_exp,
            "shelf_life_days": 6, "storage_category": "chilled", "reorder_point": 15.0,
            "safety_stock": 5.0, "max_storage_capacity": 100.0, "unit_cost": 380.0, "wastage_qty": 0.0,
        },
    ]
    if include_promo_batch:
        batches_rows.append({
            "snapshot_origin": origin, "outlet_id": "OUT02", "ingredient_id": "ING017", "batch_id": "D_EXP",
            "available_qty": 30.0, "reserved_qty": 0.0, "available_to_use_qty": 30.0,
            "unit": "kg", "procurement_date": "2025-12-17", "expiry_date": "2025-12-22",
            "shelf_life_days": 6, "storage_category": "chilled", "reorder_point": 15.0,
            "safety_stock": 5.0, "max_storage_capacity": 100.0, "unit_cost": 380.0, "wastage_qty": 0.0,
        })
    batches = pd.DataFrame(batches_rows)
    deliveries = pd.DataFrame(columns=[
        "delivery_id", "po_id", "snapshot_origin", "supplier_id", "outlet_id",
        "ingredient_id", "scheduled_date", "expected_qty", "unit", "delivery_status", "delay_days",
    ])
    # Receiver OUT01 needs lots of M06 (p50=30 serv/d -> 4.5 kg/d = 31.5 kg/7d)
    # Donor OUT02 needs little M06 (p50=10 serv/d -> 1.5 kg/d = 10.5 kg/7d, p90=14 serv/d -> 14.7 kg/7d)
    fc_rows = []
    for d in dates:
        fc_rows.append({"origin": origin, "date": d, "outlet_id": "OUT01", "menu_item_id": "M06", "is_active": True, "point": 30.0, "p10": 20.0, "p50": 30.0, "p90": 40.0})
        fc_rows.append({"origin": origin, "date": d, "outlet_id": "OUT02", "menu_item_id": "M06", "is_active": True, "point": 10.0, "p10": 6.0, "p50": 10.0, "p90": 14.0})
    forecasts = pd.DataFrame(fc_rows)
    risk = pd.DataFrame([
        {
            "origin": origin, "outlet_id": "OUT01", "ingredient_id": "ING017", "ingredient_name": "Paneer",
            "unit": "kg", "stockout_prob_horizon": 0.90, "expected_shortage_qty": 20.0,
            "earliest_likely_stockout_date": days_to_stockout_date,
        },
        {
            "origin": origin, "outlet_id": "OUT02", "ingredient_id": "ING017", "ingredient_name": "Paneer",
            "unit": "kg", "stockout_prob_horizon": 0.0, "expected_shortage_qty": 0.0,
            "earliest_likely_stockout_date": "",
        },
    ])
    return {
        "variant": "warmup_v2",
        "batches_df": batches,
        "deliveries_df": deliveries,
        "storage_cap_df": storage_cap,
        "risk_df": risk,
        "transfer_costs_df": transfer_costs,
        "supplier_items_df": supplier_items,
        "ingredients_df": ingredients,
        "recipes_df": recipes,
        "forecasts_df": forecasts,
        "raw_prices_df": raw_prices,
        "origins": (origin,),
        "write_outputs": False,
    }


def test_hand_computed_transfer_and_donor_protection() -> None:
    """Verify exact transfer quantity respects donor p90+ss protection and 60% surplus share."""
    # Donor usable=80, p90_7d=14.7, ss=5.0 -> keep=19.7 -> surplus=60.3 -> 60% share=36.18
    # Receiver need=20.0 -> transfer=20.0 kg exactly!
    recs, _, feas, _ = generate_recommendations(**_mini_world(donor_qty=80.0))
    trs = [r for r in recs if r.type == "transfer"]
    assert len(trs) == 1
    assert trs[0].quantity == pytest.approx(20.0, abs=1e-6)
    assert trs[0].counterparty_id == "OUT02"
    assert trs[0].cost_inr == pytest.approx(100.0 + 20.0 * 4.0, abs=1e-6)
    assert 80.0 - trs[0].quantity >= 19.7
    assert trs[0].status == "proposed"
    assert feas.loc[feas["outlet_id"] == "OUT01", "outcome"].iloc[0] == "resolved_by_transfer"


def test_cold_chain_and_expiry_buffer_block_transfers() -> None:
    """Chilled transfer blocked if cold_chain_allowed=0 or batch expires within buffer."""
    # Cold-chain disallowed -> 0 transfers, falls back to PO!
    recs_cc, _, _, _ = generate_recommendations(**_mini_world(cold_chain_allowed=0))
    assert not any(r.type == "transfer" for r in recs_cc)
    assert any(r.type == "purchase_order" for r in recs_cc)

    # Batch expires on 2025-12-23 (<= 2d buffer from arrival 2025-12-22) -> blocked!
    recs_exp, _, _, _ = generate_recommendations(**_mini_world(donor_exp="2025-12-23"))
    assert not any(r.type == "transfer" for r in recs_exp)


def test_tight_capacity_fixture_and_pack_moq_rules() -> None:
    """Receiver with tight zone capacity never exceeds cap; POs stay pack-multiples >= MOQ."""
    # Current stock=10, receiver_cap=22 -> room=12 kg! (20 kg transfer capped at 12 kg!)
    recs, _, _, _ = generate_recommendations(**_mini_world(receiver_cap=22.0))
    tr_sum = sum(r.quantity for r in recs if r.type == "transfer" and r.outlet_id == "OUT01")
    po_sum = sum(r.quantity for r in recs if r.type == "purchase_order" and r.outlet_id == "OUT01")
    assert tr_sum + po_sum <= 12.0 + 1e-6
    for r in recs:
        if r.type == "purchase_order":
            assert r.quantity >= 6.0
            assert (r.quantity / 2.0) == pytest.approx(round(r.quantity / 2.0), abs=1e-9)

    # Hand-computed PO supplier candidate test with room=5 (< MOQ=6) -> disqualified!
    si = pd.DataFrame({
        "supplier_id": ["SUP02"], "outlet_id": ["OUT01"], "ingredient_id": ["ING017"],
        "unit_price": [380.0], "unit": ["kg"], "min_order_qty": [6.0], "pack_size": [2.0],
        "lead_time_days_mean": [1.0], "lead_time_days_sd": [0.2], "reliability": [0.95],
        "delivery_days_of_week": ["Mon,Tue,Wed,Thu,Fri,Sat,Sun"], "max_supply_capacity": [100.0],
    })
    cands = evaluate_supplier_candidates(
        origin="2025-12-21", outlet_id="OUT01", ingredient_id="ING017",
        needed_qty=10.0, receiver_room_qty=5.0, days_until_stockout=4,
        unit_cost_ref=380.0, supplier_items_oi=si,
    )
    assert not cands[0].feasible
    assert "receiver_room" in cands[0].disqualification_reason


def test_unpreventable_shortage_flagged_as_escalation() -> None:
    """When supplier lead time >= stock-out date, emit escalation rather than fake PO."""
    recs, _, feas, _ = generate_recommendations(
        **_mini_world(cold_chain_allowed=0, supplier_lead_mean=5.0, days_to_stockout_date="2025-12-24")
    )
    escs = [r for r in recs if r.type == "escalation"]
    assert len(escs) == 1
    assert "not_preventable_by_ordering" in escs[0].constraints_applied
    assert not any(r.type == "purchase_order" for r in recs)
    assert feas.loc[feas["outlet_id"] == "OUT01", "outcome"].iloc[0] == "not_preventable"


def test_hand_computed_promotion_example() -> None:
    """Near-expiry surplus batch triggers a SIMULATED-uplift promotion recommendation."""
    recs, _, _, _ = generate_recommendations(**_mini_world(include_promo_batch=True))
    promos = [r for r in recs if r.type == "promotion"]
    assert len(promos) == 1
    p = promos[0]
    assert p.counterparty_id == "M06"
    assert "SIMULATED" in p.numeric_justification
    assert p.status == "proposed"


def test_saved_recs_pack_moq_and_anti_leakage() -> None:
    """Real warmup_v2 recs obey pack/MOQ rules, reproducibility, and zero future leakage."""
    rec_df = read_csv_safe(config.PROCESSED_DATA_DIR / "recommendations_v2.csv")
    assert not rec_df.empty
    assert (rec_df["status"] == "proposed").all()

    si = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    pos = rec_df.loc[rec_df["type"] == "purchase_order"].merge(
        si[["supplier_id", "outlet_id", "ingredient_id", "pack_size", "min_order_qty"]],
        left_on=["counterparty_id", "outlet_id", "ingredient_id"],
        right_on=["supplier_id", "outlet_id", "ingredient_id"],
        how="left",
        validate="many_to_one",
    )
    assert (pos["quantity"] + 1e-6 >= pos["min_order_qty"]).all()
    ratio = pos["quantity"] / pos["pack_size"]
    assert ((ratio - ratio.round()).abs() <= 1e-6).all()

    # Reproducibility + anti-leakage perturbation on forecasts_df.demand_quantity
    bt = read_csv_safe(config.RECURSIVE_BACKTEST_CSV, parse_dates=["origin", "date"])
    r1, _, _, _ = generate_recommendations(variant="warmup_v2", forecasts_df=bt, origins=("2025-11-30",), write_outputs=False)
    bt_pert = bt.copy()
    bt_pert["demand_quantity"] = bt_pert["demand_quantity"] * 999 + 5000
    r2, _, _, _ = generate_recommendations(variant="warmup_v2", forecasts_df=bt_pert, origins=("2025-11-30",), write_outputs=False)
    assert [x.model_dump() for x in r1] == [x.model_dump() for x in r2]
