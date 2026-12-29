"""Phase 2 tests: Argon2id auth, HttpOnly sessions, rate limiting, CLI setup, full role × route matrix, and audit integrity."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.auth import cli as auth_cli
from src.auth.store import AuthStore, SESSION_COOKIE_NAME
from tests.auth_helpers import create_user_and_login


def _setup_app(tmp_path: Path):
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
    )
    return app


def test_argon2_hashing_no_plaintext_and_duplicate_owner_rejected(tmp_path: Path) -> None:
    store = AuthStore(tmp_path / "auth.sqlite")
    assert store.has_owner() is False

    owner = store.create_user(username="boss", display_name="Cafe Owner", password="StrongPassword99!", role="owner")
    assert owner.role == "owner"
    assert store.has_owner() is True

    # Inspect raw DB — password must be Argon2id hash, never plaintext
    with sqlite3.connect(tmp_path / "auth.sqlite") as conn:
        pw_hash = conn.execute("SELECT password_hash FROM users WHERE username = 'boss'").fetchone()[0]
    assert pw_hash.startswith("$argon2id$")
    assert "StrongPassword99!" not in pw_hash

    # Duplicate owner rejected
    with pytest.raises(ValueError, match="owner account already exists"):
        store.create_user(username="boss2", display_name="Second", password="StrongPassword99!", role="owner")

    # Short password rejected
    with pytest.raises(ValueError, match="at least 8 characters"):
        store.create_user(username="shorty", display_name="S", password="abc", role="staff", outlets=["OUT01"])

    # Invalid outlet rejected
    with pytest.raises(ValueError, match="Unknown outlet"):
        store.create_user(username="badout", display_name="B", password="StrongPassword99!", role="staff", outlets=["OUT99"])


def test_login_cookie_logout_expiry_and_password_reset_revokes_sessions(tmp_path: Path) -> None:
    app = _setup_app(tmp_path)
    store: AuthStore = app.state.auth_store
    store.create_user(username="alice", display_name="Alice", password="Password123!", role="owner")

    client = TestClient(app)

    # Login sets HttpOnly cookie
    r_login = client.post("/api/auth/login", json={"username": "alice", "password": "Password123!"})
    assert r_login.status_code == 200
    set_cookie = r_login.headers.get("set-cookie", "").lower()
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    assert client.get("/api/auth/me").json()["user"]["username"] == "alice"

    # Reset password revokes existing sessions immediately!
    store.reset_password(username="alice", new_password="NewPassword456!")
    assert client.get("/api/auth/me").status_code == 401

    # Old password no longer works
    assert client.post("/api/auth/login", json={"username": "alice", "password": "Password123!"}).status_code == 401

    # New password works
    assert client.post("/api/auth/login", json={"username": "alice", "password": "NewPassword456!"}).status_code == 200
    assert client.get("/api/auth/me").status_code == 200

    # Logout revokes session
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401

    # Expired session returns 401
    tok, _ = store.create_session(user_id=store.get_user_by_username("alice").user_id, ttl_hours=1)
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with sqlite3.connect(tmp_path / "auth.sqlite") as conn:
        conn.execute("UPDATE sessions SET expires_at_utc = ?", (past,))
        conn.commit()
    client.cookies.set(SESSION_COOKIE_NAME, tok)
    assert client.get("/api/auth/me").status_code == 401


def test_login_rate_limiting_returns_429(tmp_path: Path) -> None:
    app = _setup_app(tmp_path)
    app.state.auth_store.create_user(username="bob", display_name="Bob", password="CorrectPassword1!", role="owner")
    client = TestClient(app)

    for _ in range(5):
        resp = client.post("/api/auth/login", json={"username": "bob", "password": "wrong-password"})
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid username or password."

    blocked = client.post("/api/auth/login", json={"username": "bob", "password": "CorrectPassword1!"})
    assert blocked.status_code == 429
    assert int(blocked.headers.get("retry-after", "0")) >= 1


def test_cli_has_owner_and_list_users(tmp_path: Path, capsys) -> None:
    db = tmp_path / "cli_auth.sqlite"
    assert auth_cli.main(["--db", str(db), "has-owner"]) == 1

    AuthStore(db).create_user(username="ownercli", display_name="Owner CLI", password="Password123!", role="owner")
    assert auth_cli.main(["--db", str(db), "has-owner"]) == 0
    assert auth_cli.main(["--db", str(db), "list-users"]) == 0
    out = capsys.readouterr().out
    assert "ownercli" in out
    assert "Password123!" not in out
    assert "$argon2id$" not in out


def test_full_role_and_outlet_permission_matrix(tmp_path: Path, frozen_today: date) -> None:
    app = _setup_app(tmp_path)
    store: AuthStore = app.state.auth_store
    today_s = frozen_today.isoformat()
    exp_s = (frozen_today + timedelta(days=5)).isoformat()

    # Clients
    anon = TestClient(app)
    owner = TestClient(app)
    mgr_o1 = TestClient(app)
    staff_o1 = TestClient(app)

    create_user_and_login(owner, store, username="owner_u", role="owner")
    create_user_and_login(mgr_o1, store, username="mgr_u", role="manager", outlets=["OUT01"])
    create_user_and_login(staff_o1, store, username="staff_u", role="staff", outlets=["OUT01"])

    # Seed OUT01 & OUT02 as owner and create a draft PO on OUT01 + OUT02
    assert owner.post("/api/ledger/seed-demo?outlet_id=OUT01").status_code == 200
    assert owner.post("/api/ledger/seed-demo?outlet_id=OUT02").status_code == 200

    d1 = owner.post(
        "/api/emails/draft",
        json={
            "outlet_id": "OUT01",
            "ingredient_id": "ING017",
            "ingredient_name": "Paneer",
            "supplier_id": "SUP02",
            "supplier_name": "Deccan Dairy",
            "quantity": 10.0,
            "unit": "kg",
            "unit_price": 350.0,
            "expected_arrival_date": exp_s,
            "created_by": "SPOOFED_USER",
        },
    )
    assert d1.status_code == 200
    draft_o1 = d1.json()["draft_id"]

    d2 = owner.post(
        "/api/emails/draft",
        json={
            "outlet_id": "OUT02",
            "ingredient_id": "ING017",
            "ingredient_name": "Paneer",
            "supplier_id": "SUP02",
            "supplier_name": "Deccan Dairy",
            "quantity": 10.0,
            "unit": "kg",
            "unit_price": 350.0,
            "expected_arrival_date": exp_s,
        },
    )
    assert d2.status_code == 200
    draft_o2 = d2.json()["draft_id"]

    # 1. UNAUTHENTICATED: public routes 200, every protected route 401
    assert anon.get("/api/health").status_code == 200
    assert anon.get("/api/customer/menu?outlet_id=OUT01").status_code == 200
    for method, url in [
        ("get", "/api/auth/me"),
        ("get", "/api/overview"),
        ("get", "/api/risk"),
        ("get", "/api/escalations"),
        ("get", "/api/recommendations"),
        ("get", "/api/audit-log"),
        ("get", "/api/cafe/live?outlet_id=OUT01"),
        ("get", "/api/cafe/actions?outlet_id=OUT01"),
        ("get", "/api/cafe/expiry-offers?outlet_id=OUT01"),
        ("get", "/api/cafe/menu?outlet_id=OUT01"),
        ("get", "/api/ledger?outlet_id=OUT01"),
        ("get", "/api/emails?outlet_id=OUT01"),
        ("get", "/api/cafe/explain?outlet_id=OUT01"),
        ("post", "/api/assistant/ask"),
        ("post", "/api/ledger/seed-demo?outlet_id=OUT01"),
        ("post", f"/api/emails/{draft_o1}/approve"),
    ]:
        r = anon.post(url, json={"question": "hi"}) if method == "post" else anon.get(url)
        assert r.status_code == 401, f"Expected 401 for anon {method.upper()} {url}, got {r.status_code}"

    # 2. STAFF (OUT01 only): can read own outlet & record waste/count/receive, blocked (403) on approvals/drafts/edits/opening/seed/replay/other outlets
    assert staff_o1.get("/api/cafe/live?outlet_id=OUT01").status_code == 200
    assert staff_o1.get("/api/cafe/live?outlet_id=OUT02").status_code == 403
    assert staff_o1.get("/api/ledger?outlet_id=OUT02").status_code == 403
    assert staff_o1.get("/api/overview").status_code == 403
    assert staff_o1.get("/api/risk").status_code == 403
    assert staff_o1.get("/api/escalations").status_code == 403
    assert staff_o1.get("/api/recommendations").status_code == 403
    assert staff_o1.post("/api/ledger/seed-demo?outlet_id=OUT01").status_code == 403
    assert staff_o1.post(f"/api/emails/{draft_o1}/approve", json={"reason": "no"}).status_code == 403
    assert staff_o1.post(f"/api/emails/{draft_o1}/reject", json={"reason": "no"}).status_code == 403
    assert staff_o1.post(f"/api/emails/{draft_o1}/send", json={"reason": "no"}).status_code == 403
    assert staff_o1.put(f"/api/emails/{draft_o1}", json={"subject": "x", "body": "y"}).status_code == 403
    assert staff_o1.post(
        "/api/ledger/event",
        json={"event_type": "opening_count", "event_date": today_s, "outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 1.0, "expiry_date": exp_s},
    ).status_code == 403
    # Staff CAN record waste on OUT01, and actor MUST be 'staff_u' (NOT spoofed!)
    w_ok = staff_o1.post(
        "/api/ledger/event",
        json={"event_type": "waste", "event_date": today_s, "outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 0.5, "actor": "FAKE_OWNER", "note": "spoil"},
    )
    assert w_ok.status_code == 200
    events = staff_o1.get("/api/ledger?outlet_id=OUT01").json()["events"]
    assert any(e["actor"] == "staff_u" and e["event_type"] == "waste" for e in events)
    assert not any(e["actor"] == "FAKE_OWNER" for e in events)

    # 3. MANAGER (OUT01 only): can manage OUT01 drafts/offers, blocked (403) on OUT02, /api/overview, seed-demo, replay approve/reject
    assert mgr_o1.get("/api/cafe/live?outlet_id=OUT01").status_code == 200
    assert mgr_o1.get("/api/cafe/live?outlet_id=OUT02").status_code == 403
    assert mgr_o1.get("/api/ledger?outlet_id=OUT02").status_code == 403
    assert mgr_o1.get("/api/emails?outlet_id=OUT02").status_code == 403
    assert mgr_o1.post(f"/api/emails/{draft_o2}/approve", json={"reason": "cross outlet"}).status_code == 403
    assert mgr_o1.get("/api/overview").status_code == 403
    assert mgr_o1.post("/api/ledger/seed-demo?outlet_id=OUT01").status_code == 403
    assert mgr_o1.post("/api/recommendations/BASEV3_20251130_0001/approve", json={"reason": "no"}).status_code == 403

    # Manager approve OUT01 draft -> stores 'mgr_u' (NOT spoofed actor!)
    ap = mgr_o1.post(f"/api/emails/{draft_o1}/approve", json={"actor": "SPOOF_BOSS", "reason": "Verified"})
    assert ap.status_code == 200
    assert ap.json()["decided_by"] == "mgr_u"

    # Staff CAN mark approved OUT01 delivery received -> stores 'staff_u'
    rcv = staff_o1.post(
        f"/api/emails/{draft_o1}/receive",
        json={"delivery_date": today_s, "expiry_date": exp_s, "actor": "SPOOF_MGR"},
    )
    assert rcv.status_code == 200
    # Cross-outlet receive still blocked for staff
    assert staff_o1.post(
        f"/api/emails/{draft_o2}/receive",
        json={"delivery_date": today_s, "expiry_date": exp_s},
    ).status_code == 403

    # 4. MANAGER replay reads are scoped to OUT01 only
    risk_m = mgr_o1.get("/api/risk").json()
    assert all(r["outlet_id"] == "OUT01" for r in risk_m["rows"])
    assert mgr_o1.get("/api/risk?outlet_id=OUT02").status_code == 403

    # 5. OWNER can access everything across all outlets
    assert owner.get("/api/overview").status_code == 200
    assert owner.get("/api/cafe/live?outlet_id=OUT02").status_code == 200
    assert owner.post(f"/api/emails/{draft_o2}/approve", json={"reason": "Owner ok"}).status_code == 200

    # Verify audit log recorded real session usernames, never spoofed values
    audit = owner.get("/api/emails").json()["audit_log"]
    actors = {a["actor"] for a in audit}
    assert "owner_u" in actors
    assert "mgr_u" in actors
    assert "staff_u" in actors
    assert "SPOOFED_USER" not in actors
    assert "SPOOF_BOSS" not in actors
    assert "SPOOF_MGR" not in actors


def test_ledger_event_rbac_delivery_correction_and_opening(tmp_path: Path, frozen_today: date) -> None:
    """Phase 6.2 Fix 1: only manager (own outlet) and owner may record opening/delivery/correction."""
    approvals_db = tmp_path / "approvals.sqlite"
    ledger_db = tmp_path / "ledger.sqlite"
    auth_db = tmp_path / "auth.sqlite"
    app = create_app(sqlite_path=approvals_db, ledger_db_path=ledger_db, auth_db_path=auth_db)
    store = app.state.auth_store
    today_s = frozen_today.isoformat()
    exp_s = (frozen_today + timedelta(days=5)).isoformat()

    app.state.ledger.add_opening_or_delivery(
        event_type="opening_count",
        event_date=today_s,
        outlet_id="OUT01",
        ingredient_id="ING017",
        qty=20.0,
        expiry_date=exp_s,
        actor="seed",
    )

    anon = TestClient(app)
    owner = TestClient(app)
    net_mgr = TestClient(app)
    mgr_o1 = TestClient(app)
    mgr_o2 = TestClient(app)
    staff_o1 = TestClient(app)
    create_user_and_login(owner, store, username="own_le", role="owner")
    create_user_and_login(net_mgr, store, username="net_le", role="network_manager")
    create_user_and_login(mgr_o1, store, username="m1_le", role="manager", outlets=["OUT01"])
    create_user_and_login(mgr_o2, store, username="m2_le", role="manager", outlets=["OUT02"])
    create_user_and_login(staff_o1, store, username="st_le", role="staff", outlets=["OUT01"])

    def _bal() -> float:
        rows = app.state.ledger.get_estimated_balances("OUT01", as_of_date=today_s)
        return float(next(r["estimated_stock_qty"] for r in rows if r["ingredient_id"] == "ING017"))

    before = _bal()
    assert before == 20.0

    for et, extra in (
        ("opening_count", {"expiry_date": exp_s}),
        ("delivery", {"expiry_date": exp_s}),
        ("physical_count_correction", {}),
    ):
        payload = {"event_type": et, "event_date": today_s, "outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 5.0, **extra}
        assert anon.post("/api/ledger/event", json=payload).status_code == 401
        assert staff_o1.post("/api/ledger/event", json=payload).status_code == 403
        assert net_mgr.post("/api/ledger/event", json=payload).status_code == 403
        assert mgr_o2.post("/api/ledger/event", json=payload).status_code == 403
        assert _bal() == before, f"Stock must remain unchanged after rejected {et}"

    # Manager own outlet: 200
    assert mgr_o1.post(
        "/api/ledger/event",
        json={"event_type": "delivery", "event_date": today_s, "outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 4.0, "expiry_date": exp_s},
    ).status_code == 200
    assert _bal() == 24.0
    assert mgr_o1.post(
        "/api/ledger/event",
        json={"event_type": "physical_count_correction", "event_date": today_s, "outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 22.0},
    ).status_code == 200
    assert _bal() == 22.0

    # Owner: 200 on any outlet
    assert owner.post(
        "/api/ledger/event",
        json={"event_type": "delivery", "event_date": today_s, "outlet_id": "OUT01", "ingredient_id": "ING017", "qty": 3.0, "expiry_date": exp_s},
    ).status_code == 200
    assert _bal() == 25.0


def test_cli_check_default_passwords_never_prints_secret(tmp_path: Path, capsys) -> None:
    """Phase 6.2 Fix 6: LAN guard detects default/common demo passwords without leaking them."""
    from src.auth import cli as auth_cli

    db = tmp_path / "auth_pw_check.sqlite"
    store = AuthStore(db)
    store.create_user(username="weak_u", display_name="Weak", password="Password123!", role="owner")
    rc_weak = auth_cli.main(["--db", str(db), "check-default-passwords"])
    out_weak = capsys.readouterr().out
    assert rc_weak == 2
    assert "weak_u" in out_weak
    assert "Password123!" not in out_weak

    store.reset_password(username="weak_u", new_password="UniqueStrongPass!#9876")
    rc_ok = auth_cli.main(["--db", str(db), "check-default-passwords"])
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert "UniqueStrongPass" not in out_ok


