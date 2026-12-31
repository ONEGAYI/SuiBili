"""Run CLI and service in temporary homes without sending account requests."""

import json
import os
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import httpx


def cli(path, mode):
    return subprocess.run(
        [sys.executable, "-I", "-m", "suibili", "desk", mode],
        cwd=path,
        env={**os.environ, "SUIBILI_HOME": str(path), "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        timeout=25,
    )


def config(home, port):
    (home / "config.toml").write_text(f'[review]\nmode="web"\nport={port}\n', encoding="utf8")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_web_rejects_taken_port_without_opening_a_different_one(tmp_path):
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        config(tmp_path, occupied.getsockname()[1])
        result = cli(tmp_path, "web")
        assert result.returncode == 1
        assert json.loads(result.stdout) == {"error": "WEB_PORT_IN_USE"}
        assert not (tmp_path / "session.dpapi").exists()


def test_web_is_reused_only_by_its_owner_and_protocol(tmp_path):
    from suibili.web import host

    port = free_port()
    config(tmp_path, port)
    expected = f"http://127.0.0.1:{port}/"
    other = tmp_path / "another-home"
    other.mkdir()
    config(other, port)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            results = list(pool.map(lambda _: cli(tmp_path, "web"), range(2)))
            assert all(r.returncode == 0 for r in results), [(r.stdout, r.stderr) for r in results]
            assert all(json.loads(r.stdout)["url"] == expected for r in results)
            assert host.running_url(tmp_path) == expected
            assert host.running_url(other) is None
            with httpx.Client(trust_env=False) as client:
                assert client.get(expected).status_code == 200
                assert client.post(expected + "api/auth.status", json={}).status_code == 403
            assert json.loads(cli(other, "web").stdout) == {"error": "WEB_PORT_IN_USE"}
            assert host.running_url(tmp_path) == expected
            assert not (tmp_path / "session.dpapi").exists()
        finally:
            stopped = cli(tmp_path, "web-stop")
        assert stopped.returncode == 0
        assert host.running_url(tmp_path) is None


def test_handoff_respects_selected_frontend(tmp_path, monkeypatch):
    from suibili import desktop, favorites
    from suibili.web import host

    config(tmp_path, 21178)
    monkeypatch.setattr(host, "ensure_running", lambda: {"url": "http://127.0.0.1:21178/"})
    monkeypatch.setattr(desktop, "probe", lambda: {"ready": True})
    monkeypatch.setattr(
        desktop.subprocess,
        "Popen",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected GUI")),
    )
    assert desktop.request_review("a" * 32, tmp_path) == "web"
    monkeypatch.setattr(host, "ensure_running", lambda: {"error": "WEB_PORT_IN_USE"})
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    result = favorites.handoff({"status": "pending", "id": "a" * 32})
    assert result["window"] == "unavailable" and result["window_error"] == "WEB_PORT_IN_USE"
    assert result["id"] == "a" * 32 and result["status"] == "pending"
    assert "review_url" not in result and "端口" in result["next_action"]
    assert "bili_fav_open" in result["next_action"]


def test_native_review_does_not_inherit_host_binding(tmp_path, monkeypatch):
    from suibili import desktop

    (tmp_path / "config.toml").write_text('[review]\nmode="desktop"\n', "utf8")
    monkeypatch.setenv("SUIBILI_MCP_CLIENT", "test-binding")
    monkeypatch.setenv("SUIBILI_MCP_ACCESS", "media")
    monkeypatch.setattr(desktop, "probe", lambda: {"ready": True, "interactive": True})
    env = {}
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda args, **kw: env.update(kw["env"]))
    assert desktop.request_review("b" * 32, tmp_path) == "requested"
    assert env["SUIBILI_HOME"] == str(tmp_path)
    assert not any(k.upper().startswith("SUIBILI_MCP_") for k in env)


def test_noninteractive_window_station_never_receives_a_proposal(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from suibili import desktop, favorites
    from suibili.web import host

    monkeypatch.setattr(desktop, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(desktop, "probe", lambda: {"ready": True, "interactive": False})
    monkeypatch.setattr(host, "ensure_running", lambda: {"url": "http://127.0.0.1:18765/"})
    calls = []
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda *a, **kw: calls.append(a))
    assert desktop.request_review("a" * 32, tmp_path) == "web"
    (tmp_path / "config.toml").write_text('[review]\nmode="desktop"\n', "utf8")
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    result = favorites.handoff({"status": "pending", "id": "a" * 32})
    assert result["window"] == "unavailable" and result["window_error"] == "DESKTOP_UNAVAILABLE"
    assert "suibili desk web" in result["next_action"] and result["status"] == "pending"
    assert not calls


def test_stop_after_host_terminated_process_tree_does_not_wait_on_dead_owner(tmp_path, monkeypatch):
    from suibili.web import host

    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    stale = host.Instance(tmp_path.resolve(), free_port(), b"x" * 32)
    stale.state.parent.mkdir(mode=0o700)
    stale.publish()
    assert host.ensure_running(stop=True) == {"stopped": False}
    assert not stale.state.exists()
    assert not stale.stop_file.exists()
