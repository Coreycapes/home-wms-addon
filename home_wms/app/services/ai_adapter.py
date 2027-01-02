"""Pluggable AI adapter: Google Gemini API or Local Ollama."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

import httpx

from app.config import DEFAULT_GEMINI_MODEL, AppSettings


class AIConfigError(RuntimeError):
    """Raised when the selected free AI provider is missing configuration."""


def _extract_json(text: str) -> Any:
    raw = (text or "").strip()
    if not raw:
        raise ValueError("AI returned an empty response.")
    # Strip optional markdown code fences
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Attempt to extract first JSON object or array
        match = re.search(r"(\{.*\}|\[.*\])", raw, flags=re.DOTALL)
        if match:
            return json.loads(match.group(1))
        raise


async def _call_gemini(
    settings: AppSettings,
    prompt: str,
    image_bytes: bytes | None = None,
    mime_type: str = "image/jpeg",
    images: list[tuple[bytes, str]] | None = None,
) -> Any:
    api_key = settings.gemini_api_key.strip()
    if not api_key:
        raise AIConfigError(
            "Gemini API key is not set. Add your API key in Settings, or switch to Local Ollama."
        )
    if any(ch.isspace() for ch in api_key):
        raise AIConfigError(
            "Your saved Gemini API key looks invalid (it contains spaces). Open Settings and paste your Google AI Studio key (starts with AIza…)."
        )
    model = settings.gemini_model.strip() or DEFAULT_GEMINI_MODEL
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    img_list = (
        images
        if images is not None
        else ([(image_bytes, mime_type or "image/jpeg")] if image_bytes else [])
    )
    parts: list[dict[str, Any]] = [{"text": prompt}]
    for data_bytes, mt in img_list:
        parts.append(
            {
                "inline_data": {
                    "mime_type": mt or "image/jpeg",
                    "data": base64.b64encode(data_bytes).decode("ascii"),
                }
            }
        )

    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.2,
        },
    }

    async with httpx.AsyncClient(timeout=35.0) as client:
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        res = await client.post(url, headers=headers, json=body)
        if res.status_code == 404 and model != DEFAULT_GEMINI_MODEL:
            fallback_url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/{DEFAULT_GEMINI_MODEL}:generateContent"
            )
            res = await client.post(fallback_url, headers=headers, json=body)
        if res.status_code == 429:
            raise RuntimeError(
                "Gemini API rate limit reached (HTTP 429). Wait a moment and try again, or switch to Local Ollama."
            )
        if res.status_code >= 400:
            err_msg = ""
            try:
                err_json = res.json()
                err_msg = str((err_json.get("error") or {}).get("message") or "")
            except Exception:
                err_msg = ""
            low = err_msg.lower()
            if res.status_code in (400, 401, 403) and (
                "api key" in low or "api_key" in low or "unauthenticated" in low or "permission" in low
            ):
                raise AIConfigError(
                    "Invalid Gemini API key. Open Settings, paste your Google AI Studio key (starts with AIza…), and tap Save Settings."
                )
            detail = err_msg or f"HTTP {res.status_code}"
            raise RuntimeError(f"Gemini API error ({res.status_code}): {detail}")
        data = res.json()

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini returned no candidates.")
    text_parts = candidates[0].get("content", {}).get("parts", [])
    combined = "".join(p.get("text", "") for p in text_parts)
    return _extract_json(combined)


async def _call_ollama(
    settings: AppSettings,
    prompt: str,
    image_bytes: bytes | None = None,
    images: list[tuple[bytes, str]] | None = None,
) -> Any:
    base_url = settings.ollama_url.rstrip("/")
    model = settings.ollama_model.strip() or "qwen2.5:3b"
    msg: dict[str, Any] = {"role": "user", "content": prompt}
    img_list = (
        images
        if images is not None
        else ([(image_bytes, "image/jpeg")] if image_bytes else [])
    )
    if img_list:
        msg["images"] = [base64.b64encode(data_bytes).decode("ascii") for data_bytes, _ in img_list]

    payload = {
        "model": model,
        "messages": [msg],
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.2},
    }
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            res = await client.post(f"{base_url}/api/chat", json=payload)
            res.raise_for_status()
            data = res.json()
    except httpx.ConnectError as exc:
        raise AIConfigError(
            f"Could not connect to Local Ollama at {base_url}. Install/start Ollama and run "
            f"`ollama pull {model}`, or switch to Google Gemini in Settings."
        ) from exc

    content = data.get("message", {}).get("content", "")
    return _extract_json(content)


async def _generate_json(
    settings: AppSettings,
    prompt: str,
    image_bytes: bytes | None = None,
    mime_type: str = "image/jpeg",
    images: list[tuple[bytes, str]] | None = None,
) -> Any:
    if settings.ai_provider == "disabled":
        raise AIConfigError(
            "AI features are currently disabled. Enable Google Gemini or Local Ollama in Settings."
        )
    if settings.ai_provider == "gemini_free":
        return await _call_gemini(settings, prompt, image_bytes, mime_type, images=images)
    if settings.ai_provider == "ollama_local":
        return await _call_ollama(settings, prompt, image_bytes, images=images)
    raise AIConfigError(f"Unknown AI provider: {settings.ai_provider}")


async def parse_receipt_images(
    settings: AppSettings, images: list[tuple[bytes, str]]
) -> dict[str, Any]:
    prompt = """You are parsing a grocery or household store receipt for a home inventory app.
Extract all real trackable products (skip tax, subtotal, total, discounts, bag fees, loyalty points, payment lines).
Translate cryptic store abbreviations into clear human-readable product names.
If multiple photos of the same long receipt are provided, combine all pages into one unified list and deduplicate any overlapping lines visible across consecutive photos.
Return STRICT JSON with this exact shape:
{
  "store": "Store name or empty string",
  "purchased_at": "YYYY-MM-DD or empty string",
  "items": [
    {
      "raw_text": "Original receipt line",
      "name": "Clean product name",
      "package_size": "e.g. 1L, 500ml, 16oz, 12-pack, or empty string",
      "quantity": 1,
      "unit": "pcs|gal|oz|lb|box|bag|can|bottle|pack",
      "price": 4.29,
      "category": "Fridge|Freezer|Pantry|Household Supplies|Garage",
      "suggested_zone": "Fridge|Freezer|Pantry|Household Supplies|Garage",
      "shelf_life_days": 14,
      "open_shelf_life_days": 7
    }
  ]
}"""
    parsed = await _generate_json(settings, prompt, images=images)
    if isinstance(parsed, list):
        parsed = {"store": "", "purchased_at": "", "items": parsed}
    parsed.setdefault("store", "")
    parsed.setdefault("purchased_at", "")
    parsed.setdefault("items", [])
    parsed["provider"] = settings.ai_provider
    parsed["page_count"] = len(images)
    return parsed


async def parse_receipt_image(
    settings: AppSettings, image_bytes: bytes, mime_type: str
) -> dict[str, Any]:
    return await parse_receipt_images(settings, [(image_bytes, mime_type)])


async def identify_product_image(
    settings: AppSettings, image_bytes: bytes, mime_type: str
) -> dict[str, Any]:
    prompt = """Identify this single grocery or household product photo for a home inventory app.
Return STRICT JSON with this exact shape:
{
  "name": "Clear product name including size if visible",
  "category": "Fridge|Freezer|Pantry|Household Supplies|Garage",
  "unit": "pcs|gal|oz|lb|box|bag|can|bottle|pack",
  "suggested_zone": "Fridge|Freezer|Pantry|Household Supplies|Garage",
  "shelf_life_days": 30,
  "open_shelf_life_days": 7,
  "notes": "Short optional detail"
}"""
    parsed = await _generate_json(settings, prompt, image_bytes, mime_type)
    parsed["provider"] = settings.ai_provider
    return parsed


async def suggest_meals(
    settings: AppSettings,
    inventory_items: list[dict[str, Any]],
    expiring_items: list[dict[str, Any]],
) -> dict[str, Any]:
    stock_lines = [
        f"- {i['name']} ({i['total_qty']} {i.get('unit','pcs')})" for i in inventory_items[:60]
    ]
    exp_lines = [
        f"- {i['name']} (expires {i.get('earliest_expiry')})" for i in expiring_items[:20]
    ]
    prompt = f"""You are a helpful home cooking assistant. Suggest 3 to 4 practical dinner or lunch ideas
using ingredients from the user's pantry/fridge, strongly prioritizing EXPIRING SOON items.
Keep missing_ingredients short and grocery-list ready (e.g. "Fresh cilantro", "Limes").

EXPIRING SOON:
{chr(10).join(exp_lines) if exp_lines else "- None listed"}

CURRENT INVENTORY:
{chr(10).join(stock_lines) if stock_lines else "- Very sparse inventory"}

Return STRICT JSON with this exact shape:
{{
  "meals": [
    {{
      "title": "Meal name",
      "time_mins": 20,
      "uses_expiring": ["Item 1"],
      "ingredients_on_hand": ["Item A", "Item B"],
      "missing_ingredients": ["Item X"],
      "quick_steps": "1-2 short sentences on how to cook it."
    }}
  ]
}}"""
    parsed = await _generate_json(settings, prompt)
    if isinstance(parsed, list):
        parsed = {"meals": parsed}
    parsed.setdefault("meals", [])
    parsed["provider"] = settings.ai_provider
    return parsed
