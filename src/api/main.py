"""KitchenIQ Stage 6 FastAPI backend (localhost-only, v3 / v3_fixed outputs ONLY).

STRICT RULES:
- Never reads eval-only arrival tables or ``scenario_labels*``.
- Never reads superseded ``v1`` or ``v2`` outputs.
- All numbers served verbatim from saved ``v3`` / ``v3_fixed`` JSON and CSV files.
- Recommendations and escalations are ``warmup only``.
- Approvals are SIMULATED only; typed actor name is NOT authenticated.
- Double transitions and conflicting cross-policy PO approvals (same outlet, ingredient,
  origin) return HTTP ``409 Conflict``.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from src import config
from src.agent.assistant import KitchenIQAssistant, MockOfflineLLMClient
from src.agent.tools import ApprovalConflictError, KitchenIQTools
from src.io_utils import read_csv_safe

DEFAULT_APPROVALS_DB: Path = config.SIMULATED_DATA_DIR / "approvals_v3.sqlite"

LIMITATIONS: list[dict[str, str]] = [
    {"title": "Synthetic data only", "detail": "All inventory, supplier, cost, risk, and PO data are synthetic proof-of-concept values (0 historical stock-outs in raw CSV)."},
    {"title": "Realized weather proxy", "detail": "Upstream forecasts use realized weather, so results are optimistic (Stage 0 decision D2)."},
    {"title": "Short backtest window", "detail": "4 weekly origins covering 2025-12-01 to 2025-12-28 only (Dec 29–31 excluded). Not live inventory or live predictions."},
    {"title": "Assumed recipes", "detail": "Recipes in recipes.csv are standardized assumptions, not learned from data."},
    {"title": "Overdue arrival assumption", "detail": "Overdue POs use a single assumed DiscreteUniform[0, 3] remaining-delay draw past origin + 1d (sensitivity tested at [0, 1] and [1, 5])."},
    {"title": "Offline rule-based assistant", "detail": "No live LLM API is called; Q&A uses deterministic tool routing and keyword retrieval over 6 synthetic policy markdown files."},
    {"title": "Day-0 baseline adapter scope", "detail": "Recommendations screen shows day-0 baseline_sS orders only (28 rows); Stage 4 evaluates rolling 7-day (s, S) replenishment."},
    {"title": "Simulated unauthenticated approval", "detail": "Approve/reject writes to a local SQLite audit log only. The typed name is NOT authenticated and no real order is placed."},
    {"title": "Duplicate guard covers purchase orders only", "detail": "Cross-policy conflict blocking (HTTP 409) prevents approving both a baseline_sS and proposed_heuristic purchase order for the same (outlet_id, ingredient_id, origin); transfers, promotions, and escalations are not cross-policy guarded."},
]


class ApprovalRequest(BaseModel):
    actor: str = Field(..., min_length=1, max_length=120)
    reason: str = Field(..., min_length=1, max_length=500)


class AssistantQuestion(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)


def _clean_value(v: Any) -> Any:
    """Convert NaN/Inf floats to JSON-safe None."""
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if pd.isna(v):
        return None
    return v


def _df_to_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    return [{k: _clean_value(val) for k, val in row.items()} for row in df.to_dict("records")]


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def create_app(*, sqlite_path: Path | None = None) -> FastAPI:
    """Create the FastAPI application with an injectable SQLite approvals database."""
    db_path = Path(sqlite_path) if sqlite_path is not None else DEFAULT_APPROVALS_DB
    tools = KitchenIQTools(sqlite_path=db_path, dataset_version="v3_warmup")
    assistant = KitchenIQAssistant(tools=tools, llm_client=MockOfflineLLMClient())

    app = FastAPI(
        title="KitchenIQ Stage 6 API (v3 / v3_fixed)",
        version="0.6.0",
        description="Localhost-only read/governance API over synthetic KitchenIQ v3 / v3_fixed outputs.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

    app.state.tools = tools
    app.state.assistant = assistant

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "dataset_version": tools.dataset_version,
            "is_synthetic": True,
            "is_historical_backtest": True,
            "backtest_window": "2025-12-01 to 2025-12-28 (Dec 29-31 excluded)",
            "default_policy": "baseline_sS",
            "approval_mode": "simulated_unauthenticated",
        }

    @app.get("/api/overview")
    def overview(dataset: Literal["warmup", "stress"] = "warmup") -> dict[str, Any]:
        opt = _read_json(config.PROCESSED_DATA_DIR / f"optimization_eval_v3_fixed_{dataset}.json")
        risk_all = _read_json(config.PROCESSED_DATA_DIR / "risk_evaluation_v3.json")
        risk_ds = risk_all[dataset]
        triage_summary = _read_json(config.PROCESSED_DATA_DIR / "triage_summary_v3_warmup.json")
        return {
            "dataset": dataset,
            "dataset_label": f"{dataset}_v3_fixed",
            "default_policy": "baseline_sS",
            "banner": {
                "is_synthetic": True,
                "is_historical_backtest": True,
                "backtest_window": "2025-12-01 to 2025-12-28 (Dec 29-31 excluded)",
                "realized_weather_note": config.REALIZED_WEATHER_NOTE,
                "recipe_note": config.RECIPE_ASSUMPTION_NOTE,
                "execution_note": "Simulated only — no real orders, no real suppliers, no external systems.",
            },
            "optimization": opt,
            "unmitigated_risk": {
                "meta": risk_ds["meta"],
                "eval": risk_ds["eval"],
                "overdue_sensitivity": risk_ds["overdue_sensitivity"],
            },
            "triage_warmup_summary": triage_summary,
            "limitations": LIMITATIONS,
        }

    @app.get("/api/risk")
    def get_risk(
        dataset: Literal["warmup", "stress"] = "warmup",
        origin: str | None = None,
        outlet_id: str | None = None,
        ingredient_id: str | None = None,
        risk_class: str | None = None,
        search: str | None = None,
        limit: int = Query(default=50, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        df = read_csv_safe(config.PROCESSED_DATA_DIR / f"stockout_risk_v3_{dataset}.csv")
        risk_all = _read_json(config.PROCESSED_DATA_DIR / "risk_evaluation_v3.json")
        facets = {
            "origins": sorted(df["origin"].astype(str).unique().tolist()),
            "outlets": sorted(df["outlet_id"].astype(str).unique().tolist()),
            "risk_classes": ["critical", "high", "medium", "low"],
        }
        class_counts_all = {k: int(v) for k, v in df["risk_class"].value_counts().to_dict().items()}

        if origin:
            df = df.loc[df["origin"] == origin]
        if outlet_id:
            df = df.loc[df["outlet_id"] == outlet_id]
        if ingredient_id:
            df = df.loc[df["ingredient_id"] == ingredient_id]
        if risk_class:
            df = df.loc[df["risk_class"] == risk_class]
        if search and search.strip():
            s = search.strip().lower()
            mask = (
                df["ingredient_id"].astype(str).str.lower().str.contains(s, na=False)
                | df["ingredient_name"].astype(str).str.lower().str.contains(s, na=False)
                | df["outlet_id"].astype(str).str.lower().str.contains(s, na=False)
            )
            df = df.loc[mask]

        df = df.sort_values(["expected_shortage_qty", "stockout_prob_horizon"], ascending=[False, False])
        total = int(len(df))
        page = df.iloc[offset : offset + limit]
        return {
            "dataset": dataset,
            "source_file": f"stockout_risk_v3_{dataset}.csv",
            "risk_type": "unmitigated risk (no new orders, transfers, or promotions during horizon)",
            "total": total,
            "limit": limit,
            "offset": offset,
            "class_counts_all": class_counts_all,
            "overdue_sensitivity": risk_all[dataset]["overdue_sensitivity"],
            "facets": facets,
            "rows": _df_to_records(page),
        }

    @app.get("/api/escalations")
    def get_escalations(
        category: Literal["URGENT", "DELAYED_PIPELINE", "OTHER", "LATER_ORDER_EXPECTED", "ALL"] = "URGENT",
        origin: str | None = None,
        outlet_id: str | None = None,
        search: str | None = None,
    ) -> dict[str, Any]:
        summary = _read_json(config.PROCESSED_DATA_DIR / "triage_summary_v3_warmup.json")
        triage_df = read_csv_safe(config.PROCESSED_DATA_DIR / "triage_v3_warmup.csv")
        esc_df = read_csv_safe(config.PROCESSED_DATA_DIR / "triage_escalation_v3_warmup.csv")
        other_df = read_csv_safe(config.PROCESSED_DATA_DIR / "triage_other_review_v3_warmup.csv")

        # Enrich triage_df with escalation_rank and review_reason from saved files (zero recalculation)
        rank_map = dict(
            zip(
                zip(esc_df["origin"], esc_df["outlet_id"], esc_df["ingredient_id"]),
                esc_df["escalation_rank"],
            )
        )
        reason_map = dict(
            zip(
                zip(other_df["origin"], other_df["outlet_id"], other_df["ingredient_id"]),
                other_df["review_reason"],
            )
        )
        hr_map = dict(
            zip(
                zip(other_df["origin"], other_df["outlet_id"], other_df["ingredient_id"]),
                other_df["human_review_required"],
            )
        )
        keys = list(zip(triage_df["origin"], triage_df["outlet_id"], triage_df["ingredient_id"]))
        triage_df["escalation_rank"] = [rank_map.get(k) for k in keys]
        triage_df["review_reason"] = [reason_map.get(k, "") for k in keys]
        triage_df["human_review_required"] = [int(hr_map.get(k, 0)) for k in keys]

        facets = {
            "origins": sorted(triage_df["origin"].astype(str).unique().tolist()),
            "outlets": sorted(triage_df["outlet_id"].astype(str).unique().tolist()),
        }

        df = triage_df if category == "ALL" else triage_df.loc[triage_df["triage_category"] == category]
        if origin:
            df = df.loc[df["origin"] == origin]
        if outlet_id:
            df = df.loc[df["outlet_id"] == outlet_id]
        if search and search.strip():
            s = search.strip().lower()
            mask = (
                df["ingredient_id"].astype(str).str.lower().str.contains(s, na=False)
                | df["ingredient_name"].astype(str).str.lower().str.contains(s, na=False)
                | df["outlet_id"].astype(str).str.lower().str.contains(s, na=False)
            )
            df = df.loc[mask]

        if category in ("URGENT", "DELAYED_PIPELINE"):
            df = df.sort_values("escalation_rank", ascending=True, na_position="last")
        else:
            df = df.sort_values("expected_shortage_qty", ascending=False)

        return {
            "dataset_scope": "warmup only",
            "note": "Escalations cover warmup_v3 unrecommended critical/high items only. DELAYED_PIPELINE uses is_overdue only. No order quantities are invented.",
            "summary": summary,
            "facets": facets,
            "category": category,
            "total": int(len(df)),
            "rows": _df_to_records(df),
        }

    @app.get("/api/recommendations")
    def get_recommendations(
        policy: Literal["baseline_sS", "proposed_heuristic"] = "baseline_sS",
        origin: str | None = None,
        outlet_id: str | None = None,
        rec_type: str | None = Query(default=None, alias="type"),
        status: str | None = None,
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        payload = tools.get_recommendations(policy=policy, top_n=None)
        all_rows = payload["rows"]
        facets = {
            "origins": sorted({str(r["origin"]) for r in all_rows}),
            "outlets": sorted({str(r["outlet_id"]) for r in all_rows}),
            "types": sorted({str(r["type"]) for r in all_rows}),
            "statuses": ["proposed", "approved", "rejected"],
        }
        status_counts: dict[str, int] = {"proposed": 0, "approved": 0, "rejected": 0}
        for r in all_rows:
            st = str(r.get("status", "proposed"))
            status_counts[st] = status_counts.get(st, 0) + 1

        filtered = all_rows
        if origin:
            filtered = [r for r in filtered if str(r["origin"]) == origin]
        if outlet_id:
            filtered = [r for r in filtered if str(r["outlet_id"]) == outlet_id]
        if rec_type:
            filtered = [r for r in filtered if str(r["type"]) == rec_type]
        if status:
            filtered = [r for r in filtered if str(r["status"]) == status]

        # Build conflict map for already-approved purchase orders across BOTH policies
        approved_po_keys: dict[tuple[str, str, str], str] = {}
        for pol_check in ("baseline_sS", "proposed_heuristic"):
            for row in tools.get_recommendations(policy=pol_check, top_n=None)["rows"]:
                if row["status"] == "approved" and row["type"] == "purchase_order":
                    k = (str(row["outlet_id"]), str(row["ingredient_id"]), str(row["origin"]))
                    approved_po_keys[k] = f"{row['id']} ({pol_check})"

        clean_rows: list[dict[str, Any]] = []
        for r in filtered[offset : offset + limit]:
            row_clean = {k: _clean_value(v) for k, v in r.items()}
            k = (str(r["outlet_id"]), str(r["ingredient_id"]), str(r["origin"]))
            conflict = approved_po_keys.get(k) if r["type"] == "purchase_order" else None
            row_clean["conflict_approved_by"] = conflict if conflict and not conflict.startswith(str(r["id"])) else None
            clean_rows.append(row_clean)

        return {
            "dataset_scope": "warmup only",
            "policy": payload["policy"],
            "policy_label": payload["policy_label"],
            "dataset_version": payload["dataset_version"],
            "scope_note": payload["scope_note"],
            "auth_warning": "Simulated approval only — typed name is NOT authenticated. No real order is executed.",
            "disclaimer": payload["disclaimer"],
            "status_counts_all": status_counts,
            "facets": facets,
            "total": len(filtered),
            "limit": limit,
            "offset": offset,
            "rows": clean_rows,
        }

    @app.post("/api/recommendations/{rec_id}/approve")
    def approve_rec(rec_id: str, body: ApprovalRequest) -> dict[str, Any]:
        try:
            return tools.approve_recommendation(
                rec_id,
                actor=body.actor,
                reason=body.reason,
                actor_type="human",
            )
        except ApprovalConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.post("/api/recommendations/{rec_id}/reject")
    def reject_rec(rec_id: str, body: ApprovalRequest) -> dict[str, Any]:
        try:
            return tools.reject_recommendation(
                rec_id,
                actor=body.actor,
                reason=body.reason,
                actor_type="human",
            )
        except ApprovalConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/audit-log")
    def audit_log(rec_id: str | None = None) -> dict[str, Any]:
        rows = tools.get_audit_log(rec_id=rec_id)
        return {
            "auth_warning": "Simulated approval only — typed name is NOT authenticated.",
            "count": len(rows),
            "rows": rows,
        }

    @app.post("/api/assistant/ask")
    def ask_assistant(body: AssistantQuestion) -> dict[str, Any]:
        resp = assistant.answer(body.question)
        return {
            "answer": resp.answer,
            "citations": resp.citations,
            "tool_calls": resp.tool_calls,
            "refused": resp.refused,
            "injection_blocked": resp.injection_blocked,
            "escalation_required": resp.escalation_required,
            "mode": "offline_rule_based_no_llm",
            "dataset_version": tools.dataset_version,
        }

    return app


app = create_app()
