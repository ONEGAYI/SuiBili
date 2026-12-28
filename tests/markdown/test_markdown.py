"""Synthetic notes: no files, account state or web requests are needed."""

import re

import pytest

from suibili.notes import Cue, Frame, Note, Point
from suibili.notes.markdown import render


def note(**values):
    return Note(
        **{
            "bvid": "BV1234567890",
            "cid": 4102,
            "page": 2,
            "title": "搭建数字滤波器",
            "part_title": "验证通带",
            "uploader": "示例课堂",
            "start_ms": 11500,
            "end_ms": 98250,
            "source": "manual",
            "language": "zh-CN",
            **values,
        }
    )


def test_readable_timeline_annotates_corresponding_image_and_links_only_this_part():
    first = Frame(at_ms=18050, body=["识别行"], same_frame=["通带增益"], same_scene=["噪声功率"])
    second = Frame(at_ms=32000, body=["校准测试装置"])
    doc = note(
        lead="逐步排查幅度误差。",
        frames=[second, first],
        points=[Point(at_ms=33400, text="核对两端。"), Point(at_ms=15700, text="先测增益。")],
        cues=[
            Cue(start_ms=34950, end_ms=36000, text="随后给出波形"),
            Cue(start_ms=11800, end_ms=14550, text="先观察幅频响应"),
        ],
    )
    result = render(doc)
    assert result == render(doc) and result.endswith("\n") and "\r" not in result
    assert result.startswith("# 搭建数字滤波器\n")
    for marker in ("P2", "示例课堂", "验证通带", "00:11.5", "01:38.25", "人工字幕", "zh-CN"):
        assert marker in result
    order = [
        "逐步排查幅度误差。",
        "先测增益。",
        first.image,
        "核对两端。",
        second.image,
        "先观察幅频响应",
        "随后给出波形",
    ]
    assert sorted(order, key=result.index) == order
    assert "同帧" in result and "通带增益" in result
    assert "同场景" in result and "噪声功率" in result
    for stamp in (11500, 18050, 32000, 33400, 15700, 11800, 34950):
        assert doc.jump(stamp) in result
    assert "00:18.05" in result
    for frame in doc.frames:
        assert re.search(
            r"\[!\[[^\]]+\]\("
            + re.escape(frame.image)
            + r"\)\]\("
            + re.escape(doc.jump(frame.at_ms))
            + r"\)",
            result,
        )
    assert "p=1&" not in result and "None" not in result
    assert doc.frames == [second, first]


@pytest.mark.parametrize("source,label", [("platform_ai", "AI 字幕"), ("asr", "语音识别")])
def test_subtitle_only_keeps_every_sentence_in_recording_order_with_individual_jump(source, label):
    base = 3712000
    rows = [
        Cue(start_ms=base + idx * 500, end_ms=base + (idx + 1) * 500, text=f"句子{idx:03d}。")
        for idx in range(95)
    ]
    doc = note(start_ms=base, end_ms=base + 48000, cues=rows[::-1], source=source)
    result = render(doc)
    assert "01:01:52" in result and label in result
    assert "images/" not in result and "关键画面" not in result
    assert result.count("句子") == len(rows)
    for row in rows:
        assert f"]({doc.jump(row.start_ms)}) {row.text}" in result
    assert result.index("句子000。") < result.index("句子094。")
    assert result.count("  \n") == 19 * 4
    assert "句子004。\n\n[" in result


def test_exact_point_titles_form_a_chronological_outline_and_do_not_repeat_the_body():
    frames = [Frame(at_ms=i * 1000) for i in range(12, 21)]
    points = [Point(at_ms=f.at_ms, text=f"步骤{i}｜观察结果{i}。") for i, f in enumerate(frames)]
    doc = note(frames=frames[::-1], points=points[::-1])
    result = render(doc)
    assert result == render(doc) and "｜" not in result
    contents, rest = result.split("## 关键画面\n\n")[1].split("### ", 1)
    assert "  \n" in contents
    headings = re.findall(r"^### (.*)", result, flags=re.MULTILINE)
    for i, f in enumerate(frames):
        assert f"[步骤{i}]({doc.jump(f.at_ms)})" in contents
        assert f"]({doc.jump(f.at_ms)}) 步骤{i}" in headings[i]
        assert rest.count(f"步骤{i}") == 1 and rest.count(f"观察结果{i}。") == 1
        assert rest.index(f"步骤{i}") < rest.index(f"观察结果{i}。") < rest.index(f.image)
    assert "观察结果" not in contents


@pytest.mark.parametrize("text", ["短标题|正文", "｜正文", "标题｜  ", "长" * 33 + "｜正文"])
def test_non_titles_remain_annotation_text(text):
    doc = note(frames=[Frame(at_ms=18000)], points=[Point(at_ms=18000, text=text)])
    assert f"### [00:18]({doc.jump(18000)})\n\n{text.strip()}\n" in render(doc).replace(
        "&#124;", "|"
    )


def test_only_frame_aligned_titles_count_and_only_first_separator_is_metadata():
    doc = note(
        frames=[Frame(at_ms=t) for t in (18000, 22000, 25000)],
        points=[
            Point(at_ms=18000, text="题｜甲｜乙"),
            Point(at_ms=22000, text="长" * 32 + "｜正文"),
            Point(at_ms=24999, text="不是标题｜保留"),
        ],
    )
    result = render(doc)
    assert "## 关键画面\n\n### " in result
    assert f"### [00:18]({doc.jump(18000)}) 题\n\n甲｜乙" in result
    assert f"### [00:22]({doc.jump(22000)}) " + "长" * 32 in result
    assert "不是标题｜保留" in result


def test_external_title_cannot_break_the_generated_outline():
    doc = note(
        frames=[Frame(at_ms=t) for t in (18000, 22000, 25000)],
        points=[
            Point(at_ms=18000, text="](https://bad.invalid)｜正文"),
            Point(at_ms=22000, text="![[嵌入]]｜<script>"),
            Point(at_ms=25000, text="www.bad.invalid｜正常"),
        ],
    )
    out = render(doc)
    assert all(token not in out for token in ("[[嵌入]]", "https://bad", "<script>", "www.bad"))


def test_minimal_note_omits_empty_sections_and_empty_metadata_fields():
    doc = note(uploader="", part_title="", lead="", source=None, language=None)
    result = render(doc)
    assert doc.title in result and doc.jump(doc.start_ms) in result
    assert all(
        token not in result
        for token in ("UP 主", "## ", "None", "字幕", "批注", "同帧", "同场景", "OCR")
    )
    assert len(result.splitlines()) < 6


def test_frame_without_caption_has_short_labelled_ocr_and_no_invented_match():
    doc = note(
        source=None, language=None, frames=[Frame(at_ms=55000, body=["临界频率", "重复" * 500])]
    )
    result = render(doc)
    assert "OCR" in result and "临界频率" in result and len(result) < 512
    assert "同帧" not in result and "同场景" not in result


def test_points_are_not_lost_without_frames_or_when_multiple_share_a_frame():
    points = [
        Point(at_ms=46081, text="第二处"),
        Point(at_ms=44013, text="第一处"),
    ]
    for frames in ([], [Frame(at_ms=45000)]):
        doc = note(points=points, frames=frames)
        result = render(doc)
        assert result.index("第一处") < result.index("第二处")
        if frames:
            assert result.index("第二处") < result.index("images/45000.jpg")
        for point in points:
            assert doc.jump(point.at_ms) in result


@pytest.mark.parametrize("payload", ["---", "- 测试", "+ 选项", "1. 有序", "12) 有序", "- - -"])
def test_same_time_annotation_cannot_turn_into_a_block(payload):
    doc = note(frames=[Frame(at_ms=15000)], points=[Point(at_ms=15000, text=payload)])
    assert f"\n{payload}\n" not in render(doc)


@pytest.mark.parametrize(
    "field", ["title", "uploader", "part_title", "lead", "language", "cue", "term", "ocr", "point"]
)
def test_external_fields_never_create_active_markdown_html_wikilinks_or_bare_links(field):
    hostile = "X![x](file:/x) ![[a]] <i>\n# [x](https://example.invalid) www.test.invalid a@b.co"
    note_args = {
        "cue": {"cues": [Cue(start_ms=12000, end_ms=13000, text=hostile)]},
        "term": {"frames": [Frame(at_ms=12000, same_scene=[hostile])]},
        "ocr": {"frames": [Frame(at_ms=12000, body=[hostile])]},
        "point": {"points": [Point(at_ms=12000, text=hostile)]},
        "language": {
            "language": "![[a]] <i>",
            "cues": [Cue(start_ms=12000, end_ms=13000, text="正文")],
        },
    }
    doc = note(**note_args.get(field, {field: hostile}))
    result = render(doc)
    assert "a" in result
    assert all(
        token not in result
        for token in ("![x]", "[[", "<i>", "\n# [", "https://example", "www.test", "a@b.co")
    )
    for url in re.findall(r"\]\(([^)]*)\)", result):
        assert (
            url.startswith(f"https://www.bilibili.com/video/{doc.bvid}/?p=2&t=")
            or url == "images/12000.jpg"
        )


def test_markdown_controls_and_hidden_line_breaks_cannot_start_new_blocks():
    hostile = (
        "正常\r\n---\n> [!note]\n~~~\n```\n%%隐藏%%\n$$公式$$\n# 标题\u2028<img src=x>\u202e伪造"
    )
    result = render(note(lead=hostile, points=[Point(at_ms=41000, text=hostile)]))
    assert result.count("伪造") == 2 and result.count("正常") == 2
    assert all(
        token not in result
        for token in ("<img", "\n---", "~~~", "```", "%%", "$$", "[!note]", "\u202e", "\u2028")
    )
