"""Settings & Home Assistant connection test routes."""

from __future__ import annotations

import ipaddress
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.config import MASKED_VALUE, is_supervisor_mode, load_settings, save_settings
from app.services.ha_client import HomeAssistantClient

router = APIRouter(prefix="/api/settings", tags=["settings"])

HA_INGRESS_PROXY_IP = "172.30.32.2"
URL_FIELDS = ("ha_url", "ollama_url", "printer_bridge_url", "public_base_url")
TRUSTED_LAN_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # Tailscale / CGNAT
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _is_private_ip(host: str) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host.strip())
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in net for net in TRUSTED_LAN_NETWORKS)
    except ValueError:
        return False


def _is_trusted_settings_request(request: Request) -> bool:
    """Allow Settings changes from Home Assistant Ingress or private LAN clients."""
    if not is_supervisor_mode():
        return True

    client_host = (request.client.host if request.client else "") or ""

    # 1. Home Assistant Supervisor Ingress (works both locally and remotely via HA auth)
    if (
        client_host == HA_INGRESS_PROXY_IP
        or request.headers.get("x-ingress-path")
        or request.headers.get("x-remote-user-id")
        or request.headers.get("x-hass-source")
    ):
        return True

    # 2. If proxied via another reverse proxy, verify the original client IP is private
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        first_ip = xff.split(",")[0].strip()
        return _is_private_ip(first_ip)

    # 3. Direct private LAN / loopback connection (e.g. home Wi-Fi on port 8099)
    return _is_private_ip(client_host)


def _require_trusted_settings_access(request: Request) -> None:
    if not _is_trusted_settings_request(request):
        raise HTTPException(
            status_code=403,
            detail="Settings can only be modified through Home Assistant Ingress or your local network.",
        )


def _validate_url_fields(update_data: dict) -> None:
    for field in URL_FIELDS:
        val = update_data.get(field)
        if not val:
            continue
        parsed = urlparse(str(val).strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid URL for {field}: must start with http:// or https://",
            )


class SettingsUpdate(BaseModel):
    ha_url: Optional[str] = None
    ha_token: Optional[str] = None
    clear_ha_token: Optional[bool] = False
    ha_todo_entity: Optional[str] = None
    ai_provider: Optional[str] = None
    gemini_api_key: Optional[str] = None
    clear_gemini_api_key: Optional[bool] = False
    gemini_model: Optional[str] = None
    ollama_url: Optional[str] = None
    ollama_model: Optional[str] = None
    printer_bridge_url: Optional[str] = None
    public_base_url: Optional[str] = None
    auto_sync_ha: Optional[bool] = None


@router.get("")
def get_settings() -> dict:
    return load_settings().to_public_dict()


@router.put("")
def update_settings(payload: SettingsUpdate, request: Request) -> dict:
    _require_trusted_settings_access(request)
    data = payload.model_dump(exclude_unset=True)
    _validate_url_fields(data)
    raw_key = data.get("gemini_api_key")
    if isinstance(raw_key, str):
        cleaned = raw_key.strip()
        if cleaned and cleaned != MASKED_VALUE and any(ch.isspace() for ch in cleaned):
            raise HTTPException(
                status_code=400,
                detail="That doesn't look like a Gemini API key (keys cannot contain spaces and start with AIza…). Copy your key from Google AI Studio and try again.",
            )
        data["gemini_api_key"] = cleaned
    updated = save_settings(data)
    return updated.to_public_dict()


@router.post("/test-ha")
async def test_home_assistant(request: Request) -> dict:
    _require_trusted_settings_access(request)
    settings = load_settings()
    client = HomeAssistantClient(settings)
    return await client.test_connection()
