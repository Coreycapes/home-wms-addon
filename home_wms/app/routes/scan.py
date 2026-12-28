"""Hybrid UPC Barcode lookup, QR Scan-to-Consume, Mark Opened, Bin QR, and Undo routes."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.database import db_session, utc_now_iso
from app.services.openfoodfacts import lookup_barcode
from app.services.restock import evaluate_item_restock, get_item_active_qty

router = APIRouter(prefix="/api", tags=["scan"])


class ConsumeRequest(BaseModel):
    amount: float = 1
    consume_all: bool = False


def _load_lot_detail(conn, lot_row) -> dict:
    lot = dict(lot_row)
    lot["is_leftover"] = bool(lot["is_leftover"])
    item = dict(conn.execute("SELECT * FROM items WHERE id = ?", (lot["item_id"],)).fetchone())
    item["auto_restock"] = bool(item["auto_restock"])
    zone_row = (
        conn.execute("SELECT id, name, short_code FROM zones WHERE id = ?", (lot["zone_id"] or item["zone_id"],)).fetchone()
        if (lot["zone_id"] or item["zone_id"])
        else None
    )
    total_qty = get_item_active_qty(conn, item["id"])
    return {
        "type": "lot",
        "code": lot["short_code"],
        "lot": lot,
        "item": item,
        "zone": dict(zone_row) if zone_row else None,
        "total_item_qty": round(total_qty, 2),
    }


@router.get("/barcode/{upc}")
async def scan_barcode(upc: str) -> dict:
    clean = "".join(ch for ch in upc.strip() if ch.isalnum())
    if not clean:
        raise HTTPException(status_code=400, detail="Barcode is required.")

    # 1. Check local inventory first (instant hybrid barcode reuse)
    with db_session() as conn:
        item = conn.execute("SELECT * FROM items WHERE barcode = ? LIMIT 1", (clean,)).fetchone()
        if item:
            lots = conn.execute(
                "SELECT * FROM stock_lots WHERE item_id = ? AND status != 'consumed' ORDER BY id ASC",
                (item["id"],),
            ).fetchall()
            zone_name = ""
            if item["zone_id"]:
                zr = conn.execute("SELECT name FROM zones WHERE id = ?", (item["zone_id"],)).fetchone()
                zone_name = zr["name"] if zr else ""
            return {
                "found": True,
                "source": "local",
                "barcode": clean,
                "item": {**dict(item), "auto_restock": bool(item["auto_restock"]), "zone_name": zone_name},
                "active_lots": [dict(l) for l in lots],
                "total_qty": round(sum(float(l["quantity"] or 0) for l in lots), 2),
            }

    # 2. Fallback to free Open Food Facts database
    return await lookup_barcode(clean)


@router.get("/scan/{code}")
def resolve_scan_code(code: str) -> dict:
    clean = code.strip().upper()
    with db_session() as conn:
        lot_row = conn.execute("SELECT * FROM stock_lots WHERE UPPER(short_code) = ?", (clean,)).fetchone()
        if lot_row:
            return _load_lot_detail(conn, lot_row)

        zone_row = conn.execute("SELECT * FROM zones WHERE UPPER(short_code) = ?", (clean,)).fetchone()
        if zone_row:
            lots = conn.execute(
                """
                SELECT sl.*, i.name AS item_name, i.package_size AS item_package_size, i.unit AS item_unit, i.par_level AS item_par_level
                FROM stock_lots sl
                JOIN items i ON i.id = sl.item_id
                WHERE sl.zone_id = ? AND sl.status != 'consumed'
                ORDER BY COALESCE(sl.opened_expiry_date, sl.expiry_date, '9999-12-31') ASC, i.name ASC
                """,
                (zone_row["id"],),
            ).fetchall()
            return {
                "type": "bin",
                "code": zone_row["short_code"],
                "zone": dict(zone_row),
                "lots": [dict(l) for l in lots],
                "lot_count": len(lots),
            }

    raise HTTPException(status_code=404, detail=f"No item or bin found for code '{clean}'.")


@router.post("/scan/{code}/open")
def mark_lot_opened(code: str) -> dict:
    clean = code.strip().upper()
    with db_session() as conn:
        lot_row = conn.execute("SELECT * FROM stock_lots WHERE UPPER(short_code) = ?", (clean,)).fetchone()
        if not lot_row:
            raise HTTPException(status_code=404, detail="Lot not found.")
        if lot_row["status"] == "consumed":
            raise HTTPException(status_code=400, detail="This lot is already marked consumed.")

        item = conn.execute("SELECT * FROM items WHERE id = ?", (lot_row["item_id"],)).fetchone()
        prev_state = dict(lot_row)
        now = utc_now_iso()
        opened_expiry = lot_row["opened_expiry_date"]
        if item and item["open_shelf_life_days"]:
            opened_expiry = (date.today() + timedelta(days=int(item["open_shelf_life_days"]))).isoformat()

        conn.execute(
            """
            UPDATE stock_lots
            SET status = 'opened', opened_at = ?, opened_expiry_date = ?
            WHERE id = ?
            """,
            (now, opened_expiry, lot_row["id"]),
        )
        cur = conn.execute(
            """
            INSERT INTO action_history (action_type, lot_id, prev_state_json, created_at)
            VALUES ('open', ?, ?, ?)
            """,
            (lot_row["id"], json.dumps(prev_state), now),
        )
        updated = conn.execute("SELECT * FROM stock_lots WHERE id = ?", (lot_row["id"],)).fetchone()
        detail = _load_lot_detail(conn, updated)
        detail["action_id"] = int(cur.lastrowid)
        detail["message"] = (
            f"Marked opened — best used by {opened_expiry}."
            if opened_expiry
            else "Marked opened."
        )
        return detail


@router.post("/scan/{code}/consume")
async def consume_lot(code: str, payload: Optional[ConsumeRequest] = None) -> dict:
    req = payload or ConsumeRequest()
    clean = code.strip().upper()
    with db_session() as conn:
        lot_row = conn.execute("SELECT * FROM stock_lots WHERE UPPER(short_code) = ?", (clean,)).fetchone()
        if not lot_row:
            raise HTTPException(status_code=404, detail="Lot not found.")

        prev_state = dict(lot_row)
        now = utc_now_iso()
        old_qty = float(lot_row["quantity"] or 0)
        new_qty = 0.0 if req.consume_all else max(0.0, round(old_qty - float(req.amount or 1), 3))
        new_status = "consumed" if new_qty <= 0 else lot_row["status"]
        consumed_at = now if new_status == "consumed" else None

        conn.execute(
            """
            UPDATE stock_lots
            SET quantity = ?, status = ?, consumed_at = ?
            WHERE id = ?
            """,
            (new_qty, new_status, consumed_at, lot_row["id"]),
        )
        conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (now, lot_row["item_id"]))

        restock_result = await evaluate_item_restock(conn, int(lot_row["item_id"]))
        grocery_entry_id = restock_result.get("grocery_entry_id") if restock_result.get("triggered") else None

        cur = conn.execute(
            """
            INSERT INTO action_history (action_type, lot_id, prev_state_json, grocery_entry_id, created_at)
            VALUES ('consume', ?, ?, ?, ?)
            """,
            (lot_row["id"], json.dumps(prev_state), grocery_entry_id, now),
        )
        updated = conn.execute("SELECT * FROM stock_lots WHERE id = ?", (lot_row["id"],)).fetchone()
        detail = _load_lot_detail(conn, updated)
        detail["action_id"] = int(cur.lastrowid)
        detail["restock"] = restock_result
        detail["message"] = (
            f"Consumed {detail['item']['name']}."
            + (f" {restock_result.get('message', '')}" if restock_result.get("triggered") else "")
        )
        return detail


@router.post("/actions/{action_id}/undo")
def undo_action(action_id: int) -> dict:
    with db_session() as conn:
        action = conn.execute("SELECT * FROM action_history WHERE id = ?", (action_id,)).fetchone()
        if not action:
            raise HTTPException(status_code=404, detail="Action not found.")
        if action["undone"]:
            return {"undone": True, "already_undone": True, "message": "Already undone."}

        prev = json.loads(action["prev_state_json"])
        conn.execute(
            """
            UPDATE stock_lots
            SET quantity = ?, status = ?, opened_at = ?, opened_expiry_date = ?, consumed_at = ?
            WHERE id = ?
            """,
            (
                prev["quantity"],
                prev["status"],
                prev.get("opened_at"),
                prev.get("opened_expiry_date"),
                prev.get("consumed_at"),
                prev["id"],
            ),
        )
        # Clean up a local unsynced grocery queue row created by that undone consume
        if action["grocery_entry_id"]:
            conn.execute(
                "DELETE FROM grocery_queue WHERE id = ? AND ha_synced = 0",
                (action["grocery_entry_id"],),
            )
        conn.execute("UPDATE action_history SET undone = 1 WHERE id = ?", (action_id,))
        lot_row = conn.execute("SELECT * FROM stock_lots WHERE id = ?", (prev["id"],)).fetchone()
        detail = _load_lot_detail(conn, lot_row)
        detail["undone"] = True
        detail["message"] = f"Restored {detail['item']['name']}."
        return detail
