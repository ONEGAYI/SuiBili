"""Normalized timed transcript shared by all transports."""

import json
import math
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from suibili.contracts import SuiError

MAX_BYTES = 4 * 1024 * 1024


class Segment(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)
    start_ms: StrictInt = Field(ge=0)
    end_ms: StrictInt
    text: str = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def timestamps(cls, data):
        if not isinstance(data, dict):
            return data
        values = dict(data)
        for key in ("start", "end"):
            if key not in data:
                continue
            sec = data[key]
            if type(sec) not in (float, int) or not 0 <= sec < 10**10 or not math.isfinite(sec):
                raise ValueError("invalid seconds")
            ms = round(sec * 1000)
            name = key + "_ms"
            if values.setdefault(name, ms) != ms:
                raise ValueError("conflicting timestamps")
        return values

    @model_validator(mode="after")
    def check_interval(self) -> Self:
        if self.end_ms <= self.start_ms:
            raise ValueError("invalid segment interval")
        return self


class Recognition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    language: str = Field(default="und", pattern=r"^[a-zA-Z]{2,4}(-[a-zA-Z0-9]{1,8})*$")
    segments: tuple[Segment, ...]

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if any(
            b.start_ms < a.end_ms for a, b in zip(self.segments, self.segments[1:], strict=False)
        ):
            raise ValueError("segments must be chronological")
        return self


class Transcript(Recognition):
    source: Literal["asr"] = "asr"
    provider: str


def _unique(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def parse(raw: bytes, expect: dict[str, str]) -> Recognition:
    """Read only timed speech. Ignore unrelated provider metadata."""
    if len(raw) > MAX_BYTES:
        raise SuiError("asr_result_invalid")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(data, dict) or any(data.get(k) != v for k, v in expect.items()):
            raise ValueError
        lang = data.get("language", "und")
        result = Recognition(language="und" if lang == "auto" else lang, segments=data["segments"])
        if "duration_ms" in data:
            end = result.segments[-1].end_ms if result.segments else 0
            if type(data["duration_ms"]) is not int or data["duration_ms"] < end:
                raise ValueError
        if "text" in data:
            text = data["text"]
            content = "".join("".join(s.text.split()) for s in result.segments)
            if not isinstance(text, str) or "".join(text.split()) != content:
                raise ValueError
        return result
    except (KeyError, ValueError, RecursionError, OverflowError):
        raise SuiError("asr_result_invalid") from None
