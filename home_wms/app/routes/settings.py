"""Settings & Home Assistant connection test routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.config import is_supervisor_mode, load_settings, save_settings
from app.services.ha_client import HomeAssistantClient

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _require_ingress_if_supervisor(request: Request) -> None:
    """Block unauthenticated Settings edits over direct LAN port when running inside HA."""
    if is_supervisor_mode() and not request.headers.get("x-ingress-path"):
        raise HTTPException(
            status_code=403,
            detail="Settings can only be modified through Home Assistant Ingress.",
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
    _require_ingress_if_supervisor(request)
    updated = save_settings(payload.model_dump(exclude_unset=True))
    return updated.to_public_dict()


@router.post("/test-ha")
async def test_home_assistant(request: Request) -> dict:
    _require_ingress_if_supervisor(request)
    settings = load_settings()
    client = HomeAssistantClient(settings)
    return await client.test_connection()
