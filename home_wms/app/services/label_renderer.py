"""203-DPI 14x40mm monochrome thermal label renderer for Nelko P21 + Printer Adapter stub."""

from __future__ import annotations

import io
from typing import Any

import httpx
import qrcode
from PIL import Image, ImageDraw, ImageFont

from app.config import AppSettings

# 14 x 40 mm Nelko P21 exact 1:1 printhead geometry @ ~203 DPI -> 320 x 96 px landscape
LABEL_WIDTH_PX = 320
LABEL_HEIGHT_PX = 96


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        # Linux / Docker (Debian fonts-dejavu-core)
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        # Windows
        "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except Exception:
            continue
    return ImageFont.load_default()


def _fit_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> str:
    clean = " ".join((text or "").strip().split())
    if not clean:
        return ""
    if draw.textlength(clean, font=font) <= max_width:
        return clean
    truncated = clean
    while len(truncated) > 1 and draw.textlength(truncated + "…", font=font) > max_width:
        truncated = truncated[:-1]
    return truncated.rstrip() + "…"


def wrap_title_two_lines(
    draw: ImageDraw.ImageDraw,
    title: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> tuple[str, str]:
    """Wrap title across up to 2 lines without ever reordering words."""
    words = (title or "Item").split()
    line1 = ""
    line2 = ""
    line1_done = False
    for w in words:
        if not line1_done:
            candidate = (line1 + " " + w).strip()
            if not line1 or draw.textlength(candidate, font=font) <= max_width:
                line1 = candidate
                continue
            line1_done = True
        line2 = (line2 + " " + w).strip()
    if line1:
        line1 = _fit_text(draw, line1, font, max_width)
    if line2:
        line2 = _fit_text(draw, line2, font, max_width)
    return line1 or "Item", line2


def render_qr_label_png(
    qr_url: str,
    title: str,
    subtitle: str = "",
    badge: str = "",
) -> bytes:
    """Render a crisp 1:1 320x96 px (exact Nelko P21 96-dot head) 1-bit monochrome PNG."""
    img = Image.new("RGB", (LABEL_WIDTH_PX, LABEL_HEIGHT_PX), "white")
    draw = ImageDraw.Draw(img)

    # Render QR code at an exact integer box_size (zero fractional rescaling -> uniform crisp modules)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=1,
        border=2,
    )
    qr.add_data(qr_url)
    qr.make(fit=True)
    modules_with_border = qr.modules_count + 4
    qr_box = max(2, 92 // modules_with_border)
    qr.box_size = qr_box
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    qr_x = 4
    qr_y = (LABEL_HEIGHT_PX - qr_img.height) // 2
    img.paste(qr_img, (qr_x, qr_y))

    # Text block fills the remaining width (~220px) right of the QR code
    text_x = qr_x + qr_img.width + 6
    max_w = LABEL_WIDTH_PX - text_x - 4

    font_title = _load_font(17, bold=True)
    line1, line2 = wrap_title_two_lines(draw, title, font_title, max_w)
    if line2.endswith("…"):
        # Retry slightly tighter so long product names fit cleanly without truncation
        font_title = _load_font(15, bold=True)
        line1, line2 = wrap_title_two_lines(draw, title, font_title, max_w)

    # Use bold subtitle so 1-bit thermal output never drops thin 1px glyph strokes
    font_sub = _load_font(13, bold=True)
    font_badge = _load_font(12, bold=True)

    if line2:
        draw.text((text_x, 8), line1, fill="black", font=font_title)
        draw.text((text_x, 28), line2, fill="black", font=font_title)
        sub_y = 52
    else:
        draw.text((text_x, 14), line1, fill="black", font=font_title)
        sub_y = 42

    if subtitle:
        draw.text((text_x, sub_y), _fit_text(draw, subtitle, font_sub, max_w), fill="black", font=font_sub)

    if badge:
        draw.text((text_x, 76), _fit_text(draw, badge, font_badge, max_w), fill="black", font=font_badge)

    buf = io.BytesIO()
    # Save crisp 1-bit monochrome PNG ready for exact 1:1 thermal printing
    img.convert("L").point(lambda p: 0 if p < 190 else 255, mode="1").save(buf, format="PNG")
    return buf.getvalue()


async def send_to_printer_bridge(
    png_bytes: bytes,
    settings: AppSettings,
    job_name: str = "Home WMS Label",
) -> dict[str, Any]:
    bridge_url = settings.printer_bridge_url.strip().rstrip("/")
    if not bridge_url:
        return {
            "sent": False,
            "configured": False,
            "message": (
                "No Nelko P21 printer bridge URL is configured yet (coming in Phase 3). "
                "You can preview or download the 14×40 mm PNG label right now!"
            ),
        }
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            files = {"label": ("label.png", png_bytes, "image/png")}
            data = {"job_name": job_name}
            res = await client.post(f"{bridge_url}/print", files=files, data=data)
            res.raise_for_status()
            payload = res.json() if "json" in res.headers.get("content-type", "") else {}
        return {
            "sent": True,
            "configured": True,
            "message": payload.get("message", "Sent label to printer bridge!"),
        }
    except Exception as exc:
        return {
            "sent": False,
            "configured": True,
            "message": f"Printer bridge unreachable at {bridge_url}: {exc}",
        }
