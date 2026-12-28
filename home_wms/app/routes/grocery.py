"""Grocery queue & Home Assistant todo (Google Keep) sync routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.config import load_settings
from app.database import db_session, utc_now_iso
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
