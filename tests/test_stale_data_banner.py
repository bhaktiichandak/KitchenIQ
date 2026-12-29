"""Tests for Phase 6.2 Fix 2: dynamic stale-data detection and per-KPI dates."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.main import create_app
from src.auth.store import AuthStore
from src.forecasting.live_engine import compute_live_staleness
from src.town.overview import build_town_overview
from src.town.seed_town_demo import seed_town_demo_ledger


def test_compute_live_staleness_injected_date() -> None:
    meta = {"max_sales_date": "2026-12-20", "today": "2026-12-21"}
    stale = compute_live_staleness(meta, today=date(2026, 12, 29))
    assert stale["is_stale"] is True
    assert "20 Dec" in stale["stale_message"]
    assert "29 Dec" in stale["stale_message"]
    assert "Upload sales or refresh" in stale["stale_message"]
    assert stale["system_today"] == "2026-12-29"
    assert stale["expected_yesterday"] == "2026-12-28"

    fresh = compute_live_staleness(meta, today=date(2026, 12, 21))
    assert fresh["is_stale"] is False
    assert fresh["stale_message"] == ""


def test_live_actions_and_town_expose_stale_data_and_kpi_dates(tmp_path: Path, monkeypatch) -> None:
    # Inject current date far ahead of forecast max_sales_date
    monkeypatch.setattr("src.orders.sales_progress.today_local_str", lambda tz_name=None: "2026-12-29")

    app = create_app(
        sqlite_path=tmp_path / "a.sqlite",
        ledger_db_path=tmp_path / "ledger.sqlite",
        auth_db_path=tmp_path / "auth.sqlite",
        orders_db_path=tmp_path / "orders.sqlite",
        intraday_db_path=tmp_path / "intraday.sqlite",
    )
    seed_town_demo_ledger(app.state.ledger, confirm=True)
    app.state.auth_store.create_user(
        username="st_owner", display_name="Owner", password="OwnerPassword123!", role="owner", outlets=["OUT01"]
    )
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "st_owner", "password": "OwnerPassword123!"}).status_code == 200

    live = client.get("/api/cafe/live?outlet_id=OUT01&mode=synthetic").json()
    assert live["meta"]["is_stale"] is True
    assert live["meta"]["system_today"] == "2026-12-29"
    assert "29 Dec" in live["meta"]["stale_message"]

    actions = client.get("/api/cafe/actions?outlet_id=OUT01&mode=synthetic").json()
    assert actions["stale_data"]["is_stale"] is True
    assert "29 Dec" in actions["stale_data"]["stale_message"]

    town = client.get("/api/town/overview?mode=synthetic").json()
    assert town["stale_data"]["is_stale"] is True
    assert "29 Dec" in town["stale_data"]["stale_message"]
    assert all(k.get("as_of_date") for k in town["kpis"]), "Every Town KPI must carry its own date"
