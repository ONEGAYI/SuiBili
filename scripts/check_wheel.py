"""Check the release wheel against this checkout; --smoke probes its clean venv offline."""

import argparse
import asyncio
import configparser
import csv
import json
import os
import socket
import subprocess
import sys
import sysconfig
import tomllib
from email.parser import BytesHeaderParser
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def check_archive(path: Path, *, installed: bool = False) -> tuple[str, str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    version = project["version"]
    stem = f"suibili-{version}"
    info = f"{stem}.dist-info"
    require(path.name == f"{stem}-py3-none-any.whl", f"expected {stem}-py3-none-any.whl")

    # Only runtime code, explicit shipped resources and setuptools metadata.
    sources = {p.relative_to(SRC).as_posix(): p for p in (SRC / "suibili").rglob("*.py")}
    for name in (
        "suibili/tutorial.md",
        "suibili/media/ocr_win.ps1",
        "suibili/desktop/index.html",
        "suibili/desktop/THIRD_PARTY.md",
    ):
        sources[name] = SRC / name
    sources[f"{info}/licenses/LICENSE"] = ROOT / "LICENSE"
    required = sources.keys() | {
        f"{info}/METADATA",
        f"{info}/WHEEL",
        f"{info}/RECORD",
        f"{info}/entry_points.txt",
    }
    with ZipFile(path) as archive:
        names = set(archive.namelist())
        require(len(names) == len(archive.infolist()), "duplicate wheel members")
        require(not required - names, f"missing: {sorted(required - names)}")
        extra = names - required - {f"{info}/top_level.txt"}
        require(not extra, f"unexpected: {sorted(extra)}")
        record = csv.reader(archive.read(f"{info}/RECORD").decode().splitlines())
        require(sorted(row[0] for row in record) == sorted(names), f"invalid {info}/RECORD")

        headers = BytesHeaderParser()
        metadata = headers.parsebytes(archive.read(f"{info}/METADATA"))
        require(
            metadata["Name"] == "suibili"
            and metadata["Version"] == version
            and metadata["Requires-Python"] == project["requires-python"],
            f"wrong project, version or Python requirement in {info}/METADATA",
        )
        wheel = headers.parsebytes(archive.read(f"{info}/WHEEL"))
        require(
            wheel["Root-Is-Purelib"] == "true" and wheel.get_all("Tag") == ["py3-none-any"],
            f"expected a universal wheel in {info}/WHEEL",
        )
        entries = configparser.ConfigParser(interpolation=None)
        entries.optionxform = str
        entries.read_string(archive.read(f"{info}/entry_points.txt").decode())
        require(
            entries.sections() == ["console_scripts"]
            and dict(entries["console_scripts"]) == project["scripts"],
            f"wrong console scripts in {info}/entry_points.txt",
        )

        if installed:
            require(sys.prefix != sys.base_prefix, "install the wheel in a clean venv first")
            site = Path(sysconfig.get_path("purelib"))
        for name, source in sources.items():
            data = archive.read(name)
            # Windows may check out CRLF while the single release wheel was built on Linux.
            require(
                data.replace(b"\r\n", b"\n") == source.read_bytes().replace(b"\r\n", b"\n"),
                f"stale wheel member: {name}",
            )
            if installed and name.startswith("suibili/"):
                target = site / name
                require(target.is_file() and target.read_bytes() == data, f"wrong install: {name}")
        return version, archive.read("suibili/tutorial.md").decode().replace("\r\n", "\n")


def launcher(name: str) -> str:
    suffix = ".exe" if os.name == "nt" else ""
    return str(Path(sysconfig.get_path("scripts")) / (name + suffix))


async def check_stdio(cwd: Path, env: dict[str, str], version: str, tutorial: str, layout: str):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server = StdioServerParameters(command=launcher("suibili-mcp"), cwd=cwd, env=env)
    async with (
        asyncio.timeout(45),
        stdio_client(server) as (reader, writer),
        ClientSession(reader, writer) as client,
    ):
        await client.initialize()
        tools = {tool.name for tool in (await client.list_tools()).tools}
        expected = {
            "bili_help",
            "bili_status",
            "bili_doctor",
            "bili_video",
            "bili_list",
            "bili_extract",
            "bili_search",
            "bili_search_uploaders",
            "bili_covers",
            "bili_comments",
            "bili_danmaku",
            "bili_media",
            "bili_transcribe",
            "bili_note",
            "bili_find",
        }
        require(tools == expected, f"unexpected MCP tools: {sorted(tools ^ expected)}")
        doctor = (await client.call_tool("bili_doctor", {})).structuredContent
        require(doctor["version"] == version and "providers" not in doctor["asr"], "bili_doctor")
        require(doctor.get("web", {}).get("available"), "stdio did not start the owner console")
        guide = (await client.call_tool("bili_help", {"topic": "all"})).structuredContent
        require(guide["markdown"] == tutorial, "bili_help differs from wheel")
        resources = {str(r.uri): r for r in (await client.list_resources()).resources}
        for topic, text in (("tutorial", tutorial), ("layout", layout)):
            uri = f"suibili://guide/{topic}"
            require(uri in resources and resources[uri].mimeType == "text/markdown", uri)
            content = (await client.read_resource(resources[uri].uri)).contents
            require(len(content) == 1 and content[0].text == text, f"wrong contents: {uri}")


def run_commands(cwd: Path, version: str, tutorial: str) -> None:
    # Use only the MCP SDK's safe process environment, not PYTHONPATH or account grants.
    from mcp.client.stdio import get_default_environment

    env = get_default_environment()
    profile = cwd / "home"
    profile.mkdir(mode=0o700)
    # Do not occupy or depend on the user's normal loopback port.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (profile / "config.toml").write_text(f"[review]\nport = {port}\n", "utf-8")
    env.update(SUIBILI_HOME=str(profile), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")

    def cli(*args: str) -> str:
        return subprocess.run(
            [launcher("suibili"), *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            encoding="utf-8",
            check=True,
            timeout=30,
        ).stdout

    require(cli("--version").strip() == version, "wrong CLI version")
    doctor = json.loads(cli("doctor"))
    require(doctor["version"] == version and doctor["asr"]["enabled"] is False, "CLI doctor")
    if os.name == "nt":
        desk = json.loads(cli("desk", "check"))
        require(desk["ready"] and desk["writes_enabled"] is False, "installed desktop")
    cli("help", "--export", "tutorial.md")
    require((cwd / "tutorial.md").read_bytes() == tutorial.encode(), "wrong CLI tutorial export")
    layout = cli("help", "layout")
    require(layout.startswith("## layout ") and layout in tutorial, "wrong layout chapter")
    try:
        # Some Windows MCP clients own a kill-on-close job. Exercise reuse of a
        # separately launched owner process there, and automatic startup on Linux.
        if os.name == "nt":
            ready = json.loads(cli("desk", "web"))
            require(ready.get("url") == f"http://127.0.0.1:{port}/", "CLI web address")
        asyncio.run(check_stdio(cwd, env, version, tutorial, layout))
    finally:
        # The owner console deliberately outlives the stdio client. Release the
        # test home's Windows locks even if a subsequent resource check failed.
        cli("desk", "web-stop")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--smoke", action="store_true", help="also run installed CLI and MCP")
    args = parser.parse_args()
    version, tutorial = check_archive(args.wheel, installed=args.smoke)
    print(f"SuiBili {version} wheel OK")
    if args.smoke:
        with TemporaryDirectory(prefix="suibili-smoke-") as directory:
            cwd = Path(directory).resolve()
            require(not cwd.is_relative_to(ROOT), "smoke requires a temp dir outside the checkout")
            run_commands(cwd, version, tutorial)
        print("CLI, stdio tools and tutorial resources OK")


if __name__ == "__main__":
    try:
        main()
    except (BadZipFile, OSError, ValueError, configparser.Error, subprocess.SubprocessError) as exc:
        sys.exit(f"wheel check failed: {exc}")
