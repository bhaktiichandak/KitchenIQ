"""Phase 6 tests: .env loader, 4-step Agentic AI PO email writer, grounding guard, SMTP test-mode send & RBAC."""

from __future__ import annotations

import smtplib
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from src.agent.po_email_agent import run_po_email_agent
from src.api.main import create_app
from src.env_loader import load_local_env
from src.ledger.stock_ledger import StockLedger
from src.ledger.supplier_emails import SupplierEmailWorkflow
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


def test_env_loader_reads_dotenv_without_overriding(tmp_path: Path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        'TEST_KIQ_A="hello_world"\n'
        "TEST_KIQ_B=from_file\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("TEST_KIQ_A", raising=False)
    monkeypatch.setenv("TEST_KIQ_B", "already_set")

    loaded = load_local_env(env_file, force=True)
    assert "TEST_KIQ_A" in loaded
    assert "TEST_KIQ_B" not in loaded
    import os
    assert os.environ["TEST_KIQ_A"] == "hello_world"
    assert os.environ["TEST_KIQ_B"] == "already_set"


def test_agent_grounding_guard_catches_hallucinated_price_and_accepts_exact(tmp_path: Path, frozen_today: date) -> None:
    ledger = StockLedger(tmp_path / "ledger.sqlite")
    eta = (frozen_today + timedelta(days=3)).isoformat()

    # 1. Hallucinated LLM price -> guard MUST reject & fall back to grounded draft
    res_bad = run_po_email_agent(
        po_id="PO8_TEST_001",
        outlet_id="OUT01",
        ingredient_id="ING017",
        ingredient_name="Paneer",
        supplier_id="SUP02",
        supplier_name="Deccan Dairy",
        quantity=20.0,
        unit="kg",
        unit_price=350.0,
        total_cost=7000.0,
        expected_arrival_date=eta,
        ledger=ledger,
        llm_caller=lambda _p: f"PO PO8_TEST_001: 20.00 kg Paneer at INR 350.00, Total INR 9,999.00, ETA {eta}",
    )
    assert res_bad["grounding_passed"] is False
    assert res_bad["writer_mode"] == "guard_fallback_offline"
    assert "INR 7,000.00" in res_bad["body"]
    assert "INR 9,999.00" not in res_bad["body"]
    assert len(res_bad["agent_trace"]) == 4

    # 2. Grounded LLM draft with exact PO figures -> guard PASSES
    good_text = (
        f"Hello Deccan Dairy,\nPO Reference: PO8_TEST_001\n"
        f"Item: Paneer (20.00 kg), Unit Price: INR 350.00, Estimated Total: INR 7,000.00.\n"
        f"Requested ETA: {eta}. Please confirm delivery slot. (Replies are not read automatically.)"
    )
    res_good = run_po_email_agent(
        po_id="PO8_TEST_001",
        outlet_id="OUT01",
        ingredient_id="ING017",
        ingredient_name="Paneer",
        supplier_id="SUP02",
        supplier_name="Deccan Dairy",
        quantity=20.0,
        unit="kg",
        unit_price=350.0,
        total_cost=7000.0,
        expected_arrival_date=eta,
        ledger=ledger,
        llm_caller=lambda _p: good_text,
    )
    assert res_good["grounding_passed"] is True
    assert res_good["body"] == good_text


def test_agent_draft_api_rbac_smtp_send_and_failure_keeps_approved(tmp_path: Path, monkeypatch, frozen_today: date) -> None:
    _, anon, owner, mgr_o1, mgr_o2, staff_o1 = _make_clients(tmp_path)
    eta = (frozen_today + timedelta(days=3)).isoformat()
    payload = {
        "outlet_id": "OUT01",
        "ingredient_id": "ING017",
        "ingredient_name": "Paneer",
        "supplier_id": "SUP02",
        "supplier_name": "Deccan Dairy",
        "quantity": 10.0,
        "unit": "kg",
        "unit_price": 350.0,
        "expected_arrival_date": eta,
        "mode": "synthetic",
    }

    # RBAC on draft-agent
    assert anon.post("/api/emails/draft-agent", json=payload).status_code == 401
    assert staff_o1.post("/api/emails/draft-agent", json=payload).status_code == 403
    assert mgr_o2.post("/api/emails/draft-agent", json=payload).status_code == 403

    r_draft = mgr_o1.post("/api/emails/draft-agent", json=payload)
    assert r_draft.status_code == 200
    d = r_draft.json()
    did = d["draft_id"]
    assert d["status"] == "draft"  # NEVER auto-approved
    assert len(d["agent_trace"]) == 4
    assert d["created_by"] == "mgr1"

    # RBAC on SMTP check endpoint (owner only)
    assert anon.post("/api/emails/test-smtp-check").status_code == 401
    assert staff_o1.post("/api/emails/test-smtp-check").status_code == 403
    assert mgr_o1.post("/api/emails/test-smtp-check").status_code == 403
    chk = owner.post("/api/emails/test-smtp-check")
    assert chk.status_code == 200

    # Cannot send unapproved draft (403)
    assert mgr_o1.post(f"/api/emails/{did}/send", json={"reason": "early"}).status_code == 403

    # Approve as manager
    assert mgr_o1.post(f"/api/emails/{did}/approve", json={"reason": "Verified"}).status_code == 200

    # Invalid recipient email rejected (400)
    assert mgr_o1.post(f"/api/emails/{did}/send", json={"to_email": "not-an-email"}).status_code == 400

    # Configure mock SMTP env vars
    monkeypatch.setenv("KITCHENIQ_SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("KITCHENIQ_SMTP_PORT", "587")
    monkeypatch.setenv("KITCHENIQ_SMTP_USER", "sender@example.test")
    monkeypatch.setenv("KITCHENIQ_SMTP_PASS", "app-pass-placeholder")
    monkeypatch.setenv("KITCHENIQ_TEST_EMAIL_TO", "default-test@example.test")

    # Simulate SMTP login failure -> returns 502 and draft stays 'approved' (NOT sent!)
    bad_srv = MagicMock()
    bad_srv.__enter__.return_value = bad_srv
    bad_srv.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Bad credentials")
    monkeypatch.setattr("src.ledger.supplier_emails.smtplib.SMTP", lambda *a, **kw: bad_srv)

    fail_send = mgr_o1.post(f"/api/emails/{did}/send", json={"to_email": "myinbox@example.test"})
    assert fail_send.status_code == 502
    after_fail = [x for x in mgr_o1.get("/api/emails?outlet_id=OUT01").json()["drafts"] if x["draft_id"] == did][0]
    assert after_fail["status"] == "approved"
    assert after_fail["send_count"] == 0

    # Simulate successful SMTP send to override recipient
    good_srv = MagicMock()
    good_srv.__enter__.return_value = good_srv
    monkeypatch.setattr("src.ledger.supplier_emails.smtplib.SMTP", lambda *a, **kw: good_srv)

    ok_send = mgr_o1.post(f"/api/emails/{did}/send", json={"to_email": "myinbox@example.test"})
    assert ok_send.status_code == 200
    body = ok_send.json()
    assert body["email_sent"] is True
    assert body["status"] == "sent"
    assert body["to"] == "myinbox@example.test"
    assert good_srv.starttls.called
    assert good_srv.login.called
    sent_msg = good_srv.send_message.call_args[0][0]
    assert sent_msg["To"] == "myinbox@example.test"
    assert "[KitchenIQ TEST]" in sent_msg["Subject"]

    # Double send strictly blocked (409)
    assert mgr_o1.post(f"/api/emails/{did}/send", json={"to_email": "myinbox@example.test"}).status_code == 409
