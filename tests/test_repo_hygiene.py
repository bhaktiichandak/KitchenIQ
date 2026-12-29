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
    "data/simulated/promotions_v1.sqlite",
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


def test_no_env_or_api_keys_tracked_in_git() -> None:
    """Verify .env is gitignored/untracked and no real LLM API key patterns are committed."""
    import re

    env_tracked = subprocess.check_output(["git", "ls-files", ".env"], cwd=ROOT, text=True).strip()
    assert not env_tracked, f".env file is tracked in git: {env_tracked}"
    ign = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=ROOT)
    assert ign.returncode == 0, ".env is NOT gitignored"

    tracked_files = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    key_re = re.compile(
        r"(AIza[0-9A-Za-z\-_]{30,}|sk-(?:proj-)?[0-9A-Za-z\-_]{24,}|KITCHENIQ_LLM_API_KEY\s*=\s*(?!\.{3}|<)[A-Za-z0-9\-_]{12,})"
    )
    allow_dummy = ("FAKEKEY", "SECRETKEY", "PLACEHOLDER", "YOUR_API_KEY")
    hits: list[str] = []
    for rel in tracked_files:
        if rel.replace("\\", "/") == "tests/test_repo_hygiene.py":
            continue
        p = ROOT / rel
        if not p.is_file() or p.stat().st_size > 2_000_000:
            continue
        if p.suffix.lower() not in {".py", ".ts", ".tsx", ".js", ".json", ".md", ".ps1", ".env", ".example", ".txt", ".yml", ".yaml"}:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            m = key_re.search(line)
            if not m:
                continue
            token = m.group(1)
            if rel.startswith("tests/") and any(tok in token for tok in allow_dummy):
                continue
            hits.append(f"{rel}:{lineno}: matched secret pattern")
    assert not hits, f"Potential API key(s) tracked in git: {hits}"
