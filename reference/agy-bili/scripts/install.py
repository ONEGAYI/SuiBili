#!/usr/bin/env python3
"""Cross-platform installer for the agy-bili Antigravity plugin."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PLUGIN_DIR = Path.home() / ".gemini" / "config" / "plugins" / "agy-bili"
COPY_ITEMS = [
    "plugin.json",
    "README.md",
    "LICENSE",
    "pyproject.toml",
    "assets",
    "skills",
    "rules",
    "sidecars",
    "scripts",
    "src",
]


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _write_mcp_config(plugin_dir: Path, python_exe: Path) -> None:
    config = {
        "mcpServers": {
            "agy-bili": {
                "command": str(python_exe),
                "args": ["-m", "agy_bili.mcp_server"],
            }
        }
    }
    (plugin_dir / "mcp_config.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8"
    )


def _patch_sidecar_config(plugin_dir: Path, python_exe: Path) -> None:
    sc_path = plugin_dir / "sidecars" / "bili_pane" / "sidecar.json"
    if not sc_path.is_file():
        return
    cfg = json.loads(sc_path.read_text(encoding="utf-8"))
    cfg["command"] = str(python_exe)
    sc_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def install(
    target_dir: Path,
    *,
    python_exe: Path | None = None,
    reuse_repo_venv: bool = False,
) -> int:
    if sys.version_info < (3, 10):  # noqa: UP036
        print("Error: agy-bili requires Python 3.10+.", file=sys.stderr)
        return 1
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    if target_dir.exists():
        for item in COPY_ITEMS:
            dst = target_dir / item
            if dst.is_dir():
                shutil.rmtree(dst)
            elif dst.is_file():
                dst.unlink()
    else:
        target_dir.mkdir(parents=True, exist_ok=True)

    for item in COPY_ITEMS:
        src = REPO_ROOT / item
        dst = target_dir / item
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        elif src.is_file():
            shutil.copy2(src, dst)

    if reuse_repo_venv and _venv_python(REPO_ROOT / ".venv").is_file():
        chosen_py = _venv_python(REPO_ROOT / ".venv")
        subprocess.run(
            [str(chosen_py), "-m", "pip", "install", "-e", str(REPO_ROOT), "--no-deps", "-q"],
            check=True,
        )
    else:
        venv_dir = target_dir / ".venv"
        base_py = str(python_exe) if python_exe else sys.executable
        if not _venv_python(venv_dir).is_file():
            print(f"Creating isolated venv in {venv_dir} ...")
            subprocess.run([base_py, "-m", "venv", str(venv_dir)], check=True)
        chosen_py = _venv_python(venv_dir)
        print("Installing agy-bili dependencies into plugin venv ...")
        subprocess.run([str(chosen_py), "-m", "pip", "install", "-q", str(target_dir)], check=True)

    _write_mcp_config(target_dir, chosen_py)
    _patch_sidecar_config(target_dir, chosen_py)
    print(f"Installed agy-bili plugin to {target_dir}")
    print(f"MCP Python command: {chosen_py}")

    agy_bin = shutil.which("agy")
    if agy_bin:
        val = subprocess.run([agy_bin, "plugin", "validate", str(target_dir)], capture_output=True, text=True)
        print(val.stdout.strip())
        if val.returncode != 0:
            print(val.stderr.strip(), file=sys.stderr)
            return val.returncode
        en = subprocess.run([agy_bin, "plugin", "enable", "agy-bili"], capture_output=True, text=True)
        if en.returncode == 0:
            print("Enabled plugin 'agy-bili' via agy CLI.")
    return 0


def doctor(target_dir: Path) -> int:
    mcp_cfg_path = target_dir / "mcp_config.json"
    if not mcp_cfg_path.is_file():
        print(f"agy-bili is not installed at {target_dir}", file=sys.stderr)
        return 1
    cfg = json.loads(mcp_cfg_path.read_text(encoding="utf-8"))
    py_cmd = cfg["mcpServers"]["agy-bili"]["command"]
    proc = subprocess.run([py_cmd, "-m", "agy_bili.cli", "doctor"], text=True)
    return proc.returncode


def uninstall(target_dir: Path) -> int:
    if target_dir.exists():
        shutil.rmtree(target_dir)
        print(f"Removed {target_dir}")
    else:
        print(f"Nothing to remove at {target_dir}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Install or manage the agy-bili Antigravity plugin.")
    parser.add_argument("action", choices=["install", "doctor", "uninstall"], default="install", nargs="?")
    parser.add_argument("--target", type=Path, default=DEFAULT_PLUGIN_DIR)
    parser.add_argument("--python", type=Path, default=None)
    parser.add_argument("--reuse-repo-venv", action="store_true")
    args = parser.parse_args()

    if args.action == "install":
        return install(args.target, python_exe=args.python, reuse_repo_venv=args.reuse_repo_venv)
    if args.action == "doctor":
        return doctor(args.target)
    return uninstall(args.target)


if __name__ == "__main__":
    raise SystemExit(main())
