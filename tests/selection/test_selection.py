"""Synthetic page boundaries, transient overlays and moving footage. No network."""

import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from suibili.contracts import SuiError
from suibili.media.selection import select
from suibili.media.vision import Sample

BASE = 12345


def slide(n=0, caption=0):
    page = Image.new("RGB", (352, 198), "#f7fafb")
    draw = ImageDraw.Draw(page)
    for line in range(5):
        draw.text(
            (18, 12 + 22 * line),
            f"def lesson_{line}(x): return x + {line}",
            font=ImageFont.load_default(14),
            fill="#27343c",
        )
    if n:
        draw.text((18, 122), f"result = x ** {n}", font=ImageFont.load_default(15), fill="black")
    if caption:
        x = 25 + 17 * caption % 260
        draw.rectangle((x, 66, x + 6, 71), fill="red")
        draw.rectangle((312, 1, 345, 12), fill=("red" if caption % 2 else "black"))
        draw.rectangle((36, 167, 120 + (caption * 26 % 180), 190), fill="black")
        draw.text((47, 169), f"narration {caption:02}", fill="white")
    return page


def solid(color):
    return Image.new("RGB", (352, 198), color)


def choose(images, count=6, peaks=(), hits=(), hit_spans=None):
    samples = [Sample(BASE + i * 400, page) for i, page in enumerate(images)]
    result = select(
        samples,
        start_ms=BASE,
        end_ms=BASE + len(samples) * 400,
        count=count,
        peaks=list(peaks),
        hits=list(hits),
        hit_spans=hit_spans,
    )
    assert result.stats["samples"] == len(images)
    assert sum(
        result.stats[k] for k in ("filtered", "duplicates", "budget_dropped", "selected")
    ) == len(images)
    assert len(result.picks) == result.stats["selected"] <= count
    assert all(
        BASE <= p.start_ms <= p.at_ms < p.end_ms <= BASE + 400 * len(images) for p in result.picks
    )
    assert all(p.end_ms <= n.start_ms for p, n in zip(result.picks, result.picks[1:], strict=False))
    return result


def test_hold_collapses_captions_cursors_and_corner_badges():
    result = choose([slide(caption=i) for i in range(1, 32)])
    assert len(result.picks) == 1
    assert result.picks[0].start_ms == BASE and result.picks[0].end_ms == BASE + 31 * 400
    assert result.strategy == "slides"
    assert result.stats["duplicates"] == 30


def test_similar_slide_with_extra_code_is_new_not_cursor_noise():
    result = choose([slide(caption=i) for i in range(1, 7)] + [slide(12, i) for i in range(7, 13)])
    assert len(result.picks) == 2
    assert result.picks[0].at_ms < BASE + 2400 <= result.picks[1].at_ms


def test_bottom_code_reveal_at_paragraph_margin_survives_caption_mask():
    page = slide()
    extended = page.copy()
    ImageDraw.Draw(extended).text(
        (18, 165), "print(result + 1)", font=ImageFont.load_default(14), fill="black"
    )
    result = choose([page] * 6 + [extended] * 6)
    assert [(p.start_ms, p.end_ms) for p in result.picks] == [
        (BASE, BASE + 2400),
        (BASE + 2400, BASE + 4800),
    ]


def test_bottom_centered_caption_and_one_frame_overlay_do_not_split_hold():
    page = slide()
    centered = page.copy()
    transient = page.copy()
    for im, x in ((centered, 120), (transient, 18)):
        ImageDraw.Draw(im).text(
            (x, 165), "Narration here", font=ImageFont.load_default(14), fill="black"
        )
    result = choose([page] * 4 + [transient] + [centered] * 7)
    assert result.stats["scenes"] == 1
    assert result.picks[0].end_ms == BASE + 4800


def test_duplicate_reprise_does_not_widen_first_window():
    a, b = slide(), solid("navy")
    images = [a] * 5 + [b] * 4 + [a] * 8
    result = choose(images, hits=[BASE + 4800])
    assert len(result.picks) == 2
    assert result.picks[1].start_ms == BASE + 3600
    assert "keyword" in result.picks[1].reasons
    assert result.picks[1].at_ms == BASE + 4800


def test_transient_blank_and_dissolve_are_not_extra_scenes():
    a, b = slide(), solid("navy")
    result = choose(
        [a] * 8
        + [
            solid("black"),
            solid("white"),
            a.filter(ImageFilter.GaussianBlur(5)),
            Image.blend(a, b, 0.5),
        ]
        + [b] * 7
    )
    assert len(result.picks) == 2 and result.stats["filtered"] >= 2
    assert result.picks[0].at_ms < BASE + 3200
    assert result.picks[1].at_ms >= BASE + 4800


def test_keyword_precedes_peak_and_peak_precedes_undirected_choice():
    images = sum(([solid(c)] * 4 for c in ["red", "yellow", "blue", "green"]), [])
    peak, hit = BASE + 800, BASE + 3600
    result = choose(images, count=1, peaks=[peak], hits=[hit])
    assert result.picks[0].at_ms == hit and "keyword" in result.picks[0].reasons
    result = choose(images, count=1, peaks=[peak])
    assert result.picks[0].at_ms == peak and "danmaku" in result.picks[0].reasons


def test_keyword_span_can_cross_from_motion_to_a_stable_text_page():
    animation = []
    for i in range(10):
        image = solid("#339ece")
        ImageDraw.Draw(image).ellipse((56 + i * 9, 55, 99 + i * 9, 98), fill="#ffcc00")
        animation.append(image)
    cut = BASE + 4000
    lo, hi = cut - 1200, cut + 1000
    result = choose(
        animation + [slide()] * 22,
        count=1,
        peaks=[cut - 400],
        hits=[(lo + hi) // 2],
        hit_spans=[(lo, hi)],
    )
    pick = result.picks[0]
    assert cut <= pick.at_ms < hi
    assert "keyword" in pick.reasons and "stable" in pick.reasons


@pytest.mark.parametrize("tail", [0, 1, 59])
def test_keyword_span_does_not_bleed_across_tiny_overlap(tail):
    cut = BASE + 2800
    lo, hi = cut - 1500, cut + tail
    result = choose(
        [solid("navy")] * 7 + [slide()] * 9, count=1, hits=[(lo + hi) // 2], hit_spans=[(lo, hi)]
    )
    assert lo <= result.picks[0].at_ms < cut
    assert "keyword" in result.picks[0].reasons


def test_single_tiny_keyword_interval_between_scan_samples_stays_in_bounds():
    lo, hi = BASE + 140, BASE + 151
    result = choose([slide()] * 9, count=1, hits=[(lo + hi) // 2], hit_spans=[(lo, hi)])
    assert lo <= result.picks[0].at_ms < hi


@pytest.mark.parametrize("second_hit", [False, True])
def test_unsampled_interval_cannot_earn_keyword_or_hide_measured_hit(second_hit):
    samples = [Sample(BASE + i * 400, slide()) for i in range(6)]
    spans = [(BASE + 50, BASE + 400)]  # The right boundary is exclusive.
    if second_hit:
        spans.append((BASE + 795, BASE + 810))
    (pick,) = select(
        samples,
        start_ms=BASE,
        end_ms=BASE + 2400,
        count=1,
        peaks=[],
        hits=[(a + b) // 2 for a, b in spans],
        hit_spans=spans,
        allow_unsampled=False,
    ).picks
    assert pick.at_ms in {s.at_ms for s in samples}
    assert ("keyword" in pick.reasons) == second_hit
    if second_hit:
        assert pick.at_ms == BASE + 800


def test_no_anchor_moving_shots_cover_the_window():
    images = [solid((i * 6, 40, 250 - i * 6)) for i in range(40)]
    result = choose(images, count=4, hits=[0, BASE + 16000])
    assert len(result.picks) == 4
    assert result.picks[0].at_ms < BASE + 4000 and result.picks[-1].at_ms >= BASE + 12000
    assert result.strategy == "motion"
    assert not any("keyword" in p.reasons for p in result.picks)


def test_no_new_scene_on_flat_or_short_video():
    result = choose([solid("white")] * 6)
    assert len(result.picks) == 1
    sample = Sample(BASE, slide())
    assert (
        select([sample], start_ms=BASE, end_ms=BASE + 1, count=12, peaks=[], hits=[]).picks[0].at_ms
        == BASE
    )


def test_animation_between_held_pages_survives_but_does_not_fill_board():
    # Local motion in front of a persistent backdrop is not nine useless cuts.
    animation = []
    for i in range(9):
        image = solid("#339ece")
        draw = ImageDraw.Draw(image)
        draw.ellipse((75 + i * 9, 55, 118 + i * 9, 98), fill="#ffcc00")
        animation.append(image)
    result = choose([slide()] * 10 + animation + [slide(2)] * 10)
    assert len(result.picks) == 3
    pick = result.picks[1]
    assert "motion" in pick.reasons
    assert pick.start_ms == BASE + 4000 and pick.end_ms == BASE + 7600


def test_prefer_clean_body_frame_over_banner_occlusion():
    clean = slide()
    title = clean.copy()
    draw = ImageDraw.Draw(title)
    draw.rectangle((20, 162, 326, 188), fill="#111111")
    draw.text((40, 162), "DENSE BOTTOM SUBTITLES", font=ImageFont.load_default(20), fill="white")
    result = choose([title] * 3 + [clean] + [title] * 9)
    assert len(result.picks) == 1 and result.picks[0].at_ms == BASE + 1200


def test_sparse_equation_on_white_is_content_not_blank():
    equation = solid("white")
    ImageDraw.Draw(equation).text(
        (122, 80), "x = 42", font=ImageFont.load_default(20), fill="black"
    )
    result = choose([slide()] * 5 + [equation] * 6 + [solid("white")] * 3)
    assert len(result.picks) == 2
    assert BASE + 5 * 400 <= result.picks[1].at_ms < BASE + 11 * 400


def test_empty_invalid_bounds_and_invalid_budget_fail_explicitly():
    with pytest.raises(SuiError):
        select([], start_ms=BASE, end_ms=BASE + 1, count=1, peaks=[], hits=[])
    for count in (0, 13, True):
        with pytest.raises(SuiError, match="INVALID_REQUEST"):
            choose([slide()], count=count)
