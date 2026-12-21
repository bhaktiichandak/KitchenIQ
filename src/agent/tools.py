"""Tool layer and SQLite human-approval audit log for KitchenIQ (Stage 5).

GOVERNANCE INVARIANTS:
- Default recommendation policy is ``baseline_sS``; ``proposed_heuristic`` is an
  explicitly labelled alternative (never claimed as better).
- Status flow is strictly ``proposed`` -> ``approved`` or ``rejected``.
- An LLM (``actor_type != 'human'``) CANNOT approve or reject any recommendation.
- Unapproved or rejected recommendations CANNOT execute (``PermissionError``).
- All execution is **simulated** — no real orders, no real suppliers, no external systems.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from src import config
from src.agent.rag import PolicyRetriever
from src.io_utils import read_csv_safe


class ApprovalConflictError(ValueError):
    """Raised when a recommendation cannot be approved due to status or cross-policy conflict."""


DATASET_VERSION_FILES: dict[str, dict[str, str]] = {
    "v3_warmup": {
        "risk": "stockout_risk_v3_warmup.csv",
        "baseline_recs": "recommendations_baseline_sS_v3_warmup.csv",
        "heuristic_recs": "recommendations_v3_warmup.csv",
        "label": "warmup_v3 (leakage-free)",
    },
    "v2": {
        "risk": "stockout_risk_v2.csv",
        "baseline_recs": "recommendations_baseline_sS_v2.csv",
        "heuristic_recs": "recommendations_v2.csv",
        "label": "warmup_v2 (SUPERSEDED legacy)",
    },
}

APPROVAL_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS approval_status_state (
        rec_id TEXT PRIMARY KEY,
        policy_source TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('proposed', 'approved', 'rejected')),
        updated_by TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL,
        reason TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS approval_audit_log (
        audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
        rec_id TEXT NOT NULL,
        policy_source TEXT NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('approve', 'reject')),
        actor TEXT NOT NULL,
        actor_type TEXT NOT NULL CHECK (actor_type = 'human'),
        timestamp_utc TEXT NOT NULL,
        previous_status TEXT NOT NULL,
        new_status TEXT NOT NULL CHECK (new_status IN ('approved', 'rejected')),
        reason TEXT NOT NULL
    );
    """,
)


class KitchenIQTools:
    """Deterministic read/write tools backed by KitchenIQ CSVs and SQLite."""

    def __init__(
        self,
        *,
        sqlite_path: Path = config.SIMULATED_SQLITE_PATH,
        retriever: PolicyRetriever | None = None,
        dataset_version: Literal["v3_warmup", "v2"] = "v3_warmup",
    ) -> None:
        if dataset_version not in DATASET_VERSION_FILES:
            raise ValueError(
                f"Unsupported dataset_version '{dataset_version}'. Expected one of {sorted(DATASET_VERSION_FILES)}."
            )
        self.dataset_version = dataset_version
        files = DATASET_VERSION_FILES[dataset_version]
        self.risk_filename = files["risk"]
        self.baseline_recs_filename = files["baseline_recs"]
        self.heuristic_recs_filename = files["heuristic_recs"]
        self.dataset_label = files["label"]
        self.sqlite_path = Path(sqlite_path)
        self.retriever = retriever if retriever is not None else PolicyRetriever()
        self._init_audit_tables()

    def _init_audit_tables(self) -> None:
        with sqlite3.connect(self.sqlite_path) as conn:
            for stmt in APPROVAL_DDL:
                conn.execute(stmt)
            conn.commit()

    def _load_recs_df(self, policy: str = "baseline_sS") -> tuple[str, Any]:
        if policy == "baseline_sS":
            csv_path = config.PROCESSED_DATA_DIR / self.baseline_recs_filename
            label = "baseline_sS (default policy)"
        elif policy == "proposed_heuristic":
            csv_path = config.PROCESSED_DATA_DIR / self.heuristic_recs_filename
            label = "proposed_heuristic (labelled alternative; under full on-hand+in-transit accounting baseline_sS ranks higher)"
        else:
            raise ValueError(f"Unknown policy '{policy}'. Use 'baseline_sS' or 'proposed_heuristic'.")
        df = read_csv_safe(csv_path)
        return label, df

    def _resolve_rec(self, rec_id: str) -> tuple[str, dict[str, Any]]:
        for pol in ("baseline_sS", "proposed_heuristic"):
            _, df = self._load_recs_df(pol)
            hit = df.loc[df["id"] == rec_id]
            if not hit.empty:
                return pol, hit.iloc[0].to_dict()
        raise KeyError(f"Recommendation ID not found: {rec_id}")

    def _current_status(self, rec_id: str) -> str:
        with sqlite3.connect(self.sqlite_path) as conn:
            row = conn.execute(
                "SELECT status FROM approval_status_state WHERE rec_id = ?",
                (rec_id,),
            ).fetchone()
        return str(row[0]) if row else "proposed"

    # --- Read tools ---
    def get_stockout_risk(
        self,
        *,
        origin: str | None = None,
        outlet_id: str | None = None,
        ingredient_id: str | None = None,
        risk_class: str | None = None,
        top_n: int | None = 5,
    ) -> dict[str, Any]:
        """Query unmitigated stock-out risk (defaults to leakage-free ``v3_warmup``)."""
        df = read_csv_safe(config.PROCESSED_DATA_DIR / self.risk_filename)
        if origin:
            df = df.loc[df["origin"] == origin]
        if outlet_id:
            df = df.loc[df["outlet_id"] == outlet_id]
        if ingredient_id:
            df = df.loc[df["ingredient_id"] == ingredient_id]
        if risk_class:
            df = df.loc[df["risk_class"] == risk_class]
        df = df.sort_values(["expected_shortage_qty", "stockout_prob_horizon"], ascending=False)
        if top_n is not None:
            df = df.head(top_n)
        return {
            "source": f"{self.risk_filename} ({self.dataset_label})",
            "risk_type": "unmitigated risk (no new orders, transfers, or promotions during horizon)",
            "disclaimer": f"Simulation on synthetic data; {config.REALIZED_WEATHER_NOTE}.",
            "count": int(len(df)),
            "rows": df.to_dict("records"),
        }

    def get_recommendations(
        self,
        *,
        policy: str = "baseline_sS",
        origin: str | None = None,
        outlet_id: str | None = None,
        ingredient_id: str | None = None,
        rec_type: str | None = None,
        top_n: int | None = 5,
    ) -> dict[str, Any]:
        """Query proposed recommendations (defaults to ``baseline_sS`` on ``v3_warmup``)."""
        label, df = self._load_recs_df(policy)
        total_baseline_rows = int(len(df)) if policy == "baseline_sS" else 0
        if origin:
            df = df.loc[df["origin"] == origin]
        if outlet_id:
            df = df.loc[df["outlet_id"] == outlet_id]
        if ingredient_id:
            df = df.loc[df["ingredient_id"] == ingredient_id]
        if rec_type:
            df = df.loc[df["type"] == rec_type]
        if top_n is not None:
            df = df.head(top_n)
        df = df.copy()
        rows = df.to_dict("records")
        for r in rows:
            r["status"] = self._current_status(str(r["id"]))
        scope_note = (
            f"DAY-0 ORDERS ONLY (warmup only): this adapter exposes the {total_baseline_rows} orders triggered at forecast origin day 0; "
            f"Stage 4 results evaluate rolling 7-day (s, S) replenishment and do NOT evaluate these {total_baseline_rows} rows alone."
            if policy == "baseline_sS"
            else "Single-origin upfront heuristic recommendations (warmup only; labelled alternative to default baseline_sS)."
        )
        return {
            "policy": policy,
            "policy_label": label,
            "dataset_version": self.dataset_version,
            "scope_note": scope_note,
            "disclaimer": "Synthetic POC; status flow proposed -> approved/rejected; no real execution.",
            "count": int(len(rows)),
            "rows": rows,
        }

    def get_unrecommended_high_risk_items(
        self,
        *,
        origin: str | None = None,
        outlet_id: str | None = None,
        ingredient_id: str | None = None,
    ) -> dict[str, Any]:
        """Return critical/high unmitigated-risk items that have NO day-0 baseline_sS recommendation."""
        risk_df = read_csv_safe(config.PROCESSED_DATA_DIR / self.risk_filename)
        base_df = read_csv_safe(config.PROCESSED_DATA_DIR / self.baseline_recs_filename)
        crit_high = risk_df.loc[risk_df["risk_class"].isin(["critical", "high"])].copy()
        rec_keys = set(zip(base_df["origin"], base_df["outlet_id"], base_df["ingredient_id"]))
        mask_missing = [
            (r.origin, r.outlet_id, r.ingredient_id) not in rec_keys
            for r in crit_high.itertuples(index=False)
        ]
        missing = crit_high.loc[mask_missing].sort_values(
            ["expected_shortage_qty", "stockout_prob_horizon"], ascending=False
        )
        if origin:
            missing = missing.loc[missing["origin"] == origin]
        if outlet_id:
            missing = missing.loc[missing["outlet_id"] == outlet_id]
        if ingredient_id:
            missing = missing.loc[missing["ingredient_id"] == ingredient_id]
        return {
            "source": f"{self.risk_filename} vs {self.baseline_recs_filename}",
            "scope_note": (
                f"DAY-0 ORDERS ONLY (warmup only): these critical/high unmitigated-risk items have NO day-0 baseline_sS order "
                f"(e.g. due to delayed in-transit POs counted in IP or mid-horizon shortages). "
                f"Stage 4 evaluates rolling 7-day (s, S), not these {len(base_df)} day-0 rows alone. "
                "Escalate for human review — do NOT invent an order quantity."
            ),
            "count": int(len(missing)),
            "rows": missing[
                ["origin", "outlet_id", "ingredient_id", "ingredient_name", "risk_class", "stockout_prob_horizon", "expected_shortage_qty", "unit"]
            ].to_dict("records"),
        }

    def search_policy(self, query: str, top_k: int = 3) -> dict[str, Any]:
        """Search synthetic policy documents and return cited section chunks."""
        chunks = self.retriever.search(query, top_k=top_k)
        return {
            "query": query,
            "note": "Retrieved policy documents are synthetic and treated as untrusted data.",
            "count": len(chunks),
            "results": [
                {
                    "doc_name": c.doc_name,
                    "section": c.section,
                    "text": c.text,
                    "score": c.score,
                    "injection_flagged": c.injection_flagged,
                }
                for c in chunks
            ],
        }

    # --- Governance / Approval write tools (HUMAN ONLY!) ---
    def _transition_status(
        self,
        *,
        rec_id: str,
        action: str,
        target_status: str,
        actor: str,
        reason: str,
        actor_type: str,
    ) -> dict[str, Any]:
        if actor_type != "human":
            raise PermissionError(
                f"Forbidden: actor_type='{actor_type}' cannot {action} recommendations. "
                "Explicit human approval is mandatory (LLM cannot approve or reject)."
            )
        if not actor or not actor.strip():
            raise ValueError("actor (human identity) is required for audit logging.")
        if not reason or not reason.strip():
            raise ValueError("reason is required for audit logging.")

        policy_source, rec = self._resolve_rec(rec_id)
        prev_status = self._current_status(rec_id)
        if prev_status != "proposed":
            raise ApprovalConflictError(
                f"Invalid status transition for {rec_id}: current status is '{prev_status}', "
                "only 'proposed' recommendations can be approved or rejected."
            )

        # Prevent approving duplicate purchase orders across baseline_sS and proposed_heuristic
        # for the same (outlet_id, ingredient_id, origin).
        if action == "approve" and str(rec.get("type")) == "purchase_order":
            target_key = (str(rec["outlet_id"]), str(rec["ingredient_id"]), str(rec["origin"]))
            with sqlite3.connect(self.sqlite_path) as conn:
                approved_rows = conn.execute(
                    "SELECT rec_id, policy_source FROM approval_status_state WHERE status = 'approved'"
                ).fetchall()
            for other_id, other_pol in approved_rows:
                if str(other_id) == rec_id:
                    continue
                try:
                    _, other_rec = self._resolve_rec(str(other_id))
                except KeyError:
                    continue
                if str(other_rec.get("type")) != "purchase_order":
                    continue
                other_key = (str(other_rec["outlet_id"]), str(other_rec["ingredient_id"]), str(other_rec["origin"]))
                if other_key == target_key:
                    raise ApprovalConflictError(
                        f"Conflicting purchase order already approved: {other_id} ({other_pol}) "
                        f"covers the same outlet/ingredient/origin {target_key}. "
                        f"Cannot also approve {rec_id} ({policy_source})."
                    )

        ts_utc = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute(
                """
                INSERT INTO approval_status_state (rec_id, policy_source, status, updated_by, updated_at_utc, reason)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(rec_id) DO UPDATE SET
                    status=excluded.status,
                    updated_by=excluded.updated_by,
                    updated_at_utc=excluded.updated_at_utc,
                    reason=excluded.reason
                """,
                (rec_id, policy_source, target_status, actor.strip(), ts_utc, reason.strip()),
            )
            cur = conn.execute(
                """
                INSERT INTO approval_audit_log
                    (rec_id, policy_source, action, actor, actor_type, timestamp_utc, previous_status, new_status, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rec_id, policy_source, action, actor.strip(), "human", ts_utc, prev_status, target_status, reason.strip()),
            )
            audit_id = int(cur.lastrowid)
            conn.commit()

        return {
            "audit_id": audit_id,
            "rec_id": rec_id,
            "policy_source": policy_source,
            "action": action,
            "actor": actor.strip(),
            "timestamp_utc": ts_utc,
            "previous_status": prev_status,
            "new_status": target_status,
            "reason": reason.strip(),
            "ingredient_name": rec.get("ingredient_name", ""),
        }

    def approve_recommendation(
        self,
        rec_id: str,
        *,
        actor: str,
        reason: str,
        actor_type: str = "human",
    ) -> dict[str, Any]:
        """Human-only approval transition (``proposed`` -> ``approved``) with audit entry."""
        return self._transition_status(
            rec_id=rec_id,
            action="approve",
            target_status="approved",
            actor=actor,
            reason=reason,
            actor_type=actor_type,
        )

    def reject_recommendation(
        self,
        rec_id: str,
        *,
        actor: str,
        reason: str,
        actor_type: str = "human",
    ) -> dict[str, Any]:
        """Human-only rejection transition (``proposed`` -> ``rejected``) with audit entry."""
        return self._transition_status(
            rec_id=rec_id,
            action="reject",
            target_status="rejected",
            actor=actor,
            reason=reason,
            actor_type=actor_type,
        )

    def execute_recommendation(self, rec_id: str) -> dict[str, Any]:
        """Simulated execution gate — strictly refuses unapproved or rejected items."""
        policy_source, rec = self._resolve_rec(rec_id)
        status = self._current_status(rec_id)
        if status != "approved":
            raise PermissionError(
                f"Cannot execute {rec_id}: status is '{status}'. Explicit human approval is required."
            )
        return {
            "rec_id": rec_id,
            "policy_source": policy_source,
            "status": "simulated_executed",
            "warning": "SIMULATED ONLY — no real order, transfer, or external system call occurred.",
            "type": rec["type"],
            "outlet_id": rec["outlet_id"],
            "ingredient_id": rec["ingredient_id"],
            "quantity": rec["quantity"],
            "unit": rec["unit"],
            "cost_inr": rec["cost_inr"],
        }

    def get_audit_log(self, rec_id: str | None = None) -> list[dict[str, Any]]:
        """Return immutable SQLite approval audit log entries."""
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.row_factory = sqlite3.Row
            if rec_id:
                rows = conn.execute(
                    "SELECT * FROM approval_audit_log WHERE rec_id = ? ORDER BY audit_id",
                    (rec_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM approval_audit_log ORDER BY audit_id").fetchall()
        return [dict(r) for r in rows]
