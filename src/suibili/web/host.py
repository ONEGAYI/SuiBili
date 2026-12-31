"""One owner console per private home. No browser session or MCP grants in the launcher."""

import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile

from filelock import FileLock, Timeout

from suibili import __version__, app
from suibili.contracts import SuiError
from suibili.preferences import owner_environment, review_config

_ADDRESS = "127.0.0.1"


@dataclass(frozen=True)
class Instance:
    home: Path
    port: int
    key: bytes

    @property
    def url(self):
        return f"http://{_ADDRESS}:{self.port}/"

    @property
    def state(self):
        return self.home / "web" / "instance.json"

    @property
    def stop_file(self):
        return self.home / "web" / "stop"

    def proof(self, nonce):
        payload = f"SuiBili-Web/1\0{__version__}\0{self.home}\0{self.port}\0{nonce}".encode()
        return hmac.digest(self.key, payload, "sha256").hex()

    def publish(self):
        with NamedTemporaryFile(dir=self.state.parent, delete=False) as file:
            file.write(json.dumps({"key": self.key.hex(), "port": self.port}).encode())
        pending = Path(file.name)
        try:
            pending.replace(self.state)
        finally:
            pending.unlink(missing_ok=True)


def _record(home: Path) -> Instance | None:
    try:
        state = json.loads((home / "web" / "instance.json").read_bytes())
        key = bytes.fromhex(state["key"])
        port = state["port"]
        if len(key) == 32 and type(port) is int and 1024 <= port <= 65535:
            return Instance(home, port, key)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _alive(instance: Instance) -> bool:
    # A port, PID or file alone must never identify a reusable service.
    nonce = secrets.token_hex(24)
    conn = HTTPConnection(_ADDRESS, instance.port, timeout=0.6)
    try:
        conn.request("GET", "/_ready", headers={"X-SuiBili-Probe": nonce})
        response = conn.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(256))
        return isinstance(data, dict) and hmac.compare_digest(
            data.get("proof", ""), instance.proof(nonce)
        )
    except (OSError, HTTPException, TypeError, ValueError):
        return False
    finally:
        conn.close()


def running_url(home: Path) -> str | None:
    current = _record(home.resolve())
    return current.url if current and _alive(current) else None


def _listener(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((_ADDRESS, port))
        return sock
    except OSError:
        sock.close()
        raise


def _start(home: Path) -> dict:
    current = running_url(home)
    if current:
        return {"url": current}
    port = review_config(home).port
    try:
        _listener(port).close()
    except OSError:
        return {"error": "WEB_PORT_IN_USE"}
    options = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    proc = subprocess.Popen(
        [sys.executable, "-I", "-m", "suibili.web"],
        cwd=sys.prefix,
        env=owner_environment(home),
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **options,
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.1)
        if address := running_url(home):
            return {"url": address}
    return {"error": "WEB_START_FAILED"}


def _stop(home: Path) -> dict:
    instance = _record(home)
    if not instance:
        return {"stopped": False}
    # Only a matching instance checks this file. Do not kill a PID or send an
    # HTTP shutdown request to whichever process happens to own the port.
    # launch.lock excludes another launcher. The service holds server.lock from
    # before publish() until after shutdown; the state file may outlive a crash.
    lock = FileLock(str(instance.state.parent / "server.lock"), mode=0o600)
    instance.stop_file.write_text(instance.proof("stop"), encoding="ascii")
    try:
        with lock.acquire(timeout=10):
            # A graceful shutdown removes its record before releasing the lock.
            was_running = not instance.state.exists()
            instance.state.unlink(missing_ok=True)
            instance.stop_file.unlink(missing_ok=True)
            return {"stopped": was_running}
    except Timeout:
        return {"error": "WEB_STOP_PENDING"}


def ensure_running(*, stop=False) -> dict:
    try:
        home = app.home().resolve()
        root = home / "web"
        if stop and not root.exists():
            return {"stopped": False}
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        root.mkdir(mode=0o700, exist_ok=True)
        with FileLock(str(root / "launch.lock"), mode=0o600, timeout=12):
            return _stop(home) if stop else _start(home)
    except SuiError as exc:
        return {"error": exc.code}
    except Timeout:
        return {"error": "SESSION_BUSY"}
    except OSError:
        return {"error": "WEB_UNAVAILABLE"}


def command(mode: str) -> int:
    result = ensure_running(stop=mode == "web-stop")
    print(json.dumps(result))
    return int("error" in result)
