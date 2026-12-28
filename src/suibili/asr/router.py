"""Engine-independent transcription contract and explicit retry policy."""

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, model_validator

from suibili.asr.config import AsrConfig, ProviderConfig
from suibili.contracts import SuiError


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    start_ms: StrictInt = Field(ge=0)
    end_ms: StrictInt
    text: str = Field(min_length=1)

    @model_validator(mode="after")
    def check_interval(self) -> Self:
        if self.end_ms <= self.start_ms:
            raise ValueError("invalid segment interval")
        return self


class Recognition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    language: str = Field(min_length=1)
    segments: tuple[Segment, ...]

    @model_validator(mode="after")
    def check_order(self) -> Self:
        starts = [s.start_ms for s in self.segments]
        if starts != sorted(starts):
            raise ValueError("segments must be chronological")
        return self


class Transcript(Recognition):
    source: Literal["asr"] = "asr"
    provider: str


class Backend(Protocol):
    async def transcribe(self, audio: Path, *, config: ProviderConfig) -> Recognition: ...


class BackendUnavailable(Exception):
    """Recoverable failure for which a configured retry is safe."""


async def transcribe(
    config: AsrConfig,
    audio: Path,
    backends: Mapping[str, Backend],
    *,
    has_subtitles: bool | None,
) -> Transcript | None:
    """Only try registered adapters in the user's explicit order; never discover backends."""
    if not config.active or (config.trigger == "when_no_subtitles" and has_subtitles is not False):
        return None

    # Take a validated snapshot; frozen settings still contain a provider dictionary.
    try:
        policy = AsrConfig.model_validate(config.model_dump())
    except ValidationError:
        raise SuiError("asr_config_invalid") from None

    assert policy.preferred is not None  # required by active routes
    for name in (policy.preferred, *policy.fallback):
        provider = policy.providers[name]
        backend = backends.get(name)
        if backend is None:
            raise SuiError("asr_backend_missing")
        try:
            async with asyncio.timeout(provider.timeout_sec):
                result = await backend.transcribe(audio, config=provider)
            return Transcript(provider=name, language=result.language, segments=result.segments)
        except (BackendUnavailable, TimeoutError):
            continue
        except SuiError as error:
            raise SuiError(error.code) from None
        except ValidationError:
            raise SuiError("asr_result_invalid") from None
        except Exception:
            raise SuiError("asr_backend_error") from None
    raise SuiError("asr_unavailable")
