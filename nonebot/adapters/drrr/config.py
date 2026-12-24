"""Adapter configuration."""

from pydantic import BaseModel


class AdapterConfig(BaseModel):
    drrr_config_path: str = "config.txt"
