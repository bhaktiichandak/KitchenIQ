"""Phase 5 tests: Promotion calendar, guarded AI taglines, 3 pure-SVG poster templates, RBAC & safety."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.forecasting.expiry_offers import record_offer_decision
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.promotions.poster import BANNED_WORDS_RE, render_poster_svg, validate_tagline
from src.promotions.store import PromotionsStore
from tests.auth_helpers import create_user_and_login


def _make_clients(tmp_path: Path, today: date):
    app = create_app(
        sqlite_path=tmp_path / "approvals.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=tmp_path / "intraday.sqlite",
        promotions_db_path=tmp_path / "promotions.sqlite",
    )
    seed_demo_opening_count(app.state.ledger, outlet_id="OUT01", today=today)
    store = app.state.auth_store
    anon = TestClient(app)
    owner = TestClient(app)
    net = TestClient(app)
    mgr1 = TestClient(app)
    mgr2 = TestClient(app)
    staff1 = TestClient(app)
    create_user_and_login(owner, store, username="p5_own", role="owner")
    create_user_and_login(net, store, username="p5_net", role="network_manager")
    create_user_and_login(mgr1, store, username="p5_mgr1", role="manager", outlets=["OUT01"])
    create_user_and_login(mgr2, store, username="p5_mgr2", role="manager", outlets=["OUT02"])
    create_user_and_login(staff1, store, username="p5_stf1", role="staff", outlets=["OUT01"])
    return app, anon, owner, net, mgr1, mgr2, staff1


def test_tagline_validator_blocks_banned_words_digits_and_long_text() -> None:
    assert validate_tagline("Freshly brewed warmth for your afternoon!") == "Freshly brewed warmth for your afternoon!"
    for bad in (
        "Grab this before expiry tonight!",
        "Clearing old stock fast!",
        "Zero leftover guarantee!",
        "Save on food waste today!",
        "High margin cafe treat!",
        "Lowest cost dish in town!",
        "Made with fresh ingredients!",
        "Only 199 rupees today!",
        "A" * 85,
        "   ",
    ):
        with pytest.raises(ValueError):
            validate_tagline(bad)


def test_poster_eligibility_gate_server_prices_all_templates_and_rbac(tmp_path: Path, frozen_today: date) -> None:
    app, anon, owner, net, mgr1, mgr2, staff1 = _make_clients(tmp_path, frozen_today)

    # Fetch real offers for OUT01 (no offers approved yet -> unapproved MUST return 409!)
    offs = mgr1.get("/api/cafe/expiry-offers?outlet_id=OUT01&mode=synthetic").json()["offers"]
    cream_offer = next(o for o in offs if o["action_type"] == "offer")
    oid_offer = cream_offer["offer_id"]

    # Unapproved offer CANNOT generate a poster (409)
    r_unapp = mgr1.post(
        "/api/promotions/posters/generate",
        json={"outlet_id": "OUT01", "offer_id": oid_offer, "template_style": "cafe_warm", "use_llm": False},
    )
    assert r_unapp.status_code == 409

    # Browser trying to tamper with price/discount -> 422 (extra='forbid')
    assert mgr1.post(
        "/api/promotions/posters/generate",
        json={"outlet_id": "OUT01", "offer_id": oid_offer, "discounted_price_inr": 1.0},
    ).status_code == 422

    # Approve the offer via normal manager API
    assert mgr1.post(f"/api/cafe/expiry-offers/{oid_offer}/approve", json={"reason": "OK for poster"}).status_code == 200
    menu = mgr1.get("/api/cafe/menu?outlet_id=OUT01&mode=synthetic").json()
    active = next(o for o in menu["active_offers"] if o["offer_id"] == oid_offer)

    # RBAC on generate: anon 401, staff 403, network_manager 403, other-outlet manager 403
    gen_body = {"outlet_id": "OUT01", "offer_id": oid_offer, "template_style": "cafe_warm", "use_llm": False}
    assert anon.post("/api/promotions/posters/generate", json=gen_body).status_code == 401
    assert staff1.post("/api/promotions/posters/generate", json=gen_body).status_code == 403
    assert net.post("/api/promotions/posters/generate", json=gen_body).status_code == 403
    assert mgr2.post("/api/promotions/posters/generate", json=gen_body).status_code == 403

    # Manager generates poster -> prices/discount/validity MUST equal server menu values exactly!
    r_gen = mgr1.post("/api/promotions/posters/generate", json=gen_body)
    assert r_gen.status_code == 200, r_gen.text
    p = r_gen.json()
    pid = p["poster_id"]
    assert p["status"] == "draft"
    assert p["regular_price_inr"] == active["original_price_inr"]
    assert p["discounted_price_inr"] == active["new_price_inr"]
    assert p["discount_pct"] == active["discount_pct"]
    assert p["valid_until"] == active["valid_until"]
    assert "/menu/OUT01/walk-in" in p["qr_url"]

    # Staff CANNOT view draft posters (list returns empty; direct /svg returns 403)
    assert staff1.get("/api/promotions/posters?outlet_id=OUT01").json()["posters"] == []
    assert staff1.get(f"/api/promotions/posters/{pid}/svg").status_code == 403

    # Editing tagline with banned word or digit -> 400
    assert mgr1.put(f"/api/promotions/posters/{pid}", json={"tagline": "Best expiry offer ever"}).status_code == 400
    assert mgr1.put(f"/api/promotions/posters/{pid}", json={"tagline": "Only 99 today"}).status_code == 400

    # Valid edit works (stays draft until approved)
    r_edit = mgr1.put(f"/api/promotions/posters/{pid}", json={"template_style": "bold_special", "tagline": "Warm comfort crafted fresh for your table!"})
    assert r_edit.status_code == 200
    assert r_edit.json()["status"] == "draft"

    # Approve -> staff can NOW view/download/print all 3 customer-safe SVG templates!
    assert mgr1.post(f"/api/promotions/posters/{pid}/approve?mode=synthetic").status_code == 200
    assert len(staff1.get("/api/promotions/posters?outlet_id=OUT01").json()["posters"]) == 1
    assert staff1.post(f"/api/promotions/posters/{pid}/approve?mode=synthetic").status_code == 403

    for tpl in ("cafe_warm", "bold_special", "fresh_mint"):
        import xml.etree.ElementTree as ET

        svg_resp = staff1.get(f"/api/promotions/posters/{pid}/svg?template_style={tpl}")
        assert svg_resp.status_code == 200
        assert svg_resp.headers["content-type"].startswith("image/svg+xml")
        svg = svg_resp.text
        ET.fromstring(svg)  # MUST be strictly valid XML (catches uppercase &#X27; etc.)
        assert "&#X" not in svg
        assert 'class="qrline"' in svg and 'fill="none"' in svg  # real scannable QR, never a black box
        assert "<svg" in svg and "</svg>" in svg
        assert active["dish_name"] in svg
        assert str(int(round(active["discount_pct"]))) in svg
        assert active["valid_until"] in svg
        assert BANNED_WORDS_RE.search(svg) is None, f"Banned word leaked in {tpl} SVG"

    # Rejected offer CANNOT generate a poster (409)
    other_offers = [o for o in offs if o["offer_id"] != oid_offer]
    if other_offers:
        rej_id = other_offers[0]["offer_id"]
        assert mgr1.post(f"/api/cafe/expiry-offers/{rej_id}/reject", json={"reason": "No"}).status_code == 200
        assert mgr1.post(
            "/api/promotions/posters/generate",
            json={"outlet_id": "OUT01", "offer_id": rej_id, "template_style": "fresh_mint", "use_llm": False},
        ).status_code == 409

    # Audit log captures create, edit, and approve
    audit = owner.get("/api/promotions/calendar?outlet_id=OUT01").json()["audit_log"]
    actions = {a["action"] for a in audit}
    assert {"poster_created", "poster_edited", "poster_approved"}.issubset(actions)


def test_promotion_calendar_crud_rbac_csv_and_honest_uplift(tmp_path: Path, frozen_today: date) -> None:
    app, anon, owner, net, mgr1, mgr2, staff1 = _make_clients(tmp_path, frozen_today)
    ds = (frozen_today + timedelta(days=2)).isoformat()

    # RBAC on writes
    payload = {
        "outlet_id": "OUT01",
        "event_date": ds,
        "title": "Weekend Coffee Fest",
        "event_type": "promotion",
        "expected_uplift_pct": 30.0,
        "status": "planned",
    }
    assert anon.post("/api/promotions/calendar", json=payload).status_code == 401
    assert staff1.post("/api/promotions/calendar", json=payload).status_code == 403
    assert net.post("/api/promotions/calendar", json=payload).status_code == 403
    assert mgr2.post("/api/promotions/calendar", json=payload).status_code == 403

    r_add = mgr1.post("/api/promotions/calendar", json=payload)
    assert r_add.status_code == 200
    promo_id = r_add.json()["promo_id"]

    r_upd = mgr1.put(f"/api/promotions/calendar/{promo_id}", json={"status": "approved", "title": "Weekend Coffee Festival"})
    assert r_upd.status_code == 200
    assert r_upd.json()["status"] == "approved"

    # CSV export includes approved item
    csv_text = app.state.promo_store.export_calendar_csv(outlet_id="OUT01")
    assert "Weekend Coffee Festival" in csv_text
    assert ",1,0," in csv_text  # is_promo=1, is_festival=0

    # Honest uplift message when zero real QR promo orders exist
    up = mgr1.get("/api/promotions/uplift?outlet_id=OUT01").json()
    assert up["measured"] is False
    assert up["assumed_uplift_pct"] == 30.0
    assert "assumption" in up["message"].lower()

    assert mgr1.delete(f"/api/promotions/calendar/{promo_id}").status_code == 200
    assert mgr1.get("/api/promotions/calendar?outlet_id=OUT01").json()["items"] == []


def test_tagline_and_dish_name_are_html_escaped_in_svg() -> None:
    """Injection characters in tagline or dish name must be escaped before entering SVG XML."""
    import xml.etree.ElementTree as ET

    evil_tagline = "<script>alert('xss')</script> & fresh!"
    evil_dish = 'Paneer <img src=x> & "Bowl"'
    svg = render_poster_svg(
        outlet_name="Main <Cafe> & Co",
        dish_name=evil_dish,
        customer_label="Today's Special",
        regular_price_inr=200.0,
        discounted_price_inr=170.0,
        discount_pct=15.0,
        valid_until="2026-12-31",
        template_style="cafe_warm",
        tagline=evil_tagline,
        qr_url="http://127.0.0.1:5173/menu/OUT01/walk-in",
    )
    assert "<script" not in svg.lower()
    assert "<img" not in svg.lower()
    assert "&lt;script&gt;" in svg
    assert "&lt;img" in svg
    assert "&amp;" in svg
    ET.fromstring(svg)  # strictly valid XML with zero injected elements
    assert BANNED_WORDS_RE.search(svg) is None
