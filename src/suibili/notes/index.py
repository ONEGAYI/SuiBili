"""A replaceable local FTS5 index. The note directory remains the source of truth."""

import json
import re
import sqlite3
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from suibili.contracts import SuiError

from . import Document, Note
from .markdown import _jump, render
from .store import check_file

_MAX_QUERY = 128
_MAX_GAP_MS = 1_000
_APP_ID = int.from_bytes(b"SUIB", "big")
_SCHEMA = f"""
    PRAGMA application_id = {_APP_ID};
    PRAGMA user_version = 1;
    CREATE TABLE notes (
        key TEXT PRIMARY KEY, bvid TEXT, cid INTEGER, page INTEGER,
        title TEXT, start_ms INTEGER, end_ms INTEGER
    );
    CREATE VIRTUAL TABLE passages USING fts5(
        terms, key UNINDEXED, source UNINDEXED, at_ms UNINDEXED, cells UNINDEXED,
        tokenize='ascii'
    );
"""
_SEARCH = """
    WITH matches AS (
        SELECT rowid AS id, key, source, at_ms,
               row_number() OVER (PARTITION BY key, source ORDER BY at_ms, rowid) AS nth
        FROM passages WHERE terms MATCH ?
    )
    SELECT n.*, m.source, p.cells
    FROM matches m JOIN notes n ON n.key=m.key JOIN passages p ON p.rowid=m.id
    ORDER BY m.source IN ('title', 'note'), m.nth,
             CASE m.source WHEN 'subtitle' THEN 1 WHEN 'ocr' THEN 2 WHEN 'point' THEN 3
                           WHEN 'title' THEN 4 ELSE 5 END,
             n.key, m.at_ms, m.id
    LIMIT ?
"""


def _fold(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def _tokens(folded: str) -> str:
    # One ASCII token per Unicode scalar. FTS5 handles exact positions without
    # a Chinese word dictionary. Neither punctuation nor query syntax survives as SQL.
    return " ".join(format(ord(char), "x") for char in folded)


def _passages(doc: Document) -> Iterator[tuple[str, list[tuple[int, str]]]]:
    note = doc.note
    for title in dict.fromkeys((note.title, note.part_title)):
        if title:
            yield "title", [(note.start_ms, title)]
    if note.lead:
        yield "note", [(note.start_ms, note.lead)]
    for point in note.points:
        yield "point", [(point.at_ms, point.text)]
    for frame in note.frames:
        if frame.body:
            yield "ocr", [(frame.at_ms, " ".join(frame.body))]

    # Preserve each cue's time, but permit a phrase split into several adjacent cues.
    run = []
    end = 0
    for cue in sorted(note.cues, key=lambda c: c.start_ms):
        if run and cue.start_ms - end > _MAX_GAP_MS:
            yield "subtitle", run
            run = []
        run.append((cue.start_ms, cue.text))
        end = max(end, cue.end_ms)
    if run:
        yield "subtitle", run

    for at, text in _edits(doc):
        yield "note", [(at, text)]


def _edits(doc: Document) -> Iterator[tuple[int, str]]:
    note = doc.note
    rendered = render(note)
    if rendered == doc.markdown:
        return
    # Only exact generated prefixes are trusted. Never parse a jump target or
    # infer milliseconds from the user's URL (which is rounded to seconds).
    times = {c.start_ms for c in note.cues} | {p.at_ms for p in (*note.points, *note.frames)}
    anchors = {_jump(note, at): at for at in times}
    generated = {line.strip() for line in rendered.splitlines()}
    originals: dict[str, list[str]] = {}
    for line in generated:
        prefix, _, body = line.removeprefix("### ").partition(" ")
        if prefix in anchors and body:
            originals.setdefault(prefix, []).append(body)
    for line in doc.markdown.splitlines():
        line = line.strip()
        if not line or line in generated:
            continue
        prefix, _, body = line.removeprefix("### ").partition(" ")
        if prefix in anchors:
            # An appended annotation should not create another subtitle hit.
            base = max(
                (s for s in originals.get(prefix, ()) if body.startswith(s)), key=len, default=""
            )
            line = body.removeprefix(base)
        text = re.sub(r"\]\([^)]*\)", "]", line).strip()
        if text:
            yield anchors.get(prefix, note.start_ms), text


def _insert(db: sqlite3.Connection, doc: Document) -> None:
    n = doc.note
    db.execute(
        "INSERT INTO notes VALUES (?,?,?,?,?,?,?)",
        (n.key, n.bvid, n.cid, n.page, n.title, n.start_ms, n.end_ms),
    )
    for source, cells in _passages(doc):
        terms = _tokens("".join(_fold(text) for _, text in cells))
        if terms:
            db.execute(
                "INSERT INTO passages VALUES (?,?,?,?,?)",
                (terms, n.key, source, cells[0][0], json.dumps(cells, ensure_ascii=False)),
            )


def _check(path: Path, *, replacing: bool = False) -> bool:
    try:
        present = check_file(path) is not None
    except FileNotFoundError:  # New account partition: read-only lookups cannot create it.
        return False
    for suffix in ("-wal", "-shm", "-journal"):
        info = check_file(path.with_name(path.name + suffix))
        if replacing and suffix != "-shm" and info and info.st_size:
            # Never pair a freshly published file with another DB's crash recovery data.
            raise SuiError("NOTE_INDEX_ERROR")
    if present:
        # Check ownership without opening a foreign DB in SQLite (which can
        # replay a journal). The application ID is big-endian at offset 68.
        with path.open("rb") as stream:
            header = stream.read(72)
        if (
            len(header) == 72
            and header.startswith(b"SQLite format 3\0")
            and int.from_bytes(header[68:72], "big") != _APP_ID
        ):
            raise SuiError("NOTE_INDEX_ERROR")
    return present


@contextmanager
def _database(path: Path, mode: str, *, create: bool = False) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if create:
            db.executescript(_SCHEMA)
        elif (
            db.execute("PRAGMA application_id").fetchone()[0] != _APP_ID
            or db.execute("PRAGMA user_version").fetchone()[0] != 1
        ):
            raise SuiError("NOTE_INDEX_ERROR")
        with db:
            yield db


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except SuiError:
        raise
    except Exception:
        # Includes failures while pulling from a lazy document iterator. Do not leak
        # SQL statements, local paths or document text over either public interface.
        raise SuiError("NOTE_INDEX_ERROR") from None


def update(root: Path, doc: Document) -> None:
    path = root / "index.sqlite3"
    with _errors():
        if not _check(path):
            rebuild(root, [doc])
            return
        with _database(path, "rw") as db:
            db.execute("DELETE FROM passages WHERE key=?", (doc.note.key,))
            db.execute("DELETE FROM notes WHERE key=?", (doc.note.key,))
            _insert(db, doc)


def rebuild(root: Path, docs: Iterable[Document]) -> int:
    """Build beside the live index. Close all handles before the Windows rename."""
    path = root / "index.sqlite3"
    with _errors():
        _check(path, replacing=True)
        with NamedTemporaryFile(dir=root, suffix=".sqlite3", delete=False) as temp:
            staging = Path(temp.name)
        try:
            _check(staging)
            count = 0
            with _database(staging, "rw", create=True) as db:
                for doc in docs:
                    _insert(db, doc)
                    count += 1
            _check(path, replacing=True)
            staging.replace(path)
            return count
        finally:
            staging.unlink(missing_ok=True)


def _hits(note: Note, source: str, cells: list, needle: str) -> Iterator[dict]:
    parts = [_fold(text) for _, text in cells]
    full = "".join(parts)
    original = "".join(text for _, text in cells)
    pos = full.find(needle)
    end = raw_end = 0
    for (at, text), part in zip(cells, parts, strict=True):
        if pos < 0:
            break
        start, raw_start = end, raw_end
        end += len(part)
        raw_end += len(text)
        if pos >= end:
            continue
        if not note.start_ms <= at < note.end_ms:
            raise SuiError("NOTE_INDEX_ERROR")
        # Keep the author's original spelling. Spaces and compatibility forms
        # can shift the true character offset inside a long line.
        offset = pos - start
        if offset and len(part) != len(text):
            offset = bisect_right(range(len(text)), offset, key=lambda i: len(_fold(text[: i + 1])))
        left = max(0, raw_start + offset - 22)
        excerpt = original[left : left + 180]
        if needle not in _fold(excerpt):
            excerpt = full[max(0, pos - 22) : pos + len(needle) + 28][:180]
        yield {
            "bvid": note.bvid,
            "cid": note.cid,
            "page": note.page,
            "key": note.key,
            "title": note.title,
            "at_ms": at,
            "source": source,
            "url": note.jump(at),
            "snippet": excerpt,
        }
        pos = full.find(needle, end)


def search(root: Path, query: str, *, limit: int = 10) -> list[dict]:
    if (
        type(limit) is not int
        or not 1 <= limit <= 50
        or not isinstance(query, str)
        or not 1 <= len(query) <= _MAX_QUERY
        or "\0" in query
        or not (needle := _fold(query))
    ):
        raise SuiError("INVALID_REQUEST")
    with _errors():
        path = root / "index.sqlite3"
        if not _check(path):
            raise SuiError("NOTE_INDEX_MISSING")
        with _database(path, "ro") as db:
            results = []
            extra = []
            general = []
            for key, bvid, cid, page, title, start, end, source, data in db.execute(
                _SEARCH, (f'"{_tokens(needle)}"', limit)
            ):
                note = Note(bvid=bvid, cid=cid, page=page, title=title, start_ms=start, end_ms=end)
                if note.key != key:
                    raise SuiError("NOTE_INDEX_ERROR")
                hits = _hits(note, source, json.loads(data), needle)
                if source in ("note", "title"):
                    general.append(next(hits))
                    continue
                results.append(next(hits))
                for hit in hits:
                    if len(extra) >= limit:
                        break
                    extra.append(hit)
            return (results + extra + general)[:limit]
