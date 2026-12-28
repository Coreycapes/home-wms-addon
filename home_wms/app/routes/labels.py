"""14x40mm monochrome QR label preview & Nelko P21 printer bridge routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
import httpx

from app.config import load_settings
from app.database import db_session
from app.services.label_renderer import render_qr_label_png, send_to_printer_bridge

router = APIRouter(prefix="/api/labels", tags=["labels"])


def _base_url(request: Request) -> str:
    settings = load_settings()
    if settings.public_base_url.strip():
        return settings.public_base_url.strip().rstrip("/")
    return str(request.base_url).rstrip("/")


def _build_lot_png(conn, lot_id: int, base_url: str) -> tuple[bytes, str]:
    row = conn.execute(
        """
        SELECT sl.*, i.name AS item_name, i.package_size AS item_package_size
        FROM stock_lots sl
        JOIN items i ON i.id = sl.item_id
        WHERE sl.id = ?
        """,
        (lot_id,),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Lot not found.")

    short_url = f"{base_url}/c/{row['short_code']}"
    exp = row["opened_expiry_date"] or row["expiry_date"]
    made = row["date_made"] if "date_made" in row.keys() else None
    if exp:
        subtitle = f"Exp: {exp[:10]}"
    elif made:
        subtitle = f"Made: {made[:10]}"
    else:
        subtitle = row["notes"] or ""
    badge = f"QR: {row['short_code']}"
    if made and exp:
        badge = f"Made {made[:10]} · {row['short_code']}"
    elif row["is_leftover"]:
        badge = f"LEFTOVER · {row['short_code']}"
    size_str = (row["item_package_size"] or "").strip()
    display_title = f"{row['item_name']} ({size_str})" if size_str else row["item_name"]
    png = render_qr_label_png(short_url, display_title, subtitle, badge)
    return png, f"{display_title} ({row['short_code']})"


@router.get("/lot/{lot_id}.png")
def get_lot_label_png(lot_id: int, request: Request) -> Response:
    base = _base_url(request)
    with db_session() as conn:
        png, _ = _build_lot_png(conn, lot_id, base)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/bin/{zone_id}.png")
def get_bin_label_png(zone_id: int, request: Request) -> Response:
    base = _base_url(request)
    with db_session() as conn:
        zone = conn.execute("SELECT * FROM zones WHERE id = ?", (zone_id,)).fetchone()
        if not zone:
            raise HTTPException(status_code=404, detail="Zone not found.")
        short_url = f"{base}/b/{zone['short_code']}"
        png = render_qr_label_png(short_url, zone["name"], "Bin / Zone QR", f"CODE: {zone['short_code']}")
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/lot/{lot_id}/print")
async def print_lot_label(lot_id: int, request: Request) -> dict:
    base = _base_url(request)
    settings = load_settings()
    with db_session() as conn:
        png, job_name = _build_lot_png(conn, lot_id, base)
    result = await send_to_printer_bridge(png, settings, job_name=job_name)
    result["label_png_url"] = f"api/labels/lot/{lot_id}.png"
    return result


@router.get("/printer-status")
async def get_printer_status() -> dict:
    settings = load_settings()
    bridge = settings.printer_bridge_url.strip().rstrip("/")
    if not bridge:
        return {"ok": False, "configured": False, "printer_found": False, "message": "Printer bridge URL is not set."}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.get(f"{bridge}/status")
            res.raise_for_status()
            data = res.json()
            data["configured"] = True
            return data
    except Exception as exc:
        return {
            "ok": False,
            "configured": True,
            "printer_found": False,
            "message": f"Printer bridge unreachable at {bridge}: {exc}",
        }


@router.post("/test-print")
async def proxy_test_print() -> dict:
    settings = load_settings()
    bridge = settings.printer_bridge_url.strip().rstrip("/")
    if not bridge:
        return {"ok": False, "configured": False, "message": "Printer bridge URL is not set."}
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.post(f"{bridge}/test-print")
            res.raise_for_status()
            return res.json()
    except Exception as exc:
        return {"ok": False, "configured": True, "message": f"Test print failed: {exc}"}
