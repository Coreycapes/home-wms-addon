"""Grocery queue & Home Assistant todo (Google Keep) sync routes."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.config import load_settings
from app.database import db_session, generate_short_code, today_iso, utc_now_iso
from app.services.ha_client import HomeAssistantClient
from app.services.restock import format_grocery_label, sync_pending_grocery_queue

router = APIRouter(prefix="/api/grocery", tags=["grocery"])


class GroceryCreate(BaseModel):
    item_name: str = Field(..., min_length=1, max_length=140)
    package_size: Optional[str] = None
    quantity: float = 1
    unit: str = "pcs"
    item_id: Optional[int] = None
    sync_now: bool = True


class GroceryRestockRequest(BaseModel):
    quantity: Optional[float] = Field(default=None, gt=0)
    zone_id: Optional[int] = None
    expiry_date: Optional[str] = None
    price: Optional[float] = Field(default=None, ge=0)
    store: Optional[str] = None


def _restock_grocery_entry(
    conn,
    entry_row,
    payload: Optional[GroceryRestockRequest] = None,
) -> dict:
    clean_name = (entry_row["item_name"] or "").strip()
    clean_size = (entry_row["package_size"] or "").strip()
    existing = None

    if entry_row["item_id"]:
        existing = conn.execute(
            "SELECT * FROM items WHERE id = ? LIMIT 1",
            (entry_row["item_id"],),
        ).fetchone()
    if not existing:
        existing = conn.execute(
            "SELECT * FROM items WHERE LOWER(name) = LOWER(?) AND LOWER(COALESCE(package_size, '')) = LOWER(?) LIMIT 1",
            (clean_name, clean_size),
        ).fetchone()
    if not existing and not clean_size:
        existing = conn.execute(
            "SELECT * FROM items WHERE LOWER(name) = LOWER(?) LIMIT 1",
            (clean_name,),
        ).fetchone()

    qty = (
        float(payload.quantity)
        if (payload and payload.quantity is not None)
        else max(float(entry_row["quantity"] or 1), 0.01)
    )
    now = utc_now_iso()

    if existing:
        zone_id = (
            payload.zone_id
            if (payload and payload.zone_id is not None)
            else existing["zone_id"]
        )
        expiry = payload.expiry_date if (payload and payload.expiry_date) else None
        if not expiry and existing["default_shelf_life_days"]:
            expiry = (date.today() + timedelta(days=int(existing["default_shelf_life_days"]))).isoformat()
        code = generate_short_code(conn, "stock_lots")
        lcur = conn.execute(
            """
            INSERT INTO stock_lots (item_id, zone_id, short_code, quantity, status, expiry_date, created_at)
            VALUES (?, ?, ?, ?, 'sealed', ?, ?)
            """,
            (int(existing["id"]), zone_id, code, qty, expiry, now),
        )
        if payload and payload.price is not None:
            conn.execute(
                """
                INSERT INTO price_history (item_id, store, price, quantity, unit_price, purchased_at, source)
                VALUES (?, ?, ?, ?, ?, ?, 'grocery_restock')
                """,
                (
                    int(existing["id"]),
                    (payload.store or existing["preferred_store"] or "").strip() or None,
                    payload.price,
                    qty,
                    round(payload.price / qty, 4),
                    today_iso(),
                ),
            )
        conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (now, int(existing["id"])))
        created_new_item = False
        item_id = int(existing["id"])
        item_name = existing["name"]
        unit = existing["unit"] or "each"
    else:
        zone_id = payload.zone_id if (payload and payload.zone_id is not None) else None
        if zone_id is None:
            zrow = conn.execute(
                "SELECT id FROM zones WHERE LOWER(name) = 'pantry' LIMIT 1"
            ).fetchone()
            zone_id = int(zrow["id"]) if zrow else None
        unit = (entry_row["unit"] or "each").strip() or "each"
        icur = conn.execute(
            """
            INSERT INTO items (
                name, package_size, category, zone_id, unit, par_level, restock_qty,
                auto_restock, created_at, updated_at
            ) VALUES (?, ?, 'Pantry', ?, ?, 1, 1, 1, ?, ?)
            """,
            (clean_name, clean_size or None, zone_id, unit, now, now),
        )
        item_id = int(icur.lastrowid)
        code = generate_short_code(conn, "stock_lots")
        expiry = payload.expiry_date if (payload and payload.expiry_date) else None
        lcur = conn.execute(
            """
            INSERT INTO stock_lots (item_id, zone_id, short_code, quantity, status, expiry_date, created_at)
            VALUES (?, ?, ?, ?, 'sealed', ?, ?)
            """,
            (item_id, zone_id, code, qty, expiry, now),
        )
        created_new_item = True
        item_name = clean_name

    lot_dict = dict(conn.execute("SELECT * FROM stock_lots WHERE id = ?", (lcur.lastrowid,)).fetchone())
    conn.execute("UPDATE grocery_queue SET status = 'done' WHERE id = ?", (entry_row["id"],))
    zone_name = "Pantry"
    if zone_id is not None:
        zr = conn.execute("SELECT name FROM zones WHERE id = ?", (zone_id,)).fetchone()
        if zr:
            zone_name = zr["name"]

    return {
        "restocked": True,
        "created_new_item": created_new_item,
        "item_id": item_id,
        "item_name": item_name,
        "zone_name": zone_name,
        "quantity": qty,
        "lot": lot_dict,
        "message": f"Restocked {qty:g} {unit} of {item_name} into {zone_name}!",
    }


@router.get("")
def list_grocery() -> dict:
    settings = load_settings()
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT * FROM grocery_queue
            ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, id DESC
            """
        ).fetchall()
    items = [dict(r) for r in rows]
    for it in items:
        it["ha_synced"] = bool(it["ha_synced"])
    return {
        "items": items,
        "pending_count": sum(1 for i in items if i["status"] == "pending"),
        "unsynced_count": sum(1 for i in items if i["status"] == "pending" and not i["ha_synced"]),
        "ha_configured": settings.ha_configured(),
        "ha_todo_entity": settings.ha_todo_entity,
    }


@router.post("", status_code=201)
async def add_grocery_item(payload: GroceryCreate) -> dict:
    settings = load_settings()
    now = utc_now_iso()
    clean_size = (payload.package_size or "").strip() or None
    clean_name = payload.item_name.strip()

    with db_session() as conn:
        existing = conn.execute(
            "SELECT * FROM grocery_queue WHERE LOWER(item_name) = LOWER(?) AND LOWER(COALESCE(package_size, '')) = LOWER(?) AND status = 'pending' LIMIT 1",
            (clean_name, clean_size or ""),
        ).fetchone()
        if existing:
            return {"duplicate": True, "item": dict(existing), "message": f"{payload.item_name} is already on the list."}

        cur = conn.execute(
            """
            INSERT INTO grocery_queue (item_id, item_name, package_size, quantity, unit, status, ha_synced, ha_todo_entity, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?)
            """,
            (payload.item_id, clean_name, clean_size, payload.quantity, payload.unit, settings.ha_todo_entity, now),
        )
        entry_id = int(cur.lastrowid)

    # Perform HA HTTP call outside SQLite transaction to avoid holding write locks
    ha_synced = False
    message = f"Added '{clean_name}' to grocery list."
    if payload.sync_now and settings.ha_configured() and settings.ha_todo_entity:
        client = HomeAssistantClient(settings)
        label = format_grocery_label(clean_name, payload.quantity, payload.unit, clean_size)
        try:
            res = await client.add_todo_item(settings.ha_todo_entity, label)
            ha_synced = True
            with db_session() as conn:
                conn.execute(
                    "UPDATE grocery_queue SET ha_synced = 1, synced_at = ?, last_error = NULL WHERE id = ?",
                    (utc_now_iso(), entry_id),
                )
            message = (
                f"'{label}' was already on Google Keep / HA."
                if res.get("duplicate")
                else f"Synced '{label}' to {settings.ha_todo_entity}."
            )
        except Exception as exc:
            with db_session() as conn:
                conn.execute("UPDATE grocery_queue SET last_error = ? WHERE id = ?", (str(exc), entry_id))
            message = f"Added locally (sync failed: {exc})."

    with db_session() as conn:
        row = conn.execute("SELECT * FROM grocery_queue WHERE id = ?", (entry_id,)).fetchone()
    item = dict(row)
    item["ha_synced"] = bool(item["ha_synced"])
    return {"duplicate": False, "ha_synced": ha_synced, "item": item, "message": message}


@router.post("/restock-all")
def restock_all_grocery() -> dict:
    results: list[dict] = []
    with db_session() as conn:
        pending = conn.execute(
            "SELECT * FROM grocery_queue WHERE status = 'pending' ORDER BY id ASC"
        ).fetchall()
        for row in pending:
            results.append(_restock_grocery_entry(conn, row))
    return {
        "restocked_count": len(results),
        "items": results,
        "message": (
            f"Restocked {len(results)} item(s) into Pantry!"
            if results
            else "No pending grocery items to restock."
        ),
    }


@router.post("/{entry_id}/restock")
def restock_grocery_item(
    entry_id: int,
    payload: Optional[GroceryRestockRequest] = None,
) -> dict:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM grocery_queue WHERE id = ?", (entry_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Grocery item not found.")
        return _restock_grocery_entry(conn, row, payload)


@router.post("/{entry_id}/done")
def mark_grocery_done(entry_id: int) -> dict:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM grocery_queue WHERE id = ?", (entry_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Grocery item not found.")
        conn.execute("UPDATE grocery_queue SET status = 'done' WHERE id = ?", (entry_id,))
        return {"done": True, "id": entry_id}


@router.delete("/{entry_id}")
def delete_grocery_item(entry_id: int) -> dict:
    with db_session() as conn:
        row = conn.execute("SELECT id FROM grocery_queue WHERE id = ?", (entry_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Grocery item not found.")
        conn.execute("DELETE FROM grocery_queue WHERE id = ?", (entry_id,))
        return {"deleted": True, "id": entry_id}


@router.post("/sync")
async def sync_grocery_list() -> dict:
    return await sync_pending_grocery_queue()
