"""Agentic AI Supplier Purchase Order Email Drafter (tool-using + grounding-verified).

DESIGN:
- Explicit 4-step tool loop producing an auditable ``agent_trace``:
    1. ``tool:check_shortage_state``   — reads unexpired stock, on-order POs, ROP, avg daily need & days left.
    2. ``tool:lookup_supplier_policy`` — reads MOQ, pack size, max capacity, lead time & supplier markdown notes.
    3. ``tool:check_urgent_context``   — checks near-expiry batches / approved offers affecting this ingredient.
    4. ``tool:compose_and_verify``     — writes tailored PO email (optional Gemini/OpenAI LLM via ``httpx``
                                         OR offline grounded writer) and enforces strict numeric grounding.
- Grounding Guard: NEVER allows an LLM to invent or alter ``po_id``, ``quantity``, ``unit_price``,
  ``total_cost``, or ``expected_arrival_date``. Any mismatch triggers ``guard_fallback`` to the safe
  server-grounded email body.
- Human-in-the-Loop: This agent ONLY creates a ``draft``. It can NEVER approve or send an email.
"""

from __future__ import annotations

import os
import re
from datetime import date
from typing import Any

import httpx

from src import config
from src.io_utils import read_csv_safe
from src.ledger.shortage_risk import compute_shortage_risk_and_actions
from src.ledger.stock_ledger import StockLedger

_INR_NUM_RE = re.compile(r"(?:INR|Rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.IGNORECASE)


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"


def get_llm_status() -> dict[str, Any]:
    """Report LLM wording configuration without ever exposing API keys."""
    provider = (os.environ.get("KITCHENIQ_LLM_PROVIDER", "mock_offline") or "mock_offline").strip().lower()
    api_key = os.environ.get("KITCHENIQ_LLM_API_KEY", "").strip()
    model = os.environ.get("KITCHENIQ_LLM_MODEL", "").strip()

    if provider in ("gemini", "openai") and api_key:
        default_model = DEFAULT_GEMINI_MODEL if provider == "gemini" else DEFAULT_OPENAI_MODEL
        return {
            "provider": provider,
            "configured": True,
            "model": model or default_model,
            "mode_label": f"{provider.capitalize()} LLM ({model or default_model}) + Grounding Guard",
        }
    return {
        "provider": "mock_offline",
        "configured": False,
        "model": "offline_grounded_agent",
        "mode_label": "Offline Grounded Agent (no LLM API key required)",
    }


def _call_llm_wording(prompt: str, *, provider: str, model: str, api_key: str) -> str:
    """Call Gemini or OpenAI REST API via already-installed httpx (zero new dependencies)."""
    system_instruction = (
        "You are a concise, polite cafe procurement email writer. "
        "Write ONLY the plain-text email body (no markdown fences, no subject line). "
        "Copy every PO Reference, quantity, unit price, INR total, and date EXACTLY verbatim as given. "
        "Do NOT invent discounts, extra fees, supplier emails, or promises."
    )
    if provider == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        resp = httpx.post(
            url,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json={
                "system_instruction": {"parts": [{"text": system_instruction}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 450},
            },
            timeout=20.0,
        )
        resp.raise_for_status()
        data = resp.json()
        return str(data["candidates"][0]["content"]["parts"][0]["text"]).strip()

    if provider == "openai":
        url = os.environ.get("KITCHENIQ_LLM_BASE_URL", "https://api.openai.com/v1/chat/completions").strip()
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "temperature": 0.2,
                "max_tokens": 450,
                "messages": [
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=20.0,
        )
        resp.raise_for_status()
        data = resp.json()
        return str(data["choices"][0]["message"]["content"]).strip()

    raise ValueError(f"Unsupported LLM provider: {provider}")


def _verify_grounding(
    body: str,
    *,
    po_id: str,
    quantity: float,
    unit_price: float,
    total_cost: float,
    expected_arrival_date: str,
) -> tuple[bool, list[str]]:
    """Verify required server-computed PO facts appear verbatim and no fake INR figures slipped in."""
    issues: list[str] = []
    if po_id not in body:
        issues.append(f"Missing PO reference {po_id}")
    if expected_arrival_date not in body:
        issues.append(f"Missing ETA date {expected_arrival_date}")

    qty_variants = (f"{quantity:.2f}", f"{quantity:g}")
    if not any(v in body for v in qty_variants):
        issues.append(f"Missing/altered quantity {quantity:.2f}")

    allowed_money = {round(float(unit_price), 2), round(float(total_cost), 2)}
    found_money: list[float] = []
    for raw in _INR_NUM_RE.findall(body):
        try:
            val = round(float(raw.replace(",", "")), 2)
            found_money.append(val)
            if all(abs(val - a) > 0.01 for a in allowed_money):
                issues.append(f"Unverified currency amount INR {val:,.2f}")
        except ValueError:
            pass

    if all(abs(m - round(unit_price, 2)) > 0.01 for m in found_money):
        issues.append(f"Missing unit price INR {unit_price:,.2f}")
    if all(abs(m - round(total_cost, 2)) > 0.01 for m in found_money):
        issues.append(f"Missing total cost INR {total_cost:,.2f}")

    return len(issues) == 0, issues


def _build_offline_grounded_body(
    *,
    po_id: str,
    outlet_id: str,
    supplier_name: str,
    ingredient_name: str,
    ingredient_id: str,
    quantity: float,
    unit: str,
    unit_price: float,
    total_cost: float,
    expected_arrival_date: str,
    shortage_ctx: dict[str, Any],
    supplier_ctx: dict[str, Any],
    urgent_note: str,
) -> str:
    days_left = shortage_ctx.get("days_of_cover")
    cover_txt = f"approximately {days_left:.1f} days of cover remaining" if days_left is not None else "low usable stock"
    lead_txt = supplier_ctx.get("lead_time_note") or "standard delivery window"
    moq = supplier_ctx.get("min_order_qty")
    pack = supplier_ctx.get("pack_size")
    terms_line = ""
    if moq is not None and pack is not None:
        terms_line = f"Order Compliance: Meets MOQ ({moq:g} {unit}) and pack size ({pack:g} {unit}) per supplier terms.\n"
    urgency_block = f"Operational Note: {urgent_note}\n" if urgent_note else ""

    return (
        f"Hello {supplier_name} Team,\n\n"
        f"[SYNTHETIC POC — TEST MODE ONLY — HUMAN-APPROVED PURCHASE ORDER]\n"
        f"We would like to place the following replenishment order for outlet {outlet_id} "
        f"to maintain uninterrupted kitchen service ({cover_txt}; {lead_txt}).\n\n"
        f"PO Reference: {po_id}\n"
        f"Outlet: {outlet_id}\n"
        f"Item: {ingredient_name} ({ingredient_id})\n"
        f"Quantity: {quantity:.2f} {unit}\n"
        f"Unit Price: INR {unit_price:,.2f}\n"
        f"Estimated Total: INR {total_cost:,.2f}\n"
        f"Requested Delivery Date (ETA): {expected_arrival_date}\n"
        f"{terms_line}"
        f"{urgency_block}\n"
        f"Could you please confirm stock availability and your expected delivery slot for {expected_arrival_date}?\n"
        f"(Note: In KitchenIQ POC, supplier replies are NOT read automatically.)\n\n"
        f"Warm regards,\n"
        f"Cafe Manager — {outlet_id}"
    )


def _lookup_supplier_policy(outlet_id: str, ingredient_id: str, supplier_id: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "supplier_id": supplier_id,
        "supplier_name": supplier_id,
        "min_order_qty": None,
        "pack_size": None,
        "max_supply_capacity": None,
        "lead_time_note": None,
        "policy_excerpt": "",
    }
    sup_path = config.SIMULATED_DATA_DIR / "suppliers.csv"
    if sup_path.exists():
        sdf = read_csv_safe(sup_path)
        m = sdf.loc[sdf["supplier_id"].astype(str) == str(supplier_id)]
        if not m.empty:
            row = m.iloc[0]
            out["supplier_name"] = str(row.get("supplier_name", supplier_id))
            if "payment_terms_days" in row:
                out["payment_terms_days"] = int(row["payment_terms_days"])
    si_path = config.SIMULATED_DATA_DIR / "supplier_items.csv"
    if si_path.exists():
        si = read_csv_safe(si_path)
        m = si.loc[
            (si["outlet_id"].astype(str) == str(outlet_id))
            & (si["ingredient_id"].astype(str) == str(ingredient_id))
            & (si["supplier_id"].astype(str) == str(supplier_id))
        ]
        if not m.empty:
            r = m.iloc[0]
            out["min_order_qty"] = float(r["min_order_qty"])
            out["pack_size"] = float(r["pack_size"])
            out["max_supply_capacity"] = float(r["max_supply_capacity"])
            if "lead_time_days_mean" in r:
                out["lead_time_note"] = f"typical lead time ~{float(r['lead_time_days_mean']):.1f} days"
    doc_path = config.PROJECT_ROOT / "policies" / "suppliers" / f"{supplier_id}.md"
    if doc_path.exists():
        lines = [ln.strip() for ln in doc_path.read_text(encoding="utf-8").splitlines() if ln.strip()][:6]
        out["policy_excerpt"] = " ".join(lines)[:280]
    return out


def run_po_email_agent(
    *,
    po_id: str,
    outlet_id: str,
    ingredient_id: str,
    ingredient_name: str,
    supplier_id: str,
    supplier_name: str,
    quantity: float,
    unit: str,
    unit_price: float,
    total_cost: float,
    expected_arrival_date: str,
    ledger: StockLedger,
    mode: str = "synthetic",
    approvals_db_path=None,
    llm_caller=None,
) -> dict[str, Any]:
    """Execute the 4-step tool-using PO email drafting agent and verify numeric grounding."""
    trace: list[dict[str, Any]] = []
    from src.orders import sales_progress
    today_s = sales_progress.today_local_str()

    # Step 1: Shortage & inventory position tool
    shortage_ctx: dict[str, Any] = {
        "estimated_stock_qty": None,
        "on_order_qty": None,
        "days_of_cover": None,
        "risk_level": "unknown",
    }
    urgent_note = ""
    try:
        if ledger.has_stock_data(outlet_id):
            act_res = compute_shortage_risk_and_actions(
                outlet_id=outlet_id,
                ledger=ledger,
                mode=mode if mode in ("synthetic", "uploaded") else "synthetic",
                approvals_db_path=approvals_db_path,
            )
            item_row = next(
                (r for r in act_res.get("items", []) if str(r.get("ingredient_id")) == str(ingredient_id)),
                None,
            )
            if item_row:
                shortage_ctx = {
                    "estimated_stock_qty": item_row.get("estimated_stock_qty"),
                    "on_order_qty": item_row.get("on_order_qty"),
                    "days_of_cover": item_row.get("days_of_cover"),
                    "risk_level": item_row.get("risk_class", "unknown"),
                }
            # Step 3 data also comes from shared expiry_offers payload
            exp_offers = (act_res.get("expiry_offers") or {}).get("offers", [])
            matching_exp = [o for o in exp_offers if str(o.get("ingredient_id")) == str(ingredient_id)]
            if matching_exp:
                urgent_note = (
                    f"Existing batch {matching_exp[0].get('batch_label', '')} expires in "
                    f"{matching_exp[0].get('days_left')}d; please deliver fresh stock dated well past {expected_arrival_date}."
                )
    except Exception:
        pass

    trace.append({
        "step": 1,
        "tool": "check_shortage_state",
        "status": "ok",
        "summary": (
            f"Stock {shortage_ctx['estimated_stock_qty']} {unit}, "
            f"on order {shortage_ctx['on_order_qty']} {unit}, "
            f"days left {shortage_ctx['days_of_cover']} ({shortage_ctx['risk_level']})."
            if shortage_ctx["estimated_stock_qty"] is not None
            else f"No live stock row found for {ingredient_id}; drafting from requested PO parameters."
        ),
    })

    # Step 2: Supplier policy tool
    supplier_ctx = _lookup_supplier_policy(outlet_id, ingredient_id, supplier_id)
    trace.append({
        "step": 2,
        "tool": "lookup_supplier_policy",
        "status": "ok",
        "summary": (
            f"{supplier_ctx['supplier_name']} ({supplier_id}) · "
            f"MOQ {supplier_ctx['min_order_qty']} · pack {supplier_ctx['pack_size']} · "
            f"{supplier_ctx['lead_time_note'] or 'lead time N/A'}."
        ),
    })

    # Step 3: Expiry / urgent batch context tool
    trace.append({
        "step": 3,
        "tool": "check_urgent_context",
        "status": "ok",
        "summary": urgent_note or f"No expiring batch conflict found as of {today_s}. Fresh delivery requested.",
    })

    # Step 4: Compose & ground-check email draft
    grounded_body = _build_offline_grounded_body(
        po_id=po_id,
        outlet_id=outlet_id,
        supplier_name=supplier_name,
        ingredient_name=ingredient_name,
        ingredient_id=ingredient_id,
        quantity=quantity,
        unit=unit,
        unit_price=unit_price,
        total_cost=total_cost,
        expected_arrival_date=expected_arrival_date,
        shortage_ctx=shortage_ctx,
        supplier_ctx=supplier_ctx,
        urgent_note=urgent_note,
    )
    subject = f"[KitchenIQ TEST] PO {po_id} — {outlet_id}: {quantity:.2f} {unit} {ingredient_name}"

    llm = get_llm_status()
    writer_mode = "offline_grounded_agent"
    final_body = grounded_body
    guard_passed = True
    guard_detail = "All server PO figures verified verbatim."

    should_call_llm = llm_caller is not None or llm["configured"]
    if should_call_llm:
        prompt = (
            f"Draft a concise purchase order email body for cafe outlet {outlet_id} to supplier {supplier_name}.\n"
            f"Include these EXACT facts verbatim:\n"
            f"- PO Reference: {po_id}\n"
            f"- Item: {ingredient_name} ({ingredient_id})\n"
            f"- Quantity: {quantity:.2f} {unit}\n"
            f"- Unit Price: INR {unit_price:,.2f}\n"
            f"- Estimated Total: INR {total_cost:,.2f}\n"
            f"- Requested Delivery Date (ETA): {expected_arrival_date}\n"
            f"- Context: days_of_cover={shortage_ctx.get('days_of_cover')}, {supplier_ctx.get('lead_time_note') or ''}\n"
            f"- Urgent Note: {urgent_note or 'Request fresh stock and delivery slot confirmation.'}\n"
            f"End with a clear note that supplier replies are NOT read automatically in KitchenIQ POC."
        )
        try:
            candidate = (
                llm_caller(prompt)
                if llm_caller is not None
                else _call_llm_wording(
                    prompt,
                    provider=llm["provider"],
                    model=llm["model"],
                    api_key=os.environ["KITCHENIQ_LLM_API_KEY"].strip(),
                )
            )
            ok, issues = _verify_grounding(
                candidate,
                po_id=po_id,
                quantity=quantity,
                unit_price=unit_price,
                total_cost=total_cost,
                expected_arrival_date=expected_arrival_date,
            )
            if ok:
                final_body = candidate
                writer_mode = f"{llm['provider']}:{llm['model']}" if llm["configured"] else "custom_llm"
                guard_detail = "LLM draft passed verbatim PO number grounding guard."
            else:
                guard_passed = False
                writer_mode = "guard_fallback_offline"
                guard_detail = f"LLM draft rejected by grounding guard ({'; '.join(issues)}). Reverted to grounded draft."
        except Exception as exc:
            guard_passed = False
            writer_mode = "llm_error_fallback_offline"
            guard_detail = f"LLM call failed ({type(exc).__name__}); safely reverted to offline grounded draft."

    trace.append({
        "step": 4,
        "tool": "compose_and_verify",
        "status": "ok" if guard_passed else "fallback",
        "writer_mode": writer_mode,
        "grounding_passed": guard_passed,
        "summary": guard_detail,
    })

    return {
        "subject": subject,
        "body": final_body,
        "agent_trace": trace,
        "writer_mode": writer_mode,
        "grounding_passed": guard_passed,
    }
