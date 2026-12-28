#!/usr/bin/env python3
"""Zero-friction Sidecar UI launcher for agy-bili (`sidecars/bili_pane/main.py`).

Launch order:
1. If the active Python already has agy-bili's runtime dependencies, run directly in-process
   (always adding `<plugin>/src` to `sys.path` so in-place upgrades load immediately).
2. Otherwise use `<plugin>/.venv` (auto-creating or auto-repairing dependencies on first run).
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent.parent
SRC_DIR = PLUGIN_ROOT / "src"


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _ensure_src_on_path() -> None:
    src_str = str(SRC_DIR)
    if SRC_DIR.is_dir() and src_str not in sys.path:
        sys.path.insert(0, src_str)


def _has_runtime() -> bool:
    _ensure_src_on_path()
    return (
        importlib.util.find_spec("agy_bili.sidecar_server") is not None
        and importlib.util.find_spec("httpx") is not None
        and importlib.util.find_spec("PIL") is not None
    )


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    if SRC_DIR.is_dir():
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing}" if existing else str(SRC_DIR)
    return env


def _venv_has_deps(py_exe: Path) -> bool:
    proc = subprocess.run(
        [str(py_exe), "-c", "import httpx, PIL, agy_bili.sidecar_server"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_child_env(),
    )
    return proc.returncode == 0


def _bootstrap_or_repair_venv(venv_dir: Path) -> Path:
    py_exe = _venv_python(venv_dir)
    if not py_exe.is_file():
        print(f"[agy-bili/bili_pane] First run: creating venv at {venv_dir}...", file=sys.stderr, flush=True)
        subprocess.run(
            [sys.executable, "-m", "venv", str(venv_dir)],
            check=True,
            stdout=sys.stderr,
            stderr=sys.stderr,
        )
    if not _venv_has_deps(py_exe):
        print("[agy-bili/bili_pane] Installing dependencies into plugin venv...", file=sys.stderr, flush=True)
        subprocess.run(
            [str(py_exe), "-m", "pip", "install", "-q", str(PLUGIN_ROOT)],
            check=True,
            stdout=sys.stderr,
            stderr=sys.stderr,
        )
    return py_exe


def main() -> int:
    # 1. If the active interpreter already has all dependencies, run directly in-process
    if _has_runtime():
        from agy_bili.sidecar_server import run_sidecar

        return run_sidecar()

    # 2. Otherwise use or auto-bootstrap/repair the plugin-local .venv
    if sys.version_info < (3, 10):  # noqa: UP036
        print("[agy-bili/bili_pane] Error: Python 3.10+ is required.", file=sys.stderr, flush=True)
        return 1

    venv_dir = PLUGIN_ROOT / ".venv"
    venv_py = _bootstrap_or_repair_venv(venv_dir)
    return subprocess.call([str(venv_py), "-m", "agy_bili.sidecar_server"], env=_child_env())


if __name__ == "__main__":
    raise SystemExit(main())
