"""Phase 3 tests: Emergency Nearest Outlet, whole-day ETA, real-shortage worth-it gate,
OUT01 & OUT04 role checks, timeout escalation, overrides on Town Dashboard, and edge cases.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.main import create_app
from src.ledger.stock_ledger import StockLedger
from src.transfers.emergency import (
    DEFAULT_URGENT_TIMEOUT_MINUTES,
    check_and_escalate_overdue_urgent_requests,
    compute_emergency_worth_it,
    create_emergency_request,
    enrich_transfer_record,
    format_route_eta,
    set_travel_time,
)
from src.transfers.policy import TransferPolicy, TransferRoute
from src.transfers.store import TransferConflictError, TransferStore, TransferValidationError


def _seed_donor_stock(ledger: StockLedger, outlet_id: str, ingredient_id: str, qty: float, today_d: date, days_valid: int = 12) -> None:
    ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date=today_d.isoformat(),
        outlet_id=outlet_id,
        ingredient_id=ingredient_id,
        qty=qty,
        expiry_date=(today_d + timedelta(days=days_valid)).isoformat(),
        actor="seed",
    )


def _setup_app(tmp_path: Path):
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=tmp_path / "intraday.sqlite",
    )
    store = app.state.auth_store
    store.create_user(username="p3_owner", display_name="Owner", password="OwnerPassword123!", role="owner")
    store.create_user(username="p3_net", display_name="NetMgr", password="NetMgrPassword123!", role="network_manager")
    store.create_user(username="p3_mgr1", display_name="Mgr1", password="Mgr1Password123!", role="manager", outlets=["OUT01"])
    store.create_user(username="p3_mgr4", display_name="Mgr4", password="Mgr4Password123!", role="manager", outlets=["OUT04"])
    store.create_user(username="p3_mgr2", display_name="Mgr2", password="Mgr2Password123!", role="manager", outlets=["OUT02"])
    store.create_user(username="p3_stf4", display_name="Staff4", password="Staff4Password123!", role="staff", outlets=["OUT04"])
    return app


def _login(app, username: str, password: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return c


def test_eta_whole_days_until_travel_minutes_set() -> None:
    e0 = format_route_eta(0, None)
    assert e0["eta_label"] == "same day"
    assert e0["eta_is_minutes"] is False
    assert "hour" in e0["eta_note"].lower() and "no hour" in e0["eta_note"].lower()

    e1 = format_route_eta(1, None)
    assert e1["eta_label"] == "next day"
    assert e1["eta_is_minutes"] is False

    e2 = format_route_eta(2, None)
    assert e2["eta_label"] == "in 2 days"

    em = format_route_eta(1, 22.4)
    assert em["eta_label"] == "~22 min"
    assert em["eta_is_minutes"] is True


def test_worth_it_uses_real_shortage_and_avoids_double_counting() -> None:
    # Requesting 10 units when gross shortage is 6 and 4 are already on order -> ONLY 2 units count!
    w = compute_emergency_worth_it(
        requested_qty=10.0,
        gross_shortage_qty=6.0,
        on_order_po_qty=4.0,
        inbound_transfer_qty=0.0,
        unit_gross_margin_inr=200.0,
        transport_cost_inr=280.0,
        unit="kg",
    )
    assert w["real_shortage_qty"] == 2.0
    assert w["covered_shortage_qty"] == 2.0
    assert w["margin_saved_inr"] == 400.0
    assert w["net_benefit_inr"] == 120.0
    assert w["worth_it_passed"] is True
    assert "synthetic assumption" in w["arithmetic"].lower()

    # If normal PO already covers full shortage (6 on order vs 6 gross) -> real shortage = 0 -> gate FAILS!
    w_dup = compute_emergency_worth_it(
        requested_qty=10.0,
        gross_shortage_qty=6.0,
        on_order_po_qty=6.0,
        inbound_transfer_qty=0.0,
        unit_gross_margin_inr=200.0,
        transport_cost_inr=280.0,
        unit="kg",
    )
    assert w_dup["real_shortage_qty"] == 0.0
    assert w_dup["margin_saved_inr"] == 0.0
    assert w_dup["worth_it_passed"] is False


def test_rbac_role_and_outlet_not_hardcoded_out01_plus_town_override_count(tmp_path: Path, frozen_today: date) -> None:
    app = _setup_app(tmp_path)
    today_d = frozen_today
    # Donors OUT02 & OUT03 have plenty of ING017; OUT01 & OUT04 are short receivers
    _seed_donor_stock(app.state.ledger, "OUT02", "ING017", 400.0, today_d)
    _seed_donor_stock(app.state.ledger, "OUT03", "ING017", 400.0, today_d)
    _seed_donor_stock(app.state.ledger, "OUT01", "ING017", 1.0, today_d)
    _seed_donor_stock(app.state.ledger, "OUT04", "ING017", 1.0, today_d)

    anon = TestClient(app)
    owner = _login(app, "p3_owner", "OwnerPassword123!")
    net = _login(app, "p3_net", "NetMgrPassword123!")
    mgr1 = _login(app, "p3_mgr1", "Mgr1Password123!")
    mgr4 = _login(app, "p3_mgr4", "Mgr4Password123!")
    mgr2 = _login(app, "p3_mgr2", "Mgr2Password123!")  # donor only!
    stf4 = _login(app, "p3_stf4", "Staff4Password123!")

    # Anonymous 401; staff/net/cross-outlet/donor 403
    bad_body = {"to_outlet_id": "OUT04", "ingredient_id": "ING017", "requested_qty": 2.0, "gross_shortage_qty": 0.0, "override_reason": "imminent rush"}
    assert anon.post("/api/transfers/emergency/request", json=bad_body).status_code == 401
    assert stf4.post("/api/transfers/emergency/request", json=bad_body).status_code == 403
    assert net.post("/api/transfers/emergency/request", json=bad_body).status_code == 403
    assert mgr1.post("/api/transfers/emergency/request", json=bad_body).status_code == 403  # OUT01 mgr cannot act for OUT04
    assert mgr2.post("/api/transfers/emergency/request", json=bad_body).status_code == 403  # donor mgr cannot override receiver

    # OUT04 manager blocked from OUT01
    assert mgr4.post(
        "/api/transfers/emergency/request",
        json={"to_outlet_id": "OUT01", "ingredient_id": "ING017", "requested_qty": 2.0, "gross_shortage_qty": 0.0, "override_reason": "no"},
    ).status_code == 403

    # Worth-it fails with gross_shortage=0 -> 400 without override_reason
    r_no_ovr = mgr4.post(
        "/api/transfers/emergency/request",
        json={"to_outlet_id": "OUT04", "ingredient_id": "ING017", "requested_qty": 2.0, "gross_shortage_qty": 0.0},
    )
    assert r_no_ovr.status_code == 400

    # OUT04 manager CAN override worth-it for OUT04 with reason
    r_o4 = mgr4.post(
        "/api/transfers/emergency/request",
        json={"to_outlet_id": "OUT04", "ingredient_id": "ING017", "requested_qty": 2.0, "gross_shortage_qty": 0.0, "override_reason": "VIP catering booking"},
    )
    assert r_o4.status_code == 200, r_o4.text
    j4 = r_o4.json()
    assert j4["is_urgent"] is True
    assert j4["worth_it_override_reason"] == "VIP catering booking"
    assert j4["worth_it_override_by"] == "p3_mgr4"
    assert j4["seconds_remaining"] is not None and j4["seconds_remaining"] > 0

    # Duplicate urgent request for same (OUT04, ING017) -> 409
    assert mgr4.post(
        "/api/transfers/emergency/request",
        json={"to_outlet_id": "OUT04", "ingredient_id": "ING017", "requested_qty": 2.0, "gross_shortage_qty": 5.0},
    ).status_code == 409

    # OUT01 manager CAN override worth-it for OUT01 with reason
    r_o1 = mgr1.post(
        "/api/transfers/emergency/request",
        json={"to_outlet_id": "OUT01", "ingredient_id": "ING017", "requested_qty": 2.0, "gross_shortage_qty": 0.0, "override_reason": "Evening dinner cover"},
    )
    assert r_o1.status_code == 200, r_o1.text

    # Town Dashboard shows exact override count (2) and open urgent count (2)
    town = owner.get("/api/town/overview?mode=synthetic").json()
    assert town["emergency_worth_it_overrides_count"] == 2
    assert town["open_urgent_transfers_count"] == 2

    # Only owner may edit travel_minutes
    assert mgr4.put("/api/transfers/travel-times", json={"from_outlet_id": "OUT02", "to_outlet_id": "OUT04", "travel_minutes": 18}).status_code == 403
    tt = owner.put("/api/transfers/travel-times", json={"from_outlet_id": "OUT02", "to_outlet_id": "OUT04", "travel_minutes": 18})
    assert tt.status_code == 200
    assert tt.json()["eta_label"] == "~18 min"


def test_timeout_escalation_advances_donor_logs_and_notifies_owner(tmp_path: Path) -> None:
    ledger = StockLedger(tmp_path / "ledger.sqlite")
    tstore = TransferStore(ledger=ledger)
    t0 = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    today_d = t0.date()
    _seed_donor_stock(ledger, "OUT02", "ING017", 400.0, today_d)
    _seed_donor_stock(ledger, "OUT03", "ING017", 400.0, today_d)
    _seed_donor_stock(ledger, "OUT01", "ING017", 1.0, today_d)

    rec = create_emergency_request(
        transfer_store=tstore,
        to_outlet_id="OUT01",
        ingredient_id="ING017",
        requested_qty=5.0,
        gross_shortage_qty=20.0,
        actor="own_t",
        actor_role="owner",
        actor_outlets=["OUT01"],
        timeout_minutes=DEFAULT_URGENT_TIMEOUT_MINUTES,
        now_utc=t0,
        today=today_d,
    )
    first_donor = rec["from_outlet_id"]
    tid = rec["transfer_id"]
    assert rec["seconds_remaining"] == 30 * 60

    # At +10 min: NOT overdue -> no escalation
    assert check_and_escalate_overdue_urgent_requests(tstore, now_utc=t0 + timedelta(minutes=10)) == []

    # At +31 min: OVERDUE -> escalates to next ranked donor + notifies owner + logs!
    esc1 = check_and_escalate_overdue_urgent_requests(tstore, now_utc=t0 + timedelta(minutes=31))
    assert len(esc1) == 1
    assert esc1[0]["from_donor_id"] == first_donor
    assert esc1[0]["next_donor_id"] is not None and esc1[0]["next_donor_id"] != first_donor
    assert esc1[0]["notified_owner"] is True

    updated = enrich_transfer_record(tstore.get_transfer(tid), tstore.sqlite_path, now_utc=t0 + timedelta(minutes=32))
    assert updated["from_outlet_id"] == esc1[0]["next_donor_id"]
    assert updated["escalation_count"] == 1
    assert len(updated["escalations"]) == 1
    assert any("ESCALATED #1" in a["note"] for a in updated["audit_log"])

    # At +62 min: no more donors -> notifies owner & logs!
    esc2 = check_and_escalate_overdue_urgent_requests(tstore, now_utc=t0 + timedelta(minutes=62))
    assert len(esc2) == 1
    assert esc2[0]["next_donor_id"] is None
    assert esc2[0]["notified_owner"] is True


def test_nobody_can_donate_returns_conflict(tmp_path: Path) -> None:
    ledger = StockLedger(tmp_path / "ledger.sqlite")
    tstore = TransferStore(ledger=ledger)
    try:
        create_emergency_request(
            transfer_store=tstore,
            to_outlet_id="OUT04",
            ingredient_id="ING017",
            requested_qty=5.0,
            actor="own",
            actor_role="owner",
            actor_outlets=["OUT04"],
        )
        raise AssertionError("Expected TransferConflictError when nobody can donate")
    except TransferConflictError as exc:
        assert "No eligible donor" in str(exc)


def test_get_transfers_never_writes_even_for_overdue_and_network_manager(tmp_path: Path, monkeypatch, frozen_today: date) -> None:
    """Phase 3 follow-up #1: GET /api/transfers is 100% read-only (shows overdue; never escalates/writes)."""
    import sqlite3

    monkeypatch.setenv("KITCHENIQ_ESCALATION_TICK_SECONDS", "0")
    app = _setup_app(tmp_path)
    today_d = frozen_today
    _seed_donor_stock(app.state.ledger, "OUT02", "ING017", 400.0, today_d)
    _seed_donor_stock(app.state.ledger, "OUT03", "ING017", 400.0, today_d)
    _seed_donor_stock(app.state.ledger, "OUT01", "ING017", 1.0, today_d)

    owner = _login(app, "p3_owner", "OwnerPassword123!")
    net = _login(app, "p3_net", "NetMgrPassword123!")
    mgr1 = _login(app, "p3_mgr1", "Mgr1Password123!")

    r = mgr1.post(
        "/api/transfers/emergency/request",
        json={"to_outlet_id": "OUT01", "ingredient_id": "ING017", "requested_qty": 3.0, "gross_shortage_qty": 15.0},
    )
    assert r.status_code == 200
    tid = r.json()["transfer_id"]

    # Force deadline into the past directly in DB to simulate elapsed timeout
    past_dl = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    with sqlite3.connect(app.state.transfer_store.sqlite_path) as conn:
        conn.execute("UPDATE transfer_requests SET response_deadline_utc = ? WHERE transfer_id = ?", (past_dl, tid))
        conn.commit()

    def _counts():
        with sqlite3.connect(app.state.transfer_store.sqlite_path) as conn:
            esc_n = conn.execute("SELECT COUNT(*) FROM emergency_escalations").fetchone()[0]
            aud_n = conn.execute("SELECT COUNT(*) FROM transfer_audit_log").fetchone()[0]
            tr = conn.execute("SELECT from_outlet_id, escalation_count FROM transfer_requests WHERE transfer_id = ?", (tid,)).fetchone()
            return (int(esc_n), int(aud_n), str(tr[0]), int(tr[1]))

    before = _counts()

    # GET as owner, manager, AND network_manager must show overdue and NOT write anything!
    for client in (owner, mgr1, net):
        resp = client.get("/api/transfers")
        assert resp.status_code == 200
        row = next(x for x in resp.json()["transfers"] if x["transfer_id"] == tid)
        assert row["is_overdue"] is True
        assert row["seconds_remaining"] == 0
        assert row["escalation_count"] == 0
        assert _counts() == before, "GET /api/transfers MUST NOT modify the database"

    # Explicit POST escalates cleanly!
    post_esc = owner.post("/api/transfers/emergency/escalate")
    assert post_esc.status_code == 200
    assert post_esc.json()["escalated_count"] == 1
    after = _counts()
    assert after[0] == before[0] + 1
    assert after[1] == before[1] + 1
    assert after[2] != before[2]
    assert after[3] == 1


def test_reassigned_previous_donor_gets_409_and_cannot_double_dispatch(tmp_path: Path, monkeypatch, frozen_today: date) -> None:
    """Phase 3 follow-up #2: after escalation, previous donor gets 409 on approve/dispatch; only one donor can ship."""
    import sqlite3

    monkeypatch.setenv("KITCHENIQ_ESCALATION_TICK_SECONDS", "0")
    app = _setup_app(tmp_path)
    app.state.auth_store.create_user(
        username="p3_mgr3", display_name="Mgr3", password="Mgr3Password123!", role="manager", outlets=["OUT03"]
    )
    today_d = frozen_today
    _seed_donor_stock(app.state.ledger, "OUT02", "ING017", 400.0, today_d)
    _seed_donor_stock(app.state.ledger, "OUT03", "ING017", 400.0, today_d)
    _seed_donor_stock(app.state.ledger, "OUT04", "ING017", 1.0, today_d)

    owner = _login(app, "p3_owner", "OwnerPassword123!")
    mgr2 = _login(app, "p3_mgr2", "Mgr2Password123!")
    mgr3 = _login(app, "p3_mgr3", "Mgr3Password123!")
    mgr4 = _login(app, "p3_mgr4", "Mgr4Password123!")
    clients = {"OUT02": mgr2, "OUT03": mgr3}

    r = mgr4.post(
        "/api/transfers/emergency/request",
        json={"to_outlet_id": "OUT04", "ingredient_id": "ING017", "requested_qty": 3.0, "gross_shortage_qty": 15.0},
    )
    assert r.status_code == 200
    tid = r.json()["transfer_id"]
    first_donor = r.json()["from_outlet_id"]

    # Force overdue & escalate to second donor
    past_dl = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    with sqlite3.connect(app.state.transfer_store.sqlite_path) as conn:
        conn.execute("UPDATE transfer_requests SET response_deadline_utc = ? WHERE transfer_id = ?", (past_dl, tid))
        conn.commit()
    esc = owner.post("/api/transfers/emergency/escalate").json()
    assert esc["escalated_count"] == 1
    second_donor = esc["escalations"][0]["next_donor_id"]
    assert second_donor in clients and second_donor != first_donor

    # Previous donor trying to approve AFTER reassignment -> HTTP 409!
    assert clients[first_donor].post(f"/api/transfers/{tid}/approve", json={"reason": "late"}).status_code == 409
    assert clients[first_donor].post(f"/api/transfers/{tid}/dispatch", json={"reason": "late"}).status_code == 409

    # Current donor approves & dispatches -> 200
    assert clients[second_donor].post(f"/api/transfers/{tid}/approve", json={"reason": "ok"}).status_code == 200
    assert clients[second_donor].post(f"/api/transfers/{tid}/dispatch", json={"reason": "ship"}).status_code == 200

    # Neither previous donor nor current donor can dispatch again -> HTTP 409!
    assert clients[first_donor].post(f"/api/transfers/{tid}/dispatch", json={"reason": "dup"}).status_code == 409
    assert clients[second_donor].post(f"/api/transfers/{tid}/dispatch", json={"reason": "dup"}).status_code == 409


def test_policy_limits_cannot_be_overridden_in_emergency(tmp_path: Path, monkeypatch) -> None:
    """Only the worth-it gate may be overridden; cold-chain, expiry buffer, donor cover & max share stay hard-enforced."""
    from src.transfers import emergency as em
    from src.transfers.policy import compute_daily_p50_demand_by_outlet, load_transfer_policy, load_transfer_routes

    today_d = date(2026, 12, 29)
    ledger = StockLedger(tmp_path / "ledger.sqlite")
    policy = load_transfer_policy()
    base_routes = load_transfer_routes()

    # 1. Cold-chain blocked route (ING017 requires cold chain) -> rejected even WITH override_reason
    no_cold_routes = {
        k: TransferRoute(
            from_outlet_id=v.from_outlet_id,
            to_outlet_id=v.to_outlet_id,
            distance_km=v.distance_km,
            lead_time_days=v.lead_time_days,
            fixed_cost=v.fixed_cost,
            cost_per_unit=v.cost_per_unit,
            cold_chain_allowed=False,
            is_synthetic=v.is_synthetic,
        )
        for k, v in base_routes.items()
    }
    monkeypatch.setattr(em, "load_transfer_routes", lambda: no_cold_routes)
    _seed_donor_stock(ledger, "OUT02", "ING017", 400.0, today_d, days_valid=12)
    tstore = TransferStore(ledger=ledger)
    try:
        create_emergency_request(
            transfer_store=tstore,
            to_outlet_id="OUT04",
            ingredient_id="ING017",
            requested_qty=5.0,
            gross_shortage_qty=20.0,
            override_reason="imminent rush",
            actor="own",
            actor_role="owner",
            actor_outlets=["OUT04"],
            today=today_d,
        )
        raise AssertionError("Expected cold-chain block even with override_reason")
    except TransferConflictError:
        pass

    # Restore real routes for remaining hard-limit checks
    monkeypatch.setattr(em, "load_transfer_routes", lambda: base_routes)

    # 2. Expiry buffer (expires tomorrow < arrival + expiry_buffer_days) -> rejected even WITH override_reason
    ledger_exp = StockLedger(tmp_path / "ledger_exp.sqlite")
    _seed_donor_stock(ledger_exp, "OUT02", "ING017", 400.0, today_d, days_valid=1)
    tstore_exp = TransferStore(ledger=ledger_exp)
    try:
        create_emergency_request(
            transfer_store=tstore_exp,
            to_outlet_id="OUT04",
            ingredient_id="ING017",
            requested_qty=5.0,
            gross_shortage_qty=20.0,
            override_reason="imminent rush",
            actor="own",
            actor_role="owner",
            actor_outlets=["OUT04"],
            today=today_d,
        )
        raise AssertionError("Expected expiry-buffer block even with override_reason")
    except TransferConflictError:
        pass

    # 3. Donor safety stock (min_donor_cover_days) -> rejected when stock <= donor_keep even WITH override_reason
    ledger_cov = StockLedger(tmp_path / "ledger_cov.sqlite")
    _seed_donor_stock(ledger_cov, "OUT02", "ING017", 0.5, today_d, days_valid=12)
    tstore_cov = TransferStore(ledger=ledger_cov)
    try:
        create_emergency_request(
            transfer_store=tstore_cov,
            to_outlet_id="OUT04",
            ingredient_id="ING017",
            requested_qty=0.4,
            gross_shortage_qty=20.0,
            override_reason="imminent rush",
            actor="own",
            actor_role="owner",
            actor_outlets=["OUT04"],
            today=today_d,
        )
        raise AssertionError("Expected donor safety-stock block even with override_reason")
    except TransferConflictError:
        pass

    # 4. max_transfer_share_of_surplus -> requested qty above allowed share is strictly capped, never overridden
    ledger_cap = StockLedger(tmp_path / "ledger_cap.sqlite")
    _seed_donor_stock(ledger_cap, "OUT02", "ING017", 400.0, today_d, days_valid=12)
    tstore_cap = TransferStore(ledger=ledger_cap)
    rank = em.rank_emergency_donors(
        ledger=ledger_cap,
        to_outlet_id="OUT04",
        ingredient_id="ING017",
        requested_qty=500.0,
        gross_shortage_qty=500.0,
        today=today_d,
    )
    donor_info = rank["ranked_donors"][0]
    expected_cap = donor_info["max_transferable_qty"]
    assert expected_cap < donor_info["available_qty"] - donor_info["donor_keep_qty"]
    rec = create_emergency_request(
        transfer_store=tstore_cap,
        to_outlet_id="OUT04",
        ingredient_id="ING017",
        requested_qty=expected_cap + 50.0,  # tries to exceed max_transfer_share_of_surplus
        gross_shortage_qty=500.0,
        override_reason="imminent rush",
        actor="own",
        actor_role="owner",
        actor_outlets=["OUT04"],
        today=today_d,
    )
    assert rec["requested_qty"] <= expected_cap + 1e-3
    assert rec["requested_qty"] < expected_cap + 50.0


def test_single_timeout_produces_exactly_one_escalation_under_two_instances(tmp_path: Path) -> None:
    """Two concurrent escalation workers sharing SQLite must produce EXACTLY ONE escalation for one timeout."""
    import sqlite3
    import threading

    ledger = StockLedger(tmp_path / "ledger.sqlite")
    tstore_a = TransferStore(ledger=ledger)
    tstore_b = TransferStore(ledger=StockLedger(tmp_path / "ledger.sqlite"))
    t0 = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    today_d = t0.date()
    _seed_donor_stock(ledger, "OUT02", "ING017", 400.0, today_d)
    _seed_donor_stock(ledger, "OUT03", "ING017", 400.0, today_d)
    _seed_donor_stock(ledger, "OUT01", "ING017", 1.0, today_d)

    rec = create_emergency_request(
        transfer_store=tstore_a,
        to_outlet_id="OUT01",
        ingredient_id="ING017",
        requested_qty=4.0,
        gross_shortage_qty=20.0,
        actor="own",
        actor_role="owner",
        actor_outlets=["OUT01"],
        timeout_minutes=DEFAULT_URGENT_TIMEOUT_MINUTES,
        now_utc=t0,
        today=today_d,
    )
    tid = rec["transfer_id"]
    barrier = threading.Barrier(2)
    results: list[list[dict]] = [[], []]

    def _worker(idx: int, store: TransferStore) -> None:
        barrier.wait()
        results[idx] = check_and_escalate_overdue_urgent_requests(store, now_utc=t0 + timedelta(minutes=31))

    ta = threading.Thread(target=_worker, args=(0, tstore_a))
    tb = threading.Thread(target=_worker, args=(1, tstore_b))
    ta.start()
    tb.start()
    ta.join()
    tb.join()

    # Follow-up tick at +32 min must also emit 0 duplicates
    extra = check_and_escalate_overdue_urgent_requests(tstore_a, now_utc=t0 + timedelta(minutes=32))
    assert len(results[0]) + len(results[1]) == 1
    assert extra == []
    with sqlite3.connect(tstore_a.sqlite_path) as conn:
        n_esc = conn.execute("SELECT COUNT(*) FROM emergency_escalations WHERE transfer_id = ?", (tid,)).fetchone()[0]
    assert int(n_esc) == 1

