"""Validate SuiBili's CHANGELOG.md and export the latest GitHub Release notes."""

import argparse
import re
import tomllib
from datetime import date
from pathlib import Path

REPOSITORY = "https://github.com/ONEGAYI/SuiBili"
PART = r"(?:0|[1-9][0-9]*)"
HEADER = re.compile(rf"## \[({PART}\.{PART}\.{PART})\]" r" - (\d{4}-\d{2}-\d{2})")
TOPIC = re.compile(r"\*\*[^*\s](?:[^*\n]*[^*\s])?\*\*(?:（\[[^\]\n]+\]\(https://[^)\s]+\)）)?")
REFERENCE = re.compile(r"\[[^][\n]+\]\[[^][\n]*\]|\[(?:#\d+|\d+\.\d+\.\d+)\](?!\()")
UNCLOSED_LINK = re.compile(r"\]\((?![^][\n]+\))")
THEMATIC_BREAK = re.compile(r"([-*_])(?:[ \t]*\1){2,}[ \t]*")


def is_paragraph(text: str) -> bool:
    lines = text.strip("\n").splitlines()
    for line in lines:
        if not line.strip() or re.match(r"\s*(?:#|>|\*\*|[-+*](?:\s|$)|\[.+\]:)", line):
            return False
        if re.match(r"\s*(?:`{3,}[^`]*$|~{3,})", line) or THEMATIC_BREAK.fullmatch(line.strip()):
            return False
    return bool(lines)


def check_items(label: str, text: str) -> None:
    # 一个分类可以直接列条目，也可以拆成若干「主题行 + 条目」。
    needs_list = True
    for i, block in enumerate(re.split(r"\n[ \t]*\n+", text.strip("\n"))):
        if TOPIC.fullmatch(block) and (not i or not needs_list):
            needs_list = True
        elif all(
            re.fullmatch(r"- \S.*", line) and not THEMATIC_BREAK.fullmatch(line)
            for line in block.split("\n")
        ):
            needs_list = False
        else:
            raise ValueError(f"{label}：应为独立的粗体主题行或非空的 - 列表")
    if needs_list:
        raise ValueError(f"{label}：主题后缺少条目")


def check_body(version: str, body: str) -> None:
    # 发布页不含文末链接定义。忽略行内代码，避免误判数组下标。
    prose = re.sub(r"`[^`\n]*`", "", body)
    if REFERENCE.search(prose) or UNCLOSED_LINK.search(prose):
        raise ValueError(f"{version}：发布说明请使用完整的 Markdown 内联链接")
    changes, marker, note = body.strip("\n").partition("\n> ")
    if marker and not re.fullmatch(r"\S.*(?:\n> \S.*)*", note):
        raise ValueError(f"{version}：> 提示必须非空并放在本版末尾")
    summary, *categories = re.split(r"(?=^### )", changes, flags=re.MULTILINE)
    if version == "Unreleased":
        if summary.strip():
            raise ValueError("Unreleased：待发布条目应从分类标题开始")
    elif not is_paragraph(summary):
        raise ValueError(f"{version}：分类前应有一段非空摘要")
    if not categories:
        raise ValueError(f"{version}：缺少变更分类")
    remaining = ["### 新增", "### 改进", "### 修复"]
    for category in categories:
        heading, _, content = category.partition("\n")
        if heading not in remaining:
            raise ValueError(f"{version}：按新增、改进、修复的顺序列出分类，不可重复：{heading}")
        remaining = remaining[remaining.index(heading) + 1 :]
        check_items(f"{version} {heading}", content)


def check_links(footer: str, versions: list[str]) -> None:
    links = [line for line in footer.split("\n") if line]
    if len(links) != len(versions):
        raise ValueError("底部变更链接必须与正式版本一一对应")
    for i, version in enumerate(versions):
        target = f"commits/v{version}"
        if i + 1 < len(versions):
            target = f"compare/v{versions[i + 1]}...v{version}"
        expected = f"[{version}]: {REPOSITORY}/{target}"
        if links[i] != expected:
            raise ValueError(f"变更链接应为 {expected}")


def version_key(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def latest_body(text: str, project_version: str, release: str | None) -> str:
    entries, marker, links = text.partition("\n<!-- 变更链接 -->\n")
    if not marker:
        raise ValueError("底部缺少 <!-- 变更链接 -->")
    intro, *sections = re.split(r"(?=^## )", entries, flags=re.MULTILINE)
    title, _, description = intro.partition("\n")
    if title != "# Changelog" or not is_paragraph(description):
        raise ValueError("开头应为 # Changelog 和简介")
    if "<!--" in entries:
        raise ValueError("变更链接区之前不应有 HTML 注释")
    if len(sections) < 2:
        raise ValueError("必须包含 Unreleased 和至少一个正式版本")
    development, *releases = sections
    header, _, pending = development.partition("\n")
    if header != "## Unreleased - 开发中":
        raise ValueError("简介后应为 ## Unreleased - 开发中")
    if pending.strip():
        if release is not None:
            raise ValueError("发布前请将 Unreleased 条目移入正式版本段")
        check_body("Unreleased", pending)

    versions: list[str] = []
    previous_date = date.max
    for section in releases:
        header, _, body = section.partition("\n")
        match = HEADER.fullmatch(header)
        if not match:
            raise ValueError(f"版本标题应为 ## [X.Y.Z] - YYYY-MM-DD：{header}")
        version, day = match.groups()
        try:
            published = date.fromisoformat(day)
        except ValueError as exc:
            raise ValueError(f"{version}：日期 {day} 无效") from exc
        if versions and version_key(version) >= version_key(versions[-1]):
            raise ValueError(f"{version}：版本号须从新到旧且不可重复")
        if published > previous_date:
            raise ValueError(f"{version}：日期不能晚于上一段")
        check_body(version, body)
        versions.append(version)
        previous_date = published

    check_links(links, versions)
    if versions[0] != project_version:
        raise ValueError(f"最新版本必须与 pyproject.toml 的 {project_version} 一致")
    if release is not None and release != project_version:
        raise ValueError(f"--release 必须是 {project_version}")
    return releases[0].partition("\n")[2].strip("\n") + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--release")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if (args.release is None) != (args.output is None):
        parser.error("--release 和 --output 必须同时使用")
    try:
        with Path("pyproject.toml").open("rb") as file:
            version = tomllib.load(file)["project"]["version"]
        notes = latest_body(Path("CHANGELOG.md").read_text(encoding="utf-8"), version, args.release)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(notes, encoding="utf-8", newline="\n")
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(f"CHANGELOG.md: {exc}")


if __name__ == "__main__":
    main()
