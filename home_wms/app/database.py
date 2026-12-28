"""SQLite schema, connection management, and seed data for Home WMS."""

from __future__ import annotations

import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from app.config import get_db_path

# Unambiguous uppercase alphanumeric alphabet (no 0/O/1/I)
SHORT_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today_iso() -> str:
    return datetime.now().date().isoformat()


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(get_db_path()), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def generate_short_code(conn: sqlite3.Connection, table: str, length: int = 4) -> str:
    if table not in ("zones", "stock_lots"):
        raise ValueError(f"Unsupported table for short_code: {table}")
    for _ in range(200):
        code = "".join(secrets.choice(SHORT_CODE_ALPHABET) for _ in range(length))
        row = conn.execute(
            f"SELECT 1 FROM {table} WHERE short_code = ?",
            (code,),
        ).fetchone()
        if not row:
            return code
    # Fallback to longer code if keyspace fills up
    return "".join(secrets.choice(SHORT_CODE_ALPHABET) for _ in range(length + 2))


def init_db() -> None:
    with db_session() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS zones (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                parent_id INTEGER REFERENCES zones(id) ON DELETE SET NULL,
                icon TEXT NOT NULL DEFAULT 'package',
                short_code TEXT UNIQUE NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'Pantry',
                barcode TEXT,
                zone_id INTEGER REFERENCES zones(id) ON DELETE SET NULL,
                unit TEXT NOT NULL DEFAULT 'pcs',
                par_level REAL NOT NULL DEFAULT 1,
                restock_qty REAL NOT NULL DEFAULT 1,
                default_shelf_life_days INTEGER,
                open_shelf_life_days INTEGER,
                auto_restock INTEGER NOT NULL DEFAULT 1,
                preferred_store TEXT,
                image_url TEXT,
                notes TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_items_barcode ON items(barcode);
            CREATE INDEX IF NOT EXISTS idx_items_zone ON items(zone_id);

            CREATE TABLE IF NOT EXISTS stock_lots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                zone_id INTEGER REFERENCES zones(id) ON DELETE SET NULL,
                short_code TEXT UNIQUE NOT NULL,
                quantity REAL NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'sealed',
                expiry_date TEXT,
                opened_at TEXT,
                opened_expiry_date TEXT,
                is_leftover INTEGER NOT NULL DEFAULT 0,
                notes TEXT,
                created_at TEXT NOT NULL,
                consumed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_lots_short_code ON stock_lots(short_code);
            CREATE INDEX IF NOT EXISTS idx_lots_item ON stock_lots(item_id);
            CREATE INDEX IF NOT EXISTS idx_lots_status ON stock_lots(status);

            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                store TEXT,
                price REAL NOT NULL,
                quantity REAL NOT NULL DEFAULT 1,
                unit_price REAL,
                purchased_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'manual'
            );
            CREATE INDEX IF NOT EXISTS idx_price_item ON price_history(item_id);

            CREATE TABLE IF NOT EXISTS grocery_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
                item_name TEXT NOT NULL,
                quantity REAL NOT NULL DEFAULT 1,
                unit TEXT NOT NULL DEFAULT 'pcs',
                status TEXT NOT NULL DEFAULT 'pending',
                ha_synced INTEGER NOT NULL DEFAULT 0,
                ha_todo_entity TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                synced_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_grocery_status ON grocery_queue(status);

            CREATE TABLE IF NOT EXISTS action_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action_type TEXT NOT NULL,
                lot_id INTEGER,
                prev_state_json TEXT NOT NULL,
                grocery_entry_id INTEGER,
                created_at TEXT NOT NULL,
                undone INTEGER NOT NULL DEFAULT 0
            );
            """
        )

        # Seed default starter zones & nested bins on first run
        count = conn.execute("SELECT COUNT(*) FROM zones").fetchone()[0]
        if count == 0:
            now = utc_now_iso()

            def add_zone(name: str, icon: str, parent_id: int | None = None) -> int:
                code = generate_short_code(conn, "zones")
                cur = conn.execute(
                    "INSERT INTO zones (name, parent_id, icon, short_code, created_at) VALUES (?, ?, ?, ?, ?)",
                    (name, parent_id, icon, code, now),
                )
                return int(cur.lastrowid)

            fridge_id = add_zone("Fridge", "fridge")
            add_zone("Deli Drawer", "layers", fridge_id)
            add_zone("Top Shelf", "layers", fridge_id)

            freezer_id = add_zone("Freezer", "snowflake")
            add_zone("Leftovers Bin", "utensils", freezer_id)

            pantry_id = add_zone("Pantry", "archive")
            add_zone("Dry Goods", "package", pantry_id)
            add_zone("Cans & Jars", "package", pantry_id)

            add_zone("Household Supplies", "spray-can")
            add_zone("Garage", "warehouse")
