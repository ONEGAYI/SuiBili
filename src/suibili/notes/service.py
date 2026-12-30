"""Save local bundles, never credentials, playback addresses or arbitrary user files."""

import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock, Timeout
from pydantic import ValidationError

from suibili import asr, diagnostics
from suibili.contracts import SuiError
from suibili.media import smart
from suibili.media.evidence import body_text
from suibili.media.pipeline import _window
from suibili.network import Api

from . import Cue, Document, Frame, Note, Point, index, markdown, store


def validate(
    start_ms: int,
    duration_ms: int | None,
    frames: bool,
    count: int | None,
    marks: list[int] | None,
    lead: str,
    points: list[str] | None,
    fallback: bool,
) -> list[Point]:
    if (
        type(start_ms) is not int
        or start_ms < 0
        or (duration_ms is not None and (type(duration_ms) is not int or duration_ms < 1))
        or ((frames or marks or fallback) and (duration_ms or 1) > smart.MAX_INTERVAL)
        or (count is not None and (not frames or type(count) is not int or not 1 <= count <= 12))
        or (
            marks is not None
            and (
                frames
                or not isinstance(marks, list)
                or not 1 <= len(marks) <= 12
                or any(type(t) is not int or t < start_ms for t in marks)
                or len(set(marks)) != len(marks)
            )
        )
        or not isinstance(lead, str)
        or len(lead) > 1024
        or (points is not None and (not isinstance(points, list) or len(points) > 50))
    ):
        raise SuiError("INVALID_REQUEST")
    result = []
    for raw in points or []:
        ms, _, text = raw.partition("=") if isinstance(raw, str) else ("", "", "")
        if (
            not ms.isascii()
            or not ms.isdecimal()
            or len(ms) > 13
            or not 1 <= len(text.strip()) <= 1024
        ):
            raise SuiError("INVALID_REQUEST")
        result.append(Point(at_ms=int(ms), text=text.strip()))
    return sorted(result, key=lambda p: p.at_ms)


@contextmanager
def _write(root: Path) -> Iterator[None]:
    try:
        path = root / ".notes.lock"
        store.check_file(path)
        with FileLock(path, timeout=0):
            yield
    except Timeout:
        raise SuiError("NOTE_CONFLICT") from None
    except OSError:
        raise SuiError("NOTE_WRITE_FAILED") from None


def _source(base: Note, analysis: smart.Analysis) -> Document:
    signals = analysis.data["signals"]
    cues = [
        Cue(
            start_ms=max(c["start_ms"], base.start_ms),
            end_ms=min(c["end_ms"], base.end_ms),
            text=c["text"],
        )
        for c in analysis.cues
    ]
    frames = []
    for row, page in zip(analysis.data["frames"], analysis.pages, strict=True):
        matches = row["matching_text"]
        frames.append(
            Frame(
                at_ms=row["at_ms"],
                body=body_text(page),
                same_frame=[m["phrase"] for m in matches if m["reason"] == "matched_at_frame"],
                same_scene=[m["phrase"] for m in matches if m["reason"] == "matched_in_scene"],
            )
        )
    if not (cues or frames or base.lead or base.points):
        raise SuiError("SUBTITLE_UNAVAILABLE")
    note = Note(
        **{
            **base.model_dump(),
            "source": signals["subtitle_source"],
            "language": analysis.language,
            "cues": cues,
            "frames": frames,
        }
    )
    return Document(note=note, markdown=markdown.render(note))


def _publish(
    root: Path,
    doc: Document,
    images: dict[int, Path],
    *,
    existing: bool,
    new_version: bool = False,
) -> dict:
    with _write(root):
        diagnostics.stage("note_save")
        if new_version:
            # Allocate under the same lock as save: other exports may have finished
            # while we fetched the subtitles and images.
            revision = max(store.revisions(root, doc.note.key), default=0) + 1
            note = doc.note.model_copy(update={"revision": revision})
            doc = Document(note=note, markdown=doc.markdown)
        created = not existing and store.save(root, doc, images)
        if not created and not existing:
            # A competing writer won the race. Its on-disk note is authoritative.
            doc = store.load(root, doc.note.key)
        n = doc.note
        result = dict(
            bvid=n.bvid,
            cid=n.cid,
            page=n.page,
            start_ms=n.start_ms,
            end_ms=n.end_ms,
            path=str(root / n.key / "note.md"),
            created=created,
            revision=n.revision,
            frames=len(n.frames),
            cues=len(n.cues),
            source=n.source,
            indexed=True,
        )
        if not created:
            result["message"] = (
                "已返回同一时间段的现有笔记，本次新输入未保存。"
                "要另存一版，请用 --new-version（MCP：new_version=true）。"
            )
        diagnostics.stage("note_index")
        try:
            if store.check_file(root / "index.sqlite3") is None:
                index.rebuild(root, store.documents(root))
            else:
                index.update(root, doc)
        except (SuiError, OSError) as exc:
            # The note was published; never discard it or suggest downloading it again.
            result.update(
                indexed=False,
                index_error=exc.code if isinstance(exc, SuiError) else "NOTE_INDEX_ERROR",
            )
        return result


async def export(
    root: Path,
    api: Api,
    url: str,
    *,
    start_ms: int,
    duration_ms: int | None,
    count: int,
    marks: list[int] | None,
    lead: str,
    points: list[Point],
    config: asr.AsrConfig | None,
    verify: Callable[[], Awaitable[None]],
    new_version: bool = False,
) -> dict:
    if type(new_version) is not bool:
        raise SuiError("INVALID_REQUEST")
    store.prepare(root)
    info = await api.detail(url)
    if (count or config is not None) and duration_ms is None:
        duration_ms = smart.MAX_INTERVAL
    end = _window(info, "note", start_ms, duration_ms)
    if any(t >= end for t in marks or []) or any(not start_ms <= p.at_ms < end for p in points):
        raise SuiError("INVALID_REQUEST")
    try:
        base = Note(
            bvid=info["bvid"],
            cid=info["cid"],
            page=info["page"],
            title=info["title"],
            uploader=info.get("uploader", ""),
            part_title=info.get("part_title", ""),
            start_ms=start_ms,
            end_ms=end,
            lead=lead,
            points=points,
        )
        if not new_version and (revision := min(store.revisions(root, base.key), default=0)):
            await verify()
            try:
                existing = store.load(root, base.model_copy(update={"revision": revision}).key)
            except SuiError as exc:
                if exc.code == "NOTE_INVALID":
                    raise SuiError("NOTE_CONFLICT") from None
                raise
            return _publish(root, existing, {}, existing=True)

        with tempfile.TemporaryDirectory(dir=root, prefix=".read-") as temp:
            analysis = await smart.analyze(
                api,
                info,
                Path(temp),
                start_ms=start_ms,
                end=end,
                count=count,
                config=config,
                timestamps_ms=sorted(marks) if marks else None,
            )
            doc = _source(base, analysis)
            images = {f.at_ms: p for f, p in zip(doc.note.frames, analysis.paths, strict=True)}
            await verify()
            result = _publish(root, doc, images, existing=False, new_version=new_version)
            if result["created"]:
                if "asr_provider" in analysis.data["signals"]:
                    result["asr_provider"] = analysis.data["signals"]["asr_provider"]
                result.update(
                    bytes_received=analysis.data["bytes_received"],
                    subtitle_status=analysis.data["signals"]["subtitle_status"],
                )
            return result
    except ValidationError:
        raise SuiError("NOTE_INVALID") from None
    except OSError:
        raise SuiError("NOTE_WRITE_FAILED") from None


def rebuild(root: Path) -> dict:
    store.prepare(root)
    with _write(root):
        return {"notes": index.rebuild(root, store.documents(root))}
