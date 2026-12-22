"""Stage 8 Steps 3-4 tests: 3-day demo depletion, reconciliation, dry-run/SMTP emails, Manager Q&A."""

from __future__ import annotations

import smtplib
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from tests.auth_helpers import make_authenticated_client
from src.forecasting.explain_today import answer_manager_qa, explain_today_forecast
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.ledger.stock_ledger import StockLedger
from src.ledger.supplier_emails import EmailApprovalRequiredError, EmailConflictError, SupplierEmailWorkflow


def test_demo_seed_three_days_prior_depletion_and_reconciliation(tmp_path: Path) -> None:
    ledger = StockLedger(sqlite_path=tmp_path / "ledger.sqlite")
    today_d = date(2026, 12, 21)
    res = seed_demo_opening_count(ledger, outlet_id="OUT01", today=today_d, opening_days_ago=3)

    assert res["opening_date"] == "2026-12-18"
    assert res["sales_depletion"]["applied_pairs"] == 3
    depletions = ledger.get_applied_sales_depletions("OUT01")
    assert sorted(d["sale_date"] for d in depletions) == ["2026-12-18", "2026-12-19", "2026-12-20"]

    rec = res["worked_example_reconciliation"]
    assert rec["ingredient_id"] == "ING017"
    assert rec["opening_qty"] == pytest.approx(105.0, abs=1e-3)
    assert rec["sales_depletion_qty"] > 50.0
    assert rec["waste_qty"] == pytest.approx(2.0, abs=1e-3)
    assert abs(rec["identity_check_diff"]) < 1e-3
    assert "Sales × recipe" in rec["formula_text"]
    assert "Waste 2.00 kg" in rec["formula_text"]


def test_email_workflow_dry_run_guards_edit_reject_and_receive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure SMTP is UNSET -> strict dry-run preview mode
    for k in ("KITCHENIQ_SMTP_HOST", "KITCHENIQ_SMTP_USER", "KITCHENIQ_SMTP_PASS", "KITCHENIQ_TEST_EMAIL_TO"):
        monkeypatch.delenv(k, raising=False)

    db_path = tmp_path / "ledger.sqlite"
    ledger = StockLedger(sqlite_path=db_path)
    seed_demo_opening_count(ledger, outlet_id="OUT01", today=date(2026, 12, 21))
    wf = SupplierEmailWorkflow(sqlite_path=db_path)

    stock_before = {b["ingredient_id"]: b["estimated_stock_qty"] for b in ledger.get_estimated_balances("OUT01", as_of_date="2026-12-21")}["ING006"]

    draft = wf.create_draft_from_action(
        outlet_id="OUT01",
        ingredient_id="ING006",
        ingredient_name="Chicken",
        supplier_id="SUP04",
        supplier_name="Orange City Cold Chain Foods (Synthetic)",
        quantity=135.0,
        unit="kg",
        unit_price=252.87,
        expected_arrival_date="2026-12-23",
    )
    did = draft["draft_id"]
    assert draft["status"] == "draft"
    assert ledger.get_open_on_order_map("OUT01")[("OUT01", "ING006")] == pytest.approx(135.0, abs=1e-3)

    # Duplicate open draft for same outlet + ingredient is blocked
    with pytest.raises(EmailConflictError):
        wf.create_draft_from_action(
            outlet_id="OUT01",
            ingredient_id="ING006",
            ingredient_name="Chicken",
            supplier_id="SUP04",
            supplier_name="Orange City Cold Chain Foods (Synthetic)",
            quantity=50.0,
            unit="kg",
            unit_price=252.87,
            expected_arrival_date="2026-12-24",
        )

    # Cannot send unapproved draft
    with pytest.raises(EmailApprovalRequiredError):
        wf.send_draft(draft_id=did, actor="Cafe Manager")

    # Non-human cannot approve
    with pytest.raises(EmailApprovalRequiredError):
        wf.decide_draft(draft_id=did, decision="approved", actor="llm", reason="auto", actor_type="llm")

    # Edit wording while draft
    edited = wf.edit_draft(draft_id=did, subject="Edited PO Subject", body="Edited PO Body", actor="Cafe Manager")
    assert edited["subject"] == "Edited PO Subject"

    # Approve by human; double decision blocked
    approved = wf.decide_draft(draft_id=did, decision="approved", actor="Cafe Manager", reason="Stock low")
    assert approved["status"] == "approved"
    with pytest.raises(EmailConflictError):
        wf.decide_draft(draft_id=did, decision="approved", actor="Cafe Manager", reason="again")
    with pytest.raises(EmailConflictError):
        wf.edit_draft(draft_id=did, subject="Late edit", body="Nope", actor="Cafe Manager")

    # Send without SMTP -> STRICT DRY-RUN PREVIEW (no network, email_sent=False)
    prev = wf.send_draft(draft_id=did, actor="Cafe Manager")
    assert prev["dry_run"] is True
    assert prev["email_sent"] is False
    assert prev["smtp_configured"] is False
    assert "Supplier replies are not read automatically" in prev["notice"]

    # Physical stock STILL unchanged before delivery!
    stock_mid = {b["ingredient_id"]: b["estimated_stock_qty"] for b in ledger.get_estimated_balances("OUT01", as_of_date="2026-12-21")}["ING006"]
    assert stock_mid == pytest.approx(stock_before, abs=1e-3)

    # Mark delivery received -> physical stock increases and on_order drops to 0!
    wf.mark_po_received(draft_id=did, delivery_date="2026-12-21", expiry_date="2026-12-28", actor="Cafe Manager")
    bal_after = {b["ingredient_id"]: b["estimated_stock_qty"] for b in ledger.get_estimated_balances("OUT01", as_of_date="2026-12-21")}["ING006"]
    assert bal_after == pytest.approx(stock_before + 135.0, abs=1e-3)
    assert ledger.get_open_on_order_map("OUT01").get(("OUT01", "ING006"), 0.0) == 0.0


def test_email_test_smtp_sends_once_to_own_address_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KITCHENIQ_SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("KITCHENIQ_SMTP_PORT", "587")
    monkeypatch.setenv("KITCHENIQ_SMTP_USER", "me@example.test")
    monkeypatch.setenv("KITCHENIQ_SMTP_PASS", "dummy-pass")
    monkeypatch.setenv("KITCHENIQ_TEST_EMAIL_TO", "owner-test@example.test")

    wf = SupplierEmailWorkflow(sqlite_path=tmp_path / "smtp.sqlite")
    draft = wf.create_draft_from_action(
        outlet_id="OUT01",
        ingredient_id="ING004",
        ingredient_name="Cabbage",
        supplier_id="SUP01",
        supplier_name="Sahyadri Produce Traders (Synthetic)",
        quantity=25.0,
        unit="kg",
        unit_price=43.77,
        expected_arrival_date="2026-12-23",
    )
    did = draft["draft_id"]
    wf.decide_draft(draft_id=did, decision="approved", actor="Cafe Manager", reason="approved test")

    mock_server = MagicMock()
    mock_smtp_cls = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = mock_server

    with patch.object(smtplib, "SMTP", mock_smtp_cls):
        sent = wf.send_draft(draft_id=did, actor="Cafe Manager")

    assert sent["email_sent"] is True
    assert sent["dry_run"] is False
    assert sent["to"] == "owner-test@example.test"
    msg_sent = mock_server.send_message.call_args[0][0]
    assert msg_sent["To"] == "owner-test@example.test"

    # Second send MUST be blocked (409)!
    with pytest.raises(EmailConflictError):
        wf.send_draft(draft_id=did, actor="Cafe Manager")


def test_email_api_and_reject_releases_on_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("KITCHENIQ_SMTP_HOST", "KITCHENIQ_SMTP_USER", "KITCHENIQ_SMTP_PASS", "KITCHENIQ_TEST_EMAIL_TO"):
        monkeypatch.delenv(k, raising=False)
    client = make_authenticated_client(tmp_path, sqlite_path=tmp_path / "a.sqlite", ledger_db_path=tmp_path / "l.sqlite")
    client.post("/api/ledger/seed-demo?outlet_id=OUT01")

    r_create = client.post("/api/emails/draft", json={
        "outlet_id": "OUT01",
        "ingredient_id": "ING012",
        "ingredient_name": "Milk",
        "supplier_id": "SUP04",
        "supplier_name": "Orange City Cold Chain Foods (Synthetic)",
        "quantity": 40.0,
        "unit": "L",
        "unit_price": 63.51,
        "expected_arrival_date": "2026-12-23",
    })
    assert r_create.status_code == 200
    did = r_create.json()["draft_id"]

    # Duplicate returns 409
    assert client.post("/api/emails/draft", json={
        "outlet_id": "OUT01",
        "ingredient_id": "ING012",
        "ingredient_name": "Milk",
        "supplier_id": "SUP04",
        "supplier_name": "Orange City Cold Chain Foods (Synthetic)",
        "quantity": 40.0,
        "unit": "L",
        "unit_price": 63.51,
        "expected_arrival_date": "2026-12-23",
    }).status_code == 409

    # Unapproved send returns 403
    assert client.post(f"/api/emails/{did}/send", json={"actor": "Cafe Manager"}).status_code == 403

    # Reject releases on_order
    assert client.post(f"/api/emails/{did}/reject", json={"actor": "Cafe Manager", "reason": "skip"}).status_code == 200
    bal = {b["ingredient_id"]: b for b in client.get("/api/ledger?outlet_id=OUT01").json()["balances"]}["ING012"]
    assert bal["on_order_qty"] == 0.0


def test_manager_qa_treeshap_phrasing_and_customer_refusal(tmp_path: Path) -> None:
    exp = explain_today_forecast(outlet_id="OUT01", mode="synthetic", top_k=6)
    assert exp["max_additivity_error"] < 1e-6
    assert exp["expected_plates"]["p10"] <= exp["expected_plates"]["p50"] <= exp["expected_plates"]["p90"]
    assert "because the model weighs these inputs" in exp["headline"]
    assert "NOT proven real-world causes" in exp["causal_disclaimer"]
    assert exp["metric"] == "expected_plates_only"
    assert len(exp["top_model_contributions"]) == 6

    qa_cust = answer_manager_qa("How many customers will visit today?", outlet_id="OUT01", mode="synthetic")
    assert qa_cust["asked_customers"] is True
    assert "does NOT have customer/footfall count data" in qa_cust["answer"]
    assert "because the model weighs these inputs" in qa_cust["answer"]

    qa_dish = answer_manager_qa("Why is Butter Chicken higher or lower today?", outlet_id="OUT01", mode="synthetic")
    assert qa_dish["explanation"]["menu_item_id"] is not None
    assert "Butter Chicken" in qa_dish["answer"]

    # API test
    client = make_authenticated_client(tmp_path, sqlite_path=tmp_path / "a.sqlite", ledger_db_path=tmp_path / "l.sqlite")
    r = client.post("/api/cafe/qa", json={"question": "Why is today higher or lower than usual?", "outlet_id": "OUT01"})
    assert r.status_code == 200
    assert "because the model weighs these inputs" in r.json()["answer"]
