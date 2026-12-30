"""Synthetic windows only. No account, network or knowledge-base access."""

import os
import sqlite3
from contextlib import closing

import pytest

from suibili.contracts import SuiError
from suibili.notes import Cue, Document, Frame, Note, Point, index
from suibili.notes.index import rebuild, search, update


def sample(*, bvid="BV1234567890", page=2, md=None):
    note = Note(
        bvid=bvid,
        page=page,
        cid=90 + page,
        title="中文检索 ＡＩ",
        part_title="倒排索引",
        start_ms=11234,
        end_ms=34000,
        lead="检索笔记导言",
        points=[Point(at_ms=25000, text="扩展检索批注")],
        cues=[
            Cue(start_ms=12345, end_ms=13650, text="中文全"),
            Cue(start_ms=13650, end_ms=14800, text="文"),
            Cue(start_ms=14920, end_ms=16000, text="检索ＡＩ２"),
            Cue(start_ms=27000, end_ms=32000, text="别跨空档"),
        ],
        frames=[Frame(at_ms=21800, body=["画面正文检索", "SQL 100% _OR_ \"' *"])],
    )
    if md is None:
        from suibili.notes.markdown import render

        md = render(note)
    return Document(note=note, markdown=md)


@pytest.mark.parametrize(
    "query,at",
    [
        ("全文检索ai2", 12345),
        ("全文", 12345),
        ("检", 14920),
        ("AI2", 14920),
        ("文检索", 13650),
        ("  检索aI２  ", 14920),
    ],
)
def test_cross_cue_hit_uses_first_matching_cue_not_previous_context(tmp_path, query, at):
    doc = sample()
    update(tmp_path, doc)
    results = search(tmp_path, query)
    subs = [r for r in results if r["source"] == "subtitle"]
    assert len(subs) == 1
    first = results[0]
    assert first["source"] == "subtitle" and first["at_ms"] == at
    assert first["key"] == doc.note.key and first["cid"] == 92 and first["page"] == 2
    assert first["url"] == doc.note.jump(at) and first["bvid"] == doc.note.bvid
    assert first["title"] == doc.note.title and 0 < len(first["snippet"]) <= 180
    assert search(tmp_path, "AI2别跨") == []


def test_structured_sources_and_user_markdown_are_distinct(tmp_path):
    original = sample()
    edited = sample(md=original.markdown + "\n## 我的随记\n手写的检索心得\n")
    update(tmp_path, original)
    assert [x["source"] for x in search(tmp_path, "检索")].count("note") == 1
    assert not search(tmp_path, "bilibili.com")
    assert search(tmp_path, "倒排索引")[0]["source"] == "title"
    assert rebuild(tmp_path, iter([edited])) == 1
    assert search(tmp_path, "手写的")[0]["source"] == "note"
    matches = search(tmp_path, "检索")
    assert {x["source"] for x in matches} == {"subtitle", "ocr", "point", "title", "note"}
    assert {x["source"] for x in matches[:3]} == {"subtitle", "ocr", "point"}
    assert next(x for x in matches if x["source"] == "ocr")["at_ms"] == 21800
    assert next(x for x in matches if x["source"] == "point")["at_ms"] == 25000
    assert sum(x["source"] == "subtitle" for x in matches) == 1
    update(tmp_path, sample(md=original.markdown + "\n新的批注"))
    assert not search(tmp_path, "手写的") and search(tmp_path, "新的批注")
    assert len(search(tmp_path, "中文全")) == 1


def test_distinct_videos_and_parts_upsert_and_rebuild(tmp_path):
    docs = [sample(), sample(page=3), sample(bvid="BVabcdefghij")]
    for doc in [*docs, docs[0]]:
        update(tmp_path, doc)
    baseline = search(tmp_path, "全文检索")
    assert {r["key"] for r in baseline} == {d.note.key for d in docs}
    assert len(baseline) == 3 and search(tmp_path, "全文检索", limit=1) == baseline[:1]
    assert rebuild(tmp_path, reversed(docs)) == 3
    assert search(tmp_path, "全文检索") == baseline
    assert rebuild(tmp_path, []) == 0
    assert not search(tmp_path, "中文")


def test_fts_literals_and_short_excerpt_inside_long_original(tmp_path):
    doc = sample(md="一" * 900 + "我找到了" + "二" * 1000)
    update(tmp_path, doc)
    for term in ["100%", "_OR_", '"', "'", "*"]:
        assert search(tmp_path, term)[0]["source"] == "ocr"
    for term in ["不存在 OR 检索", "' UNION SELECT * --", "100_"]:
        assert not search(tmp_path, term)
    snippet = search(tmp_path, "我找到了")[0]["snippet"]
    assert "我找到了" in snippet and len(snippet) <= 180


def test_keep_original_spacing_case_and_fullwidth_text_in_excerpt(tmp_path):
    update(tmp_path, sample(md="开 头 " * 300 + "软件 Ｂｅｔａ．01" + "洋" * 400))
    assert "软件 Ｂｅｔａ．01" in search(tmp_path, "beta.01")[0]["snippet"]
    assert "SQL 100%" in search(tmp_path, "sql")[0]["snippet"]
    assert "全文检索ＡＩ２" in search(tmp_path, "全文检索ai2")[0]["snippet"]


def test_multiple_cue_anchors_take_precedence_over_generated_title(tmp_path):
    note = sample().note.model_copy(
        update={
            "cues": [
                Cue(start_ms=12123, end_ms=14400, text="中文课一"),
                Cue(start_ms=14500, end_ms=16300, text="中文课二"),
            ]
        }
    )
    update(tmp_path, Document(note=note, markdown=""))
    assert [x["at_ms"] for x in search(tmp_path, "中文", limit=2)] == [12123, 14500]


def test_page_can_resume_inside_one_subtitle_run_without_losing_other_sources(tmp_path):
    # All 63 adjacent cues share a single indexed passage, not 63 SQL rows.
    times = list(range(12000, 18300, 100))
    cues = [Cue(start_ms=t, end_ms=t + 100, text="检索") for t in times]
    note = sample().note.model_copy(update={"cues": cues})
    rebuild(tmp_path, [sample(page=3), Document(note=note, markdown="")])

    first = index.search_page(tmp_path, "检索", limit=3)
    second = index.search_page(tmp_path, "检索", cursor=first["next_cursor"], limit=54)
    last = index.search_page(tmp_path, "检索", cursor=second["next_cursor"], limit=15)
    assert [len(p["items"]) for p in (first, second, last)] == [3, 54, 15]
    assert first["has_more"] is second["has_more"] is True
    assert last["has_more"] is False and last["next_cursor"] is None
    hits = first["items"] + second["items"] + last["items"]
    assert [(h["page"], h["source"], h["at_ms"]) for h in hits] == [
        (2, "subtitle", 12000),
        (3, "subtitle", 14920),
        (2, "ocr", 21800),
        (3, "ocr", 21800),
        (2, "point", 25000),
        (3, "point", 25000),
        *((2, "subtitle", t) for t in times[1:]),
        (2, "title", 11234),
        (3, "title", 11234),
        (2, "note", 11234),
        (3, "note", 11234),
    ]
    assert hits[:10] == search(tmp_path, "检索")
    assert search(tmp_path, "检索", limit=51) == hits[:51]
    assert index.search_page(tmp_path, "检索", limit=100)["items"] == hits
    assert index.search_page(tmp_path, "无此词") == {
        "items": [],
        "has_more": False,
        "next_cursor": None,
    }


def test_cursor_is_bound_to_query_partition_position_and_index_generation(tmp_path):
    root = tmp_path / "account-private"
    other = tmp_path / "public"
    for folder in (root, other):
        folder.mkdir()
        rebuild(folder, [sample()])

    cursor = index.search_page(root, "检索", limit=1)["next_cursor"]
    assert cursor and not any(word in cursor for word in ("检索", str(root), root.name))
    assert (
        index.search_page(root, "检索", limit=2, cursor=cursor)["items"]
        == search(root, "检索")[1:3]
    )
    for folder, query, supplied in [
        (root, "中文", cursor),
        (other, "检索", cursor),
        (root, "检索", cursor[:-1] + ("1" if cursor[-1] == "0" else "0")),
        (root, "检索", ""),
        (root, "检索", False),
        (root, "检索", "9" * 5000),
    ]:
        with pytest.raises(SuiError, match="^INVALID_CURSOR$"):
            index.search_page(folder, query, cursor=supplied)

    update(root, sample(page=1))
    with pytest.raises(SuiError, match="^INVALID_CURSOR$"):
        index.search_page(root, "检索", cursor=cursor)
    cursor = index.search_page(root, "检索", limit=1)["next_cursor"]
    rebuild(root, [sample(page=1), sample()])
    with pytest.raises(SuiError, match="^INVALID_CURSOR$"):
        index.search_page(root, "检索", cursor=cursor)


def test_rebuild_during_open_cannot_shift_a_continuation_to_different_hits(tmp_path, monkeypatch):
    rebuild(tmp_path, [sample()])
    cursor = index.search_page(tmp_path, "检索", limit=1)["next_cursor"]
    connect = sqlite3.connect

    def replace_before_open(*args, **kwargs):
        # A second process publishes a new index after the reader's file safety
        # checks, before SQLite opens its snapshot. The first hit would repeat.
        monkeypatch.setattr(sqlite3, "connect", connect)
        rebuild(tmp_path, [sample(page=1), sample()])
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", replace_before_open)
    with pytest.raises(SuiError, match="^INVALID_CURSOR$"):
        index.search_page(tmp_path, "检索", cursor=cursor)


def test_reformatting_trailing_spaces_does_not_duplicate_generated_markdown(tmp_path):
    doc = sample()
    update(tmp_path, sample(md=doc.markdown.replace("\n", "  \r\n")))
    assert [r["source"] for r in search(tmp_path, "中文全")] == ["subtitle"]
    assert not search(tmp_path, "bilibili.com")


def test_edited_cue_keeps_exact_part_and_milliseconds_without_indexing_link(tmp_path):
    doc = sample()
    update(tmp_path, doc)
    assert not search(tmp_path, "补充证据")
    assert not search(tmp_path, "bilibili.com")
    edited = sample(md=doc.markdown.replace("检索ＡＩ２", "检索ＡＩ２ · 补充证据"))
    rebuild(tmp_path, [edited])
    (hit,) = search(tmp_path, "补充证据")
    assert (hit["source"], hit["at_ms"], hit["page"]) == ("note", 14920, 2)
    assert hit["url"] == doc.note.jump(14920)
    assert "https://" not in hit["snippet"] and not search(tmp_path, "bilibili.com")
    assert [h["source"] for h in search(tmp_path, "检索ＡＩ２")] == ["subtitle"]


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "[00:14.920](https://www.bilibili.com/video/BV1234567890/?p=3&t=14)",
        "[00:14.920](https://www.bilibili.com/video/BVabcdefghij/?p=2&t=14)",
        "[00:14.900](https://www.bilibili.com/video/BV1234567890/?p=2&t=14)",
        "[00:14.920](https://www.bilibili.com/video/BV1234567890/?p=2&t=99)",
        "[00:44](https://www.bilibili.com/video/BV1234567890/?p=2&t=44)",
        "[00:14.920](https://untrusted.invalid/foo)",
    ],
)
def test_untrusted_or_absent_anchor_never_changes_note_jump(tmp_path, prefix):
    doc = sample(md=prefix + " 自由笔记")
    update(tmp_path, doc)
    (hit,) = search(tmp_path, "自由笔记")
    assert hit["at_ms"] == doc.note.start_ms
    assert hit["url"] == doc.note.jump(doc.note.start_ms)
    assert not search(tmp_path, "https://")


@pytest.mark.parametrize(
    "q,limit",
    [
        ("", 1),
        ("   ", 1),
        ("x" * 129, 1),
        ("a", False),
        ("a", 1.0),
        ("a", -1),
        ("a", 0),
        ("x\0y", 1),
    ],
)
def test_invalid_search_is_rejected_before_io(tmp_path, q, limit):
    with pytest.raises(SuiError, match="INVALID_REQUEST"):
        search(tmp_path, q, limit=limit)
    assert not any(tmp_path.iterdir())


def test_missing_and_damaged_index_can_be_rebuilt(tmp_path):
    db = tmp_path / "index.sqlite3"
    with pytest.raises(SuiError, match="NOTE_INDEX_MISSING"):
        search(tmp_path, "中文")
    assert not db.exists()
    db.write_bytes(b"unrelated data")
    with pytest.raises(SuiError, match="NOTE_INDEX_ERROR"):
        search(tmp_path, "中文")
    with pytest.raises(SuiError, match="NOTE_INDEX_ERROR"):
        update(tmp_path, sample())
    assert db.read_bytes() == b"unrelated data"
    assert rebuild(tmp_path, [sample()]) == 1
    assert search(tmp_path, "画面正文")[0]["source"] == "ocr"


def test_read_missing_partition_is_not_an_index_failure_or_creation(tmp_path):
    with pytest.raises(SuiError, match="NOTE_INDEX_MISSING"):
        search(tmp_path / "new" / "account", "中文")
    assert not list(tmp_path.iterdir())


def test_late_rebuild_error_keeps_old_index_and_no_staging_files(tmp_path):
    original = sample()
    update(tmp_path, original)

    def source():
        yield sample(page=4)
        raise RuntimeError("private contents")

    with pytest.raises(SuiError, match="NOTE_INDEX_ERROR") as info:
        rebuild(tmp_path, source())
    assert "private contents" not in str(info.value)
    assert [p.name for p in tmp_path.iterdir()] == ["index.sqlite3"]
    assert search(tmp_path, "全文检索")[0]["page"] == 2


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("app_id", [0, 71])
def test_rebuild_preserves_foreign_database(tmp_path, late, app_id):
    path = tmp_path / "index.sqlite3"

    def create_foreign():
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f"PRAGMA application_id={app_id}")
            db.execute("CREATE TABLE ledger (value TEXT)")
            db.execute("INSERT INTO ledger VALUES ('private')")

    def documents():
        yield sample()
        if late:
            create_foreign()

    if not late:
        create_foreign()
    with pytest.raises(SuiError, match="NOTE_INDEX_ERROR"):
        rebuild(tmp_path, documents())
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT value FROM ledger").fetchall() == [("private",)]
    assert [p.name for p in tmp_path.iterdir()] == ["index.sqlite3"]


@pytest.mark.parametrize("suffix", ["-journal", "-wal"])
@pytest.mark.parametrize("late", [False, True])
def test_rebuild_never_adopts_old_recovery_data(tmp_path, suffix, late):
    path = tmp_path / "index.sqlite3"
    recovery = tmp_path / ("index.sqlite3" + suffix)
    update(tmp_path, sample())
    before = path.read_bytes()

    def documents():
        yield sample(page=4)
        if late:
            recovery.write_bytes(b"pending recovery")

    if not late:
        recovery.write_bytes(b"pending recovery")
    with pytest.raises(SuiError, match="NOTE_INDEX_ERROR"):
        rebuild(tmp_path, documents())
    assert recovery.read_bytes() == b"pending recovery"
    assert path.read_bytes() == before


def test_rebuild_recognizes_damaged_own_header(tmp_path):
    update(tmp_path, sample())
    path = tmp_path / "index.sqlite3"
    path.write_bytes(path.read_bytes()[:100])
    assert rebuild(tmp_path, [sample(page=4)]) == 1
    assert search(tmp_path, "全文检索")[0]["page"] == 4


@pytest.mark.parametrize("suffix", ["", "-wal", "-journal", "-shm"])
def test_never_follow_index_hardlinks_or_sqlite_sidecars(tmp_path, suffix):
    folder = tmp_path / "notes"
    folder.mkdir()
    other = tmp_path / "other"
    other.write_bytes(b"private")
    os.link(other, folder / ("index.sqlite3" + suffix))
    for operation in [
        lambda: search(folder, "中文"),
        lambda: update(folder, sample()),
        lambda: rebuild(folder, []),
    ]:
        with pytest.raises(SuiError, match="NOTE_UNSAFE_PATH"):
            operation()
    assert other.read_bytes() == b"private"
