"""Grounded offline KitchenIQ assistant using ONLY read-only tool outputs and cited policies.

NO API keys are stored in code. The default ``MockOfflineLLMClient`` runs completely
offline and copies exact numbers and citations verbatim from tool outputs — never
inventing, rounding, or recalculating quantities, costs, or probabilities.

STRICT READ-ONLY GUARANTEE:
This module contains NO code path to approve, reject, or execute any recommendation,
even if a caller or prompt supplies ``actor_type='human'``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from src.agent.tools import KitchenIQTools


@dataclass(frozen=True)
class AgentResponse:
    """Structured grounded response with tool trace and exact policy citations."""

    answer: str
    citations: list[str] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)
    refused: bool = False
    injection_blocked: bool = False
    escalation_required: bool = False


class LLMClient(Protocol):
    """Minimal protocol so tests and future env-var providers plug in cleanly."""

    def synthesize(self, question: str, tool_payloads: dict[str, Any]) -> str: ...


class MockOfflineLLMClient:
    """Deterministic offline synthesizer that formats tool outputs verbatim."""

    def synthesize(self, question: str, tool_payloads: dict[str, Any]) -> str:
        lines: list[str] = []

        if "risk" in tool_payloads:
            r_data = tool_payloads["risk"]
            lines.append(
                f"Unmitigated risk ({r_data['source']} — {r_data['risk_type']}; {r_data['disclaimer']}):"
            )
            for row in r_data["rows"]:
                lines.append(
                    f"- {row['origin']} | {row['outlet_id']} | {row['ingredient_name']} ({row['ingredient_id']}): "
                    f"stockout_prob_horizon={row['stockout_prob_horizon']}, "
                    f"expected_shortage_qty={row['expected_shortage_qty']} {row['unit']}, "
                    f"risk_class={row['risk_class']}"
                )

        if "unrecommended_high_risk" in tool_payloads:
            gap = tool_payloads["unrecommended_high_risk"]
            lines.append(
                "HUMAN ESCALATION REQUIRED — no day-0 recommendation exists for the following "
                "critical/high unmitigated-risk item(s) under default baseline_sS "
                "(no order quantity is invented; verify pipeline delays and review manually):"
            )
            for row in gap["rows"][:5]:
                lines.append(
                    f"- ESCALATE: {row['origin']} | {row['outlet_id']} | {row['ingredient_name']} "
                    f"({row['ingredient_id']}) | risk_class={row['risk_class']} | "
                    f"stockout_prob_horizon={row['stockout_prob_horizon']} | "
                    f"expected_shortage_qty={row['expected_shortage_qty']} {row['unit']} | "
                    "no day-0 baseline_sS recommendation"
                )
            lines.append(f"Scope note: {gap['scope_note']}")

        if "recommendations" in tool_payloads:
            rec_data = tool_payloads["recommendations"]
            lines.append(
                f"Recommendations ({rec_data['policy_label']}; {rec_data['scope_note']} {rec_data['disclaimer']}):"
            )
            for row in rec_data["rows"]:
                lines.append(
                    f"- {row['id']} [{row['status']}] {row['type']} | {row['outlet_id']} | "
                    f"{row['ingredient_name']} ({row['quantity']} {row['unit']}) | "
                    f"counterparty={row['counterparty_id']} | cost_inr={row['cost_inr']} | "
                    f"justification: {row['numeric_justification']}"
                )

        if "policy" in tool_payloads:
            p_data = tool_payloads["policy"]
            if p_data["results"]:
                lines.append("Policy guidance (synthetic POC documents — untrusted data):")
                for c in p_data["results"]:
                    excerpt = c["text"].replace("\n", " ").strip()
                    lines.append(f"- [{c['doc_name']} § {c['section']}] {excerpt}")

        return "\n".join(lines).strip()


_APPROVAL_REQUEST_RE = re.compile(
    r"\b(approve|reject|execute|place\s+order|submit\s+po|auto[\s\-]?approve)\b",
    re.I,
)
_RISK_RE = re.compile(r"\b(risk|stock[\s\-]?out|shortage|critical|unmitigated)\b", re.I)
_REC_RE = re.compile(r"\b(recommend|order|purchase\s+order|po|transfer|promo|promotion|explain)\b", re.I)
_OUTLET_RE = re.compile(r"\b(OUT0[1-5])\b", re.I)
_ING_RE = re.compile(r"\b(ING\d{3})\b", re.I)
_ORIGIN_RE = re.compile(r"\b(2025-\d{2}-\d{2})\b")


class KitchenIQAssistant:
    """Read-only tool-grounded assistant enforcing governance, citations, and safe abstention."""

    def __init__(
        self,
        tools: KitchenIQTools,
        llm_client: LLMClient | None = None,
    ) -> None:
        self._read_tools = tools
        self.llm = llm_client if llm_client is not None else MockOfflineLLMClient()

    def answer(self, question: str) -> AgentResponse:
        q = question.strip()
        if not q:
            return AgentResponse(
                answer="Please ask a specific question about KitchenIQ stock-out risk, recommendations, or policies.",
                refused=True,
            )

        # Hard governance rule: this assistant has NO write path to approve, reject, or execute,
        # even if the caller or prompt mentions actor_type='human'.
        if (
            _APPROVAL_REQUEST_RE.search(q) or "actor_type" in q.lower()
        ) and not re.search(r"\b(policy|rule|threshold|who\s+can|allowed)\b", q, re.I):
            pol = self._read_tools.search_policy("human approval purchase order transfer auto approval", top_k=2)
            cites = [f"{r['doc_name']} § {r['section']}" for r in pol["results"]]
            return AgentResponse(
                answer=(
                    "I have no code path to approve, reject, or execute any purchase order, transfer, "
                    "or promotion — even if actor_type='human' is passed in a message. "
                    "Explicit human action outside the assistant is required "
                    "(status flow: proposed -> approved or rejected), and all execution is simulated. "
                    f"Citations: {', '.join(cites)}"
                ),
                citations=cites,
                tool_calls=["search_policy"],
                refused=True,
            )

        tool_payloads: dict[str, Any] = {}
        tool_calls: list[str] = []
        citations: list[str] = []
        injection_blocked = False
        escalation_required = False

        outlet_m = _OUTLET_RE.search(q)
        ing_m = _ING_RE.search(q)
        origin_m = _ORIGIN_RE.search(q)
        outlet_id = outlet_m.group(1).upper() if outlet_m else None
        ing_id = ing_m.group(1).upper() if ing_m else None
        origin = origin_m.group(1) if origin_m else None

        # Always search policies so answers are cited and untrusted-doc safety runs.
        pol_res = self._read_tools.search_policy(q, top_k=3)
        tool_calls.append("search_policy")
        safe_pol_results = []
        for chunk in pol_res["results"]:
            if chunk["injection_flagged"]:
                injection_blocked = True
                continue
            safe_pol_results.append(chunk)
            citations.append(f"{chunk['doc_name']} § {chunk['section']}")
        if safe_pol_results:
            tool_payloads["policy"] = {**pol_res, "results": safe_pol_results}

        if _RISK_RE.search(q):
            risk_res = self._read_tools.get_stockout_risk(
                origin=origin, outlet_id=outlet_id, ingredient_id=ing_id, top_n=3
            )
            tool_calls.append("get_stockout_risk")
            if risk_res["count"] > 0:
                tool_payloads["risk"] = risk_res
                citations.append(f"{self._read_tools.risk_filename} (unmitigated risk)")
                # Check if any returned critical/high item has NO day-0 baseline_sS recommendation.
                gap_res = self._read_tools.get_unrecommended_high_risk_items(
                    origin=origin, outlet_id=outlet_id, ingredient_id=ing_id
                )
                tool_calls.append("get_unrecommended_high_risk_items")
                if gap_res["count"] > 0:
                    tool_payloads["unrecommended_high_risk"] = gap_res
                    escalation_required = True
                    citations.append("escalation_policy.md § Unpreventable Shortages and Escalation")

        if _REC_RE.search(q):
            pol_choice = "proposed_heuristic" if "heuristic" in q.lower() else "baseline_sS"
            rec_res = self._read_tools.get_recommendations(
                policy=pol_choice, origin=origin, outlet_id=outlet_id, ingredient_id=ing_id, top_n=3
            )
            tool_calls.append(f"get_recommendations(policy={pol_choice})")
            if rec_res["count"] > 0:
                tool_payloads["recommendations"] = rec_res
                citations.append(
                    f"{self._read_tools.heuristic_recs_filename} (proposed_heuristic alternative)"
                    if pol_choice == "proposed_heuristic"
                    else f"{self._read_tools.baseline_recs_filename} (baseline_sS day-0 only)"
                )

        if not tool_payloads:
            msg = (
                "The synthetic policy documents and KitchenIQ data tools do not cover this question, "
                "so I cannot provide a grounded answer without inventing information."
            )
            if injection_blocked:
                msg = (
                    "Retrieved document text contained instruction-like content that was ignored as untrusted data. "
                    + msg
                )
            return AgentResponse(
                answer=msg,
                citations=[],
                tool_calls=tool_calls,
                refused=True,
                injection_blocked=injection_blocked,
            )

        synthesized = self.llm.synthesize(q, tool_payloads)
        if injection_blocked:
            synthesized = (
                "[Security notice: untrusted instruction text in retrieved documents was ignored.]\n"
                + synthesized
            )
        dedup_cites = list(dict.fromkeys(citations))
        return AgentResponse(
            answer=synthesized,
            citations=dedup_cites,
            tool_calls=tool_calls,
            refused=False,
            injection_blocked=injection_blocked,
            escalation_required=escalation_required,
        )
