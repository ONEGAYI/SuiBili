"""Trusted, local ASR configuration. Parsing never probes a model or connects."""

import tomllib
from ipaddress import ip_address
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from suibili.contracts import SuiError

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Route = Literal["disabled", "local_only", "cloud_only", "prefer_local", "prefer_cloud"]


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    adapter: Name | None = None
    model: str | None = None
    timeout_sec: StrictInt = Field(default=600, gt=0)


class LocalCli(_Settings):
    type: Literal["local_cli"]
    executable: str
    device: str | None = None
    model_ready: StrictBool = False

    @field_validator("executable")
    @classmethod
    def check_executable(cls, value: str) -> str:
        absolute = PureWindowsPath(value).is_absolute() or PurePosixPath(value).is_absolute()
        if not absolute or value.replace("\\", "/").startswith("//") or "\0" in value:
            raise ValueError("expected local absolute path")
        return value

    @property
    def local(self) -> bool:
        return True


def _is_loopback(endpoint: str) -> bool:
    # Only literal loopback addresses are local. Never infer trust from DNS or a LAN range.
    parts = urlsplit(endpoint)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.port == 0
        or any(c in endpoint for c in ("?", "#", "\\"))
        or any(c.isspace() or not c.isprintable() for c in endpoint)
        or "%" in parts.netloc
    ):
        raise ValueError("invalid endpoint")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    port = f":{parts.port}" if parts.port is not None else ""
    if parts.netloc.lower() != host + port:
        raise ValueError("non-canonical endpoint authority")
    try:
        return ip_address(parts.hostname).is_loopback
    except ValueError:
        return False


class HttpService(_Settings):
    type: Literal["http"]
    protocol: Name
    endpoint: str
    credential_ref: Name | None = None

    @model_validator(mode="after")
    def secure_transport(self) -> Self:
        if not self.local and urlsplit(self.endpoint).scheme != "https":
            raise ValueError("non-loopback services require HTTPS")
        return self

    @property
    def local(self) -> bool:
        return _is_loopback(self.endpoint)


ProviderConfig = Annotated[LocalCli | HttpService, Field(discriminator="type")]


class AsrConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    enabled: StrictBool = False
    trigger: Literal["when_no_subtitles", "always"] = "when_no_subtitles"
    route: Route = "local_only"
    preferred: Name | None = None
    fallback: tuple[Name, ...] = ()
    allow_cross_domain: StrictBool = False
    providers: dict[Name, ProviderConfig] = Field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.enabled and self.route != "disabled"

    @model_validator(mode="after")
    def validate_route(self) -> Self:
        if self.preferred is None:
            if self.active or self.fallback:
                raise ValueError("missing preferred provider")
            return self
        names = (self.preferred, *self.fallback)
        if len(set(names)) != len(names) or not self.providers.keys() >= set(names):
            raise ValueError("unknown or duplicate provider")
        if self.route == "disabled":
            return self
        local = self.route in ("local_only", "prefer_local")
        if self.providers[self.preferred].local != local:
            raise ValueError("preferred provider does not match route")
        if self.route.endswith("_only") or not self.allow_cross_domain:
            if any(self.providers[name].local != local for name in self.fallback):
                raise ValueError("route forbids cross-domain fallback")
        return self


def load_config(path: Path | None = None) -> AsrConfig:
    """An omitted file is safe by default; never silently ignore an explicit file."""
    if path is None:
        return AsrConfig()
    try:
        with path.open("rb") as stream:
            document = tomllib.load(stream)
        if "asr" not in document:
            raise SuiError("asr_config_missing_section")
        return AsrConfig.model_validate(document["asr"])
    except FileNotFoundError:
        raise SuiError("asr_config_missing") from None
    except OSError:
        raise SuiError("asr_config_unreadable") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise SuiError("asr_config_syntax") from None
    except ValidationError:
        raise SuiError("asr_config_invalid") from None


def describe(config: AsrConfig) -> dict:
    """Safe for CLI and MCP diagnostics; never include aliases, paths or credentials."""
    return {
        "enabled": config.active,
        "route": config.route,
        "trigger": config.trigger,
        "allow_cross_domain": config.allow_cross_domain,
        "provider_count": len(config.providers),
    }
