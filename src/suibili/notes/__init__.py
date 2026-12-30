"""Versioned, portable notes. URLs and file names derive only from validated identities."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class Cue(_Data):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=16384)


class Point(_Data):
    at_ms: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=1024)


class Frame(_Data):
    at_ms: int = Field(ge=0)
    body: list[str] = Field(default_factory=list, max_length=256)
    # Only the literal, correlated phrases, not bottom-of-screen narration.
    same_frame: list[str] = Field(default_factory=list, max_length=8)
    same_scene: list[str] = Field(default_factory=list, max_length=8)

    @property
    def image(self) -> str:
        return f"images/{self.at_ms}.jpg"


class Note(_Data):
    # The file format and the user's successive exports are independent.
    version: Literal[1] = 1
    revision: int = Field(default=1, ge=1, le=999_999_999)
    bvid: str = Field(pattern=r"^BV[0-9A-Za-z]{10}$")
    cid: int = Field(gt=0, lt=2**63)
    page: int = Field(gt=0, le=1000000)
    title: str = Field(min_length=1, max_length=1024)
    uploader: str = Field(default="", max_length=512)
    part_title: str = Field(default="", max_length=1024)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0, le=10**12)
    source: Literal["manual", "platform_ai", "asr"] | None = None
    language: str | None = Field(default=None, max_length=32)
    cues: list[Cue] = Field(default_factory=list, max_length=20000)
    frames: list[Frame] = Field(default_factory=list, max_length=12)
    lead: str = Field(default="", max_length=1024)
    points: list[Point] = Field(default_factory=list, max_length=50)

    @property
    def key(self) -> str:
        base = f"{self.bvid}-p{self.page}-{self.cid}-{self.start_ms}-{self.end_ms}"
        return base if self.revision == 1 else f"{base}-v{self.revision}"

    def jump(self, at_ms: int) -> str:
        return f"https://www.bilibili.com/video/{self.bvid}/?p={self.page}&t={at_ms // 1000}"

    @model_validator(mode="after")
    def timeline(self) -> Self:
        if self.start_ms >= self.end_ms:
            raise ValueError("empty window")
        if any(not self.start_ms <= c.start_ms < c.end_ms <= self.end_ms for c in self.cues):
            raise ValueError("cue outside window")
        if any(
            not self.start_ms <= row.at_ms < self.end_ms for row in (*self.points, *self.frames)
        ):
            raise ValueError("point outside window")
        if len({f.at_ms for f in self.frames}) != len(self.frames):
            raise ValueError("duplicate frame")
        return self


class Document(_Data):
    note: Note
    markdown: str
