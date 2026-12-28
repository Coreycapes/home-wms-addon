"""One-tap Leftover & Freezer label creation route."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.database import db_session, generate_short_code, today_iso, utc_now_iso

router = APIRouter(prefix="/api/leftovers", tags=["leftovers"])


class LeftoverCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    package_size: Optional[str] = None
    storage: str = "fridge"  # "fridge" or "freezer"
    zone_id: Optional[int] = None
    shelf_life_days: Optional[int] = None
    date_made: Optional[str] = None
    recipe_title: Optional[str] = None
    recipe_url: Optional[str] = None
    recipe_id: Optional[int] = None
    quantity: float = Field(default=1, ge=0)
    unit: str = "each"
    notes: Optional[str] = None


@router.post("", status_code=201)
def create_leftover(payload: LeftoverCreate) -> dict:
    is_freezer = payload.storage.lower() == "freezer"
    default_days = 90 if is_freezer else 4
    shelf_days = payload.shelf_life_days if payload.shelf_life_days is not None else default_days
    made_str = payload.date_made or today_iso()
    try:
        made_date = date.fromisoformat(made_str[:10])
    except Exception:
        made_date = date.today()
        made_str = made_date.isoformat()
    expiry_date = (made_date + timedelta(days=int(shelf_days))).isoformat()
    category = "Freezer" if is_freezer else "Fridge"
    now = utc_now_iso()

    with db_session() as conn:
        zone_id = payload.zone_id
        if zone_id is None:
            preferred = "Leftovers Bin" if is_freezer else "Fridge"
            zr = conn.execute(
                "SELECT id FROM zones WHERE LOWER(name) = LOWER(?) LIMIT 1", (preferred,)
            ).fetchone()
            if not zr and is_freezer:
                zr = conn.execute(
                    "SELECT id FROM zones WHERE LOWER(name) = 'freezer' LIMIT 1"
                ).fetchone()
            zone_id = int(zr["id"]) if zr else None

        clean_size = (payload.package_size or "").strip()
        existing = conn.execute(
            "SELECT * FROM items WHERE LOWER(name) = LOWER(?) AND LOWER(COALESCE(package_size, '')) = LOWER(?) LIMIT 1",
            (payload.name.strip(), clean_size),
        ).fetchone()
        if existing:
            item_id = int(existing["id"])
            if payload.recipe_url or payload.recipe_title or payload.recipe_id is not None:
                conn.execute(
                    """
                    UPDATE items
                    SET recipe_title = COALESCE(?, recipe_title),
                        recipe_url = COALESCE(?, recipe_url),
                        recipe_id = COALESCE(?, recipe_id),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        (payload.recipe_title or "").strip() or None,
                        (payload.recipe_url or "").strip() or None,
                        payload.recipe_id,
                        now,
                        item_id,
                    ),
                )
        else:
            icur = conn.execute(
                """
                INSERT INTO items (
                    name, package_size, category, zone_id, unit, par_level, restock_qty,
                    default_shelf_life_days, open_shelf_life_days, auto_restock,
                    preferred_store, recipe_title, recipe_url, recipe_id,
                    notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, 0, 'Homemade', ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.name.strip(),
                    clean_size or None,
                    category,
                    zone_id,
                    (payload.unit or "each").strip() or "each",
                    shelf_days,
                    shelf_days,
                    (payload.recipe_title or "").strip() or None,
                    (payload.recipe_url or "").strip() or None,
                    payload.recipe_id,
                    "Leftover / Meal prep",
                    now,
                    now,
                ),
            )
            item_id = int(icur.lastrowid)

        short_code = generate_short_code(conn, "stock_lots")
        label_note = payload.notes or (f"Froze {made_date.strftime('%b %d')}" if is_freezer else f"Made {made_date.strftime('%b %d')}")
        lcur = conn.execute(
            """
            INSERT INTO stock_lots (
                item_id, zone_id, short_code, quantity, status, expiry_date, date_made, is_leftover, notes, created_at
            ) VALUES (?, ?, ?, ?, 'opened', ?, ?, 1, ?, ?)
            """,
            (item_id, zone_id, short_code, payload.quantity, expiry_date, made_str, label_note, now),
        )
        lot_id = int(lcur.lastrowid)
        lot = dict(conn.execute("SELECT * FROM stock_lots WHERE id = ?", (lot_id,)).fetchone())
        lot["is_leftover"] = True
        return {
            "item_id": item_id,
            "name": payload.name.strip(),
            "storage": "freezer" if is_freezer else "fridge",
            "lot": lot,
            "label_png_url": f"api/labels/lot/{lot_id}.png",
            "scan_path": f"c/{short_code}",
        }
