"""Monte Carlo transfer benefit evaluation (no hand-made imbalances; fixed seeds).

METHODOLOGY:
- **Opening stock (NO hand-made imbalances):** Every outlet ``(OUT01–OUT05)`` starts with
  its exact frozen ``baseline_sS`` order-up-to level ``S`` computed strictly from its OWN
  7-day P50 forecast, ``policy_parameters.csv`` safety stock days, ``warmup_config`` cycle
  days, and primary supplier lead time in ``supplier_items.csv``.
  Batch expiry equals ``today + shelf_life_days`` (capped cleanly at natural shelf life).
- **Demand draws (backtest error distribution):** Resamples signed joint residual vectors
  ``residual = demand_quantity - p50`` across ALL outlets and menu items by ``(date, origin)``
  from ``data/processed/recursive_forecast_backtest.csv`` (preserving cross-outlet and
  cross-item correlation, plus the known negative forecast bias). Clipped at ``0.0``.
- **Identical draws for Run A vs Run B:** Run A (NO transfers) and Run B (policy-compliant
  transfers triggered only when realized stock drifts below reorder point during the 7-day
  horizon) experience the **exact same opening stock and exact same realized demand path**.
- **Stock-out valuation (no double-counting across ingredients):**
  * Converts each ``(outlet, day, ingredient)`` shortage proportionally to unmet menu-item
    plates (capped at actual realized dish demand that day, taking the worst bottleneck
    ingredient per dish).
  * **Main metric:** lost gross margin (``regular_price - recipe_cost``).
  * **Shown separately:** lost revenue (``regular_price``).
- **Zero parameter tuning:** Uses ``policy_parameters.csv`` and ``transfer_costs.csv`` verbatim.
- All outputs are explicitly labelled **synthetic proof-of-concept simulation**.
"""

from __future__ import annotations

import copy
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src import config
from src.forecasting.extend_2026 import EXTENDED_SYNTH_DIR
from src.inventory import warmup_config as wc
from src.io_utils import read_csv_safe
from src.transfers.policy import load_ingredient_meta, load_transfer_policy, load_transfer_routes

ALL_OUTLETS: tuple[str, ...] = ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05")

_MC_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def _source_file_sig() -> tuple[tuple[str, int, int], ...]:
    paths: list[Path] = [
        EXTENDED_SYNTH_DIR / "live_forecast_today.csv",
        config.PROCESSED_DATA_DIR / "recursive_forecast_backtest.csv",
        config.RECIPES_CSV,
        config.SIMULATED_DATA_DIR / "policy_parameters.csv",
        config.SIMULATED_DATA_DIR / "supplier_items.csv",
        config.SIMULATED_DATA_DIR / "transfer_costs.csv",
        config.SIMULATED_DATA_DIR / "ingredients.csv",
    ]
    sig: list[tuple[str, int, int]] = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((str(p), -1, -1))
    return tuple(sig)


def _summarize(arr: np.ndarray) -> dict[str, float]:
    return {
        "mean": round(float(np.mean(arr)), 2),
        "median": round(float(np.median(arr)), 2),
        "p10": round(float(np.percentile(arr, 10)), 2),
        "p90": round(float(np.percentile(arr, 90)), 2),
    }


def _load_joint_residual_vectors(
    outlet_ids: list[str],
    item_ids: list[str],
) -> tuple[np.ndarray, int]:
    """Build matrix (n_vectors, n_outlets, n_items) of signed backtest residuals (actual - p50)."""
    bt = read_csv_safe(config.PROCESSED_DATA_DIR / "recursive_forecast_backtest.csv")
    bt["p50"] = bt["p50"].astype(float)
    bt["demand_quantity"] = bt["demand_quantity"].astype(float)
    bt["residual"] = bt["demand_quantity"] - bt["p50"]

    o_idx = {o: i for i, o in enumerate(outlet_ids)}
    m_idx = {m: i for i, m in enumerate(item_ids)}
    groups = list(bt.groupby(["origin", "date"]))
    vecs = np.zeros((len(groups), len(outlet_ids), len(item_ids)), dtype=np.float64)
    for g_i, (_, grp) in enumerate(groups):
        for r in grp.itertuples(index=False):
            oi = o_idx.get(str(r.outlet_id))
            mi = m_idx.get(str(r.menu_item_id))
            if oi is not None and mi is not None:
                vecs[g_i, oi, mi] = float(r.residual)
    return vecs, len(groups)


def run_monte_carlo_transfer_eval(
    *,
    n_draws: int = 200,
    seed: int = 42,
    horizon_days: int = 7,
    today: date | None = None,
    forecast_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Run paired Monte Carlo simulation (no transfers vs policy transfers) from baseline_sS opening stock."""
    today_d = today if today is not None else date.today()
    n_draws = max(10, min(1000, int(n_draws)))
    horizon_days = max(1, min(7, int(horizon_days)))

    cache_key: tuple[Any, ...] | None = None
    if forecast_df is None:
        cache_key = (int(n_draws), int(seed), int(horizon_days), today_d.isoformat(), _source_file_sig())
        cached = _MC_CACHE.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)

    rng = np.random.default_rng(int(seed))

    if forecast_df is None:
        fc_df = read_csv_safe(EXTENDED_SYNTH_DIR / "live_forecast_today.csv")
    else:
        fc_df = forecast_df.copy()

    fc_df["p50"] = fc_df["p50"].astype(float)
    fc_df["regular_price"] = fc_df["regular_price"].astype(float)
    fc_df["date"] = fc_df["date"].astype(str).str[:10]

    dates = sorted(fc_df["date"].unique().tolist())[:horizon_days]
    outlets = list(ALL_OUTLETS)
    items = sorted(fc_df["menu_item_id"].astype(str).unique().tolist())
    ing_meta = load_ingredient_meta()
    ing_ids = sorted(ing_meta.keys())

    n_o, n_m, n_k, n_t = len(outlets), len(items), len(ing_ids), len(dates)
    o_idx = {o: i for i, o in enumerate(outlets)}
    m_idx = {m: i for i, m in enumerate(items)}
    k_idx = {k: i for i, k in enumerate(ing_ids)}

    # Recipe matrix R[m, k] = qty of ingredient k per plate of menu item m
    recipes = read_csv_safe(config.RECIPES_CSV)
    R = np.zeros((n_m, n_k), dtype=np.float64)
    for r in recipes.itertuples(index=False):
        mi = m_idx.get(str(r.menu_item_id))
        ki = k_idx.get(str(r.ingredient_id))
        if mi is not None and ki is not None:
            R[mi, ki] = float(r.qty_per_serving)

    ing_cost = np.array([ing_meta[k]["unit_cost_inr"] for k in ing_ids], dtype=np.float64)
    ing_shelf = np.array([ing_meta[k]["shelf_life_days"] for k in ing_ids], dtype=np.int32)
    ing_cold = np.array([ing_meta[k]["requires_cold_chain"] for k in ing_ids], dtype=bool)
    ing_perish = [ing_meta[k]["perishability_class"] for k in ing_ids]

    # Menu item price & gross margin per plate
    dish_recipe_cost = R @ ing_cost
    price_map = fc_df.drop_duplicates("menu_item_id").set_index("menu_item_id")["regular_price"].to_dict()
    dish_price = np.array([float(price_map.get(m, 0.0)) for m in items], dtype=np.float64)
    dish_margin = np.maximum(0.0, dish_price - dish_recipe_cost)

    # Forecast demand tensor F[t, o, m]
    F = np.zeros((n_t, n_o, n_m), dtype=np.float64)
    fc_win = fc_df.loc[fc_df["date"].isin(dates)]
    d_idx = {d: i for i, d in enumerate(dates)}
    for r in fc_win.itertuples(index=False):
        ti = d_idx.get(str(r.date))
        oi = o_idx.get(str(r.outlet_id))
        mi = m_idx.get(str(r.menu_item_id))
        if ti is not None and oi is not None and mi is not None:
            F[ti, oi, mi] = float(r.p50)

    # Expected daily ingredient demand avg_ing[o, k]
    F_ing = np.einsum("tom,mk->tok", F, R)
    avg_ing = np.mean(F_ing, axis=0)

    # Exact frozen baseline_sS opening stock S[o, k] computed from EACH outlet's own forecast (ZERO hand-made imbalances!)
    policy_df = read_csv_safe(config.SIMULATED_DATA_DIR / "policy_parameters.csv")
    pol_map = {str(r.param_name): float(r.param_value) for r in policy_df.itertuples(index=False) if str(r.param_type) in ("float", "int")}
    sup_items = read_csv_safe(config.SIMULATED_DATA_DIR / "supplier_items.csv")
    lt_map: dict[tuple[str, str], float] = {}
    for (oid, iid), grp in sup_items.groupby(["outlet_id", "ingredient_id"]):
        lt_map[(str(oid), str(iid))] = float(grp.sort_values(["unit_price", "supplier_id"]).iloc[0]["lead_time_days_mean"])

    S_open = np.zeros((n_o, n_k), dtype=np.float64)
    rop_mat = np.zeros((n_o, n_k), dtype=np.float64)
    for oi, oid in enumerate(outlets):
        for ki, iid in enumerate(ing_ids):
            avg_d = avg_ing[oi, ki]
            if avg_d <= 0:
                continue
            perish = ing_perish[ki]
            sl = int(ing_shelf[ki])
            ss_days = float(pol_map[f"safety_stock_days_{perish}_perish"])
            cyc_days = min(
                float(wc.TARGET_CYCLE_DAYS_BY_PERISH[perish]),
                max(1.0, sl * wc.MAX_CYCLE_SHELF_LIFE_FRAC),
            )
            lt_mean = lt_map.get((oid, iid), 2.0)
            rop = avg_d * (ss_days + lt_mean)
            rop_mat[oi, ki] = rop
            S_open[oi, ki] = rop + avg_d * cyc_days

    policy = load_transfer_policy()
    routes = load_transfer_routes()
    route_lt = np.full((n_o, n_o), 99, dtype=np.int32)
    route_fixed = np.zeros((n_o, n_o), dtype=np.float64)
    route_var = np.zeros((n_o, n_o), dtype=np.float64)
    route_cold = np.zeros((n_o, n_o), dtype=bool)
    for (fo, to), rt in routes.items():
        if fo in o_idx and to in o_idx:
            i, j = o_idx[fo], o_idx[to]
            route_lt[i, j] = rt.lead_time_days
            route_fixed[i, j] = rt.fixed_cost
            route_var[i, j] = rt.cost_per_unit
            route_cold[i, j] = rt.cold_chain_allowed

    # Load joint signed backtest residuals (actual - p50)
    resid_vecs, n_resid_vecs = _load_joint_residual_vectors(outlets, items)
    mean_resid_bias = round(float(np.mean(resid_vecs)), 3)

    # Pre-sample identical realized demand draws for Run A and Run B: shape (n_draws, n_t, n_o, n_m)
    draw_idx = rng.integers(0, n_resid_vecs, size=(n_draws, n_t))
    realized_dish_demand = np.maximum(0.0, F[None, :, :, :] + resid_vecs[draw_idx])
    realized_ing_demand = np.einsum("dtom,mk->dtok", realized_dish_demand, R)

    # Precompute static arrays for fast vectorized inner loop (math-identical to per-item loop)
    recipe_mask = R > 0
    has_recipe_mask = recipe_mask.any(axis=1)[None, :]
    dish_price_bc = dish_price[None, :]
    dish_margin_bc = dish_margin[None, :]
    ing_shelf_list = ing_shelf.tolist()
    ing_cost_list = ing_cost.tolist()
    ing_cold_list = ing_cold.tolist()
    route_lt_list = route_lt.tolist()
    route_fixed_list = route_fixed.tolist()
    route_var_list = route_var.tolist()
    route_cold_list = route_cold.tolist()
    avg_ing_list = avg_ing.tolist()
    rop_list = rop_mat.tolist()
    min_cover = policy.min_donor_cover_days
    max_share = policy.max_transfer_share_of_surplus
    exp_buf = policy.expiry_buffer_days

    def _run_sim(allow_transfers: bool):
        unmet_units_arr = np.zeros(n_draws, dtype=np.float64)
        lost_rev_arr = np.zeros(n_draws, dtype=np.float64)
        lost_gm_arr = np.zeros(n_draws, dtype=np.float64)
        waste_inr_arr = np.zeros(n_draws, dtype=np.float64)
        tr_cost_arr = np.zeros(n_draws, dtype=np.float64)
        tr_count_arr = np.zeros(n_draws, dtype=np.float64)

        for d in range(n_draws):
            stock = S_open.copy()
            # In-transit arrivals: list of (arrival_day_t, to_oi, ki, qty)
            in_transit: list[tuple[int, int, int, float]] = []
            tot_u = 0.0
            tot_rev = 0.0
            tot_gm = 0.0
            tot_w = 0.0
            tot_tc = 0.0
            tot_n_tr = 0

            for t in range(n_t):
                # 1. Deliver scheduled in-transit transfers
                if in_transit:
                    still_transit = []
                    for arr_t, to_i, ki, q in in_transit:
                        if arr_t <= t:
                            stock[to_i, ki] += q
                        else:
                            still_transit.append((arr_t, to_i, ki, q))
                    in_transit = still_transit

                # 2. Remove stock whose natural shelf life expired before day t (expiry_day = ing_shelf - 1)
                for ki in range(n_k):
                    if t > ing_shelf_list[ki]:
                        tot_w += float(np.sum(stock[:, ki])) * ing_cost_list[ki]
                        stock[:, ki] = 0.0

                # 3. Serve realized dish demand; compute unmet dish plates (worst bottleneck ingredient, no double-count!)
                dish_dem = realized_dish_demand[d, t]  # (o, m)
                ing_need = realized_ing_demand[d, t]   # (o, k)
                avail_ratio = np.ones((n_o, n_k), dtype=np.float64)
                pos = ing_need > 1e-9
                avail_ratio[pos] = np.clip(stock[pos] / ing_need[pos], 0.0, 1.0)
                stock = np.maximum(0.0, stock - ing_need)

                if np.any(avail_ratio < 1.0):
                    served_frac = np.where(recipe_mask[None, :, :], avail_ratio[:, None, :], 1.0).min(axis=2)
                    unmet_mat = np.where((dish_dem > 1e-9) & has_recipe_mask, dish_dem * (1.0 - served_frac), 0.0)
                    short_mask = unmet_mat > 1e-6
                    if np.any(short_mask):
                        unmet_vals = unmet_mat[short_mask]
                        tot_u += float(np.sum(unmet_vals))
                        tot_rev += float(np.sum(unmet_mat * dish_price_bc * short_mask))
                        tot_gm += float(np.sum(unmet_mat * dish_margin_bc * short_mask))

                # 4. End-of-day dynamic transfer check (policy-compliant, only when allow_transfers=True)
                if allow_transfers and t < n_t - 1:
                    stock_list = stock.tolist()
                    active_pairs = {(a_to, a_k) for _, a_to, a_k, _ in in_transit}
                    for ki in range(n_k):
                        is_cold = ing_cold_list[ki]
                        shelf_k = ing_shelf_list[ki]
                        for to_i in range(n_o):
                            avg_to = avg_ing_list[to_i][ki]
                            cur_to = stock_list[to_i][ki]
                            rop_to = rop_list[to_i][ki]
                            if avg_to <= 0 or cur_to >= rop_to:
                                continue
                            if (to_i, ki) in active_pairs:
                                continue
                            need_q = rop_to - cur_to
                            best = None
                            for fr_i in range(n_o):
                                if fr_i == to_i:
                                    continue
                                lt = route_lt_list[fr_i][to_i]
                                if lt >= 90 or (t + lt >= n_t):
                                    continue
                                if is_cold and not route_cold_list[fr_i][to_i]:
                                    continue
                                if shelf_k - (t + lt) < exp_buf:
                                    continue
                                min_keep = avg_ing_list[fr_i][ki] * min_cover
                                max_give = max(0.0, stock_list[fr_i][ki] - min_keep) * max_share
                                if max_give <= 0.5:
                                    continue
                                take = need_q if need_q < max_give else max_give
                                if best is None or take > best[1]:
                                    best = (fr_i, take, lt)
                            if best is not None:
                                fr_i, take, lt = best
                                stock_list[fr_i][ki] -= take
                                stock[fr_i, ki] = stock_list[fr_i][ki]
                                in_transit.append((t + lt, to_i, ki, take))
                                active_pairs.add((to_i, ki))
                                tot_tc += route_fixed_list[fr_i][to_i] + take * route_var_list[fr_i][to_i]
                                tot_n_tr += 1

            unmet_units_arr[d] = tot_u
            lost_rev_arr[d] = tot_rev
            lost_gm_arr[d] = tot_gm
            waste_inr_arr[d] = tot_w
            tr_cost_arr[d] = tot_tc
            tr_count_arr[d] = tot_n_tr

        return {
            "unmet_units": unmet_units_arr,
            "lost_rev": lost_rev_arr,
            "lost_gm": lost_gm_arr,
            "waste_inr": waste_inr_arr,
            "tr_cost": tr_cost_arr,
            "tr_count": tr_count_arr,
        }

    run_a = _run_sim(False)
    run_b = _run_sim(True)

    avoided_units = run_a["unmet_units"] - run_b["unmet_units"]
    avoided_rev = run_a["lost_rev"] - run_b["lost_rev"]
    avoided_gm = run_a["lost_gm"] - run_b["lost_gm"]
    waste_saved = run_a["waste_inr"] - run_b["waste_inr"]
    tr_cost = run_b["tr_cost"]
    net_benefit = avoided_gm + waste_saved - tr_cost
    share_helped = round(float(np.mean(net_benefit > 0.0)), 4)

    mean_waste_saved = float(np.mean(waste_saved))
    med_waste_saved = float(np.median(waste_saved))
    if abs(med_waste_saved) < 0.01 and abs(mean_waste_saved) < 10.0:
        waste_explanation = (
            f"Waste was essentially NOT reduced (mean waste saved: ₹{mean_waste_saved:,.2f}, median: ₹{med_waste_saved:,.2f}). "
            f"Opening stock starts fresh from each outlet's baseline_sS target with natural shelf life (≥ 7 days), "
            f"and policy expiry_buffer_days ({policy.expiry_buffer_days}d) blocks moving any batch already close to expiry."
        )
    else:
        waste_explanation = (
            f"Mean simulated waste saved was ₹{mean_waste_saved:,.2f} (median: ₹{med_waste_saved:,.2f}). "
            f"Transfers are constrained by expiry_buffer_days = {policy.expiry_buffer_days}d."
        )

    result = {
        "is_synthetic": True,
        "seed": int(seed),
        "n_draws": n_draws,
        "horizon_days": horizon_days,
        "as_of_date": today_d.isoformat(),
        "residual_source": "data/processed/recursive_forecast_backtest.csv (signed actual - p50, joint by origin & date)",
        "residual_vector_count": n_resid_vecs,
        "residual_mean_bias_plates": mean_resid_bias,
        "opening_stock_policy": "baseline_sS (frozen safety_stock_days + primary lead time + target_cycle; zero hand-made imbalances)",
        "transfer_policy": {
            "min_donor_cover_days_after_transfer": policy.min_donor_cover_days,
            "max_transfer_share_of_surplus": policy.max_transfer_share_of_surplus,
            "expiry_buffer_days": policy.expiry_buffer_days,
        },
        "avg_transfers_per_draw": round(float(np.mean(run_b["tr_count"])), 2),
        "share_of_draws_helped": share_helped,
        "share_of_draws_helped_pct": round(100.0 * share_helped, 1),
        "valuation_note": "Main metric is LOST GROSS MARGIN (price − recipe cost). Lost revenue is reported separately.",
        "waste_explanation": waste_explanation,
        "metrics": {
            "stockouts_avoided_units": _summarize(avoided_units),
            "stockouts_avoided_gross_margin_inr": _summarize(avoided_gm),
            "stockouts_avoided_revenue_inr": _summarize(avoided_rev),
            "waste_saved_inr": _summarize(waste_saved),
            "transport_cost_inr": _summarize(tr_cost),
            "net_benefit_inr": _summarize(net_benefit),
        },
        "disclaimer": (
            "SYNTHETIC PROOF-OF-CONCEPT SIMULATION: uses synthetic 2026 forecast, synthetic backtest residuals, "
            "standardized recipes, and synthetic transport costs (₹250 fixed + per-unit). "
            "NOT validated real-world savings."
        ),
    }
    if cache_key is not None:
        _MC_CACHE[cache_key] = copy.deepcopy(result)
    return result
