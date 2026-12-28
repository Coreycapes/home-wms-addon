"""Zones & Nested Bins API routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.database import db_session, generate_short_code, utc_now_iso

router = APIRouter(prefix="/api/zones", tags=["zones"])


class ZoneCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    parent_id: Optional[int] = None
    icon: str = "package"


class ZoneUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    parent_id: Optional[int] = None
    icon: Optional[str] = None


def _build_zone_payload(conn) -> dict:
    rows = conn.execute(
        """
        SELECT z.*,
            (SELECT COUNT(*) FROM stock_lots sl WHERE sl.zone_id = z.id AND sl.status != 'consumed') AS active_lot_count,
            (SELECT COALESCE(SUM(sl.quantity), 0) FROM stock_lots sl WHERE sl.zone_id = z.id AND sl.status != 'consumed') AS active_qty
        FROM zones z
        ORDER BY COALESCE(z.parent_id, 0) ASC, z.name ASC
        """
    ).fetchall()

    zones = [dict(r) for r in rows]
    by_id = {z["id"]: {**z, "children": []} for z in zones}

    # Build readable full path like "Fridge → Deli Drawer"
    def full_path(z_id: int) -> str:
        parts: list[str] = []
        seen: set[int] = set()
        curr = by_id.get(z_id)
        while curr and curr["id"] not in seen:
            seen.add(curr["id"])
            parts.append(curr["name"])
            pid = curr.get("parent_id")
            curr = by_id.get(pid) if pid else None
        return " → ".join(reversed(parts))

    roots: list[dict] = []
    for z in zones:
        node = by_id[z["id"]]
        node["full_path"] = full_path(z["id"])
        z["full_path"] = node["full_path"]
        pid = node.get("parent_id")
        if pid and pid in by_id:
            by_id[pid]["children"].append(node)
        else:
            roots.append(node)

    return {"zones": zones, "tree": roots}


@router.get("")
def list_zones() -> dict:
    with db_session() as conn:
        return _build_zone_payload(conn)


@router.post("", status_code=201)
def create_zone(payload: ZoneCreate) -> dict:
    with db_session() as conn:
        if payload.parent_id is not None:
            parent = conn.execute(
                "SELECT id FROM zones WHERE id = ?", (payload.parent_id,)
            ).fetchone()
            if not parent:
                raise HTTPException(status_code=404, detail="Parent zone not found.")
        code = generate_short_code(conn, "zones")
        now = utc_now_iso()
        cur = conn.execute(
            "INSERT INTO zones (name, parent_id, icon, short_code, created_at) VALUES (?, ?, ?, ?, ?)",
            (payload.name.strip(), payload.parent_id, payload.icon or "package", code, now),
        )
        zone = conn.execute("SELECT * FROM zones WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(zone)


@router.patch("/{zone_id}")
def update_zone(zone_id: int, payload: ZoneUpdate) -> dict:
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM zones WHERE id = ?", (zone_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Zone not found.")
        if payload.parent_id == zone_id:
            raise HTTPException(status_code=400, detail="A zone cannot be its own parent.")
        if payload.parent_id is not None:
            parent = conn.execute(
                "SELECT id FROM zones WHERE id = ?", (payload.parent_id,)
            ).fetchone()
            if not parent:
                raise HTTPException(status_code=404, detail="Parent zone not found.")

        data = payload.model_dump(exclude_unset=True)
        name = data.get("name", existing["name"])
        parent_id = data.get("parent_id", existing["parent_id"])
        icon = data.get("icon", existing["icon"])

        conn.execute(
            "UPDATE zones SET name = ?, parent_id = ?, icon = ? WHERE id = ?",
            (name.strip(), parent_id, icon, zone_id),
        )
        updated = conn.execute("SELECT * FROM zones WHERE id = ?", (zone_id,)).fetchone()
        return dict(updated)


@router.delete("/{zone_id}")
def delete_zone(zone_id: int) -> dict:
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM zones WHERE id = ?", (zone_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Zone not found.")
        conn.execute("DELETE FROM zones WHERE id = ?", (zone_id,))
        return {"deleted": True, "id": zone_id}
