"""Pydantic v2 schemas for validated Stage 4 recommendations and supplier scores."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Recommendation(BaseModel):
    """Single proposed, non-executed operational recommendation with numeric justification."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    origin: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    variant: Literal["warmup_v2", "stress_test_v1"]
    type: Literal["transfer", "purchase_order", "promotion", "escalation"]
    outlet_id: str
    ingredient_id: str
    ingredient_name: str
    quantity: float = Field(..., ge=0.0)
    unit: Literal["kg", "L"]
    counterparty_id: str = Field(..., description="Donor outlet_id, supplier_id, menu_item_id, or 'MANUAL_ESCALATION'.")
    arrival_date: str = Field(default="")
    cost_inr: float = Field(..., ge=0.0)
    expected_benefit_inr: float
    expected_stockout_prob_before: float = Field(..., ge=0.0, le=1.0)
    expected_stockout_prob_after: float = Field(..., ge=0.0, le=1.0)
    constraints_applied: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    numeric_justification: str = Field(..., min_length=10)
    data_timestamp: str
    status: Literal["proposed"] = "proposed"
    is_synthetic: bool = True


class SupplierCandidateScore(BaseModel):
    """Transparent scoring breakdown for one candidate supplier on a PO decision."""

    model_config = ConfigDict(extra="forbid")

    origin: str
    outlet_id: str
    ingredient_id: str
    supplier_id: str
    recommended_qty: float = Field(..., ge=0.0)
    pack_size: float = Field(..., gt=0.0)
    min_order_qty: float = Field(..., gt=0.0)
    max_supply_capacity: float = Field(..., ge=0.0)
    unit_price_inr: float = Field(..., gt=0.0)
    landed_cost_inr: float = Field(..., ge=0.0)
    lead_time_days_effective: int = Field(..., ge=0)
    days_until_stockout: int
    arrives_before_stockout: bool
    reliability: float = Field(..., gt=0.0, le=1.0)
    delivery_days_of_week: str
    landed_cost_score: float = Field(..., ge=0.0, le=1.0)
    lead_time_score: float = Field(..., ge=0.0, le=1.0)
    reliability_score: float = Field(..., ge=0.0, le=1.0)
    capacity_moq_score: float = Field(..., ge=0.0, le=1.0)
    weighted_score: float = Field(..., ge=0.0, le=1.0)
    feasible: bool
    selected: bool
    disqualification_reason: str = ""
