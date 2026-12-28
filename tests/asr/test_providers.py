"""Trusted registrations only. No live sessions, network services or real speech."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from suibili import app, asr, cli, diagnostics
from suibili.contracts import SuiError


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.delenv("SUIBILI_MCP_ACCESS", raising=False)
    (tmp_path / "clip.wav").write_bytes(b"wave")
    (tmp_path / "config.toml").write_text(
        """
[asr]
enabled = true
default = "primary"

[asr.providers.primary]
type = "cli"
executable = "D:/trusted/tool.exe"
args = ["decode", "{audio}", "--json"]

[asr.providers.second]
type = "http"
endpoint = "http://127.0.0.1:19000/transcribe"
fields = {response_format = "verbose_json"}
""",
        encoding="utf-8",
    )
    return tmp_path


def test_registry_selects_without_mutation(home):
    conf = asr.load_config(home / "config.toml")
    assert conf.default == "primary"
    assert conf.select("second").default == "second"
    assert conf.default == "primary"
    assert conf.select(None).default == "primary"
    for name in ["", "unknown", "SECOND", "a/b", "http://127.0.0.1", "second "]:
        with pytest.raises(SuiError, match="^asr_provider_unknown$"):
            conf.select(name)


@pytest.mark.parametrize(
    "key",
    [
        "fallback=[]",
        "allow_cross_domain=false",
        'route="local_only"',
        'preferred="primary"',
        'default="missing"',
    ],
)
def test_routing_keys_never_enable_an_old_policy(home, key):
    p = home / "config.toml"
    txt = p.read_text()
    txt = txt.replace(
        'default = "primary"', key if key.startswith("default") else 'default="primary"\n' + key
    )
    p.write_text(txt)
    with pytest.raises(SuiError, match="^asr_config_invalid$"):
        asr.load_config(p)


async def test_selection_before_any_video_or_account_access(home, monkeypatch):
    content = AsyncMock()
    monkeypatch.setattr(app, "_content", content)
    for action, kw in [
        (app.transcribe, {}),
        (app.media, {"mode": "smart", "asr_fallback": True}),
        (app.note, {"asr_fallback": True}),
    ]:
        assert await action("av42", provider="no-such-id", **kw) == {
            "error": "asr_provider_unknown"
        }
    for action, kw in [(app.media, {"mode": "smart"}), (app.note, {})]:
        assert await action("av42", provider="second", **kw) == {"error": "INVALID_REQUEST"}
    content.assert_not_awaited()


async def test_doctor_exposes_names_only_to_authorized_caller(home, monkeypatch):
    info = await app.doctor()
    assert info["asr"]["default"] == "primary"
    assert info["asr"]["providers"] == ["primary", "second"]
    assert "trusted" not in str(info) and "127.0.0.1" not in str(info)
    with diagnostics.mcp_call():
        assert "primary" not in str(await app.doctor())
        assert (await app.transcribe("av42", provider="second")) == {"error": "ACCESS_DENIED"}
        monkeypatch.setenv("SUIBILI_MCP_ACCESS", "asr")
        assert (await app.doctor())["asr"] == info["asr"]


@pytest.mark.parametrize(
    "command,extra",
    [
        ("transcribe", []),
        ("note", ["--asr-fallback"]),
        ("media", ["--mode", "smart", "--asr-fallback"]),
    ],
)
def test_cli_one_call_alias(home, command, extra, monkeypatch, capsys):
    operation = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(app, command, operation)
    monkeypatch.setattr(sys, "argv", ["suibili", command, "av42", *extra, "--provider", "second"])
    assert cli.main() == 0
    assert operation.await_args.kwargs["provider"] == "second"


async def test_http_multipart_isolated_and_normalized(home, monkeypatch):
    calls = []

    async def post(self, request, **kwargs):
        calls.append(request)
        body = await request.aread()
        assert b'filename="input.wav"' in body and b"wave" in body
        assert b'form-data; name="response_format"' in body and b"verbose_json" in body
        assert b"clip.wav" not in body and b"SESSDATA" not in body
        assert not {"cookie", "authorization", "referer"} & set(request.headers)
        assert self.trust_env is False and not self.follow_redirects
        return httpx.Response(
            200,
            json={
                "language": "en",
                "segments": [{"id": 1, "start": 0.125, "end": 0.77, "text": "Hello"}],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", post)
    conf = asr.load_config(home / "config.toml").select("second")
    t = await asr.transcribe(conf, home / "clip.wav", has_subtitles=False)
    assert (t.provider, t.language) == ("second", "en") and len(calls) == 1
    assert t.segments[0].model_dump() == dict(start_ms=125, end_ms=770, text="Hello")


@pytest.mark.parametrize(
    "bad",
    [
        "http://localhost:9000",
        "http://10.0.0.1",
        "https://user@127.0.0.1",
        "http://127.0.0.1.evil",
        "http://127.0.0.1/?key=demo",
        "http://127.0.0.1:0",
        "http://[::1]junk",
        "file:///x",
    ],
)
def test_no_implicit_off_machine_http(home, bad):
    path = home / "config.toml"
    path.write_text(path.read_text().replace("http://127.0.0.1:19000/transcribe", bad))
    with pytest.raises(SuiError, match="asr_config_invalid"):
        asr.load_config(path)


@pytest.mark.parametrize("failure", [302, 500, "timeout", "invalid", "cancel"])
async def test_single_provider_failure_never_replays(home, monkeypatch, failure):
    other = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", other)
    calls = 0

    async def send(self, request, **kwargs):
        nonlocal calls
        calls += 1
        if failure == "timeout":
            raise httpx.ReadTimeout("secret")
        if failure == "cancel":
            raise asyncio.CancelledError
        if failure == "invalid":
            return httpx.Response(200, content=b"not-json")
        return httpx.Response(
            failure, headers={"Location": "https://invalid.test"}, content=b"secret"
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    cfg = asr.load_config(home / "config.toml").select("second")
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else SuiError) as err:
        await asr.transcribe(cfg, home / "clip.wav", has_subtitles=False)
    assert calls == 1 and "secret" not in str(err.value)
    other.assert_not_awaited()


async def test_same_protocol_multiple_programs_and_one_call_override(home):
    for name in ("one", "two"):
        helper = home / (name + " script.py")
        helper.write_text(
            "import json,pathlib,sys\nassert pathlib.Path(sys.argv[1]).read_bytes()==b'wave'\nprint(json.dumps({'segments':[{'start_ms':1,'end_ms':23,'text':"
            + repr(name)
            + "}]}))\n"
        )
    exe = Path(sys.executable).as_posix()
    regs = {
        n: dict(
            type="cli", executable=exe, args=["-I", "-B", str(home / (n + " script.py")), "{audio}"]
        )
        for n in ("one", "two")
    }
    cfg = asr.AsrConfig.model_validate(dict(enabled=True, default="one", providers=regs))
    for alias, expected in [(None, "one"), ("two", "two"), (None, "one")]:
        result = await asr.transcribe(cfg.select(alias), home / "clip.wav", has_subtitles=False)
        assert result.provider == result.segments[0].text == expected
        assert result.language == "und"
    assert cfg.default == "one"
