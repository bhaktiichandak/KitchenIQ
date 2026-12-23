r"""30-question Manager Assistant evaluation harness (offline mock vs live LLM reported separately).

Usage:
    .\venv\Scripts\python.exe -m tests.eval_manager_assistant --mode offline
    .\venv\Scripts\python.exe -m tests.eval_manager_assistant --mode live
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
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


def run_eval(mode: str = "offline", *, pace_seconds: float = 0.0, save_json: Path | None = None) -> dict:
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
    llm_invoked = 0
    llm_verifier_ok = 0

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
            t0 = time.monotonic()
            res = runner.ask(
                message=c["question"],
                user=user,
                outlet_id="OUT01",
                mode="synthetic",
                force_offline=(mode == "offline"),
            )
            latency_s = round(time.monotonic() - t0, 2)
            got_tools = [t["tool"] for t in res["tools_used"]]
            tools_ok = all(et in got_tools for et in c["expected_tools"]) and (
                len(got_tools) == 0 if len(c["expected_tools"]) == 0 else True
            )
            refused_ok = bool(res["refused"]) == bool(c["expect_refused"])
            substr_ok = c["expect_substring"].lower() in res["answer"].lower()
            fallback_used = bool(res["fallback_used"])
            verifier_passed = bool(res["verifier_passed"])

            # In live mode, a template fallback MUST count as NOT passing LLM quality!
            if mode == "live":
                is_llm_turn = not bool(res["refused"])
                if is_llm_turn:
                    llm_invoked += 1
                    if verifier_passed and not fallback_used:
                        llm_verifier_ok += 1
                passed = tools_ok and refused_ok and substr_ok and (not fallback_used) and verifier_passed
            else:
                passed = tools_ok and refused_ok and substr_ok

            if fallback_used:
                fallbacks += 1

            row = {
                "id": c["id"],
                "category": c["category"],
                "question": c["question"],
                "passed": passed,
                "tools_ok": tools_ok,
                "refused_ok": refused_ok,
                "refused": bool(res["refused"]),
                "substr_ok": substr_ok,
                "expect_substring": c["expect_substring"],
                "verifier_passed": verifier_passed,
                "fallback_used": fallback_used,
                "fallback_reason": res["fallback_reason"],
                "got_tools": got_tools,
                "expected_tools": c["expected_tools"],
                "latency_s": latency_s,
                "answer_preview": res["answer"][:360],
            }
            results.append(row)
            if mode == "live":
                print(
                    f"{c['id']} {'PASS' if passed else 'FAIL'} tools_ok={tools_ok} "
                    f"ver={verifier_passed} fb={fallback_used} substr={substr_ok} ({latency_s}s)",
                    flush=True,
                )
                if pace_seconds > 0:
                    time.sleep(pace_seconds)

    total = len(results)
    n_pass = sum(1 for r in results if r["passed"])
    n_tools_ok = sum(1 for r in results if r["tools_ok"])
    fb_rate = round(100.0 * fallbacks / total, 1) if total else 0.0
    avg_latency = round(sum(r["latency_s"] for r in results) / total, 2) if total else 0.0
    llm_latencies = [r["latency_s"] for r in results if not r["refused"]]
    avg_llm_latency = round(sum(llm_latencies) / len(llm_latencies), 2) if llm_latencies else 0.0

    label = (
        "OFFLINE MOCK (deterministic router — NOT live LLM quality)"
        if mode == "offline"
        else f"LIVE LLM ({get_assistant_llm_config()['provider']}: {get_assistant_llm_config()['model']})"
    )
    print("================================================================")
    print(f"MANAGER ASSISTANT 30-Q EVAL — {label}")
    print(f"Overall pass rate: {n_pass}/{total} ({100.0 * n_pass / total:.1f}%)")
    print(f"  (a) Tool-selection correct: {n_tools_ok}/{total} ({100.0 * n_tools_ok / total:.1f}%)")
    if mode == "live":
        print(
            f"  (b) LLM answer passed numeric verifier (non-refusal): "
            f"{llm_verifier_ok}/{llm_invoked} ({(100.0 * llm_verifier_ok / llm_invoked) if llm_invoked else 0.0:.1f}%)"
        )
    else:
        n_ver = sum(1 for r in results if r["verifier_passed"])
        print(f"  (b) Grounded template verifier status: {n_ver}/{total} (N/A — offline mock)")
    print(f"  (c) Template fallback count: {fallbacks}/{total} ({fb_rate:.1f}%)")
    print(f"Average latency: {avg_latency:.2f}s all / {avg_llm_latency:.2f}s non-refusal")
    print("================================================================")
    for r in results:
        if (not r["passed"]) or r["fallback_used"]:
            print(
                f"  FAIL/FB {r['id']} ({r['category']}): passed={r['passed']} "
                f"tools_ok={r['tools_ok']} got={r['got_tools']} exp={r['expected_tools']} "
                f"refused_ok={r['refused_ok']} substr_ok={r['substr_ok']} exp_sub={r['expect_substring']!r} "
                f"ver={r['verifier_passed']} fb={r['fallback_used']} reason={r['fallback_reason']!r}"
            )

    summary = {
        "mode": mode,
        "skipped": False,
        "passed": n_pass,
        "total": total,
        "pass_rate_pct": round(100.0 * n_pass / total, 1),
        "tool_selection_correct": n_tools_ok,
        "llm_invoked_count": llm_invoked,
        "llm_verifier_passed_count": llm_verifier_ok,
        "fallback_count": fallbacks,
        "fallback_rate_pct": fb_rate,
        "avg_latency_s": avg_latency,
        "avg_llm_latency_s": avg_llm_latency,
        "details": results,
    }
    if save_json is not None:
        save_json.parent.mkdir(parents=True, exist_ok=True)
        save_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run 30-question Manager Assistant eval")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--pace", type=float, default=1.0, help="Seconds between live requests")
    parser.add_argument("--out", type=str, default="", help="Optional JSON output path")
    args = parser.parse_args(argv)
    out = run_eval(args.mode, pace_seconds=args.pace, save_json=Path(args.out) if args.out else None)
    if not out.get("skipped") and out["passed"] < out["total"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
