"""Shared pytest helpers for creating temporary authenticated TestClient instances."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src.api.main import create_app
from src.auth.store import AuthStore, Role


def create_user_and_login(
    client: TestClient,
    auth_store: AuthStore,
    *,
    username: str,
    password: str = "TestPass123!",
    role: Role = "owner",
    outlets: list[str] | None = None,
    display_name: str | None = None,
) -> TestClient:
    if auth_store.get_user_by_username(username) is None:
        auth_store.create_user(
            username=username,
            display_name=display_name or username.title(),
            password=password,
            role=role,
            outlets=outlets,
            allow_multiple_owners=True,
        )
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, f"Login failed for {username}: {resp.text}"
    return client


def make_authenticated_client(
    tmp_path: Path,
    *,
    sqlite_path: Path | None = None,
    ledger_db_path: Path | None = None,
    username: str = "testowner",
    role: Role = "owner",
    outlets: list[str] | None = None,
) -> TestClient:
    auth_db = tmp_path / "test_auth.sqlite"
    app = create_app(
        sqlite_path=sqlite_path or (tmp_path / "test_approvals.sqlite"),
        ledger_db_path=ledger_db_path or (tmp_path / "test_ledger.sqlite"),
        auth_db_path=auth_db,
    )
    client = TestClient(app)
    create_user_and_login(client, app.state.auth_store, username=username, role=role, outlets=outlets)
    return client
