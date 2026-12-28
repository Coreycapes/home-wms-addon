"""Auto-restock evaluation and Google Keep / Home Assistant todo sync."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.config import load_settings
from app.database import db_session, utc_now_iso
from app.services.ha_client import HomeAssistantClient


def format_grocery_label(
    name: str,
    quantity: float,
    unit: str = "pcs",
    package_size: str | None = None,
) -> str:
    clean_size = (package_size or "").strip()
    display_name = f"{name} ({clean_size})" if clean_size else name
    qty = float(quantity or 1)
    qty_str = str(int(qty)) if qty.is_integer() else f"{qty:.1f}"
    if qty > 1:
        return f"{display_name} (x{qty_str})"
    return display_name


def get_item_active_qty(conn: sqlite3.Connection, item_id: int) -> float:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(quantity), 0) AS total
        FROM stock_lots
        WHERE item_id = ? AND status != 'consumed'
        """,
        (item_id,),
    ).fetchone()
    return float(row["total"]) if row else 0.0


def queue_item_restock_local(conn: sqlite3.Connection, item_id: int) -> dict[str, Any]:
    """Check if an item fell below par_level and queue locally without holding DB locks during HTTP."""
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if not item:
        return {"triggered": False, "grocery_entry_id": None, "ha_synced": False, "needs_sync": False}

    total_qty = get_item_active_qty(conn, item_id)
    par_level = float(item["par_level"]) if item["par_level"] is not None else 0.0
    restock_qty = float(item["restock_qty"]) if item["restock_qty"] is not None else 0.0
    auto_restock = bool(item["auto_restock"])

    # Allow 0 for par_level or restock_qty -> disables auto-restock for that item
    if not auto_restock or par_level <= 0 or restock_qty <= 0 or total_qty >= par_level:
        return {
            "triggered": False,
            "total_qty": total_qty,
            "par_level": par_level,
            "restock_qty": restock_qty,
            "grocery_entry_id": None,
            "ha_synced": False,
            "needs_sync": False,
        }

    # Avoid duplicate pending entries for the same item
    existing = conn.execute(
        """
        SELECT * FROM grocery_queue
        WHERE item_id = ? AND status = 'pending'
        ORDER BY id DESC LIMIT 1
        """,
        (item_id,),
    ).fetchone()

    settings = load_settings()
    target_entity = settings.ha_todo_entity

    if existing:
        entry_id = int(existing["id"])
        already_synced = bool(existing["ha_synced"])
        return {
            "triggered": False,
            "duplicate": True,
            "total_qty": total_qty,
            "par_level": par_level,
            "grocery_entry_id": entry_id,
            "ha_synced": already_synced,
            "needs_sync": False,
            "message": f"{item['name']} is already on your grocery list.",
        }

    item_size = (item["package_size"] or "").strip() or None
    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO grocery_queue
            (item_id, item_name, package_size, quantity, unit, status, ha_synced, ha_todo_entity, created_at)
        VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?)
        """,
        (item_id, item["name"], item_size, restock_qty, item["unit"], target_entity, now),
    )
    entry_id = int(cur.lastrowid)
    label = format_grocery_label(item["name"], restock_qty, item["unit"], item_size)

    return {
        "triggered": True,
        "total_qty": total_qty,
        "par_level": par_level,
        "grocery_entry_id": entry_id,
        "ha_synced": False,
        "needs_sync": bool(settings.auto_sync_ha and target_entity),
        "target_entity": target_entity,
        "label": label,
        "item_name": item["name"],
        "message": f"Added {item['name']} to your local grocery queue.",
    }


async def sync_single_restock_entry(
    restock_info: dict[str, Any],
    ha_client: HomeAssistantClient | None = None,
) -> dict[str, Any]:
    """Push a committed grocery_queue row to Home Assistant outside any SQLite transaction."""
    if not restock_info.get("triggered") or not restock_info.get("needs_sync"):
        restock_info.pop("needs_sync", None)
        return restock_info

    settings = load_settings()
    target_entity = restock_info.get("target_entity") or settings.ha_todo_entity
    entry_id = restock_info["grocery_entry_id"]
    label = restock_info["label"]
    item_name = restock_info["item_name"]

    client = ha_client or HomeAssistantClient(settings)
    if target_entity and client.configured:
        try:
            res = await client.add_todo_item(target_entity, label)
            with db_session() as conn:
                conn.execute(
                    """
                    UPDATE grocery_queue
                    SET ha_synced = 1, ha_todo_entity = ?, synced_at = ?, last_error = NULL
                    WHERE id = ?
                    """,
                    (target_entity, utc_now_iso(), entry_id),
                )
            restock_info["ha_synced"] = True
            restock_info["message"] = (
                f"{item_name} is already on {target_entity}."
                if res.get("duplicate")
                else f"Added '{label}' to {target_entity}."
            )
        except Exception as exc:
            with db_session() as conn:
                conn.execute(
                    "UPDATE grocery_queue SET last_error = ? WHERE id = ?",
                    (str(exc), entry_id),
                )
            restock_info["message"] = f"Queued {item_name} locally (HA sync failed: {exc})."

    restock_info.pop("needs_sync", None)
    return restock_info


async def evaluate_item_restock(
    conn: sqlite3.Connection,
    item_id: int,
    ha_client: HomeAssistantClient | None = None,
) -> dict[str, Any]:
    info = queue_item_restock_local(conn, item_id)
    if info.get("triggered") and info.get("needs_sync"):
        conn.commit()
    return await sync_single_restock_entry(info, ha_client=ha_client)


async def sync_pending_grocery_queue(
    ha_client: HomeAssistantClient | None = None,
) -> dict[str, Any]:
    settings = load_settings()
    target_entity = settings.ha_todo_entity
    client = ha_client or HomeAssistantClient(settings)

    if not client.configured:
        return {
            "ok": False,
            "synced_count": 0,
            "duplicate_count": 0,
            "error_count": 0,
            "message": "Home Assistant is not connected yet. Add your token in Settings.",
        }
    if not target_entity:
        return {
            "ok": False,
            "synced_count": 0,
            "duplicate_count": 0,
            "error_count": 0,
            "message": "Select a Home Assistant todo list (e.g., Google Keep) in Settings first.",
        }

    with db_session() as conn:
        pending = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM grocery_queue WHERE status = 'pending' AND ha_synced = 0 ORDER BY id ASC"
            ).fetchall()
        ]

    synced_count = 0
    duplicate_count = 0
    error_count = 0
    errors: list[str] = []

    for row in pending:
        label = format_grocery_label(row["item_name"], row["quantity"], row["unit"], row.get("package_size"))
        try:
            res = await client.add_todo_item(target_entity, label)
            with db_session() as conn:
                conn.execute(
                    """
                    UPDATE grocery_queue
                    SET ha_synced = 1, ha_todo_entity = ?, synced_at = ?, last_error = NULL
                    WHERE id = ?
                    """,
                    (target_entity, utc_now_iso(), row["id"]),
                )
            if res.get("duplicate"):
                duplicate_count += 1
            else:
                synced_count += 1
        except Exception as exc:
            error_count += 1
            errors.append(f"{row['item_name']}: {exc}")
            with db_session() as conn:
                conn.execute(
                    "UPDATE grocery_queue SET last_error = ? WHERE id = ?",
                    (str(exc), row["id"]),
                )

    return {
        "ok": error_count == 0,
        "target_entity": target_entity,
        "synced_count": synced_count,
        "duplicate_count": duplicate_count,
        "error_count": error_count,
        "errors": errors,
        "message": (
            f"Synced {synced_count} item(s) to {target_entity}"
            + (f" ({duplicate_count} already listed)" if duplicate_count else "")
            + (f", {error_count} failed." if error_count else ".")
        ),
    }
