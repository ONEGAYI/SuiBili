"""Render a portable video note. Only Note.jump and Frame.image supply destinations."""

import re

from . import Frame, Note

_SOURCE = {"manual": "人工字幕", "platform_ai": "B 站 AI 字幕", "asr": "语音识别转写"}
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_ESCAPES = str.maketrans({c: f"&#{ord(c)};" for c in "\\&<>`*_[]$~^%#|@="})


def _plain(text: str) -> str:
    return " ".join(_CONTROLS.sub(" ", text).split())


def _inline(text: str) -> str:
    # No untrusted field may start a block, close a link or trigger an embed.
    value = _plain(text).translate(_ESCAPES)
    if re.match(r"^[-+]|^[0-9]{1,9}[.)](?: |$)", value):
        value = f"&#{ord(value[0])};" + value[1:]
    value = re.sub(r"(?i)(?<=[a-z]):(?=\S)", "&#58;", value)
    return re.sub(r"(?i)(?<=www)\.", "&#46;", value)


def _time(ms: int) -> str:
    seconds, fraction = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    clock = f"{hours:02}:" if hours else ""
    clock += f"{minutes:02}:{seconds:02}"
    return f"{clock}.{fraction:03}" if fraction else clock


def _jump(note: Note, ms: int) -> str:
    return f"[{_time(ms)}]({note.jump(ms)})"


def _evidence(frame: Frame, *, annotated: bool) -> str:
    # Keep temporal coincidence separate from a phrase elsewhere on that slide.
    labels = []
    seen = set()
    for label, phrases in (("同帧", frame.same_frame), ("同场景", frame.same_scene)):
        words = []
        for phrase in phrases:
            word = _inline(phrase)
            if word and word not in seen:
                seen.add(word)
                words.append(word)
        if words:
            labels.append(f"**{label}**：" + "、".join(words))
    if labels or annotated:
        return "　·　".join(labels)
    # A short fallback gives unannotated slides a searchable caption. The
    # complete OCR remains available to the local index, not the rendered page.
    snippet = "　".join(dict.fromkeys(s for line in frame.body if (s := _plain(line))))
    if len(snippet) > 80:
        snippet = snippet[:79] + "…"
    return f"画面文字（OCR）：{_inline(snippet)}" if snippet else ""


def _outline(note: Note, titles: dict[int, str]) -> str:
    lines, row = [], []
    width = 0
    for at, title in titles.items():
        if row and (len(row) == 3 or width + len(title) > 36):
            lines.append("　·　".join(row))
            row, width = [], 0
        row.append(f"[{_inline(title)}]({note.jump(at)})")
        width += len(title) + 3
    lines.append("　·　".join(row))
    return "  \n".join(lines)


def _story(note: Note, blocks: list[str]) -> None:
    points = sorted(note.points, key=lambda point: point.at_ms)
    frames = sorted(note.frames, key=lambda frame: frame.at_ms)
    if not frames:
        if points:
            blocks.append("## 批注")
            blocks.extend(f"{_jump(note, p.at_ms)} {_inline(p.text)}" for p in points)
        return

    blocks.append("## 关键画面")
    grouped: dict[int, list[str]] = {f.at_ms: [] for f in frames}
    titles = {}
    for point in points:
        at = min(grouped, key=lambda ms: abs(ms - point.at_ms))
        text = point.text
        if at == point.at_ms and at not in titles:
            title, _, body = _plain(text).partition("｜")
            if 1 <= len(title.strip()) <= 32 and body.strip():
                titles[at] = title.strip()
                text = body.strip()
        link = "" if point.at_ms == at else _jump(note, point.at_ms) + " "
        grouped[at].append(link + _inline(text))
    if len(titles) >= 3:
        blocks.append(_outline(note, titles))
    for frame in frames:
        at = frame.at_ms
        label = " " + _inline(titles[at]) if at in titles else ""
        blocks.append(f"### {_jump(note, at)}{label}")
        blocks.extend(grouped[at])
        alt = f"P{note.page} · {_time(at)}"
        blocks.append(f"[![{alt}]({frame.image})]({note.jump(at)})")
        evidence = _evidence(frame, annotated=bool(grouped[at]))
        if evidence:
            blocks.append(evidence)


def _transcript(note: Note, blocks: list[str], source: str) -> None:
    blocks.append("## 逐句字幕" + (f" · {source}" if source else ""))
    paragraph = []
    end, length = 0, 0
    for cue in sorted(note.cues, key=lambda item: item.start_ms):
        if paragraph and (cue.start_ms - end >= 1800 or len(paragraph) >= 5 or length >= 100):
            blocks.append("  \n".join(paragraph))
            paragraph.clear()
            length = 0
        paragraph.append(f"{_jump(note, cue.start_ms)} {_inline(cue.text)}")
        end = cue.end_ms
        length += len(cue.text)
    blocks.append("  \n".join(paragraph))


def render(note: Note) -> str:
    """Create plain Markdown; no front matter, external assets or file access."""
    title = _inline(note.title) or note.bvid
    metadata = []
    if author := _inline(note.uploader):
        metadata.append(f"UP 主：{author}")
    part = _inline(note.part_title)
    label = f"B 站 · P{note.page}"
    if part and part != title:
        label += f" · {part}"
    metadata.append(f"[{label}]({note.jump(note.start_ms)})")
    metadata.append(f"{_time(note.start_ms)}–{_time(note.end_ms)}")
    source = _SOURCE.get(note.source, "")
    if language := _inline(note.language or ""):
        source = f"{source}（{language}）" if source else language
    if source and not note.cues:
        metadata.append(source)
    blocks = [f"# {title}", "　·　".join(metadata)]
    if lead := _inline(note.lead):
        blocks.append(f"> {lead}")
    _story(note, blocks)
    if note.cues:
        _transcript(note, blocks, source)
    return "\n\n".join(blocks) + "\n"
