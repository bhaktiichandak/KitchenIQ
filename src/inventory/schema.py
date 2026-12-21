"""SQLite DDL schema (primary keys, foreign keys, and indexes) for Stage 2 simulation."""

from __future__ import annotations

import sqlite3

SCHEMA_TABLES_ORDER: tuple[str, ...] = (
    "outlets",
    "ingredients",
    "storage_capacity",
    "suppliers",
    "supplier_items",
    "transfer_costs",
    "policy_parameters",
    "inventory_batches",
    "pending_purchase_orders",
    "scheduled_deliveries",
    "scenario_labels",
)

DDL_STATEMENTS: tuple[str, ...] = (
    "PRAGMA foreign_keys = ON;",
    """
    CREATE TABLE IF NOT EXISTS outlets (
        outlet_id TEXT PRIMARY KEY,
        outlet_name TEXT NOT NULL,
        city TEXT NOT NULL,
        location TEXT NOT NULL,
        location_type TEXT NOT NULL,
        seating_capacity INTEGER NOT NULL CHECK (seating_capacity > 0),
        fictional_lat REAL NOT NULL,
        fictional_lon REAL NOT NULL,
        is_synthetic INTEGER NOT NULL DEFAULT 1
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS ingredients (
        ingredient_id TEXT PRIMARY KEY,
        ingredient_name TEXT NOT NULL UNIQUE,
        unit TEXT NOT NULL CHECK (unit IN ('kg', 'L')),
        storage_category TEXT NOT NULL CHECK (storage_category IN ('ambient', 'chilled', 'frozen')),
        shelf_life_days INTEGER NOT NULL CHECK (shelf_life_days > 0),
        perishability_class TEXT NOT NULL CHECK (perishability_class IN ('high', 'medium', 'low')),
        default_unit_cost REAL NOT NULL CHECK (default_unit_cost > 0),
        is_synthetic INTEGER NOT NULL DEFAULT 1
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS storage_capacity (
        outlet_id TEXT NOT NULL,
        storage_category TEXT NOT NULL CHECK (storage_category IN ('ambient', 'chilled', 'frozen')),
        max_capacity_qty REAL NOT NULL CHECK (max_capacity_qty > 0),
        capacity_unit TEXT NOT NULL,
        is_synthetic INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (outlet_id, storage_category),
        FOREIGN KEY (outlet_id) REFERENCES outlets (outlet_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS suppliers (
        supplier_id TEXT PRIMARY KEY,
        supplier_name TEXT NOT NULL UNIQUE,
        city TEXT NOT NULL,
        cold_chain_capable INTEGER NOT NULL CHECK (cold_chain_capable IN (0, 1)),
        reliability REAL NOT NULL CHECK (reliability > 0 AND reliability <= 1),
        payment_terms_days INTEGER NOT NULL CHECK (payment_terms_days >= 0),
        is_synthetic INTEGER NOT NULL DEFAULT 1
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS supplier_items (
        supplier_id TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        unit_price REAL NOT NULL CHECK (unit_price > 0),
        unit TEXT NOT NULL CHECK (unit IN ('kg', 'L')),
        min_order_qty REAL NOT NULL CHECK (min_order_qty > 0),
        pack_size REAL NOT NULL CHECK (pack_size > 0),
        lead_time_days_mean REAL NOT NULL CHECK (lead_time_days_mean > 0),
        lead_time_days_sd REAL NOT NULL CHECK (lead_time_days_sd >= 0),
        reliability REAL NOT NULL CHECK (reliability > 0 AND reliability <= 1),
        delivery_days_of_week TEXT NOT NULL,
        max_supply_capacity REAL NOT NULL CHECK (max_supply_capacity >= min_order_qty),
        is_single_source INTEGER NOT NULL CHECK (is_single_source IN (0, 1)),
        is_synthetic INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (supplier_id, outlet_id, ingredient_id),
        FOREIGN KEY (supplier_id) REFERENCES suppliers (supplier_id),
        FOREIGN KEY (outlet_id) REFERENCES outlets (outlet_id),
        FOREIGN KEY (ingredient_id) REFERENCES ingredients (ingredient_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS transfer_costs (
        from_outlet_id TEXT NOT NULL,
        to_outlet_id TEXT NOT NULL,
        distance_km REAL NOT NULL CHECK (distance_km > 0),
        cost_per_unit REAL NOT NULL CHECK (cost_per_unit >= 0),
        fixed_cost REAL NOT NULL CHECK (fixed_cost >= 0),
        lead_time_days INTEGER NOT NULL CHECK (lead_time_days >= 0),
        cold_chain_allowed INTEGER NOT NULL CHECK (cold_chain_allowed IN (0, 1)),
        is_synthetic INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (from_outlet_id, to_outlet_id),
        CHECK (from_outlet_id != to_outlet_id),
        FOREIGN KEY (from_outlet_id) REFERENCES outlets (outlet_id),
        FOREIGN KEY (to_outlet_id) REFERENCES outlets (outlet_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS policy_parameters (
        param_name TEXT PRIMARY KEY,
        param_value TEXT NOT NULL,
        param_type TEXT NOT NULL,
        unit TEXT NOT NULL,
        description TEXT NOT NULL,
        source_doc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS inventory_batches (
        snapshot_origin TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        batch_id TEXT NOT NULL,
        available_qty REAL NOT NULL CHECK (available_qty >= 0),
        reserved_qty REAL NOT NULL CHECK (reserved_qty >= 0),
        available_to_use_qty REAL NOT NULL CHECK (available_to_use_qty >= 0),
        unit TEXT NOT NULL CHECK (unit IN ('kg', 'L')),
        procurement_date TEXT NOT NULL,
        expiry_date TEXT NOT NULL,
        shelf_life_days INTEGER NOT NULL CHECK (shelf_life_days > 0),
        storage_category TEXT NOT NULL CHECK (storage_category IN ('ambient', 'chilled', 'frozen')),
        reorder_point REAL NOT NULL CHECK (reorder_point >= 0),
        safety_stock REAL NOT NULL CHECK (safety_stock >= 0),
        max_storage_capacity REAL NOT NULL CHECK (max_storage_capacity > 0),
        unit_cost REAL NOT NULL CHECK (unit_cost > 0),
        wastage_qty REAL NOT NULL CHECK (wastage_qty >= 0),
        is_synthetic INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (snapshot_origin, outlet_id, ingredient_id, batch_id),
        FOREIGN KEY (outlet_id) REFERENCES outlets (outlet_id),
        FOREIGN KEY (ingredient_id) REFERENCES ingredients (ingredient_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_purchase_orders (
        po_id TEXT PRIMARY KEY,
        snapshot_origin TEXT NOT NULL,
        supplier_id TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        order_date TEXT NOT NULL,
        expected_delivery_date TEXT NOT NULL,
        ordered_qty REAL NOT NULL CHECK (ordered_qty > 0),
        delivered_qty REAL NOT NULL CHECK (delivered_qty >= 0),
        remaining_qty REAL NOT NULL CHECK (remaining_qty >= 0),
        unit TEXT NOT NULL CHECK (unit IN ('kg', 'L')),
        unit_price REAL NOT NULL CHECK (unit_price > 0),
        total_cost REAL NOT NULL CHECK (total_cost >= 0),
        pack_size REAL NOT NULL CHECK (pack_size > 0),
        min_order_qty REAL NOT NULL CHECK (min_order_qty > 0),
        status TEXT NOT NULL CHECK (status IN ('on_time', 'delayed', 'partially_delivered')),
        delay_days INTEGER NOT NULL CHECK (delay_days >= 0),
        is_synthetic INTEGER NOT NULL DEFAULT 1,
        FOREIGN KEY (supplier_id, outlet_id, ingredient_id)
            REFERENCES supplier_items (supplier_id, outlet_id, ingredient_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS scheduled_deliveries (
        delivery_id TEXT PRIMARY KEY,
        po_id TEXT NOT NULL,
        snapshot_origin TEXT NOT NULL,
        supplier_id TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        scheduled_date TEXT NOT NULL,
        expected_qty REAL NOT NULL CHECK (expected_qty > 0),
        unit TEXT NOT NULL CHECK (unit IN ('kg', 'L')),
        delivery_status TEXT NOT NULL CHECK (
            delivery_status IN ('scheduled_on_time', 'delayed', 'partial_remaining')
        ),
        delay_days INTEGER NOT NULL CHECK (delay_days >= 0),
        is_synthetic INTEGER NOT NULL DEFAULT 1,
        FOREIGN KEY (po_id) REFERENCES pending_purchase_orders (po_id),
        FOREIGN KEY (supplier_id, outlet_id, ingredient_id)
            REFERENCES supplier_items (supplier_id, outlet_id, ingredient_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS scenario_labels (
        snapshot_origin TEXT NOT NULL,
        outlet_id TEXT NOT NULL,
        ingredient_id TEXT NOT NULL,
        scenario_type TEXT NOT NULL CHECK (
            scenario_type IN ('normal', 'shortage_prone', 'excess', 'near_expiry', 'delayed_delivery')
        ),
        target_cover_days REAL NOT NULL CHECK (target_cover_days >= 0),
        pre_origin_daily_consumption REAL NOT NULL CHECK (pre_origin_daily_consumption >= 0),
        actual_opening_cover_days REAL NOT NULL CHECK (actual_opening_cover_days >= 0),
        notes TEXT NOT NULL,
        is_test_only INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (snapshot_origin, outlet_id, ingredient_id),
        FOREIGN KEY (outlet_id) REFERENCES outlets (outlet_id),
        FOREIGN KEY (ingredient_id) REFERENCES ingredients (ingredient_id)
    );
    """,
    # Indexes for fast analytical / agent queries
    "CREATE INDEX IF NOT EXISTS idx_batches_origin_outlet ON inventory_batches (snapshot_origin, outlet_id);",
    "CREATE INDEX IF NOT EXISTS idx_batches_expiry ON inventory_batches (snapshot_origin, expiry_date);",
    "CREATE INDEX IF NOT EXISTS idx_batches_ing ON inventory_batches (ingredient_id);",
    "CREATE INDEX IF NOT EXISTS idx_supplier_items_oi ON supplier_items (outlet_id, ingredient_id);",
    "CREATE INDEX IF NOT EXISTS idx_pos_origin_oi ON pending_purchase_orders (snapshot_origin, outlet_id, ingredient_id);",
    "CREATE INDEX IF NOT EXISTS idx_deliv_origin_date ON scheduled_deliveries (snapshot_origin, scheduled_date);",
    "CREATE INDEX IF NOT EXISTS idx_labels_origin_type ON scenario_labels (snapshot_origin, scenario_type);",
)


def create_schema(conn: sqlite3.Connection) -> None:
    """Create all Stage 2 simulation tables and indexes (idempotent)."""
    conn.execute("PRAGMA foreign_keys = ON;")
    for stmt in DDL_STATEMENTS:
        conn.execute(stmt)
    conn.commit()
