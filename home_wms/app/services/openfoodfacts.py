"""Free Open Food Facts API client for factory UPC barcode lookup ($0 forever)."""

from __future__ import annotations

from typing import Any

import httpx


def _guess_category(raw_categories: str) -> str:
    low = (raw_categories or "").lower()
    if any(w in low for w in ("milk", "cheese", "yogurt", "dairy", "butter", "cream")):
        return "Fridge"
    if any(w in low for w in ("frozen", "ice cream", "pizza")):
        return "Freezer"
    if any(w in low for w in ("cleaning", "detergent", "soap", "paper", "tissue")):
        return "Household Supplies"
    return "Pantry"


async def lookup_barcode(barcode: str) -> dict[str, Any]:
    clean = "".join(ch for ch in barcode.strip() if ch.isalnum())
    if not clean:
        return {"found": False, "barcode": barcode, "message": "Empty barcode."}

    url = f"https://world.openfoodfacts.org/api/v2/product/{clean}.json"
    headers = {"User-Agent": "HomeWMS/0.1 (self-hosted home inventory)"}
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            res = await client.get(url, headers=headers)
            if res.status_code == 404:
                return {"found": False, "barcode": clean, "message": "Product not found in Open Food Facts."}
            res.raise_for_status()
            data = res.json()
    except Exception as exc:
        return {
            "found": False,
            "barcode": clean,
            "message": f"Open Food Facts lookup unavailable: {exc}",
        }

    if data.get("status") != 1 or not data.get("product"):
        return {"found": False, "barcode": clean, "message": "Product not found in Open Food Facts."}

    product = data["product"]
    name = (
        product.get("product_name")
        or product.get("product_name_en")
        or product.get("generic_name")
        or ""
    ).strip()
    brand = (product.get("brands") or "").split(",")[0].strip()
    display_name = name
    if brand and brand.lower() not in name.lower():
        display_name = f"{brand} {name}".strip() if name else brand

    qty_text = (product.get("quantity") or "").strip()
    categories = product.get("categories") or ""

    return {
        "found": bool(display_name),
        "barcode": clean,
        "name": display_name or f"Product {clean}",
        "brand": brand,
        "quantity_text": qty_text,
        "category": _guess_category(categories),
        "image_url": product.get("image_front_small_url") or product.get("image_url") or "",
        "source": "openfoodfacts",
    }
