"""NoneBot settings and explicit import of v0.1 connection settings."""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)


class BotConfig(BaseModel):
    """A single Drrr account joining a single room."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)
    name: str = Field(min_length=1)
    room_id: str = Field(
        pattern=r"^[A-Za-z0-9_-]+$", validation_alias=AliasChoices("room_id", "roomID")
    )
    tripcode: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("tripcode", "tc"), repr=False
    )
    throttle: float = Field(default=1.5, ge=0, allow_inf_nan=False)
    request_interval: float = Field(
        default=0.5,
        ge=0,
        allow_inf_nan=False,
        validation_alias=AliasChoices("request_interval", "qps"),
    )
    cookie_dir: Path = Path("cookies")
    keepalive_interval: int = Field(default=0, ge=0)
    keepalive_message: str = Field(default="keep", min_length=1, max_length=136)
    raw_events: bool = True
    rejoin_on_unexplained_leave: bool = True

    @field_validator("room_id", mode="before")
    @classmethod
    def room_from_url(cls, value: object) -> object:
        if isinstance(value, str) and value.startswith("https://"):
            url = urlsplit(value)
            ids = parse_qs(url.query).get("id", [])
            if (
                url.netloc.lower() == "drrr.com"
                and url.path.rstrip("/") == "/room"
                and len(ids) == 1
            ):
                return ids[0]
        return value

    @field_validator("name", "room_id")
    @classmethod
    def validate_identity(cls, value: str) -> str:
        if not value.strip() or value in {"YOUR_DRRR_NAME", "YOUR_ROOM_ID"}:
            raise ValueError("Set a Drrr account name and room ID before launching")
        if value != value.strip() or any(c in value for c in ":/\\\x00"):
            raise ValueError("Invalid Drrr account name or room ID")
        return value

    @classmethod
    def from_file(cls, path: Path) -> BotConfig:
        values = {}
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in {
                "name",
                "tc",
                "roomID",
                "throttle",
                "qps",
                "keepalive_interval",
            }:
                values[key.strip()] = value.strip()
        return cls.model_validate(values)


class AdapterConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    drrr_bots: list[BotConfig] = Field(default_factory=list)
    drrr_config_path: Path | None = None

    @classmethod
    def from_nonebot(cls) -> AdapterConfig:
        from nonebot import get_plugin_config

        settings = get_plugin_config(cls)
        # NoneBot only imports arbitrary plugin keys from the OS when the
        # corresponding key is also in an env file. Support env-only deployments.
        if not settings.model_fields_set:
            values = {}
            if "DRRR_BOTS" in os.environ:
                try:
                    values["drrr_bots"] = json.loads(os.environ["DRRR_BOTS"])
                except ValueError:
                    raise ValueError("DRRR_BOTS must contain a JSON array") from None
            if "DRRR_CONFIG_PATH" in os.environ:
                values["drrr_config_path"] = os.environ["DRRR_CONFIG_PATH"]
            return cls.model_validate(values)
        return settings

    @model_validator(mode="after")
    def validate_accounts(self) -> AdapterConfig:
        if self.drrr_config_path and self.drrr_bots:
            raise ValueError("Choose DRRR_BOTS or DRRR_CONFIG_PATH")
        if len({b.name.casefold() for b in self.drrr_bots}) != len(self.drrr_bots):
            raise ValueError("Each Drrr connection requires a unique account name")
        return self

    def accounts(self) -> list[BotConfig]:
        if self.drrr_config_path:
            return [BotConfig.from_file(self.drrr_config_path)]
        return self.drrr_bots
