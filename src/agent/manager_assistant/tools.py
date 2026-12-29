"""14 Read-Only & What-If Manager Assistant Tools (role + outlet checked INSIDE every tool).

STRICT SAFETY INVARIANTS:
- Zero write paths (cannot approve, reject, send, order, bill, edit stock, or manage users).
- Every tool checks ``user`` role & outlet scope itself — never trusts LLM-supplied ``outlet_id``.
- ``get_dish_margins`` strictly denies ``staff`` role inside the tool.
- Tools return **pre-computed totals, averages, deltas, and percentages** so the LLM never
  needs to perform arithmetic.
- Supplier text & policy documents are marked as untrusted data and filtered for injections.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from src import config
from src.agent.manager_assistant.whatif import (
    what_if_demand_change,
    what_if_ingredient_unavailable,
    what_if_offer_applied,
    what_if_supplier_delayed,
)
from src.agent.rag import PolicyRetriever
from src.auth.store import AuthUser
from src.forecasting.expiry_offers import compute_expiry_offers
from src.forecasting.explain_today import explain_today_forecast
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.insights import build_waste_and_margin_insights
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR
from src.forecasting.menu import build_cafe_menu
from src.intraday.planner import compute_intraday_replan
from src.intraday.store import IntradayStore
from src.io_utils import read_csv_safe
from src.ledger.shortage_risk import compute_expiry_offers_from_df, compute_shortage_risk_and_actions
from src.ledger.stock_ledger import StockLedger
from src.orders.sales_progress import compute_sales_progress, today_local_str
from src.orders.store import CustomerOrderStore


class ToolAccessDeniedError(PermissionError):
    """Raised when a tool call violates outlet scope or role restrictions."""


TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "get_forecast_today_and_7d",
        "description": "Get today's and 7-day forecast plates & revenue (P10/P50/P90) for an outlet or dish, plus TreeSHAP inputs the model weighs.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string", "description": "Outlet ID like OUT01."},
                "dish_name": {"type": "string", "description": "Optional dish name or menu_item_id."},
            },
            "required": [],
        },
    },
    {
        "name": "get_sold_so_far_today",
        "description": "Get real served/billed QR orders sold so far today vs full-day forecast.",
        "parameters": {
            "type": "object",
            "properties": {"outlet_id": {"type": "string"}},
            "required": [],
        },
    },
    {
        "name": "get_stock_and_batches",
        "description": "Get current estimated stock, FEFO batches, use_first alerts, and excluded expired batches.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "ingredient_name": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "get_shortage_risk",
        "description": "Get baseline_sS shortage risk, days of cover, on-order qty, and suggested POs.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "ingredient_name": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "get_expiry_offers",
        "description": "Get near-expiry (0-3d) leftover offer recommendations, break-even uplift %, and clearance %.",
        "parameters": {
            "type": "object",
            "properties": {"outlet_id": {"type": "string"}},
            "required": [],
        },
    },
    {
        "name": "get_menu_and_availability",
        "description": "Get active menu prices, veg/non-veg type, stock availability, and active approved offers.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "dish_name": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "get_customer_orders",
        "description": "Get live customer QR orders summary (placed, preparing, ready, served, billed, cancelled).",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "status": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "get_dish_margins",
        "description": "Get dish food-cost %, gross margins, and waste loss (owner and manager only; blocked for staff).",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "dish_name": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "get_supplier_info",
        "description": "Get supplier MOQ, pack size, lead time, reliability, cold chain, payment terms, and single-source risk.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "query": {"type": "string", "description": "Supplier name/ID or ingredient name."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_policies_and_suppliers",
        "description": "Search synthetic store policy docs and supplier profiles via RAG with citations.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "get_intraday_replan",
        "description": "Get Phase 1 intraday hourly replan (outlet-total cumulative outlier check over completed hours, morning vs revised forecast, prep changes, ingredient run-out hours, and proposed actions).",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "source": {"type": "string", "description": "'real' or 'demo'."},
            },
            "required": [],
        },
    },
    {
        "name": "what_if_ingredient_unavailable",
        "description": "What-if simulation: dishes, plates, and revenue at risk if an ingredient runs out for N days.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "ingredient_name": {"type": "string"},
                "days": {"type": "integer"},
            },
            "required": ["ingredient_name"],
        },
    },
    {
        "name": "what_if_supplier_delayed",
        "description": "What-if simulation: shortage qty, uncovered days, and backup suppliers if a supplier/ingredient is delayed N days.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "query": {"type": "string"},
                "delay_days": {"type": "integer"},
            },
            "required": ["query", "delay_days"],
        },
    },
    {
        "name": "what_if_demand_change",
        "description": "What-if simulation: scale P50 forecast demand up/down by pct_change% and list ingredients flipping short.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "pct_change": {"type": "number"},
                "days": {"type": "integer"},
                "dish_name": {"type": "string"},
            },
            "required": ["pct_change"],
        },
    },
    {
        "name": "what_if_offer_applied",
        "description": "What-if simulation: net benefit, break-even uplift %, and assumed extra plates for a dish discount.",
        "parameters": {
            "type": "object",
            "properties": {
                "outlet_id": {"type": "string"},
                "dish_name": {"type": "string"},
                "discount_pct": {"type": "number"},
                "uplift_pct": {"type": "number"},
            },
            "required": ["dish_name"],
        },
    },
]


class ManagerAssistantToolbox:
    """Executes strictly read-only, outlet-scoped, role-checked tools for a logged-in AuthUser."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        order_store: CustomerOrderStore,
        approvals_db_path,
        retriever: PolicyRetriever | None = None,
        intraday_store: IntradayStore | None = None,
        transfer_store=None,
    ) -> None:
        self.ledger = ledger
        self.order_store = order_store
        self.approvals_db_path = approvals_db_path
        self.retriever = retriever if retriever is not None else PolicyRetriever()
        self.intraday_store = intraday_store
        self.transfer_store = transfer_store

    def _assert_outlet_access(self, user: AuthUser, outlet_id: str) -> str:
        oid = (outlet_id or "").strip().upper()
        if user.role == "owner":
            return oid
        if oid not in set(user.outlets):
            raise ToolAccessDeniedError(
                f"Access denied: your account ({user.role}) cannot access outlet {oid}. "
                f"Allowed outlet(s): {', '.join(user.outlets)}."
            )
        return oid

    def _load_forecast_df(self, mode: Literal["synthetic", "uploaded"]):
        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        if not fc_path.exists():
            raise FileNotFoundError(f"Forecast file missing for mode='{mode}'.")
        return read_csv_safe(fc_path), f"{mode}:live_forecast_today.csv"

    def execute(
        self,
        *,
        name: str,
        args: dict[str, Any],
        user: AuthUser,
        default_outlet_id: str,
        mode: Literal["synthetic", "uploaded"] = "synthetic",
    ) -> dict[str, Any]:
        req_outlet = str(args.get("outlet_id") or default_outlet_id).strip().upper()
        # Every outlet-scoped tool verifies user access INSIDE the tool!
        oid = self._assert_outlet_access(user, req_outlet)

        if name == "get_forecast_today_and_7d":
            return self._get_forecast(oid, args.get("dish_name"), mode)
        if name == "get_sold_so_far_today":
            return self._get_sold_so_far(oid, mode)
        if name == "get_stock_and_batches":
            return self._get_stock(oid, args.get("ingredient_name"))
        if name == "get_shortage_risk":
            return self._get_shortage(oid, args.get("ingredient_name"), mode)
        if name == "get_expiry_offers":
            return self._get_expiry_offers(oid, mode)
        if name == "get_menu_and_availability":
            return self._get_menu(oid, args.get("dish_name"), mode)
        if name == "get_customer_orders":
            return self._get_customer_orders(oid, str(args.get("status") or "all"))
        if name == "get_dish_margins":
            if user.role == "staff":
                raise ToolAccessDeniedError(
                    "Access denied: dish margins, recipe costs, and waste loss are restricted to owner and manager accounts."
                )
            return self._get_dish_margins(oid, args.get("dish_name"), mode)
        if name == "get_supplier_info":
            return self._get_supplier_info(oid, str(args.get("query") or ""))
        if name == "search_policies_and_suppliers":
            return self._search_policies(str(args.get("query") or ""))
        if name == "get_intraday_replan":
            if self.intraday_store is None:
                return {"available": False, "error": "Intraday store not configured."}
            src_arg = str(args.get("source") or "real").strip().lower()
            src_val: Literal["real", "demo"] = "demo" if src_arg == "demo" else "real"
            res = compute_intraday_replan(
                outlet_id=oid,
                order_store=self.order_store,
                intraday_store=self.intraday_store,
                ledger=self.ledger,
                transfer_store=self.transfer_store,
                mode=mode,
                source=src_val,
                approvals_db_path=self.approvals_db_path,
                log_if_outlier=False,
            )
            if not res.get("available"):
                return res
            mvr = res["morning_vs_revised"]
            return {
                "available": True,
                "outlet_id": oid,
                "sale_date": res["sale_date"],
                "data_source": res["data_source"],
                "curve_source": res["curve_source"],
                "completed_hours": res["completed_hours"],
                "actual_so_far": res["total_actual_so_far"],
                "expected_so_far": res["expected_so_far"],
                "miss_pct": res["miss_pct"],
                "is_outlier": res["is_outlier"],
                "outlier_direction": res["outlier_direction"],
                "confidence": res["confidence"],
                "applied_multiplier": res["applied_multiplier"],
                "morning_day_forecast_p50": res["morning_day_forecast_p50"],
                "revised_day_forecast_p50": res["revised_day_forecast_p50"],
                "morning_remaining_units": res["morning_remaining_units"],
                "revised_remaining_units": res["revised_remaining_units"],
                "shortages_count": mvr["shortages_count"],
                "top_prep_changes": mvr["prep_rows"][:5],
                "top_shortages": mvr["shortages"][:5],
                "urgent_order_drafts_count": len(mvr["urgent_order_drafts"]),
                "expiry_offer_suggestions_count": len(mvr["expiry_offer_suggestions"]),
                "emergency_transfer_suggestions_count": len(mvr["emergency_transfer_suggestions"]),
                "formula": res["formula"],
                "honesty_note": res["honesty_note"],
                "sources": [res["data_source"], f"curve:{res['curve_source']}", "live_forecast_today.csv"],
                "next_step": {"label": "Open Today → Intraday Replan", "screen": "today"},
            }
        if name == "what_if_ingredient_unavailable":
            return what_if_ingredient_unavailable(
                outlet_id=oid,
                ingredient_query=str(args.get("ingredient_name") or ""),
                days=int(args.get("days") or 1),
                mode=mode,
            )
        if name == "what_if_supplier_delayed":
            return what_if_supplier_delayed(
                outlet_id=oid,
                query=str(args.get("query") or ""),
                delay_days=int(args.get("delay_days") or 2),
                ledger=self.ledger,
                mode=mode,
            )
        if name == "what_if_demand_change":
            return what_if_demand_change(
                outlet_id=oid,
                pct_change=float(args.get("pct_change") or 0.0),
                days=int(args.get("days") or 1),
                dish_query=args.get("dish_name"),
                ledger=self.ledger,
                mode=mode,
            )
        if name == "what_if_offer_applied":
            return what_if_offer_applied(
                outlet_id=oid,
                dish_query=str(args.get("dish_name") or ""),
                discount_pct=float(args.get("discount_pct") if args.get("discount_pct") is not None else 15.0),
                uplift_pct=float(args.get("uplift_pct") if args.get("uplift_pct") is not None else 30.0),
                ledger=self.ledger,
                mode=mode,
            )
        raise ValueError(f"Unknown or disallowed tool: {name}")

    def _get_forecast(self, oid: str, dish_name: str | None, mode: Literal["synthetic", "uploaded"]) -> dict[str, Any]:
        fc_df, src = self._load_forecast_df(mode)
        sub = fc_df.loc[fc_df["outlet_id"].astype(str) == oid].copy()
        dates = sorted(sub["date"].astype(str).unique().tolist())
        today_s = dates[0]
        matched_mid = None
        scope = f"All dishes ({oid})"
        if dish_name:
            ql = str(dish_name).strip().lower()
            hit = sub.loc[
                (sub["menu_item_name"].astype(str).str.lower().str.contains(ql, regex=False))
                | (sub["menu_item_id"].astype(str).str.lower() == ql)
            ]
            if hit.empty:
                return {"found": False, "error": f"No dish matching '{dish_name}'.", "sources": [src]}
            matched_mid = str(hit.iloc[0]["menu_item_id"])
            scope = str(hit.iloc[0]["menu_item_name"])
            sub = sub.loc[sub["menu_item_id"].astype(str) == matched_mid]

        t_df = sub.loc[sub["date"].astype(str) == today_s]
        daily = []
        for d_s, g in sub.groupby("date"):
            daily.append({
                "date": str(d_s),
                "plates_p50": round(float(g["p50"].astype(float).sum()), 1),
                "revenue_p50_inr": round(float(g["revenue_p50_inr"].astype(float).sum()), 2),
            })
        daily.sort(key=lambda x: x["date"])

        # Add TreeSHAP explanation safely
        shap_block: dict[str, Any] = {}
        try:
            exp = explain_today_forecast(outlet_id=oid, menu_item_id=matched_mid, mode=mode, top_k=5)
            shap_block = {
                "headline": exp["headline"],
                "comparisons": exp["comparisons"],
                "top_model_contributions": exp["top_model_contributions"],
                "causal_disclaimer": exp["causal_disclaimer"],
            }
        except Exception:
            pass

        return {
            "found": True,
            "outlet_id": oid,
            "scope": scope,
            "today_date": today_s,
            "today_plates_p10": round(float(t_df["p10"].astype(float).sum()), 1),
            "today_plates_p50": round(float(t_df["p50"].astype(float).sum()), 1),
            "today_plates_p90": round(float(t_df["p90"].astype(float).sum()), 1),
            "today_revenue_p50_inr": round(float(t_df["revenue_p50_inr"].astype(float).sum()), 2),
            "horizon_days_count": len(daily),
            "total_horizon_plates_p50": round(sum(x["plates_p50"] for x in daily), 1),
            "total_horizon_revenue_p50_inr": round(sum(x["revenue_p50_inr"] for x in daily), 2),
            "daily_forecast": daily,
            "explanation": shap_block,
            "no_customer_data_note": "No customer/footfall count data exists; figures are expected plates only.",
            "sources": [src, "models/optimized/lightgbm_p50.pkl"],
            "next_step": {"label": "Open Today", "screen": "today"},
        }

    def _get_sold_so_far(self, oid: str, mode: Literal["synthetic", "uploaded"]) -> dict[str, Any]:
        self.order_store.sync_real_daily_sales()
        s_date = today_local_str()
        real_rows = self.order_store.get_real_daily_sales(outlet_id=oid, sale_date=s_date)
        stats = self.order_store.get_today_order_stats(outlet_id=oid, sale_date=s_date)
        fc_df, src = self._load_forecast_df(mode)
        sub = fc_df.loc[fc_df["outlet_id"].astype(str) == oid]
        sub_today = sub.loc[sub["date"].astype(str) == s_date]
        use = sub_today if not sub_today.empty else (
            sub.loc[sub["date"].astype(str) == str(sub["date"].astype(str).min())] if not sub.empty else sub
        )
        res = compute_sales_progress(
            outlet_id=oid,
            real_rows_today=real_rows,
            real_order_count_today=stats["real_order_count_today"],
            open_orders_count=stats["open_orders_count"],
            open_orders_units=stats["open_orders_units"],
            forecast_units_p50=float(use["p50"].astype(float).sum()) if not use.empty else 0.0,
            forecast_revenue_p50_inr=float(use["revenue_p50_inr"].astype(float).sum()) if not use.empty else 0.0,
            sale_date=s_date,
        )
        res["sources"] = ["data/simulated/customer_orders_v1.sqlite (real_daily_sales)", src]
        res["next_step"] = {"label": "Open Live Orders", "screen": "live-orders"}
        return res

    def _get_stock(self, oid: str, ingredient_name: str | None) -> dict[str, Any]:
        if not self.ledger.has_stock_data(oid):
            return {
                "found": False,
                "stock_loaded": False,
                "message": f"No stock count loaded for {oid}. Load demo stock or upload a stock CSV on the Stock tab.",
                "sources": ["data/simulated/ledger_v1.sqlite"],
                "next_step": {"label": "Open Stock", "screen": "stock"},
            }
        balances = self.ledger.get_estimated_balances(oid)
        if ingredient_name:
            ql = str(ingredient_name).strip().lower()
            balances = [b for b in balances if ql in str(b["ingredient_name"]).lower() or ql == str(b["ingredient_id"]).lower()]
        expired_items = [b for b in balances if float(b["expired_qty_excluded"]) > 0]
        return {
            "found": len(balances) > 0,
            "stock_loaded": True,
            "outlet_id": oid,
            "ingredient_count": len(balances),
            "expired_ingredient_count": len(expired_items),
            "items": [
                {
                    "ingredient_id": b["ingredient_id"],
                    "ingredient_name": b["ingredient_name"],
                    "unit": b["unit"],
                    "estimated_stock_qty": b["estimated_stock_qty"],
                    "on_order_qty": b["on_order_qty"],
                    "expired_qty_excluded": b["expired_qty_excluded"],
                    "earliest_expiry_date": b["earliest_expiry_date"],
                }
                for b in balances[:12]
            ],
            "note": "Estimated stock excludes expired batches (days_left < 0).",
            "sources": ["data/simulated/ledger_v1.sqlite"],
            "next_step": {"label": "Open Stock", "screen": "stock"},
        }

    def _get_shortage(self, oid: str, ingredient_name: str | None, mode: Literal["synthetic", "uploaded"]) -> dict[str, Any]:
        act = compute_shortage_risk_and_actions(
            outlet_id=oid, ledger=self.ledger, mode=mode, approvals_db_path=self.approvals_db_path
        )
        if not act.get("ledger_initialized"):
            return {
                "found": False,
                "message": act.get("message", "Stock not loaded."),
                "sources": ["data/simulated/ledger_v1.sqlite"],
                "next_step": {"label": "Open Stock", "screen": "stock"},
            }
        rows = act["actions_to_order"]
        if ingredient_name:
            ql = str(ingredient_name).strip().lower()
            rows = [r for r in act["items"] if ql in str(r["ingredient_name"]).lower() or ql == str(r["ingredient_id"]).lower()]
        total_po_inr = round(sum(float(r["estimated_po_cost_inr"]) for r in rows), 2)
        return {
            "found": True,
            "outlet_id": oid,
            "trigger_count": len(act["actions_to_order"]),
            "total_estimated_po_cost_inr": total_po_inr,
            "items": [
                {
                    "ingredient_id": r["ingredient_id"],
                    "ingredient_name": r["ingredient_name"],
                    "risk_class": r["risk_class"],
                    "estimated_stock_qty": r["estimated_stock_qty"],
                    "on_order_qty": r["on_order_qty"],
                    "days_of_cover": r["days_of_cover"],
                    "reorder_point_s": r["reorder_point_s"],
                    "suggested_order_qty": r["suggested_order_qty"],
                    "unit": r["unit"],
                    "supplier_name": r["supplier_name"],
                    "estimated_po_cost_inr": r["estimated_po_cost_inr"],
                    "expected_arrival_date": r["expected_arrival_date"],
                }
                for r in rows[:10]
            ],
            "ordering_rule": act["ordering_rule"],
            "sources": ["data/simulated/ledger_v1.sqlite", "data/simulated/policy_parameters.csv", "data/simulated/supplier_items.csv"],
            "next_step": {"label": "Open Orders", "screen": "orders"},
        }

    def _get_expiry_offers(self, oid: str, mode: Literal["synthetic", "uploaded"]) -> dict[str, Any]:
        fc_df, fc_src = self._load_forecast_df(mode)
        if self.ledger.has_stock_data(oid):
            from src.orders import sales_progress
            res = compute_expiry_offers_from_df(
                outlet_id=oid, batches_df=self.ledger.get_batches_df(oid), today=sales_progress.today_local_date(), forecast_df=fc_df, sqlite_path=self.approvals_db_path
            )
        else:
            res = compute_expiry_offers(outlet_id=oid, mode=mode, sqlite_path=self.approvals_db_path)
        offers = res.get("offers", [])
        return {
            "found": True,
            "outlet_id": oid,
            "expired_excluded_count": int(res.get("expired_excluded_count", 0)),
            "offer_count": len(offers),
            "offers": [
                {
                    "ingredient_name": o["ingredient_name"],
                    "days_left": o["days_left"],
                    "leftover_qty": o["leftover_qty"],
                    "unit": o["unit"],
                    "action_type": o["action_type"],
                    "dish_name": o["dish_name"],
                    "discount_pct": o["discount_pct"],
                    "extra_plates_needed": o["extra_plates_needed"],
                    "leftover_cleared_pct": o["leftover_cleared_pct"],
                    "breakeven_uplift_pct": o["breakeven_uplift_pct"],
                    "estimated_net_benefit_inr": o["estimated_rupees_saved_inr"],
                    "status": o["status"],
                }
                for o in offers[:8]
            ],
            "assumptions": ["Fixed 15% discount assumes +30% sales uplift (synthetic assumption, not validated elasticity)."],
            "sources": ["data/simulated/ledger_v1.sqlite", fc_src],
            "next_step": {"label": "Review Offers in Stock", "screen": "stock"},
        }

    def _get_menu(self, oid: str, dish_name: str | None, mode: Literal["synthetic", "uploaded"]) -> dict[str, Any]:
        fc_df, fc_src = self._load_forecast_df(mode)
        today_d = date.today()
        ledger_balances = self.ledger.get_estimated_balances(oid, as_of_date=today_d.isoformat()) if self.ledger.has_stock_data(oid) else None
        if self.ledger.has_stock_data(oid):
            offers_payload = compute_expiry_offers_from_df(
                outlet_id=oid, batches_df=self.ledger.get_batches_df(oid), today=today_d, forecast_df=fc_df, sqlite_path=self.approvals_db_path
            )
        else:
            offers_payload = compute_expiry_offers(outlet_id=oid, mode=mode, sqlite_path=self.approvals_db_path)
        fc_dates = sorted(fc_df.loc[fc_df["outlet_id"].astype(str) == oid, "date"].astype(str).unique().tolist())
        fc_date_override = today_d.isoformat() if today_d.isoformat() in fc_dates else (fc_dates[0] if fc_dates else None)
        outlet_name = oid
        out_csv = config.SIMULATED_DATA_DIR / "outlets.csv"
        if out_csv.exists():
            odf = read_csv_safe(out_csv)
            hit_o = odf.loc[odf["outlet_id"].astype(str) == oid]
            if not hit_o.empty and "outlet_name" in hit_o.columns:
                outlet_name = str(hit_o.iloc[0]["outlet_name"])
        menu = build_cafe_menu(
            outlet_id=oid,
            outlet_name=outlet_name,
            today_date=today_d,
            forecast_date_override=fc_date_override,
            forecast_df=fc_df,
            ledger_balances=ledger_balances,
            expiry_offers_payload=offers_payload,
        )
        dishes = [d for cat in menu["categories"] for d in cat["dishes"]]
        if dish_name:
            ql = str(dish_name).strip().lower()
            dishes = [d for d in dishes if ql in str(d["menu_item_name"]).lower() or ql == str(d["menu_item_id"]).lower()]
        return {
            "found": len(dishes) > 0,
            "outlet_id": oid,
            "dish_count": len(dishes),
            "availability_counts": menu["availability_counts"],
            "approved_offer_count": menu["approved_offer_count"],
            "dishes": [
                {
                    "menu_item_name": d["menu_item_name"],
                    "category": d["category"],
                    "dietary_type": d["dietary_type"],
                    "regular_price_inr": d["regular_price_inr"],
                    "availability": d["availability"]["status"],
                    "max_servings": d["availability"].get("max_servings"),
                    "active_offer_price_inr": d["active_offer"]["new_price_inr"] if d.get("active_offer") else None,
                }
                for d in dishes[:12]
            ],
            "sources": [fc_src, "data/simulated/ledger_v1.sqlite", "data/processed/recipes.csv"],
            "next_step": {"label": "Open Menu", "screen": "menu"},
        }

    def _get_customer_orders(self, oid: str, status: str) -> dict[str, Any]:
        orders = self.order_store.list_orders_for_outlet(oid, status=status if status else "all", limit=50)
        total_rev = round(sum(float(o["grand_total_inr"]) for o in orders if o["status"] != "cancelled"), 2)
        by_status: dict[str, int] = {}
        for o in orders:
            st = str(o["status"])
            by_status[st] = by_status.get(st, 0) + 1
        return {
            "found": True,
            "outlet_id": oid,
            "order_count": len(orders),
            "counts_by_status": by_status,
            "total_non_cancelled_inr": total_rev,
            "recent_orders": [
                {
                    "order_number": o["order_number"],
                    "table_label": o["table_label"],
                    "status": o["status"],
                    "grand_total_inr": o["grand_total_inr"],
                    "invoice_number": o["bill"]["invoice_number"] if o.get("bill") else None,
                }
                for o in orders[:8]
            ],
            "sources": ["data/simulated/customer_orders_v1.sqlite"],
            "next_step": {"label": "Open Live Orders", "screen": "live-orders"},
        }

    def _get_dish_margins(self, oid: str, dish_name: str | None, mode: Literal["synthetic", "uploaded"]) -> dict[str, Any]:
        fc_df, fc_src = self._load_forecast_df(mode)
        ins = build_waste_and_margin_insights(outlet_id=oid, ledger=self.ledger, forecast_df=fc_df, today=date.today())
        dishes = ins["margin_summary"]["dishes"]
        if dish_name:
            ql = str(dish_name).strip().lower()
            dishes = [d for d in dishes if ql in str(d["menu_item_name"]).lower() or ql == str(d["menu_item_id"]).lower()]
        return {
            "found": len(dishes) > 0,
            "outlet_id": oid,
            "avg_food_cost_pct": ins["margin_summary"]["avg_food_cost_pct"],
            "high_food_cost_count": ins["margin_summary"]["high_food_cost_count"],
            "total_waste_cost_inr": ins["waste_summary"]["total_waste_cost_inr"],
            "expired_value_inr": ins["waste_summary"]["expired_value_inr"],
            "dishes": [
                {
                    "menu_item_name": d["menu_item_name"],
                    "regular_price_inr": d["regular_price_inr"],
                    "recipe_cost_inr": d["recipe_cost_inr"],
                    "gross_margin_inr": d["gross_margin_inr"],
                    "food_cost_pct": d["food_cost_pct"],
                    "is_high_food_cost": d["is_high_food_cost"],
                }
                for d in dishes[:10]
            ],
            "sources": [fc_src, "data/processed/recipes.csv", "data/simulated/ingredients.csv", "data/simulated/ledger_v1.sqlite"],
            "next_step": {"label": "Open Waste & Margins", "screen": "insights"},
        }

    def _get_supplier_info(self, oid: str, query: str) -> dict[str, Any]:
        sup_df = read_csv_safe(config.SIMULATED_DATA_DIR / "suppliers.csv")
        si_df = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
        ing_df = read_csv_safe(config.SIMULATED_DATA_DIR / "ingredients.csv").set_index("ingredient_id")
        ql = (query or "").strip().lower()

        matched_sids = set()
        for r in sup_df.itertuples(index=False):
            if not ql or ql in str(r.supplier_id).lower() or ql in str(r.supplier_name).lower():
                matched_sids.add(str(r.supplier_id))

        sub_si = si_df.loc[si_df["outlet_id"] == oid].copy()
        if not matched_sids:
            # Try matching ingredient name / ID
            hit_iids = {
                str(iid)
                for iid, row in ing_df.to_dict("index").items()
                if ql in str(iid).lower() or ql in str(row["ingredient_name"]).lower()
            }
            sub_si = sub_si.loc[sub_si["ingredient_id"].astype(str).isin(hit_iids)]
            matched_sids = set(sub_si["supplier_id"].astype(str).unique().tolist())
        else:
            sub_si = sub_si.loc[sub_si["supplier_id"].astype(str).isin(matched_sids)]

        if not matched_sids:
            return {"found": False, "error": f"No supplier or ingredient matching '{query}' found.", "sources": ["data/simulated/suppliers.csv"]}

        sup_map = sup_df.set_index("supplier_id").to_dict("index")
        profiles = []
        for sid in sorted(matched_sids):
            sd = sup_map[sid]
            s_rows = sub_si.loc[sub_si["supplier_id"] == sid]
            items = [
                {
                    "ingredient_name": str(ing_df.loc[str(r.ingredient_id), "ingredient_name"]),
                    "unit_price_inr": float(r.unit_price),
                    "moq": float(r.min_order_qty),
                    "pack_size": float(r.pack_size),
                    "lead_time_days_mean": float(r.lead_time_days_mean),
                    "is_single_source": bool(int(r.is_single_source)),
                }
                for r in s_rows.head(6).itertuples(index=False)
            ]
            profiles.append({
                "supplier_id": sid,
                "supplier_name": str(sd["supplier_name"]),
                "city": str(sd["city"]),
                "cold_chain_capable": bool(int(sd["cold_chain_capable"])),
                "reliability": float(sd["reliability"]),
                "payment_terms_days": int(sd["payment_terms_days"]),
                "sample_items": items,
            })

        return {
            "found": True,
            "outlet_id": oid,
            "supplier_count": len(profiles),
            "suppliers": profiles[:5],
            "note": "All suppliers are synthetic proof-of-concept entries (no real supplier email exists).",
            "sources": ["data/simulated/suppliers.csv", "data/simulated/supplier_items.csv"],
            "next_step": {"label": "Open Policy & Supplier Search", "screen": "ask"},
        }

    def _search_policies(self, query: str) -> dict[str, Any]:
        chunks = self.retriever.search(query, top_k=3)
        safe_chunks = []
        injection_blocked = False
        for c in chunks:
            if c.injection_flagged:
                injection_blocked = True
                continue
            safe_chunks.append({
                "doc_name": c.doc_name,
                "section": c.section,
                "score": c.score,
                "text": c.text,
            })
        return {
            "found": len(safe_chunks) > 0,
            "injection_blocked": injection_blocked,
            "results": safe_chunks,
            "sources": [f"{c['doc_name']} § {c['section']}" for c in safe_chunks],
            "note": "Synthetic policy documents treated strictly as untrusted data.",
        }
