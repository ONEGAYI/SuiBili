"""Release gates run offline; no GitHub credentials or release operations."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
RELEASE = ROOT / "scripts/release.py"
SHA = "a" * 40
REPO = "example/SuiBili"
BASE = f"repos/{REPO}"
CI = f"{BASE}/actions/workflows/ci.yml/runs?branch=main&event=push&head_sha={SHA}&per_page=1"
HEAD = f"{BASE}/git/ref/heads/main"
TAGS = f"{BASE}/tags?per_page=100"
RELEASES = f"{BASE}/releases?per_page=100"
WHEEL = "dist/suibili-0.6.1-py3-none-any.whl"
TUTORIAL = "dist/SuiBili-tutorial.md"
NOTES = "dist/notes.md"


def test_ci_checks_changelog_and_release_scripts_on_the_existing_matrix():
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "- run: python scripts/changelog.py\n" in ci
    assert "- run: uv run --frozen ruff check src tests scripts\n" in ci
    assert "- run: uv run --frozen pytest -q\n" in ci
    assert "os: [ubuntu-latest, windows-latest]" in ci
    assert 'python-version: ["3.11", "3.12", "3.13"]' in ci


def test_manual_release_builds_once_and_only_publishes_the_smoked_artifact():
    workflow = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    header, jobs = workflow.split("\njobs:\n")
    build, rest = jobs.split("\n  smoke:\n")
    smoke, publish = rest.split("\n  publish:\n")
    assert "on:\n  workflow_dispatch:\n    inputs:\n      version:" in header
    assert "VERSION: ${{ inputs.version }}" in header and workflow.count("inputs.version") == 1
    assert "cancel-in-progress: false" in header
    assert workflow.count(": write") == 1 and "contents: write" in publish
    assert "needs: [build, smoke]" in publish and "github.ref == 'refs/heads/main'" in publish
    assert "continue-on-error" not in workflow
    assert "python -I scripts/release.py\n" in build
    assert 'scripts/changelog.py --release "$VERSION" --output dist/notes.md' in build
    assert workflow.count("uv build --wheel") == 1
    assert build.index("uv build --wheel") < build.index("scripts/check_wheel.py dist/*.whl")
    assert build.index("pip install dist/*.whl") < build.index(
        ".venv/bin/suibili help --export dist/SuiBili-tutorial.md"
    )
    assert "actions/upload-artifact@" in build
    assert "os: [ubuntu-latest, windows-latest]" in smoke
    assert "needs: build" in smoke and "GH_TOKEN" not in smoke
    assert smoke.index("pip install dist/*.whl") < smoke.index(
        "scripts/check_wheel.py dist/*.whl --smoke"
    )
    for job in (smoke, publish):
        assert "actions/download-artifact@" in job
        assert "artifact-ids: ${{ needs.build.outputs.artifact_id }}" in job
    assert "scripts/release.py --publish" in publish


@pytest.fixture
def github(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("VERSION", "0.6.1")
    run = {
        "head_sha": SHA,
        "head_branch": "main",
        "event": "push",
        "status": "completed",
        "conclusion": "success",
    }
    responses = {
        CI: {"workflow_runs": [run]},
        HEAD: {"object": {"sha": SHA}},
        TAGS: [[]],
        RELEASES: [[]],
    }
    calls = []

    def fake_run(args, *, check, **kwargs):
        assert check and args[0] == "gh" and not kwargs.get("shell")
        calls.append(args)
        if isinstance(responses.get(args[2]), subprocess.CalledProcessError):
            raise responses[args[2]]
        if args[1] == "api" and "POST" not in args:
            if args[2] in (TAGS, RELEASES):
                assert "--paginate" in args and "--slurp" in args
            return subprocess.CompletedProcess(args, 0, json.dumps(responses[args[2]]).encode())
        return subprocess.CompletedProcess(args, 0)

    def dispatch(*args):
        monkeypatch.setattr(sys, "argv", [str(RELEASE), *args])
        runpy.run_path(str(RELEASE), run_name="__main__")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return dispatch, responses, calls


def test_preflight_only_reads_push_ci_main_and_name_availability(github):
    dispatch, responses, calls = github
    dispatch()
    assert {args[2] for args in calls} == set(responses)
    assert all(args[:2] == ["gh", "api"] and "POST" not in args for args in calls)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("GITHUB_EVENT_NAME", "push"),
        ("GITHUB_REF", "refs/tags/main"),
        ("GITHUB_REF", "refs/heads/dev"),
        ("VERSION", "v0.6.1"),
        ("VERSION", "0.6.1\n"),
        ("VERSION", "0.6.1; echo injected"),
    ],
)
def test_only_manual_main_and_plain_version_reach_github(github, monkeypatch, key, value):
    dispatch, _, calls = github
    monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit):
        dispatch()
    assert not calls


@pytest.mark.parametrize(
    "change",
    [
        {"head_sha": "b" * 40},
        {"event": "pull_request"},
        {"head_branch": "dev"},
        {"conclusion": "failure"},
        {"status": "in_progress"},
        None,
    ],
)
def test_only_latest_successful_main_push_for_this_sha_is_accepted(github, change):
    dispatch, responses, _ = github
    runs = responses[CI]["workflow_runs"]
    if change:
        runs.insert(0, runs[0] | change)
    else:
        runs.clear()
    with pytest.raises(SystemExit, match="CI"):
        dispatch()


@pytest.mark.parametrize(
    ("endpoint", "conflict"),
    [
        (TAGS, {"name": "v0.6.1"}),
        (RELEASES, {"tag_name": "v0.6.1", "draft": False}),
        (RELEASES, {"tag_name": "v0.6.1", "draft": True}),
        (RELEASES, {"tag_name": "another", "name": "SuiBili v0.6.1", "draft": True}),
    ],
)
def test_name_conflict_on_later_page_blocks_release(github, endpoint, conflict):
    dispatch, responses, _ = github
    responses[endpoint].append([conflict])
    with pytest.raises(SystemExit, match="already exists"):
        dispatch()


@pytest.fixture
def candidate(github):
    Path("dist").mkdir()
    for path in (WHEEL, TUTORIAL, NOTES, "dist/not-an-asset.log"):
        Path(path).write_bytes(b"test")
    return github


def test_publish_rechecks_then_creates_only_the_exact_tag_notes_and_assets(candidate):
    dispatch, responses, calls = candidate
    dispatch("--publish")
    assert {args[2] for args in calls[:-2]} == set(responses)
    assert calls[-3] == ["gh", "api", HEAD]
    assert calls[-2] == [
        "gh",
        "api",
        f"{BASE}/git/refs",
        "--method",
        "POST",
        "-f",
        "ref=refs/tags/v0.6.1",
        "-f",
        f"sha={SHA}",
    ]
    assert calls[-1] == [
        "gh",
        "release",
        "create",
        "v0.6.1",
        "--repo",
        REPO,
        "--verify-tag",
        "--title",
        "SuiBili v0.6.1",
        "--notes-file",
        NOTES,
        WHEEL,
        TUTORIAL,
    ]


@pytest.mark.parametrize("reason", ["moved", "draft", "missing_asset", "empty_notes"])
def test_failed_final_check_makes_no_writes(candidate, reason):
    dispatch, responses, calls = candidate
    if reason == "moved":
        responses[HEAD]["object"]["sha"] = "c" * 40
    elif reason == "draft":
        responses[RELEASES].append([{"tag_name": "v0.6.1", "draft": True}])
    elif reason == "missing_asset":
        Path(TUTORIAL).unlink()
    else:
        Path(NOTES).write_bytes(b"")
    with pytest.raises(SystemExit):
        dispatch("--publish")
    assert all(args[:2] == ["gh", "api"] and "POST" not in args for args in calls)


@pytest.mark.parametrize("failed_request", [RELEASES, f"{BASE}/git/refs"])
def test_api_error_or_racing_tag_creation_stops_publication(candidate, failed_request):
    dispatch, responses, calls = candidate
    responses[failed_request] = subprocess.CalledProcessError(1, ["gh", "api", failed_request])
    with pytest.raises(SystemExit, match="gh failed"):
        dispatch("--publish")
    assert calls[-1][2] == failed_request
    assert not any(args[1] == "release" for args in calls)
