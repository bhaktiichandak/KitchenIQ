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
import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src import config
from src.agent.assistant import KitchenIQAssistant, MockOfflineLLMClient
from src.agent.manager_assistant.provider import check_configured_model_exists
from src.agent.manager_assistant.runner import AssistantRateLimitError, ManagerAssistantRunner
from src.agent.manager_assistant.tools import ManagerAssistantToolbox
from src.agent.po_email_agent import get_llm_status
from src.agent.tools import ApprovalConflictError, KitchenIQTools
from src.env_loader import load_local_env
from src.lifecycle import config as lc_config
from src.lifecycle.registry import get_active_pointer, list_versions
from src.town.overview import build_town_overview
from src.town.seed_town_demo import seed_town_demo_ledger
from src.transfers.evaluate import run_benefit_simulations
from src.transfers.monte_carlo import run_monte_carlo_transfer_eval
from src.transfers.policy import load_ingredient_meta, load_transfer_routes
from src.transfers.store import TransferConflictError, TransferStore, TransferValidationError
from src.transfers.suggestions import generate_transfer_suggestions
from src.intraday.config import DEFAULT_INTRADAY_DB
from src.intraday.demo import seed_demo_day
from src.intraday.planner import compute_intraday_replan, load_day_forecast_df
from src.intraday.store import IntradayStore
from src.uncertainty.confidence import get_live_confidence_bundle
from src.uncertainty.newsvendor import build_outlet_critical_ratio_plan

load_local_env()
from src.auth.store import (
    DEFAULT_AUTH_DB,
    SESSION_COOKIE_NAME,
    SESSION_TTL_HOURS,
    AuthError,
    AuthStore,
    AuthUser,
    RateLimitError,
    Role,
    cookie_secure_flag,
)
from src.forecasting.expiry_offers import (
    OfferDecisionConflictError,
    compute_expiry_offers,
    record_offer_decision,
    set_offer_customer_label,
)
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.forecasting.live_engine import EXTENDED_UPLOADED_DIR, UPLOADED_STOCK_CSV
from src.forecasting.uploads import (
    validate_and_save_calendar_csv,
    validate_and_save_sales_csv,
    validate_and_save_stock_csv,
)
from src.forecasting.explain_today import answer_manager_qa, explain_today_forecast
from src.forecasting.insights import build_waste_and_margin_insights
from src.forecasting.menu import build_cafe_menu, build_customer_menu
from src.io_utils import read_csv_safe
from src.ledger.seed_demo_ledger import seed_demo_opening_count
from src.ledger.shortage_risk import compute_expiry_offers_from_df, compute_shortage_risk_and_actions
from src.ledger.stock_ledger import DEFAULT_LEDGER_DB, StockLedger
from src.ledger.supplier_emails import (
    DRY_RUN_NOTICE,
    SUPPLIER_REPLIES_NOTICE,
    EmailApprovalRequiredError,
    EmailConflictError,
    SupplierEmailWorkflow,
    get_smtp_status,
)
from src.orders.qr import build_qr_tables_payload, build_table_url, get_public_base_url, validate_outlet_id
from src.orders.sales_progress import compute_sales_progress, today_local_str
from src.orders.store import (
    DEFAULT_ORDERS_DB,
    MAX_CUSTOMER_BODY_BYTES,
    MAX_ITEM_QTY,
    MAX_ORDER_ITEMS,
    RATE_MENU_PER_IP_MIN,
    RATE_ORDER_GET_PER_IP_MIN,
    RATE_ORDER_POST_PER_IP_MIN,
    RATE_ORDER_POST_PER_TABLE_10MIN,
    RATE_SELECT_PER_IP_MIN,
    RATE_SELECT_PER_TABLE_MIN,
    CustomerOrderStore,
    OrderAuthError,
    OrderConflictError,
    OrderNotFoundError,
    OrderRateLimitError,
)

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


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=60)
    password: str = Field(..., min_length=1, max_length=200)


class OfferLabelRequest(BaseModel):
    model_config = {"extra": "forbid"}
    label: str = Field(..., min_length=1, max_length=60)
    actor: str | None = Field(default=None, max_length=100)


class ApprovalRequest(BaseModel):
    actor: str | None = Field(default=None, max_length=120)
    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("actor")
    @classmethod
    def _reject_blank_actor(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("actor cannot be blank when provided.")
        return v


class AssistantQuestion(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)


class CsvUploadRequest(BaseModel):
    filename: str = Field(default="upload.csv", max_length=200)
    csv_text: str = Field(..., min_length=1)


class BatchCreateRequest(BaseModel):
    outlet_id: str = Field(..., min_length=1, max_length=20)
    ingredient_id: str = Field(..., min_length=1, max_length=20)
    qty: float = Field(..., gt=0.0)
    expiry_date: str
    event_date: str | None = None
    batch_id: str | None = Field(default=None, max_length=60)
    note: str = Field(default="", max_length=300)


class BatchUpdateQtyRequest(BaseModel):
    new_qty: float = Field(..., ge=0.0)
    reason: str = Field(default="Manual batch count adjustment", max_length=300)


class BatchWasteRequest(BaseModel):
    qty: float = Field(..., gt=0.0)
    event_date: str | None = None
    note: str = Field(default="", max_length=300)


class LedgerEventRequest(BaseModel):
    event_type: Literal["opening_count", "delivery", "waste", "physical_count_correction"]
    event_date: str
    outlet_id: str
    ingredient_id: str
    qty: float = Field(..., ge=0.0)
    expiry_date: str | None = None
    po_id: str | None = None
    actor: str | None = Field(default=None, max_length=120)
    note: str = Field(default="", max_length=300)


class LedgerPoRequest(BaseModel):
    po_id: str = Field(..., min_length=1, max_length=80)
    outlet_id: str
    ingredient_id: str
    supplier_id: str
    quantity: float = Field(..., gt=0.0)
    unit: str
    unit_price: float = Field(..., ge=0.0)
    expected_arrival_date: str
    status: Literal["draft", "approved", "sent"] = "draft"
    created_by: str | None = Field(default=None, max_length=120)
    note: str = Field(default="", max_length=300)


class EmailDraftCreateRequest(BaseModel):
    outlet_id: str = Field(..., min_length=1, max_length=20)
    ingredient_id: str = Field(..., min_length=1, max_length=20)
    ingredient_name: str = Field(..., min_length=1, max_length=120)
    supplier_id: str = Field(..., min_length=1, max_length=20)
    supplier_name: str = Field(..., min_length=1, max_length=200)
    quantity: float = Field(..., gt=0.0)
    unit: str = Field(..., min_length=1, max_length=20)
    unit_price: float = Field(..., ge=0.0)
    expected_arrival_date: str
    created_by: str | None = Field(default=None, max_length=120)
    is_demo: bool = False
    note: str = Field(default="", max_length=300)


class EmailDraftEditRequest(BaseModel):
    subject: str = Field(..., min_length=1, max_length=300)
    body: str = Field(..., min_length=1, max_length=6000)
    actor: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="Edited email draft wording", max_length=300)


class EmailDraftQuantityRequest(BaseModel):
    model_config = {"extra": "forbid"}
    quantity: float = Field(..., gt=0.0)
    reason: str = Field(default="Adjusted order quantity before approval", max_length=300)


class EmailSendRequest(BaseModel):
    actor: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="Triggered test-mode send / dry-run preview", max_length=300)
    to_email: str | None = Field(default=None, max_length=160)


class EmailAgentDraftRequest(EmailDraftCreateRequest):
    mode: Literal["synthetic", "uploaded"] = "synthetic"


class EmailReceiveRequest(BaseModel):
    delivery_date: str
    expiry_date: str
    received_qty: float | None = Field(default=None, gt=0.0)
    actor: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="Delivery received", max_length=300)


class ManagerQaRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    outlet_id: str = Field(default="OUT01", min_length=1, max_length=20)
    mode: Literal["synthetic", "uploaded"] = "synthetic"


class ChatHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=1000)


class ManagerAssistantChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(..., min_length=1, max_length=1000)
    outlet_id: str = Field(default="OUT01", min_length=1, max_length=20)
    mode: Literal["synthetic", "uploaded"] = "synthetic"
    history: list[ChatHistoryItem] = Field(default_factory=list, max_length=12)


class CustomerSelectItemRequest(BaseModel):
    model_config = {"extra": "forbid"}
    outlet_id: str = Field(..., min_length=1, max_length=20)
    mode: Literal["synthetic", "uploaded"] = "synthetic"
    session_id: str = Field(..., min_length=4, max_length=80)
    table_label: str = Field(default="Walk-in", max_length=40)
    menu_item_name: str = Field(..., min_length=1, max_length=120)
    action: Literal["selected", "removed"] = "selected"
    qty: int = Field(default=1, ge=0, le=MAX_ITEM_QTY)


class CustomerOrderItemInput(BaseModel):
    model_config = {"extra": "forbid"}
    menu_item_name: str = Field(..., min_length=1, max_length=120)
    qty: int = Field(..., ge=1, le=MAX_ITEM_QTY)


class CustomerOrderPlaceRequest(BaseModel):
    model_config = {"extra": "forbid"}
    outlet_id: str = Field(..., min_length=1, max_length=20)
    mode: Literal["synthetic", "uploaded"] = "synthetic"
    table_label: str = Field(default="Walk-in", max_length=40)
    customer_name: str = Field(default="", max_length=80)
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=80)
    items: list[CustomerOrderItemInput] = Field(..., min_length=1, max_length=MAX_ORDER_ITEMS)


class CustomerOrderStatusRequest(BaseModel):
    model_config = {"extra": "forbid"}
    status: Literal["preparing", "ready", "served", "cancelled"]


class CustomerOrderBillRequest(BaseModel):
    model_config = {"extra": "forbid"}
    payment_method: Literal["cash", "upi", "card"]


class MarkNotificationsReadRequest(BaseModel):
    model_config = {"extra": "forbid"}
    outlet_id: str = Field(..., min_length=1, max_length=20)
    notif_id: int | None = None


class IntradayLogOutlierRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outlet_id: str = Field(..., min_length=1, max_length=20)
    mode: Literal["synthetic", "uploaded"] = "synthetic"
    source: Literal["real", "demo"] = "real"


class TownDemoSeedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool = False


class TransferPreferredBatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_batch_id: int
    qty: float = Field(..., gt=0)


class TransferCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_outlet_id: str = Field(..., min_length=1, max_length=20)
    to_outlet_id: str = Field(..., min_length=1, max_length=20)
    ingredient_id: str = Field(..., min_length=1, max_length=20)
    requested_qty: float = Field(..., gt=0)
    source_type: Literal["suggestion", "manual"] = "manual"
    reason: str = Field(default="", max_length=300)
    preferred_batches: list[TransferPreferredBatchInput] | None = None


class TransferApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved_qty: float | None = Field(default=None, gt=0)
    reason: str = Field(default="", max_length=240)


class TransferNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=240)


class TravelTimeUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_outlet_id: str = Field(..., min_length=2, max_length=12)
    to_outlet_id: str = Field(..., min_length=2, max_length=12)
    travel_minutes: float | None = Field(default=None, gt=0.0, le=1440.0)


class EmergencyTransferCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to_outlet_id: str = Field(..., min_length=2, max_length=12)
    ingredient_id: str = Field(..., min_length=2, max_length=20)
    requested_qty: float = Field(..., gt=0.0, le=10000.0)
    from_outlet_id: str | None = Field(default=None, min_length=2, max_length=12)
    gross_shortage_qty: float | None = Field(default=None, ge=0.0, le=10000.0)
    timeout_minutes: int = Field(default=30, ge=1, le=240)
    override_reason: str = Field(default="", max_length=300)
    reason: str = Field(default="", max_length=300)
    mode: Literal["synthetic", "uploaded"] = "synthetic"


class TransferBatchReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_batch_id: int
    received_qty: float = Field(..., ge=0)


class TransferReceiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipts: list[TransferBatchReceiptInput]
    note: str = Field(default="", max_length=240)


def _clean_value(v: Any) -> Any:
    """Convert NaN/Inf floats to JSON-safe None."""
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if pd.isna(v):
        return None
    return v


def _df_to_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    return [{k: _clean_value(val) for k, val in row.items()} for row in df.to_dict("records")]


class IntradayReasonRequest(BaseModel):
    reason_tag: Literal["event", "weather", "promo", "other"]
    reason_note: str = Field(default="", max_length=300)


class IntradayDemoSeedRequest(BaseModel):
    outlet_id: str = "OUT01"
    scenario: Literal["busy_day", "slow_day"] = "busy_day"
    through_hour: int = Field(default=15, ge=10, le=21)
    mode: Literal["synthetic", "uploaded"] = "synthetic"
    confirm: bool = False


class IntradayDemoClearRequest(BaseModel):
    outlet_id: str = "OUT01"


# ── Phase 5: Promotions Calendar & Automatic Marketing Posters ──────
class PromoCalendarCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outlet_id: str = "OUT01"
    event_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    title: str = Field(min_length=1, max_length=120)
    event_type: Literal["promotion", "festival", "campaign", "local_event"] = "promotion"
    expected_uplift_pct: float = Field(default=30.0, ge=0.0, le=200.0)
    status: Literal["planned", "approved", "cancelled"] = "planned"
    notes: str = Field(default="", max_length=300)


class PromoCalendarUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    title: str | None = Field(default=None, min_length=1, max_length=120)
    event_type: Literal["promotion", "festival", "campaign", "local_event"] | None = None
    expected_uplift_pct: float | None = Field(default=None, ge=0.0, le=200.0)
    status: Literal["planned", "approved", "cancelled"] | None = None
    notes: str | None = Field(default=None, max_length=300)


class PosterGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outlet_id: str = "OUT01"
    offer_id: str = Field(min_length=1, max_length=120)
    template_style: Literal["cafe_warm", "bold_special", "fresh_mint"] = "cafe_warm"
    mode: Literal["synthetic", "uploaded"] = "synthetic"
    use_llm: bool = True


class PosterUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_style: Literal["cafe_warm", "bold_special", "fresh_mint"] | None = None
    tagline: str | None = Field(default=None, min_length=1, max_length=120)


# ── Phase 4: Monthly Retraining & Owner Promotion ───────────────────
class MonthlyRetrainRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool = False
    demo_synthetic: bool = False
    include_xgboost: bool = True
    force: bool = True


class LifecyclePromoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: str = Field(min_length=1, max_length=120)
    confirm: bool = False
    reason: str = Field(default="", max_length=300)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def create_app(
    *,
    sqlite_path: Path | None = None,
    ledger_db_path: Path | None = None,
    auth_db_path: Path | None = None,
    orders_db_path: Path | None = None,
    intraday_db_path: Path | None = None,
    promotions_db_path: Path | None = None,
) -> FastAPI:
    """Create the FastAPI application with injectable SQLite approvals, ledger, auth, orders, intraday & promotions DBs."""
    from src.promotions.store import DEFAULT_PROMOTIONS_DB, PromotionsStore

    db_path = Path(sqlite_path) if sqlite_path is not None else DEFAULT_APPROVALS_DB
    l_path = Path(ledger_db_path) if ledger_db_path is not None else DEFAULT_LEDGER_DB
    a_path = Path(auth_db_path) if auth_db_path is not None else DEFAULT_AUTH_DB
    o_path = Path(orders_db_path) if orders_db_path is not None else DEFAULT_ORDERS_DB
    i_path = Path(intraday_db_path) if intraday_db_path is not None else DEFAULT_INTRADAY_DB
    p_path = Path(promotions_db_path) if promotions_db_path is not None else DEFAULT_PROMOTIONS_DB
    tools = KitchenIQTools(sqlite_path=db_path, dataset_version="v3_warmup")
    assistant = KitchenIQAssistant(tools=tools, llm_client=MockOfflineLLMClient())
    ledger = StockLedger(sqlite_path=l_path)
    transfer_store = TransferStore(ledger=ledger)
    email_wf = SupplierEmailWorkflow(sqlite_path=l_path)
    auth_store = AuthStore(sqlite_path=a_path)
    order_store = CustomerOrderStore(sqlite_path=o_path)
    intraday_store = IntradayStore(sqlite_path=i_path)
    promo_store = PromotionsStore(sqlite_path=p_path)
    mgr_toolbox = ManagerAssistantToolbox(
        ledger=ledger,
        order_store=order_store,
        approvals_db_path=db_path,
        retriever=tools.retriever,
        intraday_store=intraday_store,
        transfer_store=transfer_store,
    )
    mgr_assistant = ManagerAssistantRunner(
        toolbox=mgr_toolbox,
        rate_limit_db_path=db_path,
    )

    from src.transfers.emergency import ensure_emergency_schema, check_and_escalate_overdue_urgent_requests
    ensure_emergency_schema(transfer_store.sqlite_path)

    import threading
    from contextlib import asynccontextmanager

    tick_lock = threading.Lock()
    tick_stop = threading.Event()
    tick_seconds = max(0, int(os.environ.get("KITCHENIQ_ESCALATION_TICK_SECONDS", "60") or "60"))

    def _run_escalation_tick() -> None:
        if not tick_lock.acquire(blocking=False):
            return
        try:
            check_and_escalate_overdue_urgent_requests(transfer_store)
        except Exception:
            # Transient SQLite lock or shutdown — retry on next tick cleanly
            pass
        finally:
            tick_lock.release()

    def _ticker_loop() -> None:
        while not tick_stop.wait(timeout=float(tick_seconds)):
            _run_escalation_tick()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        thread: threading.Thread | None = None
        if tick_seconds > 0:
            # On startup/restart, pick up any overdue urgent requests immediately once!
            _run_escalation_tick()
            thread = threading.Thread(target=_ticker_loop, name="kitcheniq-escalation-tick", daemon=True)
            thread.start()
        try:
            yield
        finally:
            tick_stop.set()
            if thread is not None:
                thread.join(timeout=2.0)

    app = FastAPI(
        title="KitchenIQ Stage 6 API (v3 / v3_fixed)",
        version="0.7.0",
        description="Localhost-only authenticated API over synthetic KitchenIQ v3 / v3_fixed outputs.",
        lifespan=_lifespan,
    )
    extra_origins = [
        o.strip().rstrip("/")
        for o in os.environ.get("KITCHENIQ_ALLOWED_ORIGINS", "").split(",")
        if o.strip()
    ]
    allowed_origins = sorted(
        set(
            [
                "http://127.0.0.1:5173",
                "http://localhost:5173",
                "http://127.0.0.1:8000",
                "http://localhost:8000",
                *extra_origins,
            ]
        )
    )
    allowed_origins_set = {o.lower() for o in allowed_origins}

    from starlette.middleware.gzip import GZipMiddleware

    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Content-Type"],
    )

    def _origin_of_url(raw: str) -> str:
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return ""
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

    @app.middleware("http")
    async def security_hardening_middleware(request: Request, call_next):
        path = request.url.path

        # 1. Cross-site request protection (Origin / Referer / Sec-Fetch-Site) on state-changing requests
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            host_origin = f"{request.url.scheme.lower()}://{request.headers.get('host', '').lower()}"
            valid_origins = allowed_origins_set | ({host_origin} if request.headers.get("host") else set())

            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Cross-site request blocked."})

            origin = request.headers.get("origin")
            if origin is not None:
                norm = origin.strip().rstrip("/").lower()
                if not norm or norm == "null" or norm not in valid_origins:
                    return JSONResponse(status_code=403, content={"detail": "Cross-site request blocked."})
            else:
                referer = request.headers.get("referer")
                if referer is not None:
                    ref_origin = _origin_of_url(referer.strip())
                    if not ref_origin or ref_origin not in valid_origins:
                        return JSONResponse(status_code=403, content={"detail": "Cross-site request blocked."})

        # 2. Strict body-size limit on all public /api/customer/* endpoints (checks header + actual bytes)
        if path.startswith("/api/customer/") and request.method in ("POST", "PUT", "PATCH"):
            cl_raw = request.headers.get("content-length")
            if cl_raw is not None:
                try:
                    if int(cl_raw) > MAX_CUSTOMER_BODY_BYTES:
                        return JSONResponse(
                            status_code=413,
                            content={"detail": f"Request body exceeds {MAX_CUSTOMER_BODY_BYTES // 1024} KB limit."},
                        )
                except ValueError:
                    return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})
            body_bytes = await request.body()
            if len(body_bytes) > MAX_CUSTOMER_BODY_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={"detail": f"Request body exceeds {MAX_CUSTOMER_BODY_BYTES // 1024} KB limit."},
                )

        return await call_next(request)

    app.state.tools = tools
    app.state.assistant = assistant
    app.state.mgr_toolbox = mgr_toolbox
    app.state.mgr_assistant = mgr_assistant
    app.state.ledger = ledger
    app.state.transfer_store = transfer_store
    app.state.intraday_store = intraday_store
    app.state.promo_store = promo_store
    app.state.auth_store = auth_store

    def get_current_user(request: Request) -> AuthUser:
        token = request.cookies.get(SESSION_COOKIE_NAME)
        user = auth_store.get_user_for_token(token)
        if user is None:
            raise HTTPException(status_code=401, detail="Authentication required. Please sign in.")
        return user

    def require_roles(*roles: Role):
        def _dep(user: AuthUser = Depends(get_current_user)) -> AuthUser:
            if user.role not in roles:
                raise HTTPException(status_code=403, detail="You do not have permission for this action.")
            return user

        return _dep

    def _check_outlet(user: AuthUser, outlet_id: str) -> None:
        if not user.can_access_outlet(outlet_id):
            raise HTTPException(status_code=403, detail=f"You do not have access to outlet {outlet_id}.")

    def _check_draft_outlet(user: AuthUser, draft_id: str) -> dict[str, Any]:
        try:
            draft = email_wf.get_draft(draft_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _check_outlet(user, str(draft["outlet_id"]))
        return draft

    def _check_offer_outlet(user: AuthUser, offer_id: str) -> tuple[str, str]:
        parts = offer_id.split("_")
        oid = parts[2] if len(parts) >= 4 else "UNKNOWN"
        iid = parts[3] if len(parts) >= 4 else "UNKNOWN"
        if oid != "UNKNOWN":
            _check_outlet(user, oid)
        elif user.role != "owner":
            raise HTTPException(status_code=403, detail="Invalid offer outlet scope.")
        return oid, iid

    def _check_csv_outlets(user: AuthUser, csv_text: str) -> None:
        if user.role in ("owner", "network_manager"):
            return
        import io

        try:
            df = pd.read_csv(io.StringIO(csv_text), usecols=lambda c: c == "outlet_id")
        except Exception:
            return
        if "outlet_id" in df.columns:
            for oid in df["outlet_id"].dropna().astype(str).unique():
                _check_outlet(user, oid)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "dataset_version": tools.dataset_version,
            "is_synthetic": True,
            "is_historical_backtest": True,
            "backtest_window": "2025-12-01 to 2025-12-28 (Dec 29-31 excluded)",
            "default_policy": "baseline_sS",
            "approval_mode": "authenticated_sessions",
        }

    @app.post("/api/auth/login")
    def auth_login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
        client_ip = request.client.host if request.client else "127.0.0.1"
        try:
            user = auth_store.authenticate(
                username=body.username,
                password=body.password,
                client_ip=client_ip,
            )
        except RateLimitError as exc:
            raise HTTPException(
                status_code=429,
                detail=str(exc),
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

        raw_token, expires_at = auth_store.create_session(user_id=user.user_id)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=raw_token,
            max_age=SESSION_TTL_HOURS * 3600,
            httponly=True,
            samesite="lax",
            secure=cookie_secure_flag(),
            path="/",
        )
        return {"user": user.to_public_dict(), "expires_at_utc": expires_at}

    @app.post("/api/auth/logout")
    def auth_logout(request: Request, response: Response) -> dict[str, Any]:
        auth_store.revoke_session(request.cookies.get(SESSION_COOKIE_NAME))
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/", samesite="lax", httponly=True)
        return {"status": "signed_out"}

    @app.get("/api/auth/me")
    def auth_me(user: AuthUser = Depends(get_current_user)) -> dict[str, Any]:
        return {"user": user.to_public_dict()}

    @app.get("/api/overview")
    def overview(
        dataset: Literal["warmup", "stress"] = "warmup",
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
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
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        if outlet_id:
            _check_outlet(user, outlet_id)
        df = read_csv_safe(config.PROCESSED_DATA_DIR / f"stockout_risk_v3_{dataset}.csv")
        if user.role != "owner":
            df = df.loc[df["outlet_id"].astype(str).isin(user.outlets)]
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
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        if outlet_id:
            _check_outlet(user, outlet_id)
        summary = _read_json(config.PROCESSED_DATA_DIR / "triage_summary_v3_warmup.json")
        triage_df = read_csv_safe(config.PROCESSED_DATA_DIR / "triage_v3_warmup.csv")
        if user.role != "owner":
            triage_df = triage_df.loc[triage_df["outlet_id"].astype(str).isin(user.outlets)]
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
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        if outlet_id:
            _check_outlet(user, outlet_id)
        payload = tools.get_recommendations(policy=policy, top_n=None)
        all_rows = payload["rows"]
        if user.role != "owner":
            all_rows = [r for r in all_rows if user.can_access_outlet(str(r["outlet_id"]))]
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

        # Build conflict map for already-approved purchase orders across BOTH policies (reuse already-fetched rows!)
        approved_po_keys: dict[tuple[str, str, str], str] = {}
        for pol_check in ("baseline_sS", "proposed_heuristic"):
            check_rows = payload["rows"] if pol_check == policy else tools.get_recommendations(policy=pol_check, top_n=None)["rows"]
            for row in check_rows:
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
            "auth_warning": "Decisions are recorded under your signed-in account. No real order is executed.",
            "disclaimer": payload["disclaimer"],
            "status_counts_all": status_counts,
            "facets": facets,
            "total": len(filtered),
            "limit": limit,
            "offset": offset,
            "rows": clean_rows,
        }

    @app.post("/api/recommendations/{rec_id}/approve")
    def approve_rec(
        rec_id: str,
        body: ApprovalRequest,
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        try:
            return tools.approve_recommendation(
                rec_id,
                actor=user.username,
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
    def reject_rec(
        rec_id: str,
        body: ApprovalRequest,
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        try:
            return tools.reject_recommendation(
                rec_id,
                actor=user.username,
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
    def audit_log(
        rec_id: str | None = None,
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        rows = tools.get_audit_log(rec_id=rec_id)
        return {
            "auth_warning": "Decisions are recorded under authenticated accounts.",
            "count": len(rows),
            "rows": rows,
        }

    @app.get("/api/cafe/live")
    def cafe_live(
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        """Serve today + next 7 days live forecast for one cafe outlet (synthetic & uploaded strictly separate)."""
        _check_outlet(user, outlet_id)
        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        meta_path = src_dir / "live_forecast_metadata.json"
        if not fc_path.exists() or not meta_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"No live forecast found for mode='{mode}'. Upload sales first or generate synthetic continuation.",
            )
        fc_df = read_csv_safe(fc_path)
        meta = dict(_read_json(meta_path))
        from src.forecasting.live_engine import compute_live_staleness
        staleness = compute_live_staleness(meta, mode=mode)
        meta["is_stale"] = staleness["is_stale"]
        meta["stale_message"] = staleness["stale_message"]
        meta["system_today"] = staleness["system_today"]
        meta["expected_yesterday"] = staleness["expected_yesterday"]
        meta["yesterday"] = staleness["expected_yesterday"]
        uploaded_available = (EXTENDED_UPLOADED_DIR / "live_forecast_today.csv").exists()

        outlets_df = fc_df[["outlet_id", "outlet_name"]].drop_duplicates().sort_values("outlet_id")
        outlets = _df_to_records(outlets_df)
        if outlet_id not in set(outlets_df["outlet_id"].astype(str)):
            raise HTTPException(status_code=404, detail=f"Unknown outlet_id: {outlet_id}")

        sub = fc_df.loc[fc_df["outlet_id"] == outlet_id].copy()
        today_str = str(meta["today"])
        today_df = sub.loc[sub["date"] == today_str].sort_values("p50", ascending=False)
        today_dishes = _df_to_records(
            today_df[
                [
                    "menu_item_id", "menu_item_name", "category", "regular_price",
                    "p10", "p50", "p90", "revenue_p10_inr", "revenue_p50_inr", "revenue_p90_inr",
                ]
            ]
        )
        today_totals = {
            "units_p10": round(float(today_df["p10"].astype(float).sum()), 1),
            "units_p50": round(float(today_df["p50"].astype(float).sum()), 1),
            "units_p90": round(float(today_df["p90"].astype(float).sum()), 1),
            "revenue_p10_inr": round(float(today_df["revenue_p10_inr"].astype(float).sum()), 2),
            "revenue_p50_inr": round(float(today_df["revenue_p50_inr"].astype(float).sum()), 2),
            "revenue_p90_inr": round(float(today_df["revenue_p90_inr"].astype(float).sum()), 2),
            "range_note": "Summed P10–P90 band across dishes (not a calibrated total-outlet interval).",
        }

        daily_grp = (
            sub.groupby(["date", "horizon_from_today", "weather_condition", "temperature_c", "rainfall_mm"], as_index=False)
            .agg(
                units_p10=("p10", "sum"),
                units_p50=("p50", "sum"),
                units_p90=("p90", "sum"),
                revenue_p10_inr=("revenue_p10_inr", "sum"),
                revenue_p50_inr=("revenue_p50_inr", "sum"),
                revenue_p90_inr=("revenue_p90_inr", "sum"),
            )
            .sort_values("date")
        )
        for col in ("units_p10", "units_p50", "units_p90", "revenue_p10_inr", "revenue_p50_inr", "revenue_p90_inr"):
            daily_grp[col] = daily_grp[col].round(2)

        # Recipe-derived ingredient prep list for today (standardized recipe assumptions!)
        recipes = read_csv_safe(config.RECIPES_CSV)
        prep_join = today_df[["menu_item_id", "p10", "p50", "p90"]].merge(
            recipes[["menu_item_id", "ingredient_id", "ingredient_name", "qty_per_serving", "unit"]],
            on="menu_item_id",
            how="inner",
        )
        prep_join["need_p50"] = prep_join["p50"].astype(float) * prep_join["qty_per_serving"].astype(float)
        prep_join["need_p90"] = prep_join["p90"].astype(float) * prep_join["qty_per_serving"].astype(float)
        prep_ing = (
            prep_join.groupby(["ingredient_id", "ingredient_name", "unit"], as_index=False)[["need_p50", "need_p90"]]
            .sum()
            .sort_values("need_p50", ascending=False)
        )
        prep_ing["need_p50"] = prep_ing["need_p50"].round(3)
        prep_ing["need_p90"] = prep_ing["need_p90"].round(3)

        # Ingredient shortage ONLY if current stock CSV has been uploaded!
        if UPLOADED_STOCK_CSV.exists():
            stock_df = read_csv_safe(UPLOADED_STOCK_CSV)
            st_o = stock_df.loc[stock_df["outlet_id"] == outlet_id].copy()
            st_o["available_qty"] = st_o["available_qty"].astype(float)
            st_agg = (
                st_o.groupby("ingredient_id", as_index=False)
                .agg(stock_qty=("available_qty", "sum"), earliest_expiry=("expiry_date", "min"))
            )
            chk = prep_ing.merge(st_agg, on="ingredient_id", how="left")
            chk["stock_qty"] = chk["stock_qty"].fillna(0.0).round(3)
            chk["gap_qty"] = (chk["stock_qty"] - chk["need_p50"]).round(3)
            chk["is_short"] = chk["gap_qty"] < 0.0
            chk = chk.sort_values("gap_qty", ascending=True)
            shortages_payload: dict[str, Any] = {
                "stock_available": True,
                "source_file": "uploaded_stock.csv",
                "short_count": int(chk["is_short"].sum()),
                "rows": _df_to_records(chk),
            }
        else:
            shortages_payload = {
                "stock_available": False,
                "message": "No current stock uploaded — upload a current stock CSV to check ingredient shortages.",
                "short_count": 0,
                "rows": [],
            }

        bt_path = EXTENDED_SYNTH_DIR / "backtest_2026_metrics.json"
        backtest_2026 = _read_json(bt_path) if bt_path.exists() else None
        if isinstance(backtest_2026, dict):
            from src.uncertainty.confidence import CALIBRATED_ON_MODEL, CALIBRATION_RECHECK_NOTE, _read_active_model_version

            backtest_2026 = {
                **backtest_2026,
                "calibrated_on_model": CALIBRATED_ON_MODEL,
                "active_model_version": _read_active_model_version(),
                "calibration_note": CALIBRATION_RECHECK_NOTE,
            }

        return {
            "outlet_id": outlet_id,
            "mode": mode,
            "uploaded_forecast_available": uploaded_available,
            "outlets": outlets,
            "meta": meta,
            "today_totals": today_totals,
            "today_dishes": today_dishes,
            "seven_day_series": _df_to_records(daily_grp),
            "prep_list": {
                "note": "Forecast-derived prep baseline using standardized recipes.csv assumptions (no kitchen yield or batch-size model).",
                "top_dishes": today_dishes[:10],
                "ingredients": _df_to_records(prep_ing),
            },
            "ingredient_shortages": shortages_payload,
            "backtest_2026": backtest_2026,
        }

    @app.post("/api/cafe/upload-sales")
    def upload_sales(
        body: CsvUploadRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_csv_outlets(user, body.csv_text)
        try:
            res = validate_and_save_sales_csv(body.csv_text)
            # Auto-deplete ledger idempotently (ONLY ONCE per date/outlet!)
            if ledger.has_stock_data():
                import io
                up_df = pd.read_csv(io.StringIO(body.csv_text), keep_default_na=False, na_values=[""])
                dep_res = ledger.apply_sales_depletion(up_df)
                res["ledger_sales_depletion"] = dep_res
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cafe/upload-stock")
    def upload_stock(
        body: CsvUploadRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_csv_outlets(user, body.csv_text)
        try:
            return validate_and_save_stock_csv(body.csv_text)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cafe/upload-calendar")
    def upload_calendar(
        body: CsvUploadRequest,
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        try:
            return validate_and_save_calendar_csv(body.csv_text)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cafe/expiry-offers")
    def get_expiry_offers(
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        try:
            # Shared source of truth: read from live FEFO ledger if populated for this outlet!
            if ledger.has_stock_data(outlet_id):
                src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
                fc_path = src_dir / "live_forecast_today.csv"
                if fc_path.exists():
                    from datetime import date as _d
                    from src.orders.sales_progress import today_local_str
                    fc_df = read_csv_safe(fc_path)
                    return compute_expiry_offers_from_df(
                        outlet_id=outlet_id,
                        batches_df=ledger.get_batches_df(outlet_id),
                        today=_d.fromisoformat(today_local_str()),
                        forecast_df=fc_df,
                        sqlite_path=db_path,
                    )
            return compute_expiry_offers(outlet_id=outlet_id, mode=mode, sqlite_path=db_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/cafe/menu")
    def get_cafe_menu(
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        """Serve read-only Manager Menu with latest prices, ledger availability, approved-only expiry offers & 'With offer' assumption."""
        _check_outlet(user, outlet_id)
        return _build_menu_for_outlet(outlet_id=outlet_id, mode=mode)

    def _client_ip(request: Request) -> str:
        return request.client.host if request.client else "127.0.0.1"

    def _apply_customer_rl(bucket_key: str, max_hits: int, window_seconds: int, label: str) -> None:
        try:
            order_store.check_rate_limit(
                bucket_key=bucket_key,
                max_hits=max_hits,
                window_seconds=window_seconds,
                label=label,
            )
        except OrderRateLimitError as exc:
            raise HTTPException(
                status_code=429,
                detail=str(exc),
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc

    @app.get("/api/customer/menu")
    def get_customer_menu(
        request: Request,
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
    ) -> dict[str, Any]:
        """Strict customer-safe Menu endpoint: ZERO manager, cost, stock, ingredient, forecast, or expiry data."""
        _apply_customer_rl(f"menu:ip:{_client_ip(request)}", RATE_MENU_PER_IP_MIN, 60, "Too many menu requests")
        manager_menu = _build_menu_for_outlet(outlet_id=outlet_id, mode=mode)
        return build_customer_menu(manager_menu)

    def _index_menu_dishes_by_name(manager_menu: dict[str, Any]) -> dict[str, dict[str, Any]]:
        index: dict[str, dict[str, Any]] = {}
        for cat in manager_menu.get("categories", []):
            for dish in cat.get("dishes", []):
                index[str(dish["menu_item_name"]).strip().lower()] = dish
        return index

    @app.post("/api/customer/select-item")
    def customer_select_item(body: CustomerSelectItemRequest, request: Request) -> dict[str, Any]:
        """Public endpoint logging customer menu selection & notifying the outlet manager (rate-limited + debounced)."""
        ip = _client_ip(request)
        norm_table = (body.table_label.strip().lower() or "walk-in")[:40]
        _apply_customer_rl(f"sel:ip:{ip}", RATE_SELECT_PER_IP_MIN, 60, "Too many selection updates")
        _apply_customer_rl(
            f"sel:tbl:{body.outlet_id}:{norm_table}",
            RATE_SELECT_PER_TABLE_MIN,
            60,
            "Too many selection updates for this table",
        )
        manager_menu = _build_menu_for_outlet(outlet_id=body.outlet_id, mode=body.mode)
        dish = _index_menu_dishes_by_name(manager_menu).get(body.menu_item_name.strip().lower())
        if dish is None:
            raise HTTPException(status_code=404, detail=f"Unknown dish '{body.menu_item_name}'.")
        if body.action == "selected" and dish["availability"]["status"] == "unavailable":
            raise HTTPException(status_code=409, detail=f"{dish['menu_item_name']} is currently unavailable.")
        return order_store.record_item_selection(
            outlet_id=body.outlet_id,
            session_id=body.session_id,
            table_label=body.table_label,
            menu_item_id=str(dish["menu_item_id"]),
            menu_item_name=str(dish["menu_item_name"]),
            action=body.action,
            qty=body.qty,
        )

    @app.post("/api/customer/orders")
    def customer_place_order(body: CustomerOrderPlaceRequest, request: Request) -> dict[str, Any]:
        """Public endpoint placing a customer order with 100% server-computed prices, offers, GST & abuse caps."""
        ip = _client_ip(request)
        norm_table = (body.table_label.strip().lower() or "walk-in")[:40]
        _apply_customer_rl(f"ord:ip:{ip}", RATE_ORDER_POST_PER_IP_MIN, 60, "Too many order submissions")
        _apply_customer_rl(
            f"ord:tbl:{body.outlet_id}:{norm_table}",
            RATE_ORDER_POST_PER_TABLE_10MIN,
            600,
            "Too many orders for this table in the last 10 minutes",
        )
        manager_menu = _build_menu_for_outlet(outlet_id=body.outlet_id, mode=body.mode)
        dish_index = _index_menu_dishes_by_name(manager_menu)

        # Merge duplicate dish names so availability & qty caps use total requested qty
        merged_qty: dict[str, int] = {}
        for item in body.items:
            key = item.menu_item_name.strip().lower()
            merged_qty[key] = merged_qty.get(key, 0) + int(item.qty)

        if len(merged_qty) > MAX_ORDER_ITEMS:
            raise HTTPException(status_code=400, detail=f"Order cannot exceed {MAX_ORDER_ITEMS} distinct items.")

        priced_items: list[dict[str, Any]] = []
        for key, qty in merged_qty.items():
            dish = dish_index.get(key)
            if dish is None:
                raise HTTPException(status_code=404, detail=f"Unknown dish '{key}'.")
            if qty > MAX_ITEM_QTY:
                raise HTTPException(status_code=400, detail=f"Max {MAX_ITEM_QTY} servings per dish ({dish['menu_item_name']}).")
            avail_status = dish["availability"]["status"]
            if avail_status == "unavailable":
                raise HTTPException(status_code=409, detail=f"{dish['menu_item_name']} is currently unavailable.")
            reg_price = round(float(dish["regular_price_inr"]), 2)
            active_offer = dish.get("active_offer")
            if active_offer:
                final_price = round(float(active_offer["new_price_inr"]), 2)
                offer_id = str(active_offer["offer_id"])
                offer_label = str(active_offer["customer_label"])
            else:
                final_price = reg_price
                offer_id = None
                offer_label = None
            priced_items.append(
                {
                    "menu_item_id": str(dish["menu_item_id"]),
                    "menu_item_name": str(dish["menu_item_name"]),
                    "qty": qty,
                    "unit_regular_price_inr": reg_price,
                    "unit_final_price_inr": final_price,
                    "offer_id": offer_id,
                    "offer_label": offer_label,
                }
            )

        try:
            return order_store.place_order(
                outlet_id=body.outlet_id,
                outlet_name=str(manager_menu["outlet_name"]),
                table_label=body.table_label,
                customer_name=body.customer_name,
                priced_items=priced_items,
                idempotency_key=body.idempotency_key,
            )
        except OrderConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/customer/orders/{order_id}")
    def customer_get_order(request: Request, order_id: str, token: str = Query(..., min_length=1)) -> dict[str, Any]:
        """Token-gated public customer order tracker & printable bill (strict public whitelist)."""
        _apply_customer_rl(
            f"ordget:ip:{_client_ip(request)}",
            RATE_ORDER_GET_PER_IP_MIN,
            60,
            "Too many order status requests",
        )
        try:
            return order_store.get_customer_order(order_id, token)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except OrderAuthError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/cafe/notifications")
    def get_cafe_notifications(
        outlet_id: str = "OUT01",
        unread_only: bool = False,
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        return order_store.get_notifications(outlet_id=outlet_id, unread_only=unread_only)

    @app.post("/api/cafe/notifications/mark-read")
    def post_mark_notifications_read(
        body: MarkNotificationsReadRequest,
        user: AuthUser = Depends(require_roles("owner", "manager", "staff")),
    ) -> dict[str, Any]:
        _check_outlet(user, body.outlet_id)
        return order_store.mark_notifications_read(
            outlet_id=body.outlet_id,
            actor=user.username,
            notif_id=body.notif_id,
        )

    @app.get("/api/cafe/customer-orders")
    def get_cafe_customer_orders(
        outlet_id: str = "OUT01",
        status: str = "all",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        orders = order_store.list_orders_for_outlet(outlet_id, status=status)
        all_orders = order_store.list_orders_for_outlet(outlet_id, status="all", limit=200)
        counts: dict[str, int] = {
            "all": len(all_orders),
            "placed": 0,
            "preparing": 0,
            "ready": 0,
            "served": 0,
            "billed": 0,
            "cancelled": 0,
        }
        for o in all_orders:
            st = str(o["status"])
            if st in counts:
                counts[st] += 1
        return {"outlet_id": outlet_id, "orders": orders, "counts": counts}

    @app.post("/api/cafe/customer-orders/{order_id}/status")
    def post_cafe_customer_order_status(
        order_id: str,
        body: CustomerOrderStatusRequest,
        user: AuthUser = Depends(require_roles("owner", "manager", "staff")),
    ) -> dict[str, Any]:
        from datetime import date as _d

        try:
            existing = order_store.get_order_internal(order_id)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _check_outlet(user, str(existing["outlet_id"]))

        try:
            updated = order_store.update_order_status(
                order_id=order_id,
                new_status=body.status,
                actor=user.username,
            )
        except OrderConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        # Idempotent FEFO stock depletion when order is marked 'served'
        if body.status == "served" and not int(updated.get("stock_depleted", 0)):
            oid = str(updated["outlet_id"])
            if ledger.has_stock_data(oid):
                from src.orders import sales_progress as _sp_dep
                dep_qty = ledger.deplete_for_customer_order(
                    outlet_id=oid,
                    order_number=str(updated["order_number"]),
                    items=updated["items"],
                    as_of_date=_sp_dep.today_local_str(),
                    actor=user.username,
                )
                order_store.mark_stock_depleted(order_id=order_id, total_depleted_qty=dep_qty)
                updated["stock_depleted"] = 1
                updated["stock_depleted_qty"] = dep_qty

        # Idempotent aggregation into separate real_daily_sales table (exact once per order)
        if body.status == "served":
            order_store.sync_real_daily_sales()

        return updated

    @app.post("/api/cafe/customer-orders/{order_id}/bill")
    def post_cafe_customer_order_bill(
        order_id: str,
        body: CustomerOrderBillRequest,
        user: AuthUser = Depends(require_roles("owner", "manager", "staff")),
    ) -> dict[str, Any]:
        try:
            existing = order_store.get_order_internal(order_id)
        except OrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _check_outlet(user, str(existing["outlet_id"]))

        try:
            billed = order_store.generate_bill(
                order_id=order_id,
                payment_method=body.payment_method,
                actor=user.username,
            )
            order_store.sync_real_daily_sales()
            return billed
        except OrderConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/cafe/qr-tables")
    def get_cafe_qr_tables(
        outlet_id: str = "OUT01",
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        """Printable QR table-tent SVGs (owner/manager, outlet-scoped). Encodes public URLs ONLY."""
        try:
            oid = validate_outlet_id(outlet_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _check_outlet(user, oid)
        outlets_df = read_csv_safe(config.SIMULATED_DATA_DIR / "outlets.csv")
        hit = outlets_df.loc[outlets_df["outlet_id"] == oid]
        outlet_name = str(hit["outlet_name"].iloc[0]) if not hit.empty else oid
        try:
            return build_qr_tables_payload(outlet_id=oid, outlet_name=outlet_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cafe/real-sales")
    def get_cafe_real_sales(
        outlet_id: str = "OUT01",
        sale_date: str | None = None,
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        """Return separate real_daily_sales table (never mixed silently with synthetic data)."""
        _check_outlet(user, outlet_id)
        order_store.sync_real_daily_sales()
        rows = order_store.get_real_daily_sales(outlet_id=outlet_id, sale_date=sale_date)
        distinct_days = sorted({str(r["sale_date"]) for r in rows})
        return {
            "outlet_id": outlet_id,
            "data_source": "real_qr_orders",
            "is_synthetic": False,
            "distinct_days_count": len(distinct_days),
            "rows": rows,
            "sparse_day_lag_warning": (
                "Forecast integration is OFF by default (include_real_orders=False). "
                "The LightGBM model depends on lag_1, lag_7, lag_14, lag_28, and rolling averages; "
                "sparse real-order days leave gaps that break lag features until continuous daily history exists."
            ),
        }

    @app.post("/api/cafe/real-sales/sync")
    def post_cafe_real_sales_sync(
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        """Idempotently aggregate newly served/billed real QR orders into real_daily_sales."""
        return order_store.sync_real_daily_sales()

    @app.get("/api/cafe/sales-progress")
    def get_cafe_sales_progress(
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        """Compare real served/billed QR orders created today against today's full-day forecast."""
        _check_outlet(user, outlet_id)
        order_store.sync_real_daily_sales()
        sale_date = today_local_str()
        real_rows = order_store.get_real_daily_sales(outlet_id=outlet_id, sale_date=sale_date)
        stats = order_store.get_today_order_stats(outlet_id=outlet_id, sale_date=sale_date)

        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        fc_p10 = 0.0
        fc_p50 = 0.0
        fc_p90 = 0.0
        fc_rev = 0.0
        if fc_path.exists():
            fc_df = read_csv_safe(fc_path)
            sub = fc_df.loc[fc_df["outlet_id"].astype(str) == outlet_id]
            # Prefer matching local today; fallback to earliest forecast day if clock/file differ
            sub_today = sub.loc[sub["date"].astype(str) == sale_date]
            use = sub_today if not sub_today.empty else (
                sub.loc[sub["date"].astype(str) == str(sub["date"].astype(str).min())] if not sub.empty else sub
            )
            if not use.empty:
                fc_p10 = float(use["p10"].astype(float).sum())
                fc_p50 = float(use["p50"].astype(float).sum())
                fc_p90 = float(use["p90"].astype(float).sum())
                fc_rev = float(use["revenue_p50_inr"].astype(float).sum())

        return compute_sales_progress(
            outlet_id=outlet_id,
            real_rows_today=real_rows,
            real_order_count_today=stats["real_order_count_today"],
            open_orders_count=stats["open_orders_count"],
            open_orders_units=stats["open_orders_units"],
            forecast_units_p50=fc_p50,
            forecast_revenue_p50_inr=fc_rev,
            forecast_units_p10=fc_p10,
            forecast_units_p90=fc_p90,
            sale_date=sale_date,
        )

    def _build_menu_for_outlet(
        *,
        outlet_id: str,
        mode: Literal["synthetic", "uploaded"],
    ) -> dict[str, Any]:
        from datetime import date as _d

        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        if not fc_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"No live forecast found for mode='{mode}'. Upload sales first or generate synthetic continuation.",
            )
        fc_df = read_csv_safe(fc_path)
        meta_path = src_dir / "live_forecast_metadata.json"
        fc_meta_today = str(_read_json(meta_path)["today"]) if meta_path.exists() else None
        outlets_df = fc_df[["outlet_id", "outlet_name"]].drop_duplicates()
        match = outlets_df.loc[outlets_df["outlet_id"].astype(str) == str(outlet_id)]
        if match.empty:
            raise HTTPException(status_code=404, detail=f"Unknown outlet_id: {outlet_id}")
        outlet_name = str(match.iloc[0]["outlet_name"])

        from src.orders.sales_progress import today_local_str
        today_d = _d.fromisoformat(today_local_str())
        fc_date_d = _d.fromisoformat(fc_meta_today[:10]) if fc_meta_today else today_d
        ledger_balances = None
        offers_payload: dict[str, Any] = {"offers": [], "uplift_assumption_pct": 30.0}
        if ledger.has_stock_data(outlet_id):
            ledger_balances = ledger.get_estimated_balances(outlet_id, as_of_date=today_d.isoformat())
            offers_payload = compute_expiry_offers_from_df(
                outlet_id=outlet_id,
                batches_df=ledger.get_batches_df(outlet_id),
                today=today_d,
                forecast_df=fc_df,
                sqlite_path=db_path,
            )
        else:
            try:
                offers_payload = compute_expiry_offers(outlet_id=outlet_id, mode=mode, sqlite_path=db_path)
            except FileNotFoundError:
                pass

        return build_cafe_menu(
            outlet_id=outlet_id,
            outlet_name=outlet_name,
            today_date=today_d,
            forecast_date_override=fc_date_d.isoformat(),
            forecast_df=fc_df,
            ledger_balances=ledger_balances,
            expiry_offers_payload=offers_payload,
        )

    @app.get("/api/ledger")
    def get_ledger(
        outlet_id: str = "OUT01",
        reconcile_ingredient_id: str = "ING017",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        has_data = ledger.has_stock_data(outlet_id)
        reconciliation = None
        if has_data:
            try:
                reconciliation = ledger.get_ingredient_reconciliation(outlet_id, reconcile_ingredient_id)
            except ValueError:
                reconciliation = None
        return {
            "outlet_id": outlet_id,
            "stock_label": "Estimated stock (FEFO batch ledger)",
            "has_stock_data": has_data,
            "balances": ledger.get_estimated_balances(outlet_id),
            "batches": _df_to_records(ledger.get_batches_df(outlet_id)),
            "events": ledger.get_events(outlet_id, limit=80),
            "applied_sales_depletions": ledger.get_applied_sales_depletions(outlet_id),
            "po_pipeline": ledger.get_po_pipeline(outlet_id),
            "worked_example_reconciliation": reconciliation,
            "smtp_status": get_smtp_status(),
            "supplier_replies_notice": SUPPLIER_REPLIES_NOTICE,
            "email_drafts": email_wf.list_drafts(outlet_id),
            "email_audit_log": email_wf.list_audit_log(limit=50, outlet_id=outlet_id),
        }

    @app.post("/api/ledger/event")
    def post_ledger_event(
        body: LedgerEventRequest,
        user: AuthUser = Depends(require_roles("owner", "manager", "staff")),
    ) -> dict[str, Any]:
        _check_outlet(user, body.outlet_id)
        if body.event_type in ("opening_count", "delivery", "physical_count_correction") and user.role == "staff":
            raise HTTPException(
                status_code=403,
                detail="Only managers or owners can record opening counts, deliveries, or physical count corrections.",
            )
        try:
            if body.event_type in ("opening_count", "delivery"):
                if not body.expiry_date:
                    raise ValueError("expiry_date is required for opening_count and delivery.")
                return ledger.add_opening_or_delivery(
                    event_type=body.event_type,
                    event_date=body.event_date,
                    outlet_id=body.outlet_id,
                    ingredient_id=body.ingredient_id,
                    qty=body.qty,
                    expiry_date=body.expiry_date,
                    po_id=body.po_id,
                    actor=user.username,
                    note=body.note,
                )
            if body.event_type == "waste":
                return ledger.record_waste(
                    event_date=body.event_date,
                    outlet_id=body.outlet_id,
                    ingredient_id=body.ingredient_id,
                    qty=body.qty,
                    actor=user.username,
                    note=body.note,
                )
            return ledger.record_physical_count_correction(
                event_date=body.event_date,
                outlet_id=body.outlet_id,
                ingredient_id=body.ingredient_id,
                counted_qty=body.qty,
                expiry_date=body.expiry_date,
                actor=user.username,
                note=body.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ledger/batches")
    def post_add_batch(
        body: BatchCreateRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        from src.orders import sales_progress as _sp_ev

        _check_outlet(user, body.outlet_id)
        try:
            return ledger.add_opening_or_delivery(
                event_type="delivery",
                event_date=body.event_date or _sp_ev.today_local_str(),
                outlet_id=body.outlet_id,
                ingredient_id=body.ingredient_id,
                qty=body.qty,
                expiry_date=body.expiry_date,
                actor=user.username,
                note=body.note,
                batch_code=body.batch_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/ledger/batches/{batch_id}")
    def put_update_batch(
        batch_id: int,
        body: BatchUpdateQtyRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        try:
            existing = ledger.get_batch(batch_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _check_outlet(user, str(existing["outlet_id"]))
        try:
            return ledger.update_batch_qty(
                batch_id=batch_id,
                outlet_id=str(existing["outlet_id"]),
                new_qty=body.new_qty,
                actor=user.username,
                reason=body.reason,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ledger/batches/{batch_id}/waste")
    def post_waste_batch(
        batch_id: int,
        body: BatchWasteRequest,
        user: AuthUser = Depends(require_roles("owner", "manager", "staff")),
    ) -> dict[str, Any]:
        from src.orders import sales_progress as _sp_ev

        try:
            existing = ledger.get_batch(batch_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _check_outlet(user, str(existing["outlet_id"]))
        try:
            return ledger.record_waste(
                event_date=body.event_date or _sp_ev.today_local_str(),
                outlet_id=str(existing["outlet_id"]),
                ingredient_id=str(existing["ingredient_id"]),
                qty=body.qty,
                actor=user.username,
                note=body.note,
                batch_id=batch_id,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ledger/import-csv")
    def post_import_stock_csv(
        body: CsvUploadRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        """Validate a multi-batch stock CSV and atomically import rows into live ledger_batches."""
        import io

        _check_csv_outlets(user, body.csv_text)
        try:
            res = validate_and_save_stock_csv(body.csv_text)
            df = pd.read_csv(io.StringIO(body.csv_text), keep_default_na=False, na_values=[""])
            df.columns = [str(c).strip() for c in df.columns]
            imp = ledger.import_stock_csv_batches(df, actor=user.username)
            return {**res, **imp}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cafe/insights")
    def get_cafe_insights(
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(require_roles("owner", "network_manager", "manager")),
    ) -> dict[str, Any]:
        """Owner/Manager-only Waste & Food-Cost Analytics (never exposed to Customer view)."""
        _check_outlet(user, outlet_id)
        src_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR
        fc_path = src_dir / "live_forecast_today.csv"
        if not fc_path.exists():
            raise HTTPException(status_code=404, detail=f"No live forecast found for mode='{mode}'.")
        fc_df = read_csv_safe(fc_path)
        return build_waste_and_margin_insights(
            outlet_id=outlet_id,
            ledger=ledger,
            forecast_df=fc_df,
        )

    @app.post("/api/ledger/seed-demo")
    def post_seed_demo_ledger(
        outlet_id: str = "OUT01",
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        if ledger.has_stock_data(outlet_id):
            return {"status": "already_seeded", "outlet_id": outlet_id, "message": "Ledger already has batches for this outlet."}
        return seed_demo_opening_count(ledger, outlet_id=outlet_id)

    @app.post("/api/ledger/po-pipeline")
    def post_ledger_po(
        body: LedgerPoRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_outlet(user, body.outlet_id)
        try:
            return ledger.add_po_to_pipeline(
                po_id=body.po_id,
                outlet_id=body.outlet_id,
                ingredient_id=body.ingredient_id,
                supplier_id=body.supplier_id,
                quantity=body.quantity,
                unit=body.unit,
                unit_price=body.unit_price,
                expected_arrival_date=body.expected_arrival_date,
                status=body.status,
                created_by=user.username,
                note=body.note,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cafe/actions")
    def get_cafe_actions(
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        from src.forecasting.live_engine import compute_live_staleness
        _check_outlet(user, outlet_id)
        res = compute_shortage_risk_and_actions(
            outlet_id=outlet_id,
            ledger=ledger,
            mode=mode,
            approvals_db_path=db_path,
        )
        res["stale_data"] = compute_live_staleness(mode=mode)
        return res

    @app.get("/api/emails")
    def get_emails(
        outlet_id: str | None = None,
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        if outlet_id:
            _check_outlet(user, outlet_id)
        drafts = email_wf.list_drafts(outlet_id)
        if user.role != "owner":
            drafts = [d for d in drafts if user.can_access_outlet(str(d["outlet_id"]))]
        return {
            "smtp_status": get_smtp_status(),
            "llm_status": get_llm_status(),
            "dry_run_notice": DRY_RUN_NOTICE,
            "supplier_replies_notice": SUPPLIER_REPLIES_NOTICE,
            "drafts": drafts,
            "audit_log": (
                email_wf.list_audit_log(limit=80, outlet_id=outlet_id)
                if outlet_id
                else email_wf.list_audit_log(
                    limit=80,
                    allowed_outlets=None if user.role == "owner" else list(user.outlets),
                )
            ),
        }

    @app.post("/api/emails/draft")
    def create_email_draft(
        body: EmailDraftCreateRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_outlet(user, body.outlet_id)
        try:
            return email_wf.create_draft_from_action(
                outlet_id=body.outlet_id,
                ingredient_id=body.ingredient_id,
                ingredient_name=body.ingredient_name,
                supplier_id=body.supplier_id,
                supplier_name=body.supplier_name,
                quantity=body.quantity,
                unit=body.unit,
                unit_price=body.unit_price,
                expected_arrival_date=body.expected_arrival_date,
                created_by=user.username,
                is_demo=body.is_demo,
                note=body.note,
            )
        except EmailConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/emails/draft-agent")
    def create_email_draft_agent(
        body: EmailAgentDraftRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        """Run the 4-step tool-using Agentic AI PO email drafter (never approves or sends)."""
        _check_outlet(user, body.outlet_id)
        try:
            return email_wf.create_draft_from_action(
                outlet_id=body.outlet_id,
                ingredient_id=body.ingredient_id,
                ingredient_name=body.ingredient_name,
                supplier_id=body.supplier_id,
                supplier_name=body.supplier_name,
                quantity=body.quantity,
                unit=body.unit,
                unit_price=body.unit_price,
                expected_arrival_date=body.expected_arrival_date,
                created_by=user.username,
                is_demo=body.is_demo,
                note=body.note,
                use_agent=True,
                agent_mode=body.mode,
                approvals_db_path=db_path,
            )
        except EmailConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/emails/test-smtp-check")
    def test_smtp_check(
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        """Owner-only diagnostic: verifies SMTP env config and login handshake without sending email."""
        import smtplib as _smtplib
        import ssl as _ssl

        status = get_smtp_status()
        if not status["smtp_configured"]:
            return {
                "ok": False,
                "smtp_status": status,
                "message": f"Missing .env variables: {', '.join(status['missing_env_vars'])}",
            }
        host = os.environ["KITCHENIQ_SMTP_HOST"].strip()
        port = int(status["smtp_port"])
        smtp_user = os.environ["KITCHENIQ_SMTP_USER"].strip()
        smtp_pass = os.environ["KITCHENIQ_SMTP_PASS"].strip()
        ctx = _ssl.create_default_context()
        try:
            if port == 465:
                with _smtplib.SMTP_SSL(host, port, context=ctx, timeout=12) as srv:
                    srv.login(smtp_user, smtp_pass)
            else:
                with _smtplib.SMTP(host, port, timeout=12) as srv:
                    srv.starttls(context=ctx)
                    srv.login(smtp_user, smtp_pass)
            return {
                "ok": True,
                "smtp_status": status,
                "message": f"SMTP login verified for {host}:{port}. Ready to send test emails to {status['test_recipient']}.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "smtp_status": status,
                "message": f"SMTP handshake failed ({type(exc).__name__}): {exc}",
            }

    @app.put("/api/emails/{draft_id}/quantity")
    def edit_email_draft_quantity(
        draft_id: str,
        body: EmailDraftQuantityRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_draft_outlet(user, draft_id)
        try:
            return email_wf.update_draft_quantity(
                draft_id=draft_id,
                quantity=body.quantity,
                actor=user.username,
                reason=body.reason,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except EmailConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/emails/{draft_id}")
    def edit_email_draft(
        draft_id: str,
        body: EmailDraftEditRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_draft_outlet(user, draft_id)
        try:
            return email_wf.edit_draft(
                draft_id=draft_id,
                subject=body.subject,
                body=body.body,
                actor=user.username,
                reason=body.reason,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except EmailConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/emails/{draft_id}/approve")
    def approve_email_draft(
        draft_id: str,
        body: ApprovalRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_draft_outlet(user, draft_id)
        try:
            return email_wf.decide_draft(
                draft_id=draft_id,
                decision="approved",
                actor=user.username,
                reason=body.reason,
                actor_type="human",
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except EmailConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except EmailApprovalRequiredError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/emails/{draft_id}/reject")
    def reject_email_draft(
        draft_id: str,
        body: ApprovalRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_draft_outlet(user, draft_id)
        try:
            return email_wf.decide_draft(
                draft_id=draft_id,
                decision="rejected",
                actor=user.username,
                reason=body.reason,
                actor_type="human",
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except EmailConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except EmailApprovalRequiredError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/emails/{draft_id}/send")
    def send_email_draft(
        draft_id: str,
        body: EmailSendRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_draft_outlet(user, draft_id)
        try:
            return email_wf.send_draft(
                draft_id=draft_id,
                actor=user.username,
                reason=body.reason,
                to_email_override=body.to_email,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except EmailConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except EmailApprovalRequiredError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/town/overview")
    def get_town_overview(
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(require_roles("owner", "network_manager")),
    ) -> dict[str, Any]:
        """Read-only multi-outlet Town Dashboard overview (owner and network_manager only)."""
        ov = build_town_overview(
            ledger=ledger,
            order_store=order_store,
            approvals_db_path=db_path,
            mode=mode,
        )
        open_tr = transfer_store.list_transfers(allowed_outlets=None)
        active_tr = [t for t in open_tr if t["status"] in ("requested", "approved", "in_transit")]
        from src.transfers.emergency import count_emergency_worth_it_overrides
        ov["emergency_worth_it_overrides_count"] = count_emergency_worth_it_overrides(ledger.sqlite_path)
        ov["open_urgent_transfers_count"] = sum(1 for t in active_tr if bool(int(t.get("is_urgent") or 0)))
        ov["open_transfer_requests_count"] = sum(1 for t in active_tr if t["status"] in ("requested", "approved"))
        ov["in_transit_transfers_count"] = sum(1 for t in active_tr if t["status"] == "in_transit")
        ov["open_transfers"] = [
            {
                "transfer_id": t["transfer_id"],
                "from_outlet_id": t["from_outlet_id"],
                "to_outlet_id": t["to_outlet_id"],
                "ingredient_name": t["ingredient_name"],
                "qty": t["shipped_qty"] if t["status"] == "in_transit" else (t["approved_qty"] or t["requested_qty"]),
                "unit": t["unit"],
                "status": t["status"],
                "expected_arrival_date": t["expected_arrival_date"],
            }
            for t in active_tr[:10]
        ]
        return ov

    # ── Inter-Outlet Stock Sharing (Transfers) ────────────────────────────────

    @app.get("/api/transfers/meta")
    def get_transfers_meta(
        user: AuthUser = Depends(require_roles("owner", "network_manager", "manager")),
    ) -> dict[str, Any]:
        routes = [
            {
                "from_outlet_id": r.from_outlet_id,
                "to_outlet_id": r.to_outlet_id,
                "distance_km": r.distance_km,
                "cost_per_unit": r.cost_per_unit,
                "fixed_cost": r.fixed_cost,
                "lead_time_days": r.lead_time_days,
                "cold_chain_allowed": r.cold_chain_allowed,
                "is_synthetic": r.is_synthetic,
            }
            for r in load_transfer_routes().values()
        ]
        ings = list(load_ingredient_meta().values())
        ings.sort(key=lambda x: x["ingredient_name"])
        return {
            "routes": routes,
            "ingredients": ings,
            "assumptions_note": "Transport cost and lead time are SYNTHETIC ASSUMPTIONS from transfer_costs.csv.",
        }

    @app.get("/api/transfers/suggestions")
    def get_transfer_suggestions(
        outlet_id: str | None = None,
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(require_roles("owner", "network_manager", "manager")),
    ) -> dict[str, Any]:
        if outlet_id:
            _check_outlet(user, outlet_id)
        f_oid = outlet_id if outlet_id else (None if user.role in ("owner", "network_manager") else user.outlets[0])
        return generate_transfer_suggestions(
            ledger=ledger,
            approvals_db_path=db_path,
            mode=mode,
            active_transfer_pairs=transfer_store.active_pairs(),
            filter_outlet_id=f_oid,
        )

    @app.get("/api/transfers/benefit-simulation")
    def get_transfer_benefit_simulation(
        user: AuthUser = Depends(require_roles("owner", "network_manager")),
    ) -> dict[str, Any]:
        return run_benefit_simulations()

    @app.get("/api/transfers/monte-carlo")
    def get_transfer_monte_carlo(
        n_draws: int = Query(default=200, ge=10, le=500),
        seed: int = Query(default=42),
        user: AuthUser = Depends(require_roles("owner", "network_manager")),
    ) -> dict[str, Any]:
        return run_monte_carlo_transfer_eval(n_draws=n_draws, seed=seed)

    @app.get("/api/lifecycle/status")
    def get_lifecycle_status(
        user: AuthUser = Depends(require_roles("owner", "network_manager")),
    ) -> dict[str, Any]:
        """Pure read-only ML lifecycle, drift monitor, monthly retrain & champion/challenger status."""
        from src.lifecycle.monthly_retrain import load_monthly_retrain_log, next_first_of_month

        drift_path = lc_config.LIFECYCLE_REPORTS_DIR / "drift_status.json"
        ti_path = lc_config.LIFECYCLE_REPORTS_DIR / "time_index_study.json"
        ro_path = lc_config.LIFECYCLE_REPORTS_DIR / "rolling_origin.json"
        sh_path = lc_config.LIFECYCLE_REPORTS_DIR / "shock_study.json"
        gate_log_path = lc_config.GATE_LOG_JSON

        drift = json.loads(drift_path.read_text(encoding="utf-8")) if drift_path.exists() else None
        ti = json.loads(ti_path.read_text(encoding="utf-8")) if ti_path.exists() else None
        ro = json.loads(ro_path.read_text(encoding="utf-8")) if ro_path.exists() else None
        sh = json.loads(sh_path.read_text(encoding="utf-8")) if sh_path.exists() else None
        gate_log = json.loads(gate_log_path.read_text(encoding="utf-8")) if gate_log_path.exists() else []
        retrain_log = load_monthly_retrain_log()
        last_run = retrain_log[-1] if retrain_log else None
        # Pending owner proposal = latest retrain run that passed gate and isn't already active
        ptr = get_active_pointer()
        pending_proposal = None
        for item in reversed(retrain_log):
            if item.get("pending_owner_approval") and item.get("challenger_version") != ptr.get("active_version"):
                pending_proposal = {
                    "version_id": item.get("challenger_version"),
                    "winner_candidate": item.get("winner_candidate"),
                    "evidence_label": item.get("evidence_label"),
                    "is_demo_synthetic": bool(item.get("is_demo_synthetic")),
                    "champion_scores": item.get("champion_scores"),
                    "challenger_scores": item.get("challenger_scores"),
                    "gate_decision": item.get("gate_decision"),
                }
                break
        versions = list_versions()
        active_manifest = next((v for v in versions if v.get("version_id") == ptr.get("active_version")), None)

        return {
            "active_pointer": ptr,
            "active_manifest": active_manifest,
            "versions_count": len(versions),
            "gate_log": gate_log[-5:],
            "drift": drift,
            "time_index_winner": ti.get("winner") if ti else None,
            "rolling_origin_summary": ro.get("summary_mean_wape_pct") if ro else None,
            "shock_disclaimer": sh.get("disclaimer") if sh else None,
            "auto_promote_enabled": lc_config.is_auto_promote_enabled(),
            "last_monthly_run": last_run,
            "recent_monthly_runs": retrain_log[-5:],
            "pending_proposal": pending_proposal,
            "next_run_date": next_first_of_month(),
            "rollback_command": r".\venv\Scripts\python.exe -m src.lifecycle.registry rollback",
            "note": "Gains on synthetic or stationary data prove nothing about real drift. Earlier hyperparameter tuning used all of 2024-2025.",
        }

    retrain_lock = threading.Lock()

    @app.post("/api/lifecycle/monthly-retrain/run")
    def run_lifecycle_monthly_retrain(
        body: MonthlyRetrainRunRequest,
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        """Owner-only 'Run now' monthly retraining trigger (proposal-only by default)."""
        from src.lifecycle.monthly_retrain import run_monthly_retrain

        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirmation required (confirm=true) to run monthly retraining.")
        if not retrain_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="A monthly retraining run is already in progress.")
        try:
            return run_monthly_retrain(
                force=body.force,
                demo_synthetic=body.demo_synthetic,
                include_xgboost=body.include_xgboost,
                intraday_db_path=i_path,
                orders_db_path=o_path,
            )
        finally:
            retrain_lock.release()

    @app.post("/api/lifecycle/promote")
    def promote_lifecycle_model(
        body: LifecyclePromoteRequest,
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        """Owner-only explicit promotion of a registered challenger model (backups active.json first)."""
        from src.lifecycle.monthly_retrain import promote_version_by_owner

        if not body.confirm:
            raise HTTPException(status_code=400, detail="Confirmation required (confirm=true) to promote a model version.")
        try:
            return promote_version_by_owner(
                version_id=body.version_id,
                actor=user.username,
                reason=body.reason,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/transfers")
    def get_transfers(
        status: str = "all",
        outlet_id: str | None = None,
        user: AuthUser = Depends(require_roles("owner", "network_manager", "manager")),
    ) -> dict[str, Any]:
        """Pure read-only transfer list (NEVER writes or escalates; overdue flags only)."""
        from src.transfers.emergency import enrich_transfer_record

        if outlet_id:
            clean_oid = outlet_id.strip().upper()
            _check_outlet(user, clean_oid)
            allowed: list[str] | None = [clean_oid]
        else:
            allowed = None if user.role in ("owner", "network_manager") else list(user.outlets)
        rows = [
            enrich_transfer_record(r, transfer_store.sqlite_path)
            for r in transfer_store.list_transfers(allowed_outlets=allowed, status=status)
        ]
        return {"transfers": rows}

    @app.get("/api/transfers/travel-times")
    def get_transfer_travel_times(
        user: AuthUser = Depends(require_roles("owner", "network_manager", "manager")),
    ) -> dict[str, Any]:
        from src.transfers.emergency import list_travel_times

        return {
            "routes": list_travel_times(transfer_store.sqlite_path),
            "note": "Optional editable travel_minutes. When blank, ETAs use whole-day lead_time_days from transfer_costs.csv (same day / next day).",
        }

    @app.put("/api/transfers/travel-times")
    def put_transfer_travel_times(
        body: TravelTimeUpdateRequest,
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        from src.transfers.emergency import set_travel_time

        try:
            return set_travel_time(
                transfer_store.sqlite_path,
                from_outlet_id=body.from_outlet_id,
                to_outlet_id=body.to_outlet_id,
                travel_minutes=body.travel_minutes,
                actor=user.username,
            )
        except TransferValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/transfers/emergency/rank")
    def get_emergency_rank(
        to_outlet_id: str,
        ingredient_id: str,
        requested_qty: float = Query(gt=0.0, le=10000.0),
        gross_shortage_qty: float | None = Query(default=None, ge=0.0, le=10000.0),
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        from src.transfers.emergency import rank_emergency_donors

        clean_to = to_outlet_id.strip().upper()
        _check_outlet(user, clean_to)
        try:
            return rank_emergency_donors(
                ledger=ledger,
                to_outlet_id=clean_to,
                ingredient_id=ingredient_id,
                requested_qty=requested_qty,
                gross_shortage_qty=gross_shortage_qty,
                mode=mode,
            )
        except TransferValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/transfers/emergency/request")
    def post_emergency_request(
        body: EmergencyTransferCreateRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        from src.transfers.emergency import create_emergency_request

        clean_to = body.to_outlet_id.strip().upper()
        _check_outlet(user, clean_to)
        try:
            return create_emergency_request(
                transfer_store=transfer_store,
                to_outlet_id=clean_to,
                ingredient_id=body.ingredient_id,
                requested_qty=body.requested_qty,
                actor=user.username,
                actor_role=user.role,
                actor_outlets=list(user.outlets),
                from_outlet_id=body.from_outlet_id,
                gross_shortage_qty=body.gross_shortage_qty,
                timeout_minutes=body.timeout_minutes,
                override_reason=body.override_reason,
                reason=body.reason,
                mode=body.mode,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except TransferConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TransferValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/transfers/emergency/escalate")
    def post_emergency_escalate(
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        from src.transfers.emergency import check_and_escalate_overdue_urgent_requests

        escalated = check_and_escalate_overdue_urgent_requests(transfer_store)
        return {"escalated_count": len(escalated), "escalations": escalated}

    @app.post("/api/transfers/request")
    def post_transfer_request(
        body: TransferCreateRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        # Receiver manager (or owner) initiates the request
        _check_outlet(user, body.to_outlet_id)
        try:
            pref = [p.model_dump() for p in body.preferred_batches] if body.preferred_batches else None
            return transfer_store.create_request(
                from_outlet_id=body.from_outlet_id,
                to_outlet_id=body.to_outlet_id,
                ingredient_id=body.ingredient_id,
                requested_qty=body.requested_qty,
                actor=user.username,
                actor_role=user.role,
                source_type=body.source_type,
                reason=body.reason,
                preferred_batches=pref,
            )
        except TransferConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TransferValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/transfers/{transfer_id}/approve")
    def post_transfer_approve(
        transfer_id: str,
        body: TransferApproveRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        from src.transfers.emergency import was_reassigned_away_from

        try:
            existing = transfer_store.get_transfer(transfer_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if (
            user.role != "owner"
            and existing["from_outlet_id"] not in user.outlets
            and was_reassigned_away_from(transfer_store.sqlite_path, transfer_id, list(user.outlets))
        ):
            raise HTTPException(
                status_code=409,
                detail=f"Transfer '{transfer_id}' was reassigned to {existing['from_outlet_id']} after timeout and can no longer be approved by a previous donor.",
            )
        _check_outlet(user, existing["from_outlet_id"])
        try:
            return transfer_store.approve(
                transfer_id=transfer_id, actor=user.username, actor_role=user.role,
                approved_qty=body.approved_qty, reason=body.reason,
            )
        except TransferConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TransferValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/transfers/{transfer_id}/reject")
    def post_transfer_reject(
        transfer_id: str,
        body: TransferNoteRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        try:
            existing = transfer_store.get_transfer(transfer_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _check_outlet(user, existing["from_outlet_id"])
        try:
            return transfer_store.reject(
                transfer_id=transfer_id, actor=user.username, actor_role=user.role, reason=body.reason,
            )
        except TransferConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/transfers/{transfer_id}/cancel")
    def post_transfer_cancel(
        transfer_id: str,
        body: TransferNoteRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        try:
            existing = transfer_store.get_transfer(transfer_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _check_outlet(user, existing["to_outlet_id"])
        try:
            return transfer_store.cancel(
                transfer_id=transfer_id, actor=user.username, actor_role=user.role, reason=body.reason,
            )
        except TransferConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/transfers/{transfer_id}/dispatch")
    def post_transfer_dispatch(
        transfer_id: str,
        body: TransferNoteRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        from src.transfers.emergency import was_reassigned_away_from

        try:
            existing = transfer_store.get_transfer(transfer_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if (
            user.role != "owner"
            and existing["from_outlet_id"] not in user.outlets
            and was_reassigned_away_from(transfer_store.sqlite_path, transfer_id, list(user.outlets))
        ):
            raise HTTPException(
                status_code=409,
                detail=f"Transfer '{transfer_id}' was reassigned to {existing['from_outlet_id']} after timeout and can no longer be dispatched by a previous donor.",
            )
        _check_outlet(user, existing["from_outlet_id"])
        try:
            return transfer_store.dispatch(
                transfer_id=transfer_id, actor=user.username, actor_role=user.role, note=body.reason,
            )
        except TransferConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/transfers/{transfer_id}/receive")
    def post_transfer_receive(
        transfer_id: str,
        body: TransferReceiveRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        try:
            existing = transfer_store.get_transfer(transfer_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _check_outlet(user, existing["to_outlet_id"])
        try:
            return transfer_store.receive(
                transfer_id=transfer_id, actor=user.username, actor_role=user.role,
                receipts=[r.model_dump() for r in body.receipts], note=body.note,
            )
        except TransferConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TransferValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/uncertainty/plan")
    def get_uncertainty_plan(
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        salvage: float = Query(default=0.0, ge=0.0, le=0.9),
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        conf = get_live_confidence_bundle(outlet_id=outlet_id, mode=mode)
        if not conf.get("available"):
            return {**conf, "critical_ratio_plan": []}
        from src.orders.sales_progress import today_local_str
        day_df, _ = load_day_forecast_df(outlet_id=outlet_id, sale_date=today_local_str(), mode=mode)
        cr_rows = build_outlet_critical_ratio_plan(day_df=day_df, salvage_fraction=salvage) if not day_df.empty else []
        for row in cr_rows:
            d_conf = conf["by_dish"].get(row["menu_item_id"])
            if d_conf:
                row["confidence"] = d_conf["confidence"]
                row["rule_explanation"] = d_conf["rule_explanation"]
        return {**conf, "critical_ratio_plan": cr_rows, "baseline_sS_unchanged": True}

    @app.get("/api/uncertainty/eval")
    def get_uncertainty_eval(
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        eval_path = config.PROJECT_ROOT / "reports" / "uncertainty" / "phase2_eval.json"
        if not eval_path.exists():
            return {"available": False}
        return {"available": True, **_read_json(eval_path)}

    @app.get("/api/intraday/replan")
    def get_intraday_replan(
        outlet_id: str = "OUT01",
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        source: Literal["real", "demo"] = "real",
        log_if_outlier: bool = Query(
            default=True,
            description=(
                "Legacy default True preserves tests/test_intraday_replan.py:291-300. "
                "New callers should pass log_if_outlier=false and call POST /api/intraday/replan/log-outlier."
            ),
        ),
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        from src.orders.sales_progress import get_business_tz_name
        from src.intraday.scenarios import PHASE1B_EVAL_PATH

        _check_outlet(user, outlet_id)
        oid = outlet_id.strip().upper()
        now_local = datetime.now(timezone.utc).astimezone(ZoneInfo(get_business_tz_name()))
        fc_dir = EXTENDED_SYNTH_DIR if mode == "synthetic" else EXTENDED_UPLOADED_DIR

        def _sig(path: Path) -> tuple[int, int]:
            try:
                st = path.stat()
                return (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                return (0, 0)

        cache: dict[tuple[Any, ...], dict[str, Any]] = getattr(app.state, "_intraday_replan_cache", None) or {}
        app.state._intraday_replan_cache = cache
        ver = int(getattr(app.state, "_intraday_cache_version", 0))
        key = (
            oid,
            mode,
            source,
            bool(log_if_outlier),
            now_local.date().isoformat(),
            now_local.hour,
            ver,
            _sig(i_path),
            _sig(Path(f"{i_path}-wal")),
            _sig(o_path),
            _sig(Path(f"{o_path}-wal")),
            _sig(l_path),
            _sig(Path(f"{l_path}-wal")),
            _sig(db_path),
            _sig(fc_dir / "live_forecast_today.csv"),
            _sig(PHASE1B_EVAL_PATH),
        )
        cached = cache.get(key)
        if cached is not None:
            return cached

        result = compute_intraday_replan(
            outlet_id=oid,
            order_store=order_store,
            intraday_store=intraday_store,
            ledger=ledger,
            transfer_store=transfer_store,
            mode=mode,
            source=source,
            approvals_db_path=db_path,
            log_if_outlier=bool(log_if_outlier),
        )
        # Recompute signature post-call so anomaly log write doesn't cause a wasted miss next call
        post_key = (
            oid,
            mode,
            source,
            bool(log_if_outlier),
            now_local.date().isoformat(),
            now_local.hour,
            ver,
            _sig(i_path),
            _sig(Path(f"{i_path}-wal")),
            _sig(o_path),
            _sig(Path(f"{o_path}-wal")),
            _sig(l_path),
            _sig(Path(f"{l_path}-wal")),
            _sig(db_path),
            _sig(fc_dir / "live_forecast_today.csv"),
            _sig(PHASE1B_EVAL_PATH),
        )
        if len(cache) > 64:
            cache.clear()
        cache[post_key] = result
        return result

    @app.post("/api/intraday/replan/log-outlier")
    def post_intraday_log_outlier(
        body: IntradayLogOutlierRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        """Explicit state-changing route for logging an active intraday outlier (replaces legacy GET side effect)."""
        _check_outlet(user, body.outlet_id)
        oid = body.outlet_id.strip().upper()
        result = compute_intraday_replan(
            outlet_id=oid,
            order_store=order_store,
            intraday_store=intraday_store,
            ledger=ledger,
            transfer_store=transfer_store,
            mode=body.mode,
            source=body.source,
            approvals_db_path=db_path,
            log_if_outlier=True,
        )
        app.state._intraday_cache_version = int(getattr(app.state, "_intraday_cache_version", 0)) + 1
        return {
            "outlet_id": oid,
            "is_outlier": bool(result.get("is_outlier")),
            "outlier_direction": result.get("outlier_direction"),
            "logged_anomaly_id": result.get("logged_anomaly_id"),
            "legacy_get_note": "New callers should use GET /api/intraday/replan?log_if_outlier=false + this POST route.",
        }

    @app.get("/api/intraday/noon-eval")
    def get_intraday_noon_eval(
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        from src.intraday.scenarios import PHASE1B_EVAL_PATH

        if not PHASE1B_EVAL_PATH.exists():
            return {"available": False}
        return {"available": True, **_read_json(PHASE1B_EVAL_PATH)}

    @app.get("/api/intraday/anomalies")
    def get_intraday_anomalies(
        outlet_id: str | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        if outlet_id:
            clean_oid = outlet_id.strip().upper()
            _check_outlet(user, clean_oid)
            rows = intraday_store.list_anomalies(outlet_id=clean_oid, limit=limit)
        elif user.role in ("owner", "network_manager"):
            rows = intraday_store.list_anomalies(outlet_id=None, limit=limit)
        else:
            rows = [r for oid in user.outlets for r in intraday_store.list_anomalies(outlet_id=oid, limit=limit)]
        return {"anomalies": rows}

    @app.get("/api/intraday/detector-eval")
    def get_intraday_detector_eval(
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        eval_path = config.PROJECT_ROOT / "reports" / "intraday" / "detector_eval.json"
        if not eval_path.exists():
            return {"available": False}
        return {"available": True, **_read_json(eval_path)}

    @app.post("/api/intraday/anomalies/{log_id}/reason")
    def post_intraday_anomaly_reason(
        log_id: int,
        body: IntradayReasonRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        rows = [r for r in intraday_store.list_anomalies(limit=500) if int(r["id"]) == int(log_id)]
        if not rows:
            raise HTTPException(status_code=404, detail=f"Anomaly log {log_id} not found.")
        _check_outlet(user, str(rows[0]["outlet_id"]))
        try:
            return intraday_store.set_anomaly_reason(
                log_id=log_id,
                reason_tag=body.reason_tag,
                reason_note=body.reason_note,
                actor=user.username,
                actor_role=user.role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/intraday/demo/seed")
    def post_intraday_demo_seed(
        body: IntradayDemoSeedRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_outlet(user, body.outlet_id)
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Explicit confirmation (confirm=true) is required to seed demo hourly orders.")
        from src.orders.sales_progress import today_local_str
        sale_date = today_local_str()
        day_df, _ = load_day_forecast_df(outlet_id=body.outlet_id, sale_date=sale_date, mode=body.mode)
        if day_df.empty:
            raise HTTPException(status_code=400, detail=f"No forecast available for {body.outlet_id} (mode='{body.mode}').")
        res = seed_demo_day(
            store=intraday_store,
            outlet_id=body.outlet_id,
            sale_date=sale_date,
            day_forecast_df=day_df,
            scenario=body.scenario,
            actor=user.username,
            actor_role=user.role,
            through_hour=body.through_hour,
        )
        app.state._intraday_cache_version = int(getattr(app.state, "_intraday_cache_version", 0)) + 1
        app.state._intraday_replan_cache = {}
        return res

    @app.post("/api/intraday/demo/clear")
    def post_intraday_demo_clear(
        body: IntradayDemoClearRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_outlet(user, body.outlet_id)
        deleted = intraday_store.clear_demo_orders(
            outlet_id=body.outlet_id,
            actor=user.username,
            actor_role=user.role,
        )
        app.state._intraday_cache_version = int(getattr(app.state, "_intraday_cache_version", 0)) + 1
        app.state._intraday_replan_cache = {}
        return {"outlet_id": body.outlet_id.strip().upper(), "deleted_rows": deleted}

    @app.post("/api/town/seed-demo")
    def post_town_seed_demo(
        body: TownDemoSeedRequest,
        user: AuthUser = Depends(require_roles("owner")),
    ) -> dict[str, Any]:
        """Owner-only explicit DEMO town stock seed (backs up ledger first; never overwrites real rows)."""
        if not body.confirm:
            raise HTTPException(status_code=400, detail="Explicit confirmation (confirm=true) is required to seed DEMO town stock.")
        try:
            return seed_town_demo_ledger(ledger, confirm=True)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/emails/{draft_id}/receive")
    def receive_email_po(
        draft_id: str,
        body: EmailReceiveRequest,
        user: AuthUser = Depends(require_roles("owner", "manager", "staff")),
    ) -> dict[str, Any]:
        _check_draft_outlet(user, draft_id)
        try:
            return email_wf.mark_po_received(
                draft_id=draft_id,
                delivery_date=body.delivery_date,
                expiry_date=body.expiry_date,
                received_qty=body.received_qty,
                actor=user.username,
                reason=body.reason,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except EmailConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cafe/explain")
    def get_cafe_explain(
        outlet_id: str = "OUT01",
        menu_item_id: str | None = None,
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        try:
            return explain_today_forecast(
                outlet_id=outlet_id,
                menu_item_id=menu_item_id or None,
                mode=mode,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cafe/qa")
    def post_cafe_qa(
        body: ManagerQaRequest,
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, body.outlet_id)
        try:
            return answer_manager_qa(
                body.question,
                outlet_id=body.outlet_id,
                mode=body.mode,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cafe/assistant/status")
    def get_manager_assistant_status(
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        """Return active assistant provider/model status & model-exists check (never exposes keys)."""
        return check_configured_model_exists()

    @app.post("/api/cafe/assistant/chat")
    def post_manager_assistant_chat(
        body: ManagerAssistantChatRequest,
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        """Read-only, tool-calling Manager Assistant (outlet & role checked inside every tool)."""
        _check_outlet(user, body.outlet_id)
        try:
            return mgr_assistant.ask(
                message=body.message,
                user=user,
                outlet_id=body.outlet_id,
                mode=body.mode,
                history=[h.model_dump() for h in body.history],
            )
        except AssistantRateLimitError as exc:
            raise HTTPException(
                status_code=429,
                detail=str(exc),
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/cafe/expiry-offers/{offer_id}/label")
    def update_offer_label(
        offer_id: str,
        body: OfferLabelRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_offer_outlet(user, offer_id)
        try:
            return set_offer_customer_label(
                offer_id=offer_id,
                label=body.label,
                actor=user.username,
                sqlite_path=db_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cafe/expiry-offers/{offer_id}/approve")
    def approve_expiry_offer(
        offer_id: str,
        body: ApprovalRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        oid, iid = _check_offer_outlet(user, offer_id)
        try:
            return record_offer_decision(
                offer_id=offer_id,
                outlet_id=oid,
                ingredient_id=iid,
                decision="approved",
                actor=user.username,
                reason=body.reason,
                sqlite_path=db_path,
            )
        except OfferDecisionConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cafe/expiry-offers/{offer_id}/reject")
    def reject_expiry_offer(
        offer_id: str,
        body: ApprovalRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        oid, iid = _check_offer_outlet(user, offer_id)
        try:
            return record_offer_decision(
                offer_id=offer_id,
                outlet_id=oid,
                ingredient_id=iid,
                decision="rejected",
                actor=user.username,
                reason=body.reason,
                sqlite_path=db_path,
            )
        except OfferDecisionConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── Phase 5: Promotions Calendar & Automatic Marketing Posters ──────
    def _find_eligible_approved_offer(oid: str, offer_id: str, mode: Literal["synthetic", "uploaded"]) -> tuple[dict[str, Any], str]:
        """Strict gate: ONLY approved, unexpired, in-stock offers appear in build_cafe_menu()['active_offers']."""
        menu = _build_menu_for_outlet(outlet_id=oid, mode=mode)
        outlet_name = str(menu.get("outlet_name") or f"KitchenIQ {oid}")
        for off in menu.get("active_offers") or []:
            if str(off["offer_id"]) == offer_id:
                return off, outlet_name
        raise HTTPException(
            status_code=409,
            detail="Only approved, unexpired, in-stock offers can produce a marketing poster.",
        )

    def _poster_outlet_name(oid: str) -> str:
        from src.orders.qr import ALLOWED_OUTLETS
        return f"KitchenIQ {oid}" if oid in ALLOWED_OUTLETS else oid

    @app.get("/api/promotions/calendar")
    def list_promo_calendar(
        outlet_id: str = "OUT01",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        oid = outlet_id.strip().upper()
        return {
            "outlet_id": oid,
            "items": promo_store.list_calendar(outlet_id=oid),
            "audit_log": promo_store.list_audit_log(outlet_id=oid, limit=30),
        }

    @app.post("/api/promotions/calendar")
    def create_promo_calendar(
        body: PromoCalendarCreateRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        _check_outlet(user, body.outlet_id)
        try:
            return promo_store.create_calendar_item(
                outlet_id=body.outlet_id,
                event_date=body.event_date,
                title=body.title,
                event_type=body.event_type,
                expected_uplift_pct=body.expected_uplift_pct,
                status=body.status,
                notes=body.notes,
                actor=user.username,
                actor_role=user.role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/promotions/calendar/{promo_id}")
    def update_promo_calendar(
        promo_id: int,
        body: PromoCalendarUpdateRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        existing = promo_store.get_calendar_item(promo_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Promotion {promo_id} not found.")
        _check_outlet(user, str(existing["outlet_id"]))
        try:
            return promo_store.update_calendar_item(
                promo_id,
                event_date=body.event_date,
                title=body.title,
                event_type=body.event_type,
                expected_uplift_pct=body.expected_uplift_pct,
                status=body.status,
                notes=body.notes,
                actor=user.username,
                actor_role=user.role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/promotions/calendar/{promo_id}")
    def delete_promo_calendar(
        promo_id: int,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        existing = promo_store.get_calendar_item(promo_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Promotion {promo_id} not found.")
        _check_outlet(user, str(existing["outlet_id"]))
        promo_store.delete_calendar_item(promo_id, actor=user.username, actor_role=user.role)
        return {"deleted": True, "promo_id": promo_id}

    @app.get("/api/promotions/uplift")
    def get_promo_uplift(
        outlet_id: str = "OUT01",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        return promo_store.measure_promotion_uplift(outlet_id=outlet_id, order_store=order_store)

    @app.get("/api/promotions/posters")
    def list_marketing_posters(
        outlet_id: str = "OUT01",
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
        _check_outlet(user, outlet_id)
        oid = outlet_id.strip().upper()
        # Staff may ONLY view/download/print already-approved posters for their outlet
        approved_only = user.role == "staff"
        return {
            "outlet_id": oid,
            "approved_only": approved_only,
            "templates": ["cafe_warm", "bold_special", "fresh_mint"],
            "posters": promo_store.list_posters(outlet_id=oid, approved_only=approved_only),
        }

    @app.post("/api/promotions/posters/generate")
    def generate_marketing_poster(
        body: PosterGenerateRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        from src.promotions.poster import generate_tagline

        _check_outlet(user, body.outlet_id)
        oid = body.outlet_id.strip().upper()
        off, _outlet_name = _find_eligible_approved_offer(oid, body.offer_id, body.mode)
        tagline, tag_src = generate_tagline(
            dish_name=str(off["dish_name"]),
            customer_label=str(off["customer_label"]),
            use_llm=body.use_llm,
        )
        qr_url = build_table_url(get_public_base_url(), oid, "Walk-in")
        return promo_store.upsert_poster_draft(
            outlet_id=oid,
            offer_id=str(off["offer_id"]),
            dish_name=str(off["dish_name"]),
            customer_label=str(off["customer_label"]),
            regular_price_inr=float(off["original_price_inr"]),
            discounted_price_inr=float(off["new_price_inr"]),
            discount_pct=float(off["discount_pct"]),
            valid_until=str(off["valid_until"]),
            template_style=body.template_style,
            tagline=tagline,
            tagline_source=tag_src,
            qr_url=qr_url,
            actor=user.username,
            actor_role=user.role,
        )

    @app.put("/api/promotions/posters/{poster_id}")
    def edit_marketing_poster(
        poster_id: int,
        body: PosterUpdateRequest,
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        from src.promotions.poster import validate_tagline

        existing = promo_store.get_poster(poster_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Poster {poster_id} not found.")
        _check_outlet(user, str(existing["outlet_id"]))
        clean_tag: str | None = None
        if body.tagline is not None:
            try:
                clean_tag = validate_tagline(body.tagline)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            return promo_store.update_poster(
                poster_id,
                template_style=body.template_style,
                tagline=clean_tag,
                tagline_source="manager_edit",
                actor=user.username,
                actor_role=user.role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/promotions/posters/{poster_id}/approve")
    def approve_marketing_poster(
        poster_id: int,
        mode: Literal["synthetic", "uploaded"] = "synthetic",
        user: AuthUser = Depends(require_roles("owner", "manager")),
    ) -> dict[str, Any]:
        existing = promo_store.get_poster(poster_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Poster {poster_id} not found.")
        oid = str(existing["outlet_id"])
        _check_outlet(user, oid)
        # Re-verify offer is still approved, unexpired, and in stock before locking approval
        _find_eligible_approved_offer(oid, str(existing["offer_id"]), mode)
        return promo_store.approve_poster(poster_id, actor=user.username, actor_role=user.role)

    @app.get("/api/promotions/posters/{poster_id}/svg")
    def get_marketing_poster_svg(
        poster_id: int,
        template_style: Literal["cafe_warm", "bold_special", "fresh_mint"] | None = None,
        user: AuthUser = Depends(get_current_user),
    ):
        from fastapi.responses import Response
        from src.promotions.poster import render_poster_svg

        existing = promo_store.get_poster(poster_id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Poster {poster_id} not found.")
        oid = str(existing["outlet_id"])
        _check_outlet(user, oid)
        if user.role == "staff" and existing["status"] != "approved":
            raise HTTPException(status_code=403, detail="Staff can only view approved posters.")
        tpl = template_style or str(existing["template_style"])
        try:
            svg = render_poster_svg(
                outlet_name=_poster_outlet_name(oid),
                dish_name=str(existing["dish_name"]),
                customer_label=str(existing["customer_label"]),
                regular_price_inr=float(existing["regular_price_inr"]),
                discounted_price_inr=float(existing["discounted_price_inr"]),
                discount_pct=float(existing["discount_pct"]),
                valid_until=str(existing["valid_until"]),
                template_style=tpl,
                tagline=str(existing["tagline"]),
                qr_url=str(existing["qr_url"]),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(content=svg, media_type="image/svg+xml")

    @app.get("/api/assistant/ask")
    def _dummy_health_guard(user: AuthUser = Depends(get_current_user)) -> None:  # pragma: no cover
        raise HTTPException(status_code=405, detail="Use POST /api/assistant/ask")

    @app.post("/api/assistant/ask")
    def ask_assistant(
        body: AssistantQuestion,
        user: AuthUser = Depends(get_current_user),
    ) -> dict[str, Any]:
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
