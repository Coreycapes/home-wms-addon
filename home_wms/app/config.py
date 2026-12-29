"""Configuration & persistent settings for Home WMS."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

AIProvider = Literal["gemini_free", "ollama_local", "disabled"]

MASKED_VALUE = "••••••••"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEPRECATED_GEMINI_MODELS = {
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
}


def get_data_dir() -> Path:
    env_dir = os.environ.get("HOME_WMS_DATA_DIR")
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    supervisor_data = Path("/data")
    if supervisor_data.exists() and os.access(supervisor_data, os.W_OK):
        return supervisor_data
    local_data = Path(__file__).resolve().parent.parent / "data"
    local_data.mkdir(parents=True, exist_ok=True)
    return local_data


def get_db_path() -> Path:
    env_db = os.environ.get("HOME_WMS_DB_PATH")
    if env_db:
        p = Path(env_db)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return get_data_dir() / "home_wms.db"


def get_settings_path() -> Path:
    env_settings = os.environ.get("HOME_WMS_SETTINGS_PATH")
    if env_settings:
        p = Path(env_settings)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return get_data_dir() / "settings.json"


def get_recipe_images_dir() -> Path:
    env_dir = os.environ.get("HOME_WMS_RECIPE_IMAGES_DIR")
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    p = get_data_dir() / "recipe_images"
    p.mkdir(parents=True, exist_ok=True)
    return p


def is_supervisor_mode() -> bool:
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


class AppSettings(BaseModel):
    ha_url: str = Field(default="http://homeassistant.local:8123")
    ha_token: str = Field(default="")
    ha_todo_entity: str = Field(default="todo.grocery_list")
    ai_provider: AIProvider = Field(default="gemini_free")
    gemini_api_key: str = Field(default="")
    gemini_model: str = Field(default=DEFAULT_GEMINI_MODEL)
    ollama_url: str = Field(default="http://127.0.0.1:11434")
    ollama_model: str = Field(default="qwen2.5:3b")
    printer_bridge_url: str = Field(default="")
    public_base_url: str = Field(default="")
    auto_sync_ha: bool = Field(default=True)

    def effective_ha_url(self) -> str:
        if is_supervisor_mode():
            return "http://supervisor/core"
        return self.ha_url.rstrip("/")

    def effective_ha_token(self) -> str:
        if is_supervisor_mode():
            return os.environ.get("SUPERVISOR_TOKEN", "")
        return self.ha_token.strip()

    def ha_configured(self) -> bool:
        return bool(self.effective_ha_url() and self.effective_ha_token())

    def to_public_dict(self) -> dict:
        data = self.model_dump()
        data["ha_token_set"] = bool(self.ha_token)
        data["gemini_api_key_set"] = bool(self.gemini_api_key)
        data["ha_token"] = MASKED_VALUE if self.ha_token else ""
        data["gemini_api_key"] = MASKED_VALUE if self.gemini_api_key else ""
        data["supervisor_mode"] = is_supervisor_mode()
        data["ha_configured"] = self.ha_configured()
        return data


def load_settings() -> AppSettings:
    merged: dict = {}

    # 1. Home Assistant Add-on options (lowest priority, overridden by UI settings)
    options_path = Path(os.environ.get("HOME_WMS_OPTIONS_PATH", "/data/options.json"))
    if options_path.exists():
        try:
            ha_opts = json.loads(options_path.read_text(encoding="utf-8"))
            if isinstance(ha_opts, dict):
                merged.update({k: v for k, v in ha_opts.items() if v is not None})
        except Exception:
            pass

    # 2. Persistent UI settings file (do not let empty secrets clobber HA Add-on options)
    settings_path = get_settings_path()
    if settings_path.exists():
        try:
            saved = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if v is None:
                        continue
                    if k in ("gemini_api_key", "ha_token") and v == "" and merged.get(k):
                        continue
                    merged[k] = v
        except Exception:
            pass

    # Keep default Ollama URL friendly inside Docker/HA add-on
    if is_supervisor_mode() and "ollama_url" not in merged:
        merged["ollama_url"] = "http://host.docker.internal:11434"

    # Auto-migrate deprecated Gemini model IDs to the current default
    if str(merged.get("gemini_model") or "").strip().lower() in DEPRECATED_GEMINI_MODELS:
        merged["gemini_model"] = DEFAULT_GEMINI_MODEL

    return AppSettings(**merged)


def save_settings(update: dict) -> AppSettings:
    current = load_settings()
    current_data = current.model_dump()

    for key, value in update.items():
        if key not in current_data:
            continue
        # Preserve stored secrets if client sends back empty or masked placeholder
        if key in ("ha_token", "gemini_api_key"):
            if value is None or value == "" or value == MASKED_VALUE:
                continue
        current_data[key] = value

    # Allow explicit clearing of secrets via separate flags
    if update.get("clear_ha_token"):
        current_data["ha_token"] = ""
    if update.get("clear_gemini_api_key"):
        current_data["gemini_api_key"] = ""

    new_settings = AppSettings(**current_data)
    settings_path = get_settings_path()
    settings_path.write_text(
        json.dumps(new_settings.model_dump(), indent=2),
        encoding="utf-8",
    )
    if os.name != "nt":
        try:
            os.chmod(settings_path, 0o600)
        except Exception:
            pass
    return new_settings
