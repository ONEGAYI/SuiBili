"""A replaceable local FTS5 index. The note directory remains the source of truth."""

import json
import re
import sqlite3
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from hashlib import blake2s
from pathlib import Path
from tempfile import NamedTemporaryFile

from suibili.contracts import SuiError

from . import Document, Note
from .markdown import _jump, render
from .store import check_file, key_revision

_MAX_QUERY = 128
_MAX_GAP_MS = 1_000
_CURSOR = re.compile(r"find:1:([0-9]{1,19}):([0-9]{1,5}):[0-9a-f]{24}")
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
# Preserve the original ranking: one hit per timed passage, remaining cue hits
# within each subtitle run, then titles and notes. Only subtitle runs span cells.
_SEARCH = """
    WITH matches AS (
        SELECT rowid AS id, key, source, at_ms,
               row_number() OVER (PARTITION BY key, source ORDER BY at_ms, rowid) AS nth
        FROM passages WHERE terms MATCH ?
    ), ranked AS (
        SELECT *, CASE WHEN source IN ('title', 'note') THEN 2 ELSE 0 END AS tier FROM matches
        UNION ALL
        SELECT *, 1 FROM matches WHERE source='subtitle'
    )
    SELECT id, tier FROM ranked
    ORDER BY tier, nth,
             CASE source WHEN 'subtitle' THEN 1 WHEN 'ocr' THEN 2 WHEN 'point' THEN 3
                           WHEN 'title' THEN 4 ELSE 5 END,
             key, at_ms, id
    LIMIT -1 OFFSET ?
"""
_DETAIL = """
    SELECT n.*, p.source, p.cells
    FROM passages p JOIN notes n ON n.key=p.key WHERE p.rowid=?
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


def _check(path: Path, *, replacing: bool = False) -> tuple[int, int, int] | None:
    try:
        index = check_file(path)
    except FileNotFoundError:  # New account partition: read-only lookups cannot create it.
        return None
    for suffix in ("-wal", "-shm", "-journal"):
        info = check_file(path.with_name(path.name + suffix))
        if replacing and suffix != "-shm" and info and info.st_size:
            # Never pair a freshly published file with another DB's crash recovery data.
            raise SuiError("NOTE_INDEX_ERROR")
    if index is not None:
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
        # Detect both atomic replacements and in-place commits, even when two
        # writes share a timestamp (SQLite file change counter at offset 24).
        return index.st_ino, index.st_mtime_ns, int.from_bytes(header[24:28], "big")
    return None


@contextmanager
def _database(path: Path, mode: str, *, create: bool = False) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if mode == "ro":
            # Keep the same snapshot from the header checks through the last match.
            db.execute("BEGIN")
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
        if _check(path) is None:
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


def _hits(note: Note, source: str, cells: list, needle: str, skip: int = 0) -> Iterator[dict]:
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
        if skip:
            skip -= 1
            pos = full.find(needle, end)
            continue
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


def _ranked_hits(
    db: sqlite3.Connection, needle: str, offset: int, skip: int
) -> Iterator[tuple[int, int, dict]]:
    # Sort just identifiers, then fetch only the transcripts needed for this page.
    rows = db.execute(_SEARCH, (f'"{_tokens(needle)}"', offset))
    for position, (rowid, tier) in enumerate(rows, offset):
        row = db.execute(_DETAIL, (rowid,)).fetchone()
        key, bvid, cid, page, title, start, end, source, data = row
        note = Note(
            bvid=bvid,
            cid=cid,
            page=page,
            title=title,
            start_ms=start,
            end_ms=end,
            revision=key_revision(key),
        )
        if note.key != key:
            raise SuiError("NOTE_INDEX_ERROR")
        cells = json.loads(data)
        if tier == 1:
            start_hit = skip if position == offset else 1
            for number, hit in enumerate(_hits(note, source, cells, needle, start_hit), start_hit):
                yield position, number, hit
        else:
            yield position, 0, next(_hits(note, source, cells, needle))


def search_page(root: Path, query: str, *, limit: int = 10, cursor: str | None = None) -> dict:
    if (
        type(limit) is not int
        or limit < 1
        or not isinstance(query, str)
        or not 1 <= len(query) <= _MAX_QUERY
        or "\0" in query
        or not (needle := _fold(query))
    ):
        raise SuiError("INVALID_REQUEST")
    offset = skip = 0
    if cursor is not None:
        if not isinstance(cursor, str) or not (token := _CURSOR.fullmatch(cursor)):
            raise SuiError("INVALID_CURSOR")
        offset, skip = map(int, token.groups())
    with _errors():
        path = root / "index.sqlite3"
        stamp = _check(path)
        if stamp is None:
            raise SuiError("INVALID_CURSOR" if cursor is not None else "NOTE_INDEX_MISSING")

        def continuation(position: int, number: int) -> str:
            # Do not echo the query or local partition name. Page size may change.
            scope = (str(path), query, stamp, position, number)
            tag = blake2s(json.dumps(scope).encode(), digest_size=12).hexdigest()
            return f"find:1:{position}:{number}:{tag}"

        with _database(path, "ro") as db:
            if cursor is not None:
                # A writer could have published between _check and SQLite's open.
                current = path.lstat()
                if (current.st_ino, current.st_mtime_ns) != stamp[:2] or cursor != continuation(
                    offset, skip
                ):
                    raise SuiError("INVALID_CURSOR")
            items = []
            for position, number, hit in _ranked_hits(db, needle, offset, skip):
                if len(items) == limit:
                    # Point at the first unreturned hit, even in the middle of a run.
                    return {
                        "items": items,
                        "has_more": True,
                        "next_cursor": continuation(position, number),
                    }
                items.append(hit)
            return {"items": items, "has_more": False, "next_cursor": None}


def search(root: Path, query: str, *, limit: int = 10) -> list[dict]:
    """Return the first page as a list for callers that do not need a cursor."""
    return search_page(root, query, limit=limit)["items"]
