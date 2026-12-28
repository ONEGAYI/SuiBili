"""CI and CD share the same offline changelog gate."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BODY = """可以直接下载 [教程](https://example.org/guide)。

### 新增

**离线阅读**（[#12](https://github.com/ONEGAYI/SuiBili/pull/12)）

- 新增命令行帮助。
- 可以导出教程。

### 修复

- 修复旧链接。

> 提示：升级后重启客户端。
"""
LOG = f"""# Changelog

面向用户的版本变更。

## Unreleased - 开发中

## [0.10.0] - 2026-12-28

{BODY}
## [0.9.1] - 2026-12-27

上一个版本。

### 改进

- 改进搜索。

<!-- 变更链接 -->
[0.10.0]: https://github.com/ONEGAYI/SuiBili/compare/v0.9.1...v0.10.0
[0.9.1]: https://github.com/ONEGAYI/SuiBili/commits/v0.9.1
"""
RELEASE = ("--release", "0.10.0", "--output", "dist/notes.md")


def run(root, *args):
    return subprocess.run(
        [sys.executable, ROOT / "scripts/changelog.py", *args],
        cwd=root,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )


def project(root, log=LOG):
    (root / "CHANGELOG.md").write_text(log, encoding="utf-8", newline="\r\n")
    (root / "pyproject.toml").write_text('[project]\nversion = "0.10.0"\n', encoding="utf-8")


def test_release_exports_only_the_latest_body(tmp_path):
    project(tmp_path)
    result = run(tmp_path, *RELEASE)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "dist/notes.md").read_bytes() == BODY.encode()


def test_repository_changelog():
    result = run(ROOT)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "args",
    [
        ("--output", "dist/notes.md"),
        ("--release", "0.10.0"),
        ("--release", "0.9.1", "--output", "dist/notes.md"),
        ("--release", "v0.10.0", "--output", "dist/notes.md"),
    ],
)
def test_only_export_the_requested_current_version(tmp_path, args):
    project(tmp_path)
    result = run(tmp_path, *args)
    assert result.returncode != 0 and "--release" in result.stderr
    assert not (tmp_path / "dist/notes.md").exists()


def test_latest_version_must_match_pyproject_even_in_ci(tmp_path):
    project(tmp_path, LOG.replace("0.10.0", "0.10.1"))
    result = run(tmp_path)
    assert result.returncode != 0 and "pyproject.toml" in result.stderr


def test_only_ci_accepts_unreleased_changes(tmp_path):
    project(tmp_path, LOG.replace("开发中", "开发中\n\n### 改进\n\n- 开发中的变更。"))
    check = run(tmp_path)
    assert check.returncode == 0, check.stderr
    release = run(tmp_path, *RELEASE)
    assert release.returncode != 0 and "Unreleased" in release.stderr
    assert not (tmp_path / "dist/notes.md").exists()


def test_ci_does_not_ignore_invalid_unreleased_changes(tmp_path):
    project(tmp_path, LOG.replace("开发中", "开发中\n\n### 改进\n\n自由文本"))
    check = run(tmp_path)
    assert check.returncode != 0 and "Unreleased" in check.stderr


@pytest.mark.parametrize("link", ["[旧版][0.9.1]", "[0.9.1]", "[#12]"])
def test_notes_cannot_depend_on_external_link_definitions(tmp_path, link):
    project(tmp_path, LOG.replace("旧链接", link))
    result = run(tmp_path, *RELEASE)
    assert result.returncode != 0 and "内联链接" in result.stderr
    assert not (tmp_path / "dist/notes.md").exists()


def test_same_day_release_and_code_literals_are_valid(tmp_path):
    body = BODY.replace(
        "旧链接", "代码示例 `values[0][1]`、`[#1](`、`- - -` 和 [示例](https://example.org/a(b))"
    )
    project(tmp_path, LOG.replace("2026-12-27", "2026-12-28").replace(BODY, body))
    result = run(tmp_path, *RELEASE)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "dist/notes.md").read_bytes() == body.encode()


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("面向用户的版本变更。", "~~~md"),
        (BODY.splitlines()[0], "```md"),
        ("- 修复旧链接。", "- - -"),
        ("- 修复旧链接。", "- ---"),
        ("旧链接", "[#1](https://github.com/ONEGAYI/SuiBili/pull/1"),
        (
            "旧链接",
            "[修复 #1](https://github.com/ONEGAYI/SuiBili/pull/1 和 [另一项](https://example.org)",
        ),
    ],
)
def test_broken_markdown_blocks_ci_and_release(tmp_path, before, after):
    assert before in LOG
    project(tmp_path, LOG.replace(before, after))
    for args in ((), RELEASE):
        result = run(tmp_path, *args)
        assert result.returncode != 0 and "CHANGELOG.md:" in result.stderr
    assert not (tmp_path / "dist/notes.md").exists()


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("# Changelog", "# Changes"),
        ("面向用户的版本变更。", ""),
        ("面向用户的版本变更。", "# Changelog"),
        ("## Unreleased - 开发中", "## 开发中"),
        ("## Unreleased - 开发中", ""),
        ("## [0.10.0]", "## 0.11.0 - 2026-12-29\n\n## [0.10.0]"),
        ("2026-12-28", "2026-02-29"),
        ("2026-12-28", "20261228"),
        ("2026-12-27", "2026-12-29"),
        ("## [0.9.1]", "## 0.9.1"),
        ("0.9.1", "0.09.1"),
        ("0.9.1", "0.10.0"),
        ("0.9.1", "0.11.0"),
        (BODY, ""),
        (BODY, "只有摘要。\n"),
        (BODY.splitlines()[0], ""),
        (BODY.splitlines()[0], "### 未知"),
        (BODY.splitlines()[0], "<!-- 草稿 -->"),
        (BODY.splitlines()[0], "---"),
        ("### 新增", "### 其他"),
        ("### 修复", "### 新增"),
        ("### 新增", "### 改进\n\n- 乱序。\n\n### 新增"),
        ("**离线阅读**", "** **"),
        ("**离线阅读**", "**离线阅读"),
        ("**离线阅读**", "**无条目**\n\n**离线阅读**"),
        ("- 修复旧链接。", ""),
        ("- 修复旧链接。", "-  "),
        ("- 修复旧链接。", "- 修复旧链接。\n\n**无条目**"),
        ("- 修复旧链接。", "#### 修复旧链接"),
        ("- 修复旧链接。", "- 修复旧链接。\n\n[0.9.1]: https://example.org"),
        ("- 修复旧链接。", "> 提前出现的提示。\n\n- 修复旧链接。"),
        ("> 提示：升级后重启客户端。", "> "),
        ("上一个版本。", ""),
        ("- 改进搜索。", "* 历史条目也要检查。"),
        ("<!-- 变更链接 -->", ""),
        ("compare/v0.9.1", "compare/v0.9.0"),
        ("commits/v0.9.1", "commits/v0.10.0"),
        ("commits/v0.9.1", "commits/v0.9.1\n\n漏进来的旧版文字。"),
    ],
)
def test_invalid_log_blocks_export(tmp_path, before, after):
    assert before in LOG
    project(tmp_path, LOG.replace(before, after))
    result = run(tmp_path, *RELEASE)
    assert result.returncode != 0 and "CHANGELOG.md:" in result.stderr
    assert "Traceback" not in result.stderr
    assert not (tmp_path / "dist/notes.md").exists()
