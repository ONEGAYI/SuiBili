"""Local preferences shared by the CLI and the authenticated settings page."""

import os
import tomllib
from hashlib import blake2s
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import __version__, asr
from .contracts import SuiError


def owner_environment(home: Path) -> dict[str, str]:
    """The host's client identity and grants are not owner-console settings."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("SUIBILI_MCP_")}
    env["SUIBILI_HOME"] = str(home)
    return env


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class ReviewConfig(_Fields):
    mode: Literal["auto", "desktop", "web"] = "auto"
    port: int = Field(default=18765, ge=1024, le=65535)


class _Media(_Fields):
    count: int = Field(default=6, ge=1, le=12)


class _Speech(_Fields):
    enabled: bool
    default: str
    trigger: Literal["always", "when_no_subtitles"] | None = None


class _Update(ReviewConfig):
    revision: str
    asr: _Speech
    media: _Media


def _source(home: Path) -> bytes:
    try:
        return (home / "config.toml").read_bytes()
    except FileNotFoundError:
        return b""
    except OSError:
        raise SuiError("STORE_ERROR") from None


def _parse(raw: bytes) -> dict:
    try:
        return tomllib.loads(raw.decode("utf8"))
    except (ValueError, UnicodeError):
        raise SuiError("asr_config_syntax") from None


def _revision(raw: bytes) -> str:
    # Compare-and-swap covers even external edits to fields the page cannot see.
    return blake2s(raw, digest_size=16).hexdigest()


def review_config(home: Path) -> ReviewConfig:
    try:
        return ReviewConfig.model_validate(_parse(_source(home)).get("review", {}))
    except ValidationError:
        raise SuiError("INVALID_REQUEST") from None


def smart_count(home: Path) -> int:
    try:
        return _Media.model_validate(_parse(_source(home)).get("media", {})).count
    except ValidationError:
        raise SuiError("INVALID_REQUEST") from None


def _view(raw: bytes) -> dict:
    doc = _parse(raw)
    try:
        review = ReviewConfig.model_validate(doc.get("review", {}))
        media = _Media.model_validate(doc.get("media", {}))
    except ValidationError:
        raise SuiError("INVALID_REQUEST") from None
    try:
        speech = asr.AsrConfig.model_validate(doc.get("asr", {}))
    except ValidationError:
        raise SuiError("asr_config_invalid") from None
    return {
        **review.model_dump(),
        "version": __version__,
        "media": media.model_dump(),
        "asr": {
            "enabled": speech.enabled,
            "trigger": speech.trigger,
            "default": speech.default or "",
            "providers": list(speech.providers),
        },
        "revision": _revision(raw),
    }


def read_settings(home: Path) -> dict:
    return _view(_source(home))


def _save(home: Path, original: bytes, change: _Update) -> dict:
    import tomlkit
    from tomlkit.exceptions import TOMLKitError

    if _revision(original) != change.revision:
        raise SuiError("SESSION_BUSY")
    try:
        _view(original)
        doc = tomlkit.parse(original.decode("utf8"))
        doc.setdefault("review", {}).update(mode=change.mode, port=change.port)
        doc.setdefault("media", {})["count"] = change.media.count
        speech = doc.setdefault("asr", {})
        speech["enabled"] = change.asr.enabled
        if change.asr.default:
            speech["default"] = change.asr.default
        else:
            speech.pop("default", None)
        if change.asr.trigger is not None:
            speech["trigger"] = change.asr.trigger
        updated = tomlkit.dumps(doc).encode("utf8")
        view = _view(updated)
    except (TOMLKitError, ValueError, TypeError):
        raise SuiError("INVALID_REQUEST") from None
    pending = None
    try:
        with NamedTemporaryFile(dir=home, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        if original != _source(home):
            raise SuiError("SESSION_BUSY")
        pending.replace(home / "config.toml")
    finally:
        if pending:
            pending.unlink(missing_ok=True)
    return view


def update_settings(home: Path, data: dict) -> dict:
    try:
        patch = _Update.model_validate(data)
        with FileLock(str(home / "config.lock"), timeout=1, mode=0o600):
            return _save(home, _source(home), patch)
    except ValidationError:
        raise SuiError("INVALID_REQUEST") from None
    except Timeout:
        raise SuiError("SESSION_BUSY") from None
    except OSError:
        raise SuiError("STORE_ERROR") from None
