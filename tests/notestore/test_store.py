"""Only synthetic local frames and throw-away, partitioned stores."""

import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from suibili.contracts import SuiError
from suibili.notes import Document, Frame, Note
from suibili.notes.store import check_file, documents, load, prepare, save


def note(*, page=2, image=True):
    return Note(
        bvid="BV1234567890",
        cid=40 + page,
        page=page,
        title="示例 / .. / 课程",
        start_ms=500,
        end_ms=15_000,
        frames=[Frame(at_ms=1_501)] if image else [],
    )


def document(*, page=2, image=True):
    return Document(note=note(page=page, image=image), markdown="# 示例\n\n第一课\n")


def photo(tmp_path):
    path = tmp_path / "不作文件名.bin"
    Image.new("RGB", (16, 9), "green").save(path, format="JPEG")
    return path


def test_publishes_one_portable_directory_and_uses_current_hand_edits(tmp_path):
    root = tmp_path / "notes" / "anonymous"
    frame = photo(tmp_path)
    doc = document()
    key = doc.note.key
    assert save(root, doc, {1501: frame}) is True
    assert list(root.iterdir()) == [root / key]
    directory = root / key
    assert {p.name for p in directory.iterdir()} == {"note.md", "source.json", "images"}
    assert (directory / "source.json").read_bytes() == doc.note.model_dump_json().encode()
    assert (directory / "images" / "1501.jpg").read_bytes() == frame.read_bytes()
    assert load(root, key) == doc
    edited = "我自己的笔记\r\n第二行！"
    (directory / "note.md").write_bytes(edited.encode())
    frame.unlink()
    assert save(root, doc, {1501: frame}) is False
    assert load(root, key).markdown == edited
    assert list(documents(root)) == [Document(note=doc.note, markdown=edited)]


def test_local_rebuild_only_yields_complete_export_names(tmp_path):
    root = tmp_path / "notes"
    prepare(root)
    prepare(root)
    assert list(documents(root)) == []
    for name in ("random.md", "index.sqlite3", ".export-incomplete"):
        (root / name).write_text("not a note", encoding="utf-8")
    other = tmp_path / "other"
    second = document(page=2, image=False)
    third = document(page=3, image=False)
    assert save(root, third, {}) and save(root, second, {}) and save(other, third, {})
    assert list(documents(root)) == [second, third]
    assert list(documents(other)) == [third]


@pytest.mark.parametrize("bad", ["../other", "not-a-key", "a:b", "a/b", "."])
def test_never_accept_arbitrary_key_or_relative_root(tmp_path, bad):
    with pytest.raises(SuiError, match="^NOTE_UNSAFE_PATH$"):
        load(tmp_path, bad)
    with pytest.raises(SuiError, match="^NOTE_UNSAFE_PATH$"):
        prepare(Path(bad))
    with pytest.raises(SuiError, match="^NOTE_UNSAFE_PATH$"):
        prepare(tmp_path / ".." / "escape")


def test_parent_reparse_rejected_before_mkdir_or_read(tmp_path, monkeypatch):
    junction = tmp_path / "junction"
    junction.mkdir()
    frame = photo(junction)
    real_lstat = Path.lstat

    def reparse(path):
        if path == junction:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return real_lstat(path)

    monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(SuiError, match="^NOTE_UNSAFE_PATH$"):
        prepare(junction / "new")
    assert not (junction / "new").exists()
    with pytest.raises(SuiError, match="^NOTE_UNSAFE_PATH$"):
        save(tmp_path / "notes", document(), {1501: frame})


def test_refuses_hardlinked_image_and_metadata(tmp_path):
    root = tmp_path / "notes"
    src = photo(tmp_path)
    alias = tmp_path / "alias.jpg"
    alias.hardlink_to(src)
    with pytest.raises(SuiError, match="^NOTE_UNSAFE_PATH$"):
        save(root, document(), {1501: alias})
    doc = document(image=False)
    save(root, doc, {})
    sheet = root / doc.note.key / "note.md"
    (tmp_path / "mirror").hardlink_to(sheet)
    with pytest.raises(SuiError, match="^NOTE_UNSAFE_PATH$"):
        check_file(sheet)
    with pytest.raises(SuiError, match="^NOTE_UNSAFE_PATH$"):
        load(root, doc.note.key)


@pytest.mark.parametrize("field", ["source.json", "note.md", "images/1501.jpg"])
def test_invalid_or_incomplete_notes_not_overwritten(tmp_path, field):
    root = tmp_path / "notes"
    doc = document()
    images = {1501: photo(tmp_path)}
    assert save(root, doc, images)
    target = root / doc.note.key / field
    target.write_bytes(b"\xff")
    with pytest.raises(SuiError, match="^NOTE_INVALID$"):
        list(documents(root))
    with pytest.raises(SuiError, match="^NOTE_CONFLICT$"):
        save(root, doc, images)
    assert target.read_bytes() == b"\xff"


def test_tampered_identity_does_not_remap_to_another_note(tmp_path):
    root = tmp_path / "notes"
    doc = document(image=False)
    assert save(root, doc, {})
    source = root / doc.note.key / "source.json"
    source.write_bytes(note(page=3, image=False).model_dump_json().encode())
    with pytest.raises(SuiError, match="^NOTE_INVALID$"):
        load(root, doc.note.key)
    with pytest.raises(SuiError, match="^NOTE_CONFLICT$"):
        save(root, doc, {})


def test_failed_export_does_not_leave_partial_folder(tmp_path, monkeypatch):
    root = tmp_path / "notes"
    doc = document()
    good = photo(tmp_path)
    for images in ({}, {1500: good}, {1501: good, 2000: good}):
        with pytest.raises(SuiError, match="^NOTE_INVALID$"):
            save(root, doc, images)
    bad = tmp_path / "corrupt.jpg"
    bad.write_bytes(b"not a jpeg")
    with pytest.raises(SuiError, match="^NOTE_INVALID$"):
        save(root, doc, {1501: bad})
    assert list(root.iterdir()) == []

    def fail_publication(staging, destination):
        assert (staging / "images/1501.jpg").is_file()
        assert not destination.exists()
        raise PermissionError("private-path")

    monkeypatch.setattr(Path, "rename", fail_publication)
    with pytest.raises(SuiError, match="^NOTE_WRITE_FAILED$"):
        save(root, doc, {1501: good})
    assert list(root.iterdir()) == []


def test_oversized_markdown_blocks_rebuild(tmp_path):
    root = tmp_path / "notes"
    doc = document(image=False)
    assert save(root, doc, {})
    with (root / doc.note.key / "note.md").open("r+b") as stream:
        stream.truncate(32 * 1024 * 1024)
    with pytest.raises(SuiError, match="^NOTE_INVALID$"):
        list(documents(root))


def test_validates_document_before_publish_even_after_unchecked_copy(tmp_path):
    malformed = document(image=False).model_copy(update={"markdown": None})
    with pytest.raises(SuiError, match="^NOTE_INVALID$"):
        save(tmp_path, malformed, {})
    assert not list(tmp_path.iterdir())


def test_refuses_existing_empty_slot(tmp_path):
    doc = document(image=False)
    folder = tmp_path / doc.note.key
    folder.mkdir()
    with pytest.raises(SuiError, match="^NOTE_CONFLICT$"):
        save(tmp_path, doc, {})
    assert not list(folder.iterdir())
