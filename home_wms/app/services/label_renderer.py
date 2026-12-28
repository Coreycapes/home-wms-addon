"""203-DPI 14x40mm monochrome thermal label renderer for Nelko P21 + Printer Adapter stub."""

from __future__ import annotations

import io
from typing import Any

import httpx
import qrcode
from PIL import Image, ImageDraw, ImageFont

from app.config import AppSettings

# 14 x 40 mm @ 203 DPI (~8 dots/mm) -> 320 x 112 px landscape
LABEL_WIDTH_PX = 320
LABEL_HEIGHT_PX = 112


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
    """Render a crisp 1-bit friendly 320x112 px (14x40 mm @ 203 DPI) label PNG."""
    img = Image.new("RGB", (LABEL_WIDTH_PX, LABEL_HEIGHT_PX), "white")
    draw = ImageDraw.Draw(img)

    # Compact QR code on the left (maximizes readability on 14 mm tall tape)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=3,
        border=1,
    )
    qr.add_data(qr_url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    qr_size = 96
    qr_img = qr_img.resize((qr_size, qr_size), Image.Resampling.NEAREST)
    img.paste(qr_img, (8, (LABEL_HEIGHT_PX - qr_size) // 2))

    # Text block on the right
    text_x = 114
    max_w = LABEL_WIDTH_PX - text_x - 8

    font_title = _load_font(19, bold=True)
    font_sub = _load_font(14, bold=False)
    font_badge = _load_font(12, bold=True)

    line1, line2 = wrap_title_two_lines(draw, title, font_title, max_w)
    if line2:
        draw.text((text_x, 12), line1, fill="black", font=font_title)
        draw.text((text_x, 36), line2, fill="black", font=font_title)
        sub_y = 65
    else:
        draw.text((text_x, 20), line1, fill="black", font=font_title)
        sub_y = 52

    if subtitle:
        draw.text((text_x, sub_y), _fit_text(draw, subtitle, font_sub, max_w), fill="black", font=font_sub)

    if badge:
        draw.text((text_x, 86), _fit_text(draw, badge, font_badge, max_w), fill="black", font=font_badge)

    buf = io.BytesIO()
    # Save crisp 1-bit monochrome PNG ready for thermal printers
    img.convert("L").point(lambda p: 0 if p < 180 else 255, mode="1").save(buf, format="PNG")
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
