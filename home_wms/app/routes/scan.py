"""Hybrid UPC Barcode lookup, QR Scan-to-Consume, Mark Opened, Bin QR, and Undo routes."""

from __future__ import annotations

import io
import json
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, File, HTTPException, UploadFile
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from app.database import db_session, generate_short_code, utc_now_iso
from app.services.openfoodfacts import lookup_barcode
from app.services.restock import (
    get_item_active_qty,
    queue_item_restock_local,
    sync_single_restock_entry,
)

router = APIRouter(prefix="/api", tags=["scan"])

MAX_SCAN_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB


class ConsumeRequest(BaseModel):
    amount: float = Field(default=1, gt=0)
    consume_all: bool = False


class OpenRequest(BaseModel):
    split_one: bool = False


@router.post("/scan/decode-image")
async def decode_barcode_image(file: UploadFile = File(...)) -> dict:
    """Server-side barcode/QR decoder for phones on plain HTTP or restrictive WebViews."""
    raw = await file.read(MAX_SCAN_IMAGE_BYTES + 1)
    if len(raw) > MAX_SCAN_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image is too large (max 15 MB).")
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded image is empty.")

    try:
        import zxingcpp
    except ImportError as exc:
        raise HTTPException(
            status_code=501,
            detail="Server-side barcode decoder (zxing-cpp) is not installed on this platform.",
        ) from exc

    try:
        img = Image.open(io.BytesIO(raw))
        img = ImageOps.exif_transpose(img)
        if max(img.size) > 1600:
            img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        rgb = img.convert("RGB")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read image: {exc}") from exc

    results = zxingcpp.read_barcodes(rgb)
    if not results:
        gray = ImageOps.autocontrast(rgb.convert("L"))
        results = zxingcpp.read_barcodes(gray)
    if not results:
        rotated = rgb.transpose(Image.Transpose.ROTATE_90)
        results = zxingcpp.read_barcodes(rotated)
    if not results:
        rotated_gray = ImageOps.autocontrast(rotated.convert("L"))
        results = zxingcpp.read_barcodes(rotated_gray)

    if not results:
        return {
            "found": False,
            "codes": [],
            "message": "No barcode or QR code detected. Try holding closer with steady lighting.",
        }

    codes = [{"text": r.text, "format": str(r.format)} for r in results if r.text]
    if not codes:
        return {"found": False, "codes": [], "message": "No readable barcode text found."}

    return {
        "found": True,
        "text": codes[0]["text"],
        "format": codes[0]["format"],
        "codes": codes,
    }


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
def mark_lot_opened(code: str, payload: Optional[OpenRequest] = None) -> dict:
    clean = code.strip().upper()
    with db_session() as conn:
        lot_row = conn.execute("SELECT * FROM stock_lots WHERE UPPER(short_code) = ?", (clean,)).fetchone()
        if not lot_row:
            raise HTTPException(status_code=404, detail="Lot not found.")
        if lot_row["status"] == "consumed":
            raise HTTPException(status_code=400, detail="This lot is already marked consumed.")
        if lot_row["status"] == "opened":
            raise HTTPException(status_code=400, detail="This lot is already marked opened.")

        item = conn.execute("SELECT * FROM items WHERE id = ?", (lot_row["item_id"],)).fetchone()
        prev_state = dict(lot_row)
        now = utc_now_iso()
        opened_expiry = lot_row["opened_expiry_date"]
        if item and item["open_shelf_life_days"]:
            opened_expiry = (date.today() + timedelta(days=int(item["open_shelf_life_days"]))).isoformat()

        old_qty = float(lot_row["quantity"] or 0)
        if payload and payload.split_one and old_qty > 1:
            remaining = round(old_qty - 1.0, 3)
            conn.execute(
                "UPDATE stock_lots SET quantity = ? WHERE id = ?",
                (remaining, lot_row["id"]),
            )
            new_code = generate_short_code(conn, "stock_lots")
            lcur = conn.execute(
                """
                INSERT INTO stock_lots (
                    item_id, zone_id, short_code, quantity, status,
                    expiry_date, date_made, opened_at, opened_expiry_date,
                    is_leftover, notes, created_at
                ) VALUES (?, ?, ?, 1, 'opened', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lot_row["item_id"],
                    lot_row["zone_id"],
                    new_code,
                    lot_row["expiry_date"],
                    lot_row["date_made"],
                    now,
                    opened_expiry,
                    lot_row["is_leftover"],
                    lot_row["notes"],
                    now,
                ),
            )
            new_opened_id = int(lcur.lastrowid)
            prev_state["split_lot_id"] = new_opened_id
            cur = conn.execute(
                """
                INSERT INTO action_history (action_type, lot_id, prev_state_json, created_at)
                VALUES ('open', ?, ?, ?)
                """,
                (lot_row["id"], json.dumps(prev_state), now),
            )
            new_opened_row = conn.execute("SELECT * FROM stock_lots WHERE id = ?", (new_opened_id,)).fetchone()
            detail = _load_lot_detail(conn, new_opened_row)
            detail["action_id"] = int(cur.lastrowid)
            detail["split"] = True
            detail["message"] = (
                f"Opened 1 ({remaining:g} still sealed) — best used by {opened_expiry}."
                if opened_expiry
                else f"Opened 1 ({remaining:g} still sealed)."
            )
            return detail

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
        detail["split"] = False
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
        new_qty = 0.0 if req.consume_all else max(0.0, round(old_qty - float(req.amount), 3))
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

        restock_result = queue_item_restock_local(conn, int(lot_row["item_id"]))
        grocery_entry_id = restock_result.get("grocery_entry_id") if restock_result.get("triggered") else None

        cur = conn.execute(
            """
            INSERT INTO action_history (action_type, lot_id, prev_state_json, grocery_entry_id, created_at)
            VALUES ('consume', ?, ?, ?, ?)
            """,
            (lot_row["id"], json.dumps(prev_state), grocery_entry_id, now),
        )
        action_id = int(cur.lastrowid)
        updated = conn.execute("SELECT * FROM stock_lots WHERE id = ?", (lot_row["id"],)).fetchone()
        detail = _load_lot_detail(conn, updated)

    # Sync to Home Assistant outside the SQLite transaction
    restock_result = await sync_single_restock_entry(restock_result)
    detail["action_id"] = action_id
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
        lot_exists = conn.execute("SELECT id FROM stock_lots WHERE id = ?", (prev["id"],)).fetchone()
        if not lot_exists:
            raise HTTPException(status_code=404, detail="The original stock lot was deleted and cannot be restored.")

        if prev.get("split_lot_id"):
            conn.execute("DELETE FROM stock_lots WHERE id = ?", (prev["split_lot_id"],))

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
        synced_note = ""
        if action["grocery_entry_id"]:
            g_row = conn.execute(
                "SELECT ha_synced FROM grocery_queue WHERE id = ?",
                (action["grocery_entry_id"],),
            ).fetchone()
            if g_row and not g_row["ha_synced"]:
                conn.execute("DELETE FROM grocery_queue WHERE id = ?", (action["grocery_entry_id"],))
            elif g_row and g_row["ha_synced"]:
                synced_note = " (Note: already synced to Google Keep — remove manually if not needed.)"

        conn.execute("UPDATE action_history SET undone = 1 WHERE id = ?", (action_id,))
        lot_row = conn.execute("SELECT * FROM stock_lots WHERE id = ?", (prev["id"],)).fetchone()
        detail = _load_lot_detail(conn, lot_row)
        detail["undone"] = True
        detail["message"] = f"Restored {detail['item']['name']}.{synced_note}"
        return detail
