"""AI Receipt parsing, Product Photo identification, and 'What Can I Cook?' routes."""

from __future__ import annotations

import re
from datetime import date
from typing import List, Optional

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.config import load_settings
from app.database import db_session
from app.services.ai_adapter import (
    AIConfigError,
    identify_product_image,
    parse_receipt_images,
    suggest_meals,
)

router = APIRouter(prefix="/api/ai", tags=["ai"])

MAX_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MB per photo
MAX_RECEIPT_IMAGES = 6
MAX_TOTAL_RECEIPT_BYTES = 40 * 1024 * 1024  # 40 MB combined

_RECEIPT_STOPWORDS = {
    "organic",
    "fresh",
    "natural",
    "grade",
    "brand",
    "pack",
    "the",
    "and",
    "of",
    "with",
    "for",
    "original",
    "classic",
    "style",
}


def _name_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) >= 2 and w not in _RECEIPT_STOPWORDS}


def _match_pantry_item(
    name: str,
    package_size: str,
    existing_items: list[dict],
) -> tuple[Optional[dict], Optional[str]]:
    clean_name = (name or "").strip().lower()
    clean_size = (package_size or "").strip().lower()
    if not clean_name or not existing_items:
        return None, None

    # Pass 1: exact name + exact size match
    for item in existing_items:
        iname = (item.get("name") or "").strip().lower()
        isize = (item.get("package_size") or "").strip().lower()
        if iname == clean_name and isize == clean_size:
            return item, "exact"

    # Pass 2: exact name match when either size is empty
    for item in existing_items:
        iname = (item.get("name") or "").strip().lower()
        isize = (item.get("package_size") or "").strip().lower()
        if iname == clean_name and (not clean_size or not isize):
            return item, "exact"

    # Pass 3: token overlap fuzzy match
    parsed_tokens = _name_tokens(clean_name)
    if not parsed_tokens:
        return None, None

    best_item: Optional[dict] = None
    best_score = 0.0
    for item in existing_items:
        existing_tokens = _name_tokens(item.get("name") or "")
        if not existing_tokens:
            continue
        intersection = len(parsed_tokens & existing_tokens)
        if intersection == 0:
            continue
        union = len(parsed_tokens | existing_tokens)
        jaccard = intersection / union
        is_subset = parsed_tokens <= existing_tokens or existing_tokens <= parsed_tokens
        if not (is_subset or jaccard >= 0.6):
            continue
        isize = (item.get("package_size") or "").strip().lower()
        size_bonus = 0.15 if (clean_size == isize or not clean_size or not isize) else 0.0
        score = jaccard + size_bonus
        if score >= 0.55 and score > best_score:
            best_score = score
            best_item = item

    if best_item is not None:
        return best_item, "fuzzy"
    return None, None


@router.post("/receipt")
async def ai_parse_receipt(
    files: Optional[List[UploadFile]] = File(default=None),
    file: Optional[UploadFile] = File(default=None),
) -> dict:
    settings = load_settings()
    uploads = list(files or []) + ([file] if file is not None else [])
    if not uploads:
        raise HTTPException(status_code=400, detail="Please attach at least one receipt image.")
    if len(uploads) > MAX_RECEIPT_IMAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Too many receipt photos (max {MAX_RECEIPT_IMAGES} pages per scan).",
        )

    image_pairs: list[tuple[bytes, str]] = []
    total_bytes = 0
    for up in uploads:
        img_bytes = await up.read(MAX_IMAGE_BYTES + 1)
        if len(img_bytes) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Image is too large (max 15 MB per photo).")
        if not img_bytes:
            raise HTTPException(status_code=400, detail="One of the uploaded receipt images is empty.")
        total_bytes += len(img_bytes)
        if total_bytes > MAX_TOTAL_RECEIPT_BYTES:
            raise HTTPException(status_code=413, detail="Combined receipt photos are too large (max 40 MB).")
        image_pairs.append((img_bytes, up.content_type or "image/jpeg"))

    try:
        result = await parse_receipt_images(settings, image_pairs)
    except AIConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI receipt parsing failed: {exc}") from exc

    with db_session() as conn:
        existing_rows = conn.execute(
            "SELECT id, name, package_size, zone_id, unit, category FROM items"
        ).fetchall()
    existing_items = [dict(r) for r in existing_rows]

    enriched_items = []
    for raw_item in result.get("items") or []:
        it = dict(raw_item) if isinstance(raw_item, dict) else {"name": str(raw_item)}
        matched, confidence = _match_pantry_item(
            str(it.get("name") or ""),
            str(it.get("package_size") or ""),
            existing_items,
        )
        it["matched_item_id"] = int(matched["id"]) if matched else None
        it["matched_item_name"] = matched["name"] if matched else None
        it["matched_item_size"] = matched.get("package_size") if matched else None
        it["matched_zone_id"] = matched.get("zone_id") if matched else None
        it["match_confidence"] = confidence
        enriched_items.append(it)
    result["items"] = enriched_items
    return result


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
