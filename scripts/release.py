"""Check a GitHub Actions release candidate; only --publish may write."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path


def check_remote(repo, sha, tag):
    def api(path, *flags):
        return json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/{path}", *flags]))

    def entries(resource):
        pages = api(f"{resource}?per_page=100", "--paginate", "--slurp")
        for page in pages:
            yield from page

    # Never filter by success: a newer failed or pending run must block publication.
    query = f"branch=main&event=push&head_sha={sha}&per_page=1"
    runs = api(f"actions/workflows/ci.yml/runs?{query}")["workflow_runs"]
    expected = {
        "head_sha": sha,
        "head_branch": "main",
        "event": "push",
        "status": "completed",
        "conclusion": "success",
    }
    if not runs or any(runs[0].get(k) != v for k, v in expected.items()):
        raise SystemExit("Latest main push CI for this commit is missing or not successful")
    if any(item["name"] == tag for item in entries("tags")):
        raise SystemExit(f"Tag {tag} already exists")
    if any(
        item["tag_name"] == tag or item.get("name") == f"SuiBili {tag}"
        for item in entries("releases")
    ):
        raise SystemExit(f"Release {tag} already exists")
    if api("git/ref/heads/main")["object"]["sha"] != sha:
        raise SystemExit("main has moved")


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    env = os.environ
    if env["GITHUB_EVENT_NAME"] != "workflow_dispatch" or env["GITHUB_REF"] != "refs/heads/main":
        raise SystemExit("Run Release manually on main")
    version = env["VERSION"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit("Use a plain version such as 0.6.1")
    repo, sha, tag = env["GITHUB_REPOSITORY"], env["GITHUB_SHA"], f"v{version}"
    notes = "dist/notes.md"
    wheel = f"dist/suibili-{version}-py3-none-any.whl"
    tutorial = "dist/SuiBili-tutorial.md"
    if args.publish:
        for file in (notes, wheel, tutorial):
            path = Path(file)
            if not path.is_file() or not path.stat().st_size:
                raise SystemExit(f"Missing or empty release file: {path}")

    # Repeat under the publishing token, which can also see draft releases.
    check_remote(repo, sha, tag)
    if not args.publish:
        return

    # Create only: never adopt a tag that appeared between the check and this request.
    subprocess.run(
        [
            "gh",
            "api",
            f"repos/{repo}/git/refs",
            "--method",
            "POST",
            "-f",
            f"ref=refs/tags/{tag}",
            "-f",
            f"sha={sha}",
        ],
        check=True,
    )
    subprocess.run(
        [
            "gh",
            "release",
            "create",
            tag,
            "--repo",
            repo,
            "--verify-tag",
            "--title",
            f"SuiBili {tag}",
            "--notes-file",
            notes,
            wheel,
            tutorial,
        ],
        check=True,
    )


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            f"gh failed (exit {exc.returncode}); check the tag and any draft before retrying"
        ) from exc
