"""AI Receipt parsing, Product Photo identification, and 'What Can I Cook?' routes."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.config import load_settings
from app.database import db_session
from app.services.ai_adapter import (
    AIConfigError,
    identify_product_image,
    parse_receipt_image,
    suggest_meals,
)

router = APIRouter(prefix="/api/ai", tags=["ai"])

MAX_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB


@router.post("/receipt")
async def ai_parse_receipt(file: UploadFile = File(...)) -> dict:
    settings = load_settings()
    image_bytes = await file.read(MAX_IMAGE_BYTES + 1)
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image is too large (max 15 MB).")
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Uploaded receipt image is empty.")
    try:
        return await parse_receipt_image(settings, image_bytes, file.content_type or "image/jpeg")
    except AIConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI receipt parsing failed: {exc}") from exc


@router.post("/product")
async def ai_identify_product(file: UploadFile = File(...)) -> dict:
    settings = load_settings()
    image_bytes = await file.read(MAX_IMAGE_BYTES + 1)
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image is too large (max 15 MB).")
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Uploaded product image is empty.")
    try:
        return await identify_product_image(settings, image_bytes, file.content_type or "image/jpeg")
    except AIConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI product lookup failed: {exc}") from exc


@router.post("/meals")
async def ai_suggest_meals() -> dict:
    settings = load_settings()
    today = date.today()
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT i.id, i.name, i.unit,
                COALESCE(SUM(CASE WHEN sl.status != 'consumed' THEN sl.quantity ELSE 0 END), 0) AS total_qty,
                MIN(CASE WHEN sl.status != 'consumed' THEN COALESCE(sl.opened_expiry_date, sl.expiry_date) END) AS earliest_expiry
            FROM items i
            LEFT JOIN stock_lots sl ON sl.item_id = i.id
            GROUP BY i.id
            HAVING total_qty > 0
            ORDER BY COALESCE(earliest_expiry, '9999-12-31') ASC, i.name ASC
            """
        ).fetchall()
    inventory = [dict(r) for r in rows]
    expiring = []
    for item in inventory:
        exp = item.get("earliest_expiry")
        if exp:
            try:
                if (date.fromisoformat(exp[:10]) - today).days <= 5:
                    expiring.append(item)
            except Exception:
                pass
    try:
        return await suggest_meals(settings, inventory, expiring)
    except AIConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI meal suggestion failed: {exc}") from exc
