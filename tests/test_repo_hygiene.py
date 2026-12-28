"""Repository hygiene checks: runtime SQLite databases must never be tracked in git."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RUNTIME_SQLITE_PATHS = {
    "data/simulated/approvals_v3.sqlite",
    "data/processed/approvals_v3.sqlite",
    "data/simulated/ledger_v1.sqlite",
    "data/simulated/auth_v1.sqlite",
    "data/simulated/customer_orders_v1.sqlite",
    "data/simulated/intraday_replan_v1.sqlite",
}


def test_no_runtime_sqlite_databases_tracked_in_git() -> None:
    out = subprocess.check_output(
        ["git", "ls-files", "*.sqlite", "*.sqlite3", "*.db", "*.sqlite.bak.*", "*.sqlite-wal", "*.sqlite-shm"],
        cwd=ROOT,
        text=True,
    )
    tracked = {line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()}
    leaked = sorted(tracked & RUNTIME_SQLITE_PATHS)
    assert not leaked, f"Runtime SQLite database(s) tracked in git: {leaked}"
    backups = sorted(p for p in tracked if ".bak" in p or p.endswith(("-wal", "-shm")))
    assert not backups, f"SQLite backup/WAL file(s) tracked in git: {backups}"
    # Also ensure every runtime DB path is explicitly gitignored
    for rel in sorted(RUNTIME_SQLITE_PATHS):
        proc = subprocess.run(["git", "check-ignore", "-q", rel], cwd=ROOT)
        assert proc.returncode == 0, f"Runtime DB path is NOT gitignored: {rel}"
