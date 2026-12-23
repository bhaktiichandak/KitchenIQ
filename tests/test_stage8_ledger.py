"""Stage 8 Steps 1-2 tests: FEFO ledger, idempotent sales depletion, PO pipeline, baseline_sS."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src import config
from src.api.main import create_app
from tests.auth_helpers import make_authenticated_client
from src.io_utils import read_csv_safe
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.ledger.shortage_risk import compute_shortage_risk_and_actions
from src.ledger.stock_ledger import StockLedger


def test_ledger_fefo_conservation_idempotent_sales_and_physical_correction(tmp_path: Path) -> None:
    """Sales deduct FEFO once per (date, outlet); re-running skips; physical count logs exact variance."""
    ledger = StockLedger(sqlite_path=tmp_path / "ledger.sqlite")
    today_d = date(2026, 12, 21)
    rec = read_csv_safe(config.RECIPES_CSV)
    q_pan = float(rec.loc[(rec["menu_item_id"] == "M01") & (rec["ingredient_id"] == "ING017"), "qty_per_serving"].iloc[0])

    # Add 1 expired batch + 2 unexpired batches (+1d, +5d)
    ledger.add_opening_or_delivery(event_type="opening_count", event_date="2026-12-15", outlet_id="OUT01", ingredient_id="ING017", qty=10.0, expiry_date="2026-12-20")
    ledger.add_opening_or_delivery(event_type="opening_count", event_date="2026-12-21", outlet_id="OUT01", ingredient_id="ING017", qty=2.0, expiry_date="2026-12-22")
    ledger.add_opening_or_delivery(event_type="delivery", event_date="2026-12-21", outlet_id="OUT01", ingredient_id="ING017", qty=5.0, expiry_date="2026-12-26")

    # Sales: 20 plates of M01 on 2026-12-21
    sales_df = pd.DataFrame([{"date": "2026-12-21", "outlet_id": "OUT01", "menu_item_id": "M01", "demand_quantity": 20.0}])
    d1 = ledger.apply_sales_depletion(sales_df)
    assert d1["applied_pairs"] == 1
    assert d1["skipped_already_applied"] == 0

    # Re-upload / re-apply SAME date -> MUST deduct ZERO!
    d2 = ledger.apply_sales_depletion(sales_df)
    assert d2["applied_pairs"] == 0
    assert d2["skipped_already_applied"] == 1
    assert d2["total_depleted_qty"] == 0.0

    # Check FEFO: earliest batch (+1d, 2.0 kg) depleted first!
    batches = ledger.get_batches_df("OUT01")
    pan_b = batches.loc[(batches["ingredient_id"] == "ING017") & (batches["expiry_date"] >= "2026-12-21")]
    est_expected = round(7.0 - 20.0 * q_pan, 3)
    assert float(pan_b["available_qty"].sum()) == pytest.approx(est_expected, abs=1e-3)

    # Physical count correction logs exact variance
    pc = ledger.record_physical_count_correction(event_date="2026-12-21", outlet_id="OUT01", ingredient_id="ING017", counted_qty=3.0, note="scale check")
    assert pc["variance_qty"] == pytest.approx(3.0 - est_expected, abs=1e-3)
    bal = {b["ingredient_id"]: b for b in ledger.get_estimated_balances("OUT01", as_of_date="2026-12-21")}["ING017"]
    assert bal["estimated_stock_qty"] == pytest.approx(3.0, abs=1e-3)
    assert bal["expired_qty_excluded"] == pytest.approx(10.0, abs=1e-3)


def test_po_pipeline_subtracts_on_order_and_adds_stock_only_on_delivery(tmp_path: Path) -> None:
    """Draft/sent PO reduces baseline_sS suggested qty without adding physical stock until delivery."""
    ledger = StockLedger(sqlite_path=tmp_path / "ledger_po.sqlite")
    today_d = date(2026, 12, 21)
    seed_demo_opening_count(ledger, outlet_id="OUT01", today=today_d)

    act_before = compute_shortage_risk_and_actions(outlet_id="OUT01", ledger=ledger, mode="synthetic", today=today_d, approvals_db_path=tmp_path / "app.sqlite")
    assert act_before["ledger_initialized"] is True
    assert len(act_before["actions_to_order"]) >= 3
    # Shared ledger feeds Expiry Offers (Cream near-expiry surplus + Milk expired excluded!)
    assert act_before["expiry_offers"]["stock_source"] == "shared_fefo_stock_ledger"
    assert act_before["expiry_offers"]["expired_excluded_count"] == 1

    target = act_before["actions_to_order"][0]
    iid = target["ingredient_id"]
    orig_stock = target["estimated_stock_qty"]
    orig_sug = target["suggested_order_qty"]

    # Place a SENT PO in pipeline covering the exact suggested qty -> physical stock unchanged, suggested drops to 0!
    ledger.add_po_to_pipeline(
        po_id="PO_TEST_PIPE_1",
        outlet_id="OUT01",
        ingredient_id=iid,
        supplier_id=target["supplier_id"],
        quantity=orig_sug,
        unit=target["unit"],
        unit_price=target["unit_price_inr"],
        expected_arrival_date=target["expected_arrival_date"],
        status="sent",
    )
    act_after_po = compute_shortage_risk_and_actions(outlet_id="OUT01", ledger=ledger, mode="synthetic", today=today_d, approvals_db_path=tmp_path / "app.sqlite")
    item_after = next(x for x in act_after_po["items"] if x["ingredient_id"] == iid)
    assert item_after["estimated_stock_qty"] == pytest.approx(orig_stock, abs=1e-3)
    assert item_after["on_order_qty"] == pytest.approx(orig_sug, abs=1e-3)
    assert item_after["suggested_order_qty"] == 0.0

    # Record delivery -> PO moves to received, physical stock increases!
    ledger.add_opening_or_delivery(
        event_type="delivery",
        event_date=today_d.isoformat(),
        outlet_id="OUT01",
        ingredient_id=iid,
        qty=orig_sug,
        expiry_date=(today_d + timedelta(days=10)).isoformat(),
        po_id="PO_TEST_PIPE_1",
    )
    bal_after = {b["ingredient_id"]: b for b in ledger.get_estimated_balances("OUT01", as_of_date=today_d.isoformat())}[iid]
    assert bal_after["estimated_stock_qty"] == pytest.approx(orig_stock + orig_sug, abs=1e-3)
    assert bal_after["on_order_qty"] == 0.0


def test_ledger_api_and_demo_seed_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze 'today' to 2026-12-21 (matching committed synthetic CSV max 2026-12-20) so this test passes on any day."""
    import src.ledger.seed_demo_ledger as seed_mod
    import src.ledger.shortage_risk as risk_mod
    import src.ledger.stock_ledger as ledger_mod

    class _FrozenDate(date):
        @classmethod
        def today(cls) -> date:
            return cls(2026, 12, 21)

    monkeypatch.setattr(seed_mod, "date", _FrozenDate)
    monkeypatch.setattr(risk_mod, "date", _FrozenDate)
    monkeypatch.setattr(ledger_mod, "date", _FrozenDate)

    client = make_authenticated_client(tmp_path, sqlite_path=tmp_path / "a.sqlite", ledger_db_path=tmp_path / "l.sqlite")
    assert client.get("/api/ledger?outlet_id=OUT01").json()["has_stock_data"] is False
    r_seed = client.post("/api/ledger/seed-demo?outlet_id=OUT01")
    assert r_seed.status_code == 200
    assert r_seed.json()["is_demo"] is True

    r_act = client.get("/api/cafe/actions?outlet_id=OUT01&mode=synthetic")
    assert r_act.status_code == 200
    body = r_act.json()
    assert body["ledger_initialized"] is True
    assert len(body["actions_to_order"]) >= 3
    assert body["expiry_offers"]["expired_excluded_count"] == 1
