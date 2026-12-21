# KitchenIQ Stage 2 — Simulated Operational Database Schema

> **Disclaimers:**
> - **Synthetic proof of concept:** Every table in `data/simulated/kitcheniq_simulation.sqlite` (and matching CSVs in `data/simulated/*.csv`) is **synthetic data** generated with `numpy.random.default_rng(42)` for stress-testing and historical backtest replay.
> - **Historical replay, NOT current inventory:** Snapshots are anchored to the 4 backtest forecast origins: `2025-11-30`, `2025-12-07`, `2025-12-14`, `2025-12-21`.
> - **Recipes assumption:** **Recipes in `recipes.csv` are standardized assumptions, not learned from data.**
> - **Anti-leakage guarantee:** Opening stock, reorder points, safety stock, and storage capacities are sized strictly from raw historical demand in the 28 days ending on each `snapshot_origin`. Post-origin demand and forecast files are never read by `src/inventory/simulate.py`.
> - **Test-only isolation:** `scenario_labels` is strictly for testing and evaluation. No forecast model, optimizer, or AI agent may read it.

- **Database file:** `data/simulated/kitcheniq_simulation.sqlite` (`PRAGMA foreign_keys = ON`)
- **DDL source:** `src/inventory/schema.py`
- **Generator:** `src/inventory/simulate.py` (configurable via `src/inventory/sim_config.py`)
- **Validator:** `src/inventory/validate.py` (`28/28` rules passed, `0` violations)
- **Random seed:** `42` (`src/config.py::RANDOM_SEED`)

## Table Inventory

| # | Table | Rows (seed=42) | Primary Key | Foreign Keys | Purpose |
|---:|---|---:|---|---|---|
| 1 | `outlets` | `5` | `outlet_id` | — | Outlet metadata and fictional Nagpur coordinates for transfer distances |
| 2 | `ingredients` | `31` | `ingredient_id` | — | Ingredient master with storage category, shelf life, perishability, default cost |
| 3 | `storage_capacity` | `15` | `(outlet_id, storage_category)` | `outlet_id -> outlets` | Capacity cap per outlet and storage zone (`ambient`, `chilled`, `frozen`) |
| 4 | `suppliers` | `8` | `supplier_id` | — | Fictional supplier directory with cold-chain flag, reliability, payment terms |
| 5 | `supplier_items` | `297` | `(supplier_id, outlet_id, ingredient_id)` | `supplier_id -> suppliers`, `outlet_id -> outlets`, `ingredient_id -> ingredients` | Supplier-outlet-ingredient pricing, MOQ, pack size, lead times, delivery days (`26` multi-source, `5` single-source ingredients) |
| 6 | `transfer_costs` | `20` | `(from_outlet_id, to_outlet_id)` | `from_outlet_id -> outlets`, `to_outlet_id -> outlets` | Directed inter-outlet Haversine distances, variable & fixed transfer costs, lead time, cold-chain flag |
| 7 | `policy_parameters` | `12` | `param_name` | — | Authoritative operational & governance policy thresholds (to match Stage 5 RAG docs) |
| 8 | `inventory_batches` | `1,680` | `(snapshot_origin, outlet_id, ingredient_id, batch_id)` | `outlet_id -> outlets`, `ingredient_id -> ingredients` | Multi-batch FEFO opening inventory snapshots per origin/outlet/ingredient |
| 9 | `pending_purchase_orders` | `184` | `po_id` | `(supplier_id, outlet_id, ingredient_id) -> supplier_items` | Open synthetic POs (`71` on_time, `71` delayed, `42` partially_delivered) |
| 10 | `scheduled_deliveries` | `184` | `delivery_id` | `po_id -> pending_purchase_orders`, `(supplier_id, outlet_id, ingredient_id) -> supplier_items` | Expected incoming delivery dates and remaining quantities linked to open POs |
| 11 | `scenario_labels` | `620` | `(snapshot_origin, outlet_id, ingredient_id)` | `outlet_id -> outlets`, `ingredient_id -> ingredients` | **Evaluation/test only:** stress-test scenario type assigned at generation |

## Column Specifications

### `outlets`
`outlet_id` (TEXT PK), `outlet_name` (TEXT), `city` (TEXT), `location` (TEXT), `location_type` (TEXT), `seating_capacity` (INTEGER > 0), `fictional_lat` (REAL), `fictional_lon` (REAL), `is_synthetic` (INTEGER).

### `ingredients`
`ingredient_id` (TEXT PK), `ingredient_name` (TEXT UNIQUE), `unit` (TEXT: `kg`/`L`), `storage_category` (TEXT: `ambient`/`chilled`/`frozen`), `shelf_life_days` (INTEGER > 0), `perishability_class` (TEXT: `high`/`medium`/`low`), `default_unit_cost` (REAL > 0, INR), `is_synthetic` (INTEGER).

### `storage_capacity`
`outlet_id` (TEXT PK/FK), `storage_category` (TEXT PK: `ambient`/`chilled`/`frozen`), `max_capacity_qty` (REAL > 0), `capacity_unit` (TEXT: `kg_or_L_equiv`), `is_synthetic` (INTEGER).

### `suppliers`
`supplier_id` (TEXT PK), `supplier_name` (TEXT UNIQUE, fictional), `city` (TEXT), `cold_chain_capable` (INTEGER 0/1), `reliability` (REAL in `(0, 1]`), `payment_terms_days` (INTEGER >= 0), `is_synthetic` (INTEGER).

### `supplier_items`
`supplier_id` (TEXT PK/FK), `outlet_id` (TEXT PK/FK), `ingredient_id` (TEXT PK/FK), `unit_price` (REAL > 0, INR), `unit` (TEXT: `kg`/`L`), `min_order_qty` (REAL > 0), `pack_size` (REAL > 0), `lead_time_days_mean` (REAL > 0), `lead_time_days_sd` (REAL >= 0), `reliability` (REAL in `(0, 1]`), `delivery_days_of_week` (TEXT), `max_supply_capacity` (REAL >= `min_order_qty`), `is_single_source` (INTEGER 0/1), `is_synthetic` (INTEGER).

### `transfer_costs`
`from_outlet_id` (TEXT PK/FK), `to_outlet_id` (TEXT PK/FK, `!= from_outlet_id`), `distance_km` (REAL > 0), `cost_per_unit` (REAL >= 0, INR), `fixed_cost` (REAL >= 0, INR), `lead_time_days` (INTEGER >= 0), `cold_chain_allowed` (INTEGER 0/1), `is_synthetic` (INTEGER).

### `policy_parameters`
`param_name` (TEXT PK), `param_value` (TEXT), `param_type` (TEXT), `unit` (TEXT), `description` (TEXT), `source_doc` (TEXT).

### `inventory_batches`
`snapshot_origin` (TEXT PK), `outlet_id` (TEXT PK/FK), `ingredient_id` (TEXT PK/FK), `batch_id` (TEXT PK), `available_qty` (REAL >= 0), `reserved_qty` (REAL >= 0), `available_to_use_qty` (REAL `= available_qty - reserved_qty`), `unit` (TEXT: `kg`/`L`), `procurement_date` (TEXT YYYY-MM-DD), `expiry_date` (TEXT YYYY-MM-DD, strictly `> procurement_date`), `shelf_life_days` (INTEGER > 0), `storage_category` (TEXT), `reorder_point` (REAL >= 0), `safety_stock` (REAL >= 0), `max_storage_capacity` (REAL > 0), `unit_cost` (REAL > 0, INR), `wastage_qty` (REAL >= 0), `is_synthetic` (INTEGER).

### `pending_purchase_orders`
`po_id` (TEXT PK), `snapshot_origin` (TEXT), `supplier_id` (TEXT FK), `outlet_id` (TEXT FK), `ingredient_id` (TEXT FK), `order_date` (TEXT YYYY-MM-DD), `expected_delivery_date` (TEXT YYYY-MM-DD), `ordered_qty` (REAL > 0, `>= min_order_qty`, multiple of `pack_size`), `delivered_qty` (REAL >= 0), `remaining_qty` (REAL `= ordered_qty - delivered_qty`), `unit` (TEXT), `unit_price` (REAL > 0), `total_cost` (REAL >= 0), `pack_size` (REAL > 0), `min_order_qty` (REAL > 0), `status` (TEXT: `on_time`/`delayed`/`partially_delivered`), `delay_days` (INTEGER >= 0), `is_synthetic` (INTEGER).

### `scheduled_deliveries`
`delivery_id` (TEXT PK), `po_id` (TEXT FK), `snapshot_origin` (TEXT), `supplier_id` (TEXT FK), `outlet_id` (TEXT FK), `ingredient_id` (TEXT FK), `scheduled_date` (TEXT YYYY-MM-DD), `expected_qty` (REAL > 0), `unit` (TEXT), `delivery_status` (TEXT: `scheduled_on_time`/`delayed`/`partial_remaining`), `delay_days` (INTEGER >= 0), `is_synthetic` (INTEGER).

### `scenario_labels` *(TEST & EVALUATION ONLY)*
`snapshot_origin` (TEXT PK), `outlet_id` (TEXT PK/FK), `ingredient_id` (TEXT PK/FK), `scenario_type` (TEXT: `normal`/`shortage_prone`/`excess`/`near_expiry`/`delayed_delivery`), `target_cover_days` (REAL >= 0), `pre_origin_daily_consumption` (REAL >= 0), `actual_opening_cover_days` (REAL >= 0), `notes` (TEXT), `is_test_only` (INTEGER = 1).

## Indexes
- `idx_batches_origin_outlet` on `inventory_batches (snapshot_origin, outlet_id)`
- `idx_batches_expiry` on `inventory_batches (snapshot_origin, expiry_date)`
- `idx_batches_ing` on `inventory_batches (ingredient_id)`
- `idx_supplier_items_oi` on `supplier_items (outlet_id, ingredient_id)`
- `idx_pos_origin_oi` on `pending_purchase_orders (snapshot_origin, outlet_id, ingredient_id)`
- `idx_deliv_origin_date` on `scheduled_deliveries (snapshot_origin, scheduled_date)`
- `idx_labels_origin_type` on `scenario_labels (snapshot_origin, scenario_type)`
