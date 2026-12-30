"""One atomic, portable directory per note. The caller owns the partition write lock."""

import io
import os
import re
import stat
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from suibili.contracts import SuiError

from . import Document, Note

_KEY = re.compile(
    r"(?P<base>BV[A-Za-z0-9]{10}-p[1-9][0-9]{0,6}-[1-9][0-9]{0,18}-[0-9]{1,12}-[1-9][0-9]{0,12})"
    r"(?:-v(?P<revision>[2-9]|[1-9][0-9]{1,8}))?"
)
_MAX_FILE = 16 * 1024 * 1024


def _local(path: Path) -> None:
    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path.as_posix().startswith("//")
        or ".." in path.parts
        or path.parent == path
        or "\x00" in str(path)
    ):
        raise SuiError("NOTE_UNSAFE_PATH")
    if os.name == "nt":
        import win32file

        if any(":" in part or part.endswith((" ", ".")) for part in path.parts[1:]):
            raise SuiError("NOTE_UNSAFE_PATH")
        if win32file.GetDriveType(path.anchor) != win32file.DRIVE_FIXED:
            raise SuiError("NOTE_UNSAFE_PATH")


def _entry(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise SuiError("NOTE_UNSAFE_PATH")
    return info


def _directories(path: Path, *, create: bool = False) -> None:
    # Examine each parent before descending, including before creating missing children.
    for current in (*reversed(path.parents), path):
        info = _entry(current)
        if info is None and create:
            current.mkdir(mode=0o700, exist_ok=True)
            info = _entry(current)
        if info is None:
            raise FileNotFoundError
        if not stat.S_ISDIR(info.st_mode):
            raise SuiError("NOTE_UNSAFE_PATH")


def prepare(root: Path) -> None:
    _local(root)
    try:
        _directories(root, create=True)
    except OSError:
        raise SuiError("NOTE_WRITE_FAILED") from None


def check_file(path: Path) -> os.stat_result | None:
    """Return None for a missing file. Existing files must have a single local name."""
    _local(path)
    _directories(path.parent)
    info = _entry(path)
    if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise SuiError("NOTE_UNSAFE_PATH")
    return info


def _read(path: Path) -> bytes:
    info = check_file(path)
    if info is None or not 0 < info.st_size <= _MAX_FILE:
        raise SuiError("NOTE_INVALID")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise SuiError("NOTE_UNSAFE_PATH")
        content = stream.read(info.st_size + 1)
    if len(content) != info.st_size:
        raise SuiError("NOTE_INVALID")
    return content


def _jpeg(path: Path) -> bytes:
    try:
        raw = _read(path)
        with Image.open(io.BytesIO(raw), formats=("JPEG",)) as image:
            if image.width * image.height > 16_777_216:
                raise SuiError("NOTE_INVALID")
            image.load()
        return raw
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise SuiError("NOTE_INVALID") from None


def key_revision(key: str) -> int:
    match = _KEY.fullmatch(key)
    if not match:
        raise ValueError("invalid note key")
    return int(match["revision"] or 1)


def revisions(root: Path, base: str) -> Iterator[int]:
    """Discover editions on disk, including notes moved without the index or first edition."""
    _local(root)
    _directories(root)
    for path in root.iterdir():
        if (match := _KEY.fullmatch(path.name)) and match["base"] == base:
            yield int(match["revision"] or 1)


def load(root: Path, key: str) -> Document:
    """Use the original structured evidence, but always read the user's current Markdown."""
    _local(root)
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise SuiError("NOTE_UNSAFE_PATH")
    folder = root / key
    try:
        note = Note.model_validate_json(_read(folder / "source.json"))
        if note.key != key:
            raise SuiError("NOTE_INVALID")
        markdown = _read(folder / "note.md").decode("utf-8")
        if "\x00" in markdown:
            raise SuiError("NOTE_INVALID")
        for frame in note.frames:
            _jpeg(folder / frame.image)
        return Document(note=note, markdown=markdown)
    except (OSError, ValueError):
        raise SuiError("NOTE_INVALID") from None


def documents(root: Path) -> Iterator[Document]:
    _local(root)
    try:
        _directories(root)
        keys = sorted(path.name for path in root.iterdir() if _KEY.fullmatch(path.name))
    except OSError:
        raise SuiError("NOTE_INVALID") from None
    for key in keys:
        yield load(root, key)


def save(root: Path, doc: Document, images: dict[int, Path]) -> bool:
    """Publish only a fully written note. Existing exports are immutable to the exporter."""
    prepare(root)
    try:
        # Revalidate mutable lists and unchecked model_copy updates without logging values.
        if not isinstance(doc, Document) or not isinstance(images, dict):
            raise SuiError("NOTE_INVALID")
        doc = Document.model_validate(doc.model_dump(warnings=False))
        note = doc.note
        folder = root / note.key
        if _entry(folder) is not None:
            try:
                load(root, note.key)
            except SuiError as exc:
                if exc.code == "NOTE_INVALID":
                    raise SuiError("NOTE_CONFLICT") from None
                raise
            return False

        if any(type(key) is not int for key in images) or set(images) != {
            f.at_ms for f in note.frames
        }:
            raise SuiError("NOTE_INVALID")
        source = note.model_dump_json().encode()
        markdown = doc.markdown.encode()
        if not markdown or b"\x00" in markdown or max(len(source), len(markdown)) > _MAX_FILE:
            raise SuiError("NOTE_INVALID")

        with TemporaryDirectory(dir=root, prefix=".export-") as staging:
            stage = Path(staging)
            (stage / "source.json").write_bytes(source)
            (stage / "note.md").write_bytes(markdown)
            if note.frames:
                (stage / "images").mkdir()
            for frame in note.frames:
                (stage / frame.image).write_bytes(_jpeg(images[frame.at_ms]))
            if _entry(folder) is not None:
                raise SuiError("NOTE_CONFLICT")
            stage.rename(folder)
        return True
    except (TypeError, ValueError):
        raise SuiError("NOTE_INVALID") from None
    except FileExistsError:
        raise SuiError("NOTE_CONFLICT") from None
    except OSError:
        raise SuiError("NOTE_WRITE_FAILED") from None
