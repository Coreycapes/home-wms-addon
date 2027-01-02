"""Items, stock lots, batch receipt import, price history, and dashboard routes."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel, Field

from app.config import load_settings
from app.database import db_session, generate_short_code, today_iso, utc_now_iso
from app.routes.sources import ensure_source_exists
from app.services.ha_client import HomeAssistantClient

router = APIRouter(prefix="/api", tags=["items"])


class ItemCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    package_size: Optional[str] = None
    category: str = "Pantry"
    barcode: Optional[str] = None
    zone_id: Optional[int] = None
    unit: str = "pcs"
    par_level: float = Field(default=1, ge=0)
    restock_qty: float = Field(default=1, ge=0)
    default_shelf_life_days: Optional[int] = None
    open_shelf_life_days: Optional[int] = None
    auto_restock: bool = True
    preferred_store: Optional[str] = None
    recipe_title: Optional[str] = None
    recipe_url: Optional[str] = None
    recipe_id: Optional[int] = None
    image_url: Optional[str] = None
    notes: Optional[str] = None
    # Initial stock lot fields
    initial_quantity: float = Field(default=1, ge=0)
    expiry_date: Optional[str] = None
    date_made: Optional[str] = None
    # Optional price history fields
    price: Optional[float] = None
    store: Optional[str] = None
    purchased_at: Optional[str] = None


class ItemUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=160)
    package_size: Optional[str] = None
    category: Optional[str] = None
    barcode: Optional[str] = None
    zone_id: Optional[int] = None
    unit: Optional[str] = None
    par_level: Optional[float] = Field(default=None, ge=0)
    restock_qty: Optional[float] = Field(default=None, ge=0)
    default_shelf_life_days: Optional[int] = None
    open_shelf_life_days: Optional[int] = None
    auto_restock: Optional[bool] = None
    preferred_store: Optional[str] = None
    recipe_title: Optional[str] = None
    recipe_url: Optional[str] = None
    recipe_id: Optional[int] = None
    image_url: Optional[str] = None
    notes: Optional[str] = None


class LotCreate(BaseModel):
    zone_id: Optional[int] = None
    quantity: float = Field(default=1, ge=0)
    expiry_date: Optional[str] = None
    date_made: Optional[str] = None
    is_leftover: bool = False
    notes: Optional[str] = None
    price: Optional[float] = None
    store: Optional[str] = None
    purchased_at: Optional[str] = None


class PriceCreate(BaseModel):
    store: Optional[str] = None
    price: float
    quantity: float = 1
    purchased_at: Optional[str] = None
    source: str = "manual"


class BatchItemEntry(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    package_size: Optional[str] = None
    category: str = "Pantry"
    zone_id: Optional[int] = None
    suggested_zone: Optional[str] = None
    quantity: float = 1
    unit: str = "pcs"
    price: Optional[float] = None
    shelf_life_days: Optional[int] = None
    open_shelf_life_days: Optional[int] = None
    barcode: Optional[str] = None
    par_level: float = Field(default=1, ge=0)
    restock_qty: float = Field(default=1, ge=0)
    merge_item_id: Optional[int] = None


class BatchImportPayload(BaseModel):
    store: Optional[str] = None
    purchased_at: Optional[str] = None
    items: list[BatchItemEntry]


def _resolve_zone_by_name(conn, name: Optional[str]) -> Optional[int]:
    if not name:
        return None
    row = conn.execute(
        "SELECT id FROM zones WHERE LOWER(name) = LOWER(?) LIMIT 1",
        (name.strip(),),
    ).fetchone()
    if row:
        return int(row["id"])
    row = conn.execute(
        "SELECT id FROM zones WHERE LOWER(name) LIKE LOWER(?) LIMIT 1",
        (f"%{name.strip()}%",),
    ).fetchone()
    return int(row["id"]) if row else None


def _effective_expiry(lot: dict) -> Optional[str]:
    dates = [d for d in (lot.get("expiry_date"), lot.get("opened_expiry_date")) if d]
    return min(dates) if dates else None


def _enrich_item(conn, row, zone_map: dict[int, str], today: date) -> dict:
    item = dict(row)
    item["auto_restock"] = bool(item["auto_restock"])
    item["zone_name"] = zone_map.get(item["zone_id"], "") if item["zone_id"] else ""

    lots_raw = conn.execute(
        """
        SELECT * FROM stock_lots
        WHERE item_id = ? AND status != 'consumed'
        ORDER BY COALESCE(opened_expiry_date, expiry_date, '9999-12-31') ASC, id DESC
        """,
        (item["id"],),
    ).fetchall()
    lots: list[dict] = []
    total_qty = 0.0
    opened_count = 0
    opened_qty = 0.0
    sealed_count = 0
    sealed_qty = 0.0
    leftover_count = 0
    earliest_expiry: Optional[str] = None
    latest_date_made: Optional[str] = None

    for lr in lots_raw:
        ld = dict(lr)
        ld["is_leftover"] = bool(ld["is_leftover"])
        ld["zone_name"] = zone_map.get(ld["zone_id"], item["zone_name"]) if ld["zone_id"] else item["zone_name"]
        if ld.get("date_made") and (latest_date_made is None or ld["date_made"] > latest_date_made):
            latest_date_made = ld["date_made"]
        eff = _effective_expiry(ld)
        ld["effective_expiry"] = eff
        if eff:
            try:
                exp_date = date.fromisoformat(eff[:10])
                ld["days_left"] = (exp_date - today).days
            except Exception:
                ld["days_left"] = None
            if earliest_expiry is None or eff < earliest_expiry:
                earliest_expiry = eff
        else:
            ld["days_left"] = None
        qty_val = float(ld["quantity"] or 0)
        total_qty += qty_val
        if ld["status"] == "opened":
            opened_count += 1
            opened_qty += qty_val
        else:
            sealed_count += 1
            sealed_qty += qty_val
        if ld["is_leftover"]:
            leftover_count += 1
        lots.append(ld)

    days_left = None
    if earliest_expiry:
        try:
            days_left = (date.fromisoformat(earliest_expiry[:10]) - today).days
        except Exception:
            days_left = None

    par = float(item["par_level"] or 0)
    is_low = par > 0 and total_qty < par
    if par > 0:
        stock_pct = int(min(100, round((total_qty / max(par, 1)) * 100)))
    else:
        stock_pct = 100 if total_qty > 0 else 0

    latest_price_row = conn.execute(
        "SELECT price, unit_price, store, purchased_at FROM price_history WHERE item_id = ? ORDER BY purchased_at DESC, id DESC LIMIT 1",
        (item["id"],),
    ).fetchone()

    item.update(
        {
            "total_qty": round(total_qty, 2),
            "lot_count": len(lots),
            "opened_count": opened_count,
            "opened_qty": round(opened_qty, 2),
            "sealed_count": sealed_count,
            "sealed_qty": round(sealed_qty, 2),
            "leftover_count": leftover_count,
            "earliest_expiry": earliest_expiry,
            "latest_date_made": latest_date_made,
            "days_left": days_left,
            "is_low": is_low,
            "is_expiring": days_left is not None and days_left <= 4,
            "stock_pct": stock_pct,
            "lots": lots,
            "latest_price": dict(latest_price_row) if latest_price_row else None,
        }
    )
    return item


def _load_zone_map(conn) -> dict[int, str]:
    rows = conn.execute("SELECT id, name FROM zones").fetchall()
    return {int(r["id"]): r["name"] for r in rows}


def _create_item_internal(conn, payload: ItemCreate) -> dict:
    now = utc_now_iso()
    zone_id = payload.zone_id or _resolve_zone_by_name(conn, payload.category)
    source_name = (payload.store or payload.preferred_store or "").strip() or None
    if source_name:
        ensure_source_exists(conn, source_name)
    cur = conn.execute(
        """
        INSERT INTO items (
            name, package_size, category, barcode, zone_id, unit, par_level, restock_qty,
            default_shelf_life_days, open_shelf_life_days, auto_restock,
            preferred_store, recipe_title, recipe_url, recipe_id, image_url, notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload.name.strip(),
            (payload.package_size or "").strip() or None,
            payload.category or "Pantry",
            (payload.barcode or "").strip() or None,
            zone_id,
            payload.unit or "pcs",
            payload.par_level,
            payload.restock_qty,
            payload.default_shelf_life_days,
            payload.open_shelf_life_days,
            1 if payload.auto_restock else 0,
            source_name,
            (payload.recipe_title or "").strip() or None,
            (payload.recipe_url or "").strip() or None,
            payload.recipe_id,
            (payload.image_url or "").strip() or None,
            (payload.notes or "").strip() or None,
            now,
            now,
        ),
    )
    item_id = int(cur.lastrowid)

    created_lot = None
    if payload.initial_quantity is not None and payload.initial_quantity > 0:
        expiry = payload.expiry_date
        if not expiry and payload.default_shelf_life_days and not payload.date_made:
            expiry = (date.today() + timedelta(days=int(payload.default_shelf_life_days))).isoformat()
        code = generate_short_code(conn, "stock_lots")
        lcur = conn.execute(
            """
            INSERT INTO stock_lots (
                item_id, zone_id, short_code, quantity, status, expiry_date, date_made, is_leftover, notes, created_at
            ) VALUES (?, ?, ?, ?, 'sealed', ?, ?, 0, ?, ?)
            """,
            (item_id, zone_id, code, payload.initial_quantity, expiry, payload.date_made, payload.notes, now),
        )
        created_lot = dict(conn.execute("SELECT * FROM stock_lots WHERE id = ?", (lcur.lastrowid,)).fetchone())

    if payload.price is not None and payload.price >= 0:
        qty = payload.initial_quantity if payload.initial_quantity and payload.initial_quantity > 0 else 1
        unit_price = round(payload.price / qty, 4) if qty else payload.price
        conn.execute(
            """
            INSERT INTO price_history (item_id, store, price, quantity, unit_price, purchased_at, source)
            VALUES (?, ?, ?, ?, ?, ?, 'manual')
            """,
            (
                item_id,
                source_name,
                payload.price,
                qty,
                unit_price,
                payload.purchased_at or today_iso(),
            ),
        )

    zone_map = _load_zone_map(conn)
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    result = _enrich_item(conn, row, zone_map, date.today())
    result["created_lot"] = created_lot
    return result


def _enrich_items_bulk(conn, rows, zone_map: dict[int, str], today: date) -> list[dict]:
    """Enrich many items using only 2 bulk SQL queries (eliminates N+1 slowdown)."""
    if not rows:
        return []
    lots_by_item: dict[int, list[dict]] = {}
    for lr in conn.execute(
        """
        SELECT * FROM stock_lots
        WHERE status != 'consumed'
        ORDER BY COALESCE(opened_expiry_date, expiry_date, '9999-12-31') ASC, id DESC
        """
    ).fetchall():
        ld = dict(lr)
        lots_by_item.setdefault(int(ld["item_id"]), []).append(ld)

    latest_price_by_item: dict[int, dict] = {}
    for pr in conn.execute(
        """
        SELECT p.item_id, p.price, p.unit_price, p.store, p.purchased_at
        FROM price_history p
        INNER JOIN (
            SELECT item_id, MAX(id) AS max_id
            FROM price_history
            WHERE (item_id, purchased_at) IN (
                SELECT item_id, MAX(purchased_at) FROM price_history GROUP BY item_id
            )
            GROUP BY item_id
        ) latest ON latest.max_id = p.id
        """
    ).fetchall():
        latest_price_by_item[int(pr["item_id"])] = {
            "price": pr["price"],
            "unit_price": pr["unit_price"],
            "store": pr["store"],
            "purchased_at": pr["purchased_at"],
        }

    out: list[dict] = []
    for row in rows:
        item = dict(row)
        iid = int(item["id"])
        item["auto_restock"] = bool(item["auto_restock"])
        item["zone_name"] = zone_map.get(item["zone_id"], "") if item["zone_id"] else ""

        lots: list[dict] = []
        total_qty = 0.0
        opened_count = 0
        opened_qty = 0.0
        sealed_count = 0
        sealed_qty = 0.0
        leftover_count = 0
        earliest_expiry: Optional[str] = None
        latest_date_made: Optional[str] = None

        for ld in lots_by_item.get(iid, []):
            ld = dict(ld)
            ld["is_leftover"] = bool(ld["is_leftover"])
            ld["zone_name"] = zone_map.get(ld["zone_id"], item["zone_name"]) if ld["zone_id"] else item["zone_name"]
            if ld.get("date_made") and (latest_date_made is None or ld["date_made"] > latest_date_made):
                latest_date_made = ld["date_made"]
            eff = _effective_expiry(ld)
            ld["effective_expiry"] = eff
            if eff:
                try:
                    ld["days_left"] = (date.fromisoformat(eff[:10]) - today).days
                except Exception:
                    ld["days_left"] = None
                if earliest_expiry is None or eff < earliest_expiry:
                    earliest_expiry = eff
            else:
                ld["days_left"] = None
            qty_val = float(ld["quantity"] or 0)
            total_qty += qty_val
            if ld["status"] == "opened":
                opened_count += 1
                opened_qty += qty_val
            else:
                sealed_count += 1
                sealed_qty += qty_val
            if ld["is_leftover"]:
                leftover_count += 1
            lots.append(ld)

        days_left = None
        if earliest_expiry:
            try:
                days_left = (date.fromisoformat(earliest_expiry[:10]) - today).days
            except Exception:
                days_left = None

        par = float(item["par_level"] or 0)
        is_low = par > 0 and total_qty < par
        stock_pct = int(min(100, round((total_qty / max(par, 1)) * 100))) if par > 0 else (100 if total_qty > 0 else 0)

        item.update(
            {
                "total_qty": round(total_qty, 2),
                "lot_count": len(lots),
                "opened_count": opened_count,
                "opened_qty": round(opened_qty, 2),
                "sealed_count": sealed_count,
                "sealed_qty": round(sealed_qty, 2),
                "leftover_count": leftover_count,
                "earliest_expiry": earliest_expiry,
                "latest_date_made": latest_date_made,
                "days_left": days_left,
                "is_low": is_low,
                "is_expiring": days_left is not None and days_left <= 4,
                "stock_pct": stock_pct,
                "lots": lots,
                "latest_price": latest_price_by_item.get(iid),
            }
        )
        out.append(item)
    return out


@router.get("/dashboard")
async def get_dashboard(background_tasks: BackgroundTasks) -> dict:
    with db_session() as conn:
        zone_map = _load_zone_map(conn)
        today = date.today()
        rows = conn.execute("SELECT * FROM items ORDER BY name ASC").fetchall()
        enriched = _enrich_items_bulk(conn, rows, zone_map, today)

        low_items = [i for i in enriched if i["is_low"]]
        expiring_items = [i for i in enriched if i["is_expiring"]]
        opened_lots = sum(i["opened_count"] for i in enriched)
        leftover_lots = sum(i["leftover_count"] for i in enriched)
        pending_grocery = conn.execute(
            "SELECT COUNT(*) FROM grocery_queue WHERE status = 'pending'"
        ).fetchone()[0]

    # Publish HA sensors in the background so dashboard loads never wait on HA HTTP
    settings = load_settings()
    if settings.ha_configured():
        client = HomeAssistantClient(settings)
        background_tasks.add_task(
            client.publish_sensors,
            len(low_items),
            len(expiring_items),
            [i["name"] for i in low_items],
            [f"{i['name']} ({i['days_left']}d)" for i in expiring_items],
        )

    return {
        "total_items": len(enriched),
        "low_stock_count": len(low_items),
        "expiring_soon_count": len(expiring_items),
        "opened_count": opened_lots,
        "leftover_count": leftover_lots,
        "pending_grocery_count": int(pending_grocery),
        "low_stock_items": low_items[:10],
        "expiring_soon_items": sorted(expiring_items, key=lambda x: x["days_left"] if x["days_left"] is not None else 999)[:10],
    }


@router.get("/items")
def list_items(
    q: Optional[str] = Query(default=None),
    zone_id: Optional[int] = Query(default=None),
    filter_type: Optional[str] = Query(default=None, alias="filter"),
) -> dict:
    with db_session() as conn:
        zone_map = _load_zone_map(conn)
        today = date.today()

        # Include child bins when filtering by a parent zone
        zone_ids: list[int] = []
        if zone_id is not None:
            zone_ids = [zone_id]
            frontier = [zone_id]
            while frontier:
                cur_id = frontier.pop()
                children = conn.execute("SELECT id FROM zones WHERE parent_id = ?", (cur_id,)).fetchall()
                for c in children:
                    cid = int(c["id"])
                    if cid not in zone_ids:
                        zone_ids.append(cid)
                        frontier.append(cid)

        sql = "SELECT * FROM items ORDER BY updated_at DESC, name ASC"
        rows = conn.execute(sql).fetchall()
        items = _enrich_items_bulk(conn, rows, zone_map, today)

        if q:
            ql = q.strip().lower()
            items = [
                i
                for i in items
                if ql in i["name"].lower()
                or ql in (i.get("package_size") or "").lower()
                or ql in (i.get("category") or "").lower()
                or ql in (i.get("barcode") or "").lower()
                or ql in (i.get("zone_name") or "").lower()
            ]
        if zone_ids:
            zset = set(zone_ids)
            items = [
                i
                for i in items
                if i.get("zone_id") in zset or any(l.get("zone_id") in zset for l in i["lots"])
            ]
        if filter_type == "low":
            items = [i for i in items if i["is_low"]]
        elif filter_type == "expiring":
            items = [i for i in items if i["is_expiring"]]
            items.sort(key=lambda x: x["days_left"] if x["days_left"] is not None else 999)
        elif filter_type == "opened":
            items = [i for i in items if i["opened_count"] > 0]
        elif filter_type == "sealed":
            items = [i for i in items if i["sealed_count"] > 0]
        elif filter_type == "leftovers":
            items = [i for i in items if i["leftover_count"] > 0]

        return {"items": items, "count": len(items)}


@router.post("/items", status_code=201)
def create_item(payload: ItemCreate) -> dict:
    with db_session() as conn:
        return _create_item_internal(conn, payload)


@router.post("/items/batch", status_code=201)
def batch_import_items(payload: BatchImportPayload) -> dict:
    created: list[dict] = []
    merged_count = 0
    created_new_count = 0
    clean_store = (payload.store or "").strip() or None
    with db_session() as conn:
        if clean_store:
            ensure_source_exists(conn, clean_store)
        zone_map = _load_zone_map(conn)
        for entry in payload.items:
            zone_id = (
                entry.zone_id
                or _resolve_zone_by_name(conn, entry.suggested_zone)
                or _resolve_zone_by_name(conn, entry.category)
            )
            clean_size = (entry.package_size or "").strip()
            existing = None
            if entry.merge_item_id is not None and entry.merge_item_id > 0:
                existing = conn.execute(
                    "SELECT * FROM items WHERE id = ? LIMIT 1",
                    (entry.merge_item_id,),
                ).fetchone()
            elif entry.merge_item_id == -1:
                existing = None
            else:
                existing = conn.execute(
                    "SELECT * FROM items WHERE LOWER(name) = LOWER(?) AND LOWER(COALESCE(package_size, '')) = LOWER(?) LIMIT 1",
                    (entry.name.strip(), clean_size),
                ).fetchone()

            now = utc_now_iso()
            purchased = payload.purchased_at or today_iso()
            if existing:
                item_id = int(existing["id"])
                shelf_days = entry.shelf_life_days or existing["default_shelf_life_days"]
                expiry = None
                if shelf_days:
                    expiry = (date.today() + timedelta(days=int(shelf_days))).isoformat()
                code = generate_short_code(conn, "stock_lots")
                lcur = conn.execute(
                    """
                    INSERT INTO stock_lots (item_id, zone_id, short_code, quantity, status, expiry_date, created_at)
                    VALUES (?, ?, ?, ?, 'sealed', ?, ?)
                    """,
                    (item_id, zone_id or existing["zone_id"], code, entry.quantity, expiry, now),
                )
                lot = dict(conn.execute("SELECT * FROM stock_lots WHERE id = ?", (lcur.lastrowid,)).fetchone())
                if entry.price is not None and entry.price >= 0:
                    qty = entry.quantity if entry.quantity > 0 else 1
                    conn.execute(
                        """
                        INSERT INTO price_history (item_id, store, price, quantity, unit_price, purchased_at, source)
                        VALUES (?, ?, ?, ?, ?, ?, 'receipt')
                        """,
                        (item_id, clean_store, entry.price, qty, round(entry.price / qty, 4), purchased),
                    )
                conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (now, item_id))
                item_row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
                enriched = _enrich_item(conn, item_row, zone_map, date.today())
                enriched["created_lot"] = lot
                enriched["merged"] = True
                merged_count += 1
                created.append(enriched)
            else:
                item_payload = ItemCreate(
                    name=entry.name,
                    package_size=entry.package_size,
                    category=entry.category or entry.suggested_zone or "Pantry",
                    barcode=entry.barcode,
                    zone_id=zone_id,
                    unit=entry.unit or "pcs",
                    par_level=entry.par_level,
                    restock_qty=entry.restock_qty,
                    default_shelf_life_days=entry.shelf_life_days,
                    open_shelf_life_days=entry.open_shelf_life_days,
                    preferred_store=clean_store,
                    initial_quantity=entry.quantity,
                    price=entry.price,
                    store=clean_store,
                    purchased_at=purchased,
                )
                res = _create_item_internal(conn, item_payload)
                if entry.price is not None:
                    conn.execute(
                        "UPDATE price_history SET source = 'receipt' WHERE item_id = ?",
                        (res["id"],),
                    )
                res["merged"] = False
                created_new_count += 1
                created.append(res)
    return {
        "created_count": len(created),
        "merged_count": merged_count,
        "created_new_count": created_new_count,
        "items": created,
    }


@router.get("/items/{item_id}")
def get_item(item_id: int) -> dict:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Item not found.")
        zone_map = _load_zone_map(conn)
        item = _enrich_item(conn, row, zone_map, date.today())
        prices = conn.execute(
            "SELECT * FROM price_history WHERE item_id = ? ORDER BY purchased_at DESC, id DESC",
            (item_id,),
        ).fetchall()
        item["price_history"] = [dict(p) for p in prices]
        return item


@router.patch("/items/{item_id}")
def update_item(item_id: int, payload: ItemUpdate) -> dict:
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Item not found.")
        data = payload.model_dump(exclude_unset=True)
        if "package_size" in data:
            data["package_size"] = (data["package_size"] or "").strip() or None
        if "preferred_store" in data:
            data["preferred_store"] = (data["preferred_store"] or "").strip() or None
            if data["preferred_store"]:
                ensure_source_exists(conn, data["preferred_store"])
        if "recipe_title" in data:
            data["recipe_title"] = (data["recipe_title"] or "").strip() or None
        if "recipe_url" in data:
            data["recipe_url"] = (data["recipe_url"] or "").strip() or None
        if "auto_restock" in data and data["auto_restock"] is not None:
            data["auto_restock"] = 1 if data["auto_restock"] else 0
        if not data:
            zone_map = _load_zone_map(conn)
            return _enrich_item(conn, existing, zone_map, date.today())

        data["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{k} = ?" for k in data.keys())
        values = list(data.values()) + [item_id]
        conn.execute(f"UPDATE items SET {assignments} WHERE id = ?", values)

        updated = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        zone_map = _load_zone_map(conn)
        return _enrich_item(conn, updated, zone_map, date.today())


@router.delete("/items/{item_id}")
def delete_item(item_id: int) -> dict:
    with db_session() as conn:
        existing = conn.execute("SELECT id FROM items WHERE id = ?", (item_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Item not found.")
        conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
        return {"deleted": True, "id": item_id}


@router.post("/items/{item_id}/lots", status_code=201)
def add_lot(item_id: int, payload: LotCreate) -> dict:
    with db_session() as conn:
        item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            raise HTTPException(status_code=404, detail="Item not found.")
        now = utc_now_iso()
        expiry = payload.expiry_date
        if not expiry and item["default_shelf_life_days"] and not payload.date_made:
            expiry = (date.today() + timedelta(days=int(item["default_shelf_life_days"]))).isoformat()
        zone_id = payload.zone_id if payload.zone_id is not None else item["zone_id"]
        if payload.store:
            ensure_source_exists(conn, payload.store)
        code = generate_short_code(conn, "stock_lots")
        cur = conn.execute(
            """
            INSERT INTO stock_lots (
                item_id, zone_id, short_code, quantity, status, expiry_date, date_made, is_leftover, notes, created_at
            ) VALUES (?, ?, ?, ?, 'sealed', ?, ?, ?, ?, ?)
            """,
            (item_id, zone_id, code, payload.quantity, expiry, payload.date_made, 1 if payload.is_leftover else 0, payload.notes, now),
        )
        if payload.price is not None and payload.price >= 0:
            qty = payload.quantity if payload.quantity > 0 else 1
            conn.execute(
                """
                INSERT INTO price_history (item_id, store, price, quantity, unit_price, purchased_at, source)
                VALUES (?, ?, ?, ?, ?, ?, 'restock')
                """,
                (
                    item_id,
                    (payload.store or item["preferred_store"] or "").strip() or None,
                    payload.price,
                    qty,
                    round(payload.price / qty, 4),
                    payload.purchased_at or today_iso(),
                ),
            )
        conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (now, item_id))
        lot = dict(conn.execute("SELECT * FROM stock_lots WHERE id = ?", (cur.lastrowid,)).fetchone())
        return lot


@router.get("/items/{item_id}/prices")
def get_item_prices(item_id: int) -> dict:
    with db_session() as conn:
        item = conn.execute("SELECT id, name FROM items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            raise HTTPException(status_code=404, detail="Item not found.")
        rows = conn.execute(
            "SELECT * FROM price_history WHERE item_id = ? ORDER BY purchased_at DESC, id DESC",
            (item_id,),
        ).fetchall()
        prices = [dict(r) for r in rows]
        best = min(prices, key=lambda p: p["unit_price"] if p["unit_price"] is not None else p["price"]) if prices else None
        return {"item_id": item_id, "item_name": item["name"], "prices": prices, "best_price": best}


@router.post("/items/{item_id}/prices", status_code=201)
def add_item_price(item_id: int, payload: PriceCreate) -> dict:
    with db_session() as conn:
        item = conn.execute("SELECT id FROM items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            raise HTTPException(status_code=404, detail="Item not found.")
        qty = payload.quantity if payload.quantity > 0 else 1
        unit_price = round(payload.price / qty, 4)
        cur = conn.execute(
            """
            INSERT INTO price_history (item_id, store, price, quantity, unit_price, purchased_at, source)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                (payload.store or "").strip() or None,
                payload.price,
                qty,
                unit_price,
                payload.purchased_at or today_iso(),
                payload.source or "manual",
            ),
        )
        row = conn.execute("SELECT * FROM price_history WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
