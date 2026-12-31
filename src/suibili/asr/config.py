"""Trusted provider registry. Reading a configuration never starts a provider."""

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


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    timeout_sec: StrictInt = Field(default=600, gt=0)
    # Optional exact assertions on the response, never copied into the transcript.
    expect: dict[Name, str] = Field(default_factory=dict)


class LocalCli(_Settings):
    type: Literal["cli"]
    executable: str
    args: tuple[str, ...] = ("{audio}",)

    @field_validator("executable")
    @classmethod
    def check_executable(cls, value: str) -> str:
        windows = PureWindowsPath(value)
        absolute = windows.is_absolute() or PurePosixPath(value).is_absolute()
        if (
            not absolute
            or value.replace("\\", "/").startswith("//")
            or "\0" in value
            or windows.suffix.lower() in {".bat", ".cmd"}
        ):
            raise ValueError("expected a local executable")
        return value

    @field_validator("args")
    @classmethod
    def check_arguments(cls, args: tuple[str, ...]) -> tuple[str, ...]:
        if args.count("{audio}") != 1 or any(
            "\0" in a or ("{audio}" in a and a != "{audio}") for a in args
        ):
            raise ValueError("expected one standalone audio argument")
        return args


class HttpService(_Settings):
    type: Literal["http"]
    endpoint: str
    fields: dict[Name, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_endpoint(self) -> Self:
        # A local service is explicitly registered by address, never discovered via DNS.
        url = urlsplit(self.endpoint)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.port == 0
            or any(c in self.endpoint for c in ("?", "#", "\\"))
            or any(c.isspace() or not c.isprintable() for c in self.endpoint)
            or "%" in url.netloc
            or "file" in self.fields
        ):
            raise ValueError("invalid transcription endpoint")
        host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        port = f":{url.port}" if url.port is not None else ""
        if url.netloc.lower() != host + port or not ip_address(url.hostname).is_loopback:
            raise ValueError("expected a loopback IP")
        return self


ProviderConfig = Annotated[LocalCli | HttpService, Field(discriminator="type")]


class AsrConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    enabled: StrictBool = False
    trigger: Literal["when_no_subtitles", "always"] = "when_no_subtitles"
    default: Name | None = None
    providers: dict[Name, ProviderConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_default(self) -> Self:
        if self.default is not None and self.default not in self.providers:
            raise ValueError("unknown default")
        if self.enabled and self.default is None:
            raise ValueError("missing default")
        return self

    def select(self, name: str | None) -> Self:
        """Apply an explicit alias to this request without mutating the registry."""
        if name is None:
            return self
        if not isinstance(name, str) or name not in self.providers:
            raise SuiError("asr_provider_unknown")
        return self.model_copy(update={"default": name})


def load_config(path: Path | None = None) -> AsrConfig:
    """An omitted file is safe by default; never silently ignore an explicit file."""
    if path is None:
        return AsrConfig()
    try:
        with path.open("rb") as stream:
            document = tomllib.load(stream)
        if "asr" not in document:
            if document.keys() & {"review", "media", "credentials"}:
                return AsrConfig()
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


def describe(config: AsrConfig, *, show_names: bool = False) -> dict:
    info = {
        "enabled": config.enabled,
        "trigger": config.trigger,
        "provider_count": len(config.providers),
    }
    if show_names:
        info.update(default=config.default, providers=list(config.providers))
    return info
