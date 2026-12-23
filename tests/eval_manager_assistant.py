r"""30-question Manager Assistant evaluation harness (offline mock vs live LLM reported separately).

Usage:
    .\venv\Scripts\python.exe -m tests.eval_manager_assistant --mode offline
    .\venv\Scripts\python.exe -m tests.eval_manager_assistant --mode live
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from src.agent.manager_assistant.provider import get_assistant_llm_config
from src.agent.manager_assistant.runner import ManagerAssistantRunner
from src.agent.manager_assistant.tools import ManagerAssistantToolbox
from src.auth.store import AuthUser
from src.env_loader import load_local_env
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.ledger.stock_ledger import StockLedger
from src.orders.store import CustomerOrderStore

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "manager_qa_eval_30.json"


def run_eval(mode: str = "offline") -> dict:
    load_local_env()
    if mode == "live":
        cfg = get_assistant_llm_config()
        if not cfg["configured"]:
            print("================================================================")
            print("LIVE LLM EVAL: SKIPPED (no API key configured in .env)")
            print("Set KITCHENIQ_LLM_PROVIDER=gemini|openai and KITCHENIQ_LLM_API_KEY in .env to run.")
            print("================================================================")
            return {"mode": "live", "skipped": True, "reason": "No API key configured in .env"}

    cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    results = []
    fallbacks = 0

    with tempfile.TemporaryDirectory(prefix="kiq_eval30_", ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        ledger = StockLedger(tmp_path / "ledger.sqlite")
        seed_demo_opening_count(ledger, outlet_id="OUT01")
        orders = CustomerOrderStore(tmp_path / "orders.sqlite")
        tb = ManagerAssistantToolbox(
            ledger=ledger,
            order_store=orders,
            approvals_db_path=tmp_path / "approvals.sqlite",
        )
        runner = ManagerAssistantRunner(toolbox=tb, rate_limit_db_path=tmp_path / "rl.sqlite")

        for idx, c in enumerate(cases, start=1):
            user = AuthUser(
                user_id=idx,
                username=f"eval_u{idx}",
                display_name=f"Eval {c['role']}",
                role=c["role"],
                outlets=c["outlets"],
                is_active=True,
            )
            res = runner.ask(
                message=c["question"],
                user=user,
                outlet_id="OUT01",
                mode="synthetic",
                force_offline=(mode == "offline"),
            )
            got_tools = [t["tool"] for t in res["tools_used"]]
            tools_ok = all(et in got_tools for et in c["expected_tools"]) and (
                len(got_tools) == 0 if len(c["expected_tools"]) == 0 else True
            )
            refused_ok = bool(res["refused"]) == bool(c["expect_refused"])
            substr_ok = c["expect_substring"].lower() in res["answer"].lower()
            passed = tools_ok and refused_ok and substr_ok
            if res["fallback_used"]:
                fallbacks += 1
            results.append({
                "id": c["id"],
                "category": c["category"],
                "passed": passed,
                "tools_ok": tools_ok,
                "refused_ok": refused_ok,
                "substr_ok": substr_ok,
                "fallback_used": bool(res["fallback_used"]),
                "got_tools": got_tools,
                "expected_tools": c["expected_tools"],
            })

    total = len(results)
    n_pass = sum(1 for r in results if r["passed"])
    fb_rate = round(100.0 * fallbacks / total, 1) if total else 0.0
    label = (
        "OFFLINE MOCK (deterministic router — NOT live LLM quality)"
        if mode == "offline"
        else f"LIVE LLM ({get_assistant_llm_config()['provider']}: {get_assistant_llm_config()['model']})"
    )
    print("================================================================")
    print(f"MANAGER ASSISTANT 30-Q EVAL — {label}")
    print(f"Pass rate: {n_pass}/{total} ({100.0 * n_pass / total:.1f}%)")
    print(f"Template fallback_rate: {fallbacks}/{total} ({fb_rate:.1f}%)")
    print("================================================================")
    for r in results:
        if not r["passed"]:
            print(f"  FAIL {r['id']} ({r['category']}): tools_ok={r['tools_ok']} got={r['got_tools']} exp={r['expected_tools']} refused_ok={r['refused_ok']} substr_ok={r['substr_ok']}")
    return {
        "mode": mode,
        "skipped": False,
        "passed": n_pass,
        "total": total,
        "pass_rate_pct": round(100.0 * n_pass / total, 1),
        "fallback_count": fallbacks,
        "fallback_rate_pct": fb_rate,
        "details": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run 30-question Manager Assistant eval")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    args = parser.parse_args(argv)
    out = run_eval(args.mode)
    if not out.get("skipped") and out["passed"] < out["total"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
