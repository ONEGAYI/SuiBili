"""No real media, API calls or local account data."""

import pytest

from suibili.media.evidence import anchors, correlate
from suibili.media.vision import OcrLine, OcrPage, Pick, Selection

BODY = (0.07, 0.21, 0.7, 0.27)
BOTTOM = (0.20, 0.88, 0.8, 0.94)
SHOT = Pick(6500, 4000, 9000, ("stable",))


def cue(start, end, text):
    return {"start_ms": start, "end_ms": end, "text": text}


def evaluate(cues, lines, terms=(), status="ok"):
    pages = [OcrPage(status, [OcrLine(text, box) for text, box in lines])]
    selection = Selection([SHOT], "slides", {})
    return correlate(selection, pages, cues, terms=list(terms))[0]


@pytest.mark.parametrize("danmaku", [[], [{"at_ms": 4500, "text": "收藏"}]])
def test_never_invent_a_peak_from_no_or_isolated_comments(danmaku):
    assert anchors([], danmaku, start_ms=4000, end_ms=20000, query=None) == ([], [])


def test_density_uses_real_times_suppresses_neighbors_and_clips_to_window():
    times = [29999] * 4 + [32000, 32400, 32300, 42000, 53200, 53000, 53400] + [60000] * 10
    comments = [{"at_ms": ms, "text": "明白了"} for ms in times[::-1]]
    peaks, hits = anchors([], comments, start_ms=30000, end_ms=60000, query=None)
    assert peaks == [32300, 53200]
    assert hits == []


def test_keyword_anchors_keep_clipped_cue_spans_exclude_touching_intervals():
    cues = [
        cue(0, 4000, "DCT"),
        cue(3000, 5000, "ＤＣＴ　计算"),
        cue(6200, 6700, "addct"),
        cue(7000, 9000, "dct 변환"),
        cue(8000, 9000, "dct"),
    ]
    assert anchors(cues[::-1], [], start_ms=4000, end_ms=8000, query="DCT") == (
        [],
        [(4000, 5000), (7000, 8000)],
    )
    assert anchors(cues, [], start_ms=4000, end_ms=8000, query="   ") == ([], [])


def test_boundaries_not_interpreted_as_temporal_support():
    cues = [
        cue(1200, 4000, "采样保持"),
        cue(5700, 6500, "采样频率"),
        cue(6500, 6800, "模数转换"),
        cue(9000, 10000, "量化误差"),
    ]
    out = evaluate(
        cues,
        [("采样保持 采样频率 模数转换 量化误差", BODY)],
        ["采样保持", "采样频率", "模数转换", "量化误差"],
    )
    assert (out["start_ms"], out["at_ms"], out["end_ms"]) == (4000, 6500, 9000)
    before, scene, frame, after = out["terms"]
    assert not before["subtitle"] and not after["subtitle"]
    assert scene["reason"] == "matched_in_scene"
    assert scene["subtitle"][0]["at_frame"] is False
    assert frame["reason"] == "matched_at_frame"
    assert frame["subtitle"][0]["at_frame"] is True
    assert out["reason"] == "matched_at_frame"


def test_tiny_tail_does_not_validate_previous_slide_unless_visible_at_frame():
    lines = [("测试指令", BODY)]
    cues = [cue(8955, 9045, "测试指令")]
    out = evaluate(cues, lines, ["指令"])
    assert out["terms"][0]["reason"] == "body_only"
    assert not out["matching_text"]
    current = Pick(8960, 4000, 9000, ())
    page = OcrPage("ok", [OcrLine(*lines[0])])
    hit = correlate(Selection([current], "slides", {}), [page], cues, terms=["指令"])
    assert hit[0]["terms"][0]["reason"] == "matched_at_frame"


def test_automatic_correspondence_without_terms_has_traceable_sources():
    out = evaluate(
        [cue(6100, 7400, "现在解释傅里叶变换的原理")], [("第一章：傅 里 叶 变 换", BODY)]
    )
    assert out["terms"] == []
    match = out["matching_text"][0]
    assert match["phrase"] == "傅里叶变换"
    assert match["reason"] == "matched_at_frame"
    assert match["subtitle"]["start_ms"] == 6100
    assert match["subtitle"]["end_ms"] == 7400
    assert match["body"]["box"] == list(BODY)
    assert "傅 里 叶" in match["body"]["text"]


def test_whole_scene_match_never_claims_current_frame_subtitle():
    out = evaluate([cue(7900, 8100, "模数转换器")], [("这是一种模数转换器", BODY)])
    assert out["matching_text"][0]["reason"] == out["reason"] == "matched_in_scene"
    assert not out["matching_text"][0]["subtitle"]["at_frame"]


def test_alternative_visible_readings_are_not_corrected_or_merged():
    cues = [cue(5700, 6900, "外部时钟进入锁向环")]
    out = evaluate(cues, [("锁相环", BODY), ("外部时钟进入锁向环", BOTTOM)], ["锁相环", "锁向环"])
    visual, spoken = out["terms"]
    assert visual["reason"] == "body_only" and visual["subtitle"] == []
    assert spoken["reason"] == "overlay_only" and spoken["body"] == []
    assert spoken["overlay"][0]["box"] == list(BOTTOM)
    assert spoken["subtitle"][0]["text"] == cues[0]["text"]
    assert out["matching_text"] == []


@pytest.mark.parametrize("box", [BOTTOM, (0.12, 0.765, 0.85, 0.82)])
def test_burnt_in_speech_is_not_evidence_from_slide_content(box):
    out = evaluate(
        [cue(6000, 8000, "时间复杂度是线性的")], [("时间复杂度是线性的", box)], ["时间复杂度"]
    )
    assert out["matching_text"] == []
    assert out["reason"] == out["terms"][0]["reason"] == "overlay_only"
    assert out["terms"][0]["overlay"][0]["box"] == list(box)


def test_technical_tokens_match_width_and_case_but_not_substrings_of_longer_words():
    out = evaluate(
        [cue(5100, 6900, "输出 fft 之后再用 AI")], [("ＦＦＴ TRAIN", BODY)], ["fft", "ai"]
    )
    assert out["terms"][0]["reason"] == "matched_at_frame"
    assert out["terms"][1]["reason"] == "subtitle_only"
    assert len(out["matching_text"]) == 1


@pytest.mark.parametrize("text", ["那么我们来看一下", "的这个部分", "000012", "the", "这个", "……"])
def test_generic_or_numeric_overlaps_are_not_automatic_proof(text):
    assert not evaluate([cue(6000, 7000, text)], [(text, BODY)])["matching_text"]


@pytest.mark.parametrize("status", ["unavailable", "failed", "empty"])
def test_missing_ocr_never_discards_subtitle_or_reports_absence_as_refutation(status):
    out = evaluate([cue(6000, 7000, "采样率")], [], ["采样率"], status)
    assert out["ocr_status"] == status
    assert out["matching_text"] == []
    assert out["terms"][0]["subtitle"][0]["text"] == "采样率"
    assert not out["terms"][0]["body"] and not out["terms"][0]["overlay"]


def test_long_excerpts_are_bounded_around_actual_hits_and_do_not_return_all_ocr_lines():
    text = "填" * 260 + "抗混叠滤波器" + "补" * 300
    cues = [cue(4000 + i * 100, 4070 + i * 100, text) for i in range(48)]
    out = evaluate(cues, [(text, BODY)] * 8, ["抗混叠滤波器"])
    term = out["terms"][0]
    assert 0 < len(term["body"]) <= 2 and 0 < len(term["subtitle"]) <= 2
    for hit in term["body"] + term["subtitle"]:
        assert "抗混叠滤波器" in hit["text"] and len(hit["text"]) <= 68
    assert 0 < len(out["matching_text"]) <= 3
    assert len(str(out)) < 2200


def test_no_wrong_page_after_ocr_batch_shortfall():
    selection = Selection([SHOT, Pick(9100, 9000, 11000, ())], "slides", {})
    result = correlate(selection, [], [cue(9100, 9200, "测试")], terms=["测试"])
    assert [r["at_ms"] for r in result] == [6500, 9100]
    assert all(r["ocr_status"] == "unavailable" for r in result)
    assert not result[0]["terms"][0]["subtitle"] and result[1]["terms"][0]["subtitle"]


def test_terms_preserve_the_order_of_user_spellings_but_deduplicate_automatic_evidence():
    terms = ["FFT", "ＦＦＴ", "fft"]
    out = evaluate([cue(6000, 7000, "我们学习 fft")], [("FFT", BODY)], terms)
    assert [r["term"] for r in out["terms"]] == terms
    assert all(r["reason"] == "matched_at_frame" for r in out["terms"])
    assert len(out["matching_text"]) == 1


def test_full_length_term_is_not_cut_off_by_surrounding_excerpt():
    term = "抗混叠滤波器" * 10
    text = "前文" * 55 + term + "后文" * 20
    out = evaluate([cue(6000, 7000, text)], [(text, BODY)], [term])
    assert term in out["terms"][0]["body"][0]["text"]
    assert term in out["terms"][0]["subtitle"][0]["text"]


@pytest.mark.parametrize("first,separator", [(1, "．"), (14, "、"), (7, "."), (1, "，"), (1, ",")])
def test_numbered_slide_tail_stays_body_despite_overlay_and_ocr_order(first, separator):
    # Synthetic left-aligned rows. The last row lies in the usual lower-third band.
    lines = [
        (f"{first + i} {separator} 步骤", (0.066, 0.215 + i * 0.063, 0.5, 0.267 + i * 0.063))
        for i in range(9)
    ]
    tail = (0.067, 0.783, 0.681, 0.836)
    lines += [
        ("0", (0.658, 0.251, 0.673, 0.291)),
        ("口播字幕", BOTTOM),
        (f"{first + 9} {separator} 校验结果", tail),
    ]
    result = evaluate([cue(6000, 7000, "校验结果与口播字幕")], lines, ["校验结果", "口播字幕"])
    item, speech = result["terms"]
    assert item["reason"] == "matched_at_frame"
    assert item["body"][0]["box"] == list(tail)
    assert not item["overlay"]
    assert speech["reason"] == "overlay_only"
    assert [m["phrase"] for m in result["matching_text"]] == ["校验结果"]


@pytest.mark.parametrize(
    "label,box",
    [
        ("", (0.07, 0.78, 0.62, 0.83)),
        ("10.", (0.07, 0.78, 0.62, 0.83)),  # non-contiguous numbering
        ("3.", (0.28, 0.78, 0.72, 0.83)),  # centered subtitle, unlike the list margin
        ("3.", (0.07, 0.877, 0.62, 0.927)),  # vertical cadence changes
        ("3.", (0.07, 0.78, 0.62, 0.87)),  # much taller text
        ("3.14", (0.07, 0.78, 0.62, 0.83)),
    ],
)
def test_lower_third_requires_consistent_numbering_and_geometry(label, box):
    result = evaluate(
        [cue(6000, 7000, "口播字幕")],
        [
            ("1. 标题甲", (0.07, 0.66, 0.6, 0.71)),
            ("2. 标题乙", (0.07, 0.72, 0.6, 0.77)),
            (label + "口播字幕", box),
        ],
        ["口播字幕"],
    )
    assert result["terms"][0]["reason"] == "overlay_only"
    assert result["matching_text"] == []


@pytest.mark.parametrize("separator", ["，", ","])
def test_comma_followed_by_digits_is_not_a_numbered_tail(separator):
    result = evaluate(
        [cue(6000, 7000, "口播字幕")],
        [
            ("8,项目甲", (0.07, 0.66, 0.6, 0.71)),
            ("9，项目乙", (0.07, 0.72, 0.6, 0.77)),
            (f"10{separator}000口播字幕", (0.07, 0.78, 0.6, 0.83)),
        ],
        ["口播字幕"],
    )
    assert result["terms"][0]["reason"] == "overlay_only"
    assert not result["matching_text"]


def test_ordinal_pair_wholly_in_subtitle_band_remains_excluded():
    result = evaluate(
        [cue(6000, 7000, "口播字幕")],
        [
            ("1. 字幕", (0.07, 0.78, 0.68, 0.83)),
            ("2. 口播字幕", (0.07, 0.84, 0.68, 0.89)),
        ],
        ["口播字幕"],
    )
    assert result["terms"][0]["reason"] == "overlay_only"
    assert not result["matching_text"]
