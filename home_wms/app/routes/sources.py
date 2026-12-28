"""Sources / Stores ('Where it came from') management routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.database import db_session, utc_now_iso

router = APIRouter(prefix="/api/sources", tags=["sources"])


class SourceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    is_homemade: bool = False


def ensure_source_exists(conn, name: str | None) -> None:
    """Save any newly entered store/source name so it appears in the dropdown next time."""
    clean = (name or "").strip()
    if not clean:
        return
    existing = conn.execute(
        "SELECT id FROM sources WHERE LOWER(name) = LOWER(?) LIMIT 1",
        (clean,),
    ).fetchone()
    if not existing:
        conn.execute(
            "INSERT OR IGNORE INTO sources (name, is_homemade, created_at) VALUES (?, ?, ?)",
            (clean, 1 if clean.lower() == "homemade" else 0, utc_now_iso()),
        )


@router.get("")
def list_sources() -> dict:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM sources ORDER BY is_homemade DESC, LOWER(name) ASC"
        ).fetchall()
    sources = []
    for r in rows:
        d = dict(r)
        d["is_homemade"] = bool(d["is_homemade"])
        sources.append(d)
    return {"sources": sources}


@router.post("", status_code=201)
def create_source(payload: SourceCreate) -> dict:
    clean = payload.name.strip()
    if not clean:
        raise HTTPException(status_code=400, detail="Source name is required.")
    with db_session() as conn:
        existing = conn.execute(
            "SELECT * FROM sources WHERE LOWER(name) = LOWER(?) LIMIT 1",
            (clean,),
        ).fetchone()
        if existing:
            d = dict(existing)
            d["is_homemade"] = bool(d["is_homemade"])
            return d
        is_hm = 1 if (payload.is_homemade or clean.lower() == "homemade") else 0
        cur = conn.execute(
            "INSERT INTO sources (name, is_homemade, created_at) VALUES (?, ?, ?)",
            (clean, is_hm, utc_now_iso()),
        )
        row = conn.execute("SELECT * FROM sources WHERE id = ?", (cur.lastrowid,)).fetchone()
        d = dict(row)
        d["is_homemade"] = bool(d["is_homemade"])
        return d


@router.delete("/{source_id}")
def delete_source(source_id: int) -> dict:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Source not found.")
        if row["is_homemade"] or row["name"].lower() == "homemade":
            raise HTTPException(status_code=400, detail="The built-in Homemade source cannot be deleted.")
        conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        return {"deleted": True, "id": source_id}
