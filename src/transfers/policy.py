"""Single-source-of-truth loader for transfer policy parameters, routes, and ingredient metadata."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

from src import config
from src.perf_cache import read_csv_cached


@dataclass(frozen=True)
class TransferPolicy:
    min_donor_cover_days: float
    max_transfer_share_of_surplus: float
    expiry_buffer_days: int
    transfer_approval_threshold_inr: float


@dataclass(frozen=True)
class TransferRoute:
    from_outlet_id: str
    to_outlet_id: str
    distance_km: float
    cost_per_unit: float
    fixed_cost: float
    lead_time_days: int
    cold_chain_allowed: bool
    is_synthetic: bool

    def transport_cost(self, qty: float) -> float:
        if qty <= 0:
            return 0.0
        return round(self.fixed_cost + qty * self.cost_per_unit, 2)


def load_transfer_policy() -> TransferPolicy:
    df = read_csv_cached(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    vals = {str(r.param_name): str(r.param_value) for r in df.itertuples(index=False)}
    return TransferPolicy(
        min_donor_cover_days=float(vals.get("min_donor_cover_days_after_transfer", 2.5)),
        max_transfer_share_of_surplus=float(vals.get("max_transfer_share_of_surplus", 0.60)),
        expiry_buffer_days=int(float(vals.get("expiry_buffer_days", 2))),
        transfer_approval_threshold_inr=float(vals.get("transfer_approval_threshold_inr", 0.0)),
    )


def load_transfer_routes(override_df: pd.DataFrame | None = None) -> dict[tuple[str, str], TransferRoute]:
    df = override_df if override_df is not None else read_csv_cached(config.SIMULATED_DATA_DIR / "transfer_costs.csv")
    routes: dict[tuple[str, str], TransferRoute] = {}
    for r in df.itertuples(index=False):
        frm = str(r.from_outlet_id)
        to = str(r.to_outlet_id)
        routes[(frm, to)] = TransferRoute(
            from_outlet_id=frm,
            to_outlet_id=to,
            distance_km=float(r.distance_km),
            cost_per_unit=float(r.cost_per_unit),
            fixed_cost=float(r.fixed_cost),
            lead_time_days=int(float(r.lead_time_days)),
            cold_chain_allowed=bool(int(float(r.cold_chain_allowed))),
            is_synthetic=bool(int(float(getattr(r, "is_synthetic", 1)))),
        )
    return routes


def load_ingredient_meta() -> dict[str, dict[str, Any]]:
    df = read_csv_cached(config.SIMULATED_DATA_DIR / "ingredients.csv")
    out: dict[str, dict[str, Any]] = {}
    for r in df.itertuples(index=False):
        sc = str(r.storage_category).strip().lower()
        out[str(r.ingredient_id)] = {
            "ingredient_id": str(r.ingredient_id),
            "ingredient_name": str(r.ingredient_name),
            "unit": str(r.unit),
            "storage_category": sc,
            "requires_cold_chain": sc in ("chilled", "frozen"),
            "shelf_life_days": int(float(r.shelf_life_days)),
            "perishability_class": str(r.perishability_class),
            "unit_cost_inr": float(r.default_unit_cost),
        }
    return out


def compute_daily_p50_demand_by_outlet(forecast_df: pd.DataFrame) -> dict[tuple[str, str], list[tuple[str, float]]]:
    """Return {(outlet_id, ingredient_id): [(date_str, p50_qty), ...]} sorted by date."""
    if forecast_df.empty:
        return {}
    recipes = read_csv_cached(config.RECIPES_CSV)
    fc = forecast_df[["date", "outlet_id", "menu_item_id", "p50"]].copy()
    fc["p50"] = fc["p50"].astype(float)
    fc["date"] = fc["date"].astype(str).str[:10]
    rec = recipes[["menu_item_id", "ingredient_id", "qty_per_serving"]].copy()
    rec["qty_per_serving"] = rec["qty_per_serving"].astype(float)

    merged = fc.merge(rec, on="menu_item_id", how="inner")
    merged["need"] = merged["p50"] * merged["qty_per_serving"]
    agg = merged.groupby(["outlet_id", "ingredient_id", "date"], as_index=False)["need"].sum()
    agg = agg.sort_values(["outlet_id", "ingredient_id", "date"])

    out: dict[tuple[str, str], list[tuple[str, float]]] = {}
    for r in agg.itertuples(index=False):
        out.setdefault((str(r.outlet_id), str(r.ingredient_id)), []).append((str(r.date), float(r.need)))
    return out
