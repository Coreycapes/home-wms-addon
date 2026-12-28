"""Async Home Assistant REST API client (supports Supervisor & External LAN modes)."""

from __future__ import annotations

from typing import Any

import httpx

from app.config import AppSettings, is_supervisor_mode


class HomeAssistantClient:
    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self.base_url = settings.effective_ha_url()
        self.token = settings.effective_ha_token()
        self.mode = "supervisor" if is_supervisor_mode() else "external_lan"

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    async def test_connection(self) -> dict[str, Any]:
        if not self.configured:
            return {
                "connected": False,
                "mode": self.mode,
                "message": "Home Assistant URL or Long-Lived Access Token is not set yet.",
                "todo_entities": [],
            }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(f"{self.base_url}/api/", headers=self._headers())
                res.raise_for_status()
                payload = res.json()
            todos = await self.list_todo_entities()
            return {
                "connected": True,
                "mode": self.mode,
                "message": payload.get("message", "API running."),
                "todo_entities": todos,
            }
        except httpx.HTTPStatusError as exc:
            return {
                "connected": False,
                "mode": self.mode,
                "message": f"Home Assistant returned HTTP {exc.response.status_code}. Check your token.",
                "todo_entities": [],
            }
        except Exception as exc:
            return {
                "connected": False,
                "mode": self.mode,
                "message": f"Could not reach Home Assistant at {self.base_url}: {exc}",
                "todo_entities": [],
            }

    async def list_todo_entities(self) -> list[dict[str, Any]]:
        if not self.configured:
            return []
        async with httpx.AsyncClient(timeout=8.0) as client:
            res = await client.get(f"{self.base_url}/api/states", headers=self._headers())
            res.raise_for_status()
            states = res.json()
        todos: list[dict[str, Any]] = []
        for s in states:
            eid = str(s.get("entity_id", ""))
            if eid.startswith("todo."):
                attrs = s.get("attributes", {}) or {}
                todos.append(
                    {
                        "entity_id": eid,
                        "friendly_name": attrs.get("friendly_name", eid),
                        "state": s.get("state", "0"),
                    }
                )
        todos.sort(key=lambda t: t["friendly_name"].lower())
        return todos

    async def get_todo_items(self, entity_id: str) -> list[dict[str, Any]]:
        if not self.configured:
            return []
        async with httpx.AsyncClient(timeout=8.0) as client:
            res = await client.post(
                f"{self.base_url}/api/services/todo/get_items?return_response",
                headers=self._headers(),
                json={"entity_id": entity_id, "status": "needs_action"},
            )
            res.raise_for_status()
            data = res.json()
        # Response format: {"service_response": {"todo.xxx": {"items": [...]}}}
        service_resp = data.get("service_response", data) if isinstance(data, dict) else {}
        entity_block = service_resp.get(entity_id, {}) if isinstance(service_resp, dict) else {}
        items = entity_block.get("items", []) if isinstance(entity_block, dict) else []
        return items

    async def add_todo_item(self, entity_id: str, summary: str) -> dict[str, Any]:
        if not self.configured:
            raise RuntimeError("Home Assistant connection is not configured.")
        clean = summary.strip()
        if not clean:
            return {"added": False, "duplicate": False, "summary": clean}

        # Deduplicate against existing unchecked items in HA / Google Keep
        existing_items: list[dict[str, Any]] = []
        try:
            existing_items = await self.get_todo_items(entity_id)
        except Exception:
            existing_items = []

        lower_clean = clean.lower()
        base_name = lower_clean.split(" (x")[0].strip()
        for entry in existing_items:
            existing_summary = str(entry.get("summary", "")).strip().lower()
            if existing_summary == lower_clean or (
                base_name and existing_summary.split(" (x")[0].strip() == base_name
            ):
                return {"added": False, "duplicate": True, "summary": clean}

        async with httpx.AsyncClient(timeout=8.0) as client:
            res = await client.post(
                f"{self.base_url}/api/services/todo/add_item",
                headers=self._headers(),
                json={"entity_id": entity_id, "item": clean},
            )
            res.raise_for_status()
        return {"added": True, "duplicate": False, "summary": clean}

    async def publish_sensors(
        self,
        low_stock_count: int,
        expiring_soon_count: int,
        low_stock_names: list[str],
        expiring_names: list[str],
    ) -> None:
        if not self.configured:
            return
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(
                    f"{self.base_url}/api/states/sensor.wms_low_stock",
                    headers=self._headers(),
                    json={
                        "state": str(low_stock_count),
                        "attributes": {
                            "friendly_name": "Home WMS Low Stock",
                            "unit_of_measurement": "items",
                            "icon": "mdi:cart-arrow-down",
                            "items": low_stock_names[:25],
                        },
                    },
                )
                await client.post(
                    f"{self.base_url}/api/states/sensor.wms_expiring_soon",
                    headers=self._headers(),
                    json={
                        "state": str(expiring_soon_count),
                        "attributes": {
                            "friendly_name": "Home WMS Expiring Soon",
                            "unit_of_measurement": "items",
                            "icon": "mdi:clock-alert-outline",
                            "items": expiring_names[:25],
                        },
                    },
                )
        except Exception:
            # Sensor publishing is best-effort and must not break inventory actions
            return
