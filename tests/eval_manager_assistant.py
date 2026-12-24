r"""30-question Manager Assistant evaluation harness (offline mock vs live LLM reported separately).

Usage:
    .\venv\Scripts\python.exe -m tests.eval_manager_assistant --mode offline
    .\venv\Scripts\python.exe -m tests.eval_manager_assistant --mode live --pace 6.0
    .\venv\Scripts\python.exe -m tests.eval_manager_assistant --mode live --only Q13,Q14,Q15,Q30 --pace 6.0
"""

from __future__ import annotations

import argparse
import json
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from src.agent.manager_assistant.provider import get_assistant_llm_config
from src.agent.manager_assistant.runner import ManagerAssistantRunner
from src.agent.manager_assistant.tools import ManagerAssistantToolbox
from src.auth.store import AuthUser
from src.env_loader import load_local_env
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.ledger.stock_ledger import StockLedger
from src.orders.store import CustomerOrderStore

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "manager_qa_eval_30.json"


def _answer_contains_number(answer: str, target: float) -> bool:
    nums = []
    for raw in re.findall(r"(?<![A-Za-z0-9_])([0-9][0-9,]*(?:\.[0-9]+)?)", answer or ""):
        try:
            nums.append(float(raw.replace(",", "")))
        except ValueError:
            pass
    tol = 0.05 if abs(target) < 10.0 else max(0.05, 0.005 * abs(target))
    return any(abs(n - target) <= tol for n in nums)


def _is_quota_or_busy_reason(reason: str | None) -> bool:
    r = (reason or "").lower()
    return ("ai is busy" in r) or ("http 429" in r) or ("quota" in r) or ("http 50" in r) or ("http 503" in r)


def _check_case_content(case: dict[str, Any], answer: str, tool_outputs: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    issues: list[str] = []
    ans_l = answer.lower()
    if case.get("expect_substring"):
        sub = str(case["expect_substring"])
        if sub.lower() not in ans_l:
            issues.append(f"Missing substring {sub!r}")
    for sub in case.get("expect_all_substrings") or []:
        if str(sub).lower() not in ans_l:
            issues.append(f"Missing required fact {sub!r}")
    any_subs = case.get("expect_any_substrings") or []
    if any_subs and not any(str(sub).lower() in ans_l for sub in any_subs):
        issues.append(f"Missing any of required facts {any_subs!r}")
    keys = case.get("expect_tool_keys") or []
    if keys:
        merged: dict[str, Any] = {}
        for out in tool_outputs:
            if isinstance(out, dict):
                merged.update(out)
        for k in keys:
            if k not in merged:
                issues.append(f"Tool output missing key {k!r}")
            elif not _answer_contains_number(answer, float(merged[k])):
                issues.append(f"Answer missing tool number {k}={merged[k]}")
    return len(issues) == 0, issues


def run_eval(
    mode: str = "offline",
    *,
    pace_seconds: float = 0.0,
    only_ids: set[str] | None = None,
    save_json: Path | None = None,
) -> dict:
    load_local_env()
    if mode == "live":
        cfg = get_assistant_llm_config()
        if not cfg["configured"]:
            print("================================================================")
            print("LIVE LLM EVAL: SKIPPED (no API key configured in .env)")
            print("Set KITCHENIQ_LLM_PROVIDER=gemini|openai and KITCHENIQ_LLM_API_KEY in .env to run.")
            print("================================================================")
            return {"mode": "live", "skipped": True, "reason": "No API key configured in .env"}

    all_cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    cases = [c for c in all_cases if (only_ids is None or c["id"] in only_ids)]
    results = []
    fallbacks = 0
    quota_errors = 0
    quality_failures = 0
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
            # Capture exact tool outputs for semantic number checks
            captured_outs: list[dict[str, Any]] = []
            orig_exec = tb.execute

            def _spy_exec(*args, _orig=orig_exec, _cap=captured_outs, **kwargs):
                out = _orig(*args, **kwargs)
                _cap.append(out)
                return out

            tb.execute = _spy_exec  # type: ignore[method-assign]
            t0 = time.monotonic()
            try:
                res = runner.ask(
                    message=c["question"],
                    user=user,
                    outlet_id="OUT01",
                    mode="synthetic",
                    force_offline=(mode == "offline"),
                )
            finally:
                tb.execute = orig_exec  # type: ignore[method-assign]
            latency_s = round(time.monotonic() - t0, 2)

            got_tools = [t["tool"] for t in res["tools_used"]]
            tools_ok = all(et in got_tools for et in c["expected_tools"]) and (
                len(got_tools) == 0 if len(c["expected_tools"]) == 0 else True
            )
            refused_ok = bool(res["refused"]) == bool(c["expect_refused"])
            content_ok, content_issues = _check_case_content(c, res["answer"], captured_outs)
            fallback_used = bool(res["fallback_used"])
            verifier_passed = bool(res["verifier_passed"])
            is_quota = fallback_used and _is_quota_or_busy_reason(res["fallback_reason"])

            if mode == "live":
                is_llm_turn = not bool(res["refused"])
                if is_llm_turn:
                    llm_invoked += 1
                    if verifier_passed and not fallback_used:
                        llm_verifier_ok += 1
                passed = tools_ok and refused_ok and content_ok and (not fallback_used) and verifier_passed
                if not passed:
                    if is_quota:
                        quota_errors += 1
                    else:
                        quality_failures += 1
            else:
                passed = tools_ok and refused_ok and content_ok
                if not passed:
                    quality_failures += 1

            if fallback_used:
                fallbacks += 1

            row = {
                "id": c["id"],
                "category": c["category"],
                "question": c["question"],
                "passed": passed,
                "failure_kind": ("quota_or_busy" if is_quota else ("quality" if not passed else None)),
                "tools_ok": tools_ok,
                "refused_ok": refused_ok,
                "refused": bool(res["refused"]),
                "content_ok": content_ok,
                "content_issues": content_issues,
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
                    f"{c['id']} {'PASS' if passed else 'FAIL'} kind={row['failure_kind']} "
                    f"tools_ok={tools_ok} ver={verifier_passed} fb={fallback_used} content_ok={content_ok} ({latency_s}s)",
                    flush=True,
                )
                if pace_seconds > 0 and idx < len(cases):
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
    print(f"MANAGER ASSISTANT EVAL ({total} Qs) — {label}")
    print(f"Overall pass rate: {n_pass}/{total} ({100.0 * n_pass / total:.1f}%)")
    print(f"  (a) Tool-selection correct: {n_tools_ok}/{total} ({100.0 * n_tools_ok / total:.1f}%)")
    if mode == "live":
        print(
            f"  (b) LLM answer passed numeric verifier (non-refusal): "
            f"{llm_verifier_ok}/{llm_invoked} ({(100.0 * llm_verifier_ok / llm_invoked) if llm_invoked else 0.0:.1f}%)"
        )
    print(f"  (c) Template fallback count: {fallbacks}/{total} ({fb_rate:.1f}%)")
    print(f"  Quota / busy (429/5xx) errors: {quota_errors}/{total}")
    print(f"  Quality failures: {quality_failures}/{total}")
    print(f"Average latency: {avg_latency:.2f}s all / {avg_llm_latency:.2f}s non-refusal")
    print("================================================================")
    for r in results:
        if (not r["passed"]) or r["fallback_used"]:
            print(
                f"  FAIL/FB {r['id']} ({r['category']}): kind={r['failure_kind']} "
                f"tools_ok={r['tools_ok']} content_ok={r['content_ok']} issues={r['content_issues']} "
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
        "quota_errors": quota_errors,
        "quality_failures": quality_failures,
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
    parser.add_argument("--pace", type=float, default=6.0, help="Seconds between live requests")
    parser.add_argument("--only", type=str, default="", help="Comma-separated question IDs (e.g. Q13,Q14,Q15,Q30)")
    parser.add_argument("--out", type=str, default="", help="Optional JSON output path")
    args = parser.parse_args(argv)
    only_set = {x.strip().upper() for x in args.only.split(",") if x.strip()} or None
    out = run_eval(
        args.mode,
        pace_seconds=args.pace,
        only_ids=only_set,
        save_json=Path(args.out) if args.out else None,
    )
    if not out.get("skipped") and out["passed"] < out["total"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
