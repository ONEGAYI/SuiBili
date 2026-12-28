import asyncio
from pathlib import Path

import pytest

from suibili.asr import (
    BackendUnavailable,
    Recognition,
    describe,
    load_config,
    transcribe,
)
from suibili.contracts import SuiError

LOCAL = """
[asr.providers.engine]
type = "local_cli"
executable = "D:/Tools/Speech/engine.exe"
model = "model-a"
device = "cpu"
"""
CLOUD = """
[asr.providers.remote]
type = "http"
protocol = "service_v1"
endpoint = "https://transcribe.example.org/v1"
credential_ref = "private-asr-key"
"""
LOOPBACK = """
[asr.providers.loop]
type = "http"
protocol = "service_v1"
endpoint = "http://127.0.0.1:9100"
"""


def config(tmp_path, options="", providers=LOCAL + CLOUD + LOOPBACK):
    path = tmp_path / "config.toml"
    path.write_text("[asr]\nenabled = true\n" + options + "\n" + providers, encoding="utf-8")
    return load_config(path)


class Fake:
    def __init__(self, failure=None):
        self.calls = []
        self.failure = failure

    async def transcribe(self, audio, *, config):
        self.calls.append((audio, config))
        if self.failure is not None:
            raise self.failure
        return Recognition(language="zh", segments=[dict(start_ms=100, end_ms=120, text="测试")])


@pytest.mark.asyncio
async def test_disabled_and_when_subtitles_exist_are_side_effect_free(tmp_path):
    f = Fake()
    for conf, has_subtitles in [
        (load_config(), False),
        (config(tmp_path, 'route="disabled"'), False),
        (config(tmp_path, 'preferred="engine"'), True),
        (config(tmp_path, 'preferred="engine"'), None),
    ]:
        assert (
            await transcribe(conf, Path("clip.wav"), {"engine": f}, has_subtitles=has_subtitles)
            is None
        )
    assert f.calls == []


def test_example_and_summary_contain_no_sensitive_fields():
    example = Path(__file__).resolve().parents[2] / "config.example.toml"
    report = describe(load_config(example))
    assert report == {
        "enabled": False,
        "route": "local_only",
        "trigger": "when_no_subtitles",
        "allow_cross_domain": False,
        "provider_count": 3,
    }


def test_missing_and_syntax_errors_hide_paths_and_values(tmp_path):
    path = tmp_path / "private.toml"
    for content, code in [
        (None, "asr_config_missing"),
        ('[asr]\npreferred="private', "asr_config_syntax"),
        ('[asr]\napi_key="private"', "asr_config_invalid"),
    ]:
        if content is not None:
            path.write_text(content, encoding="utf-8")
        with pytest.raises(SuiError) as err:
            load_config(path)
        assert str(err.value) == code
        assert "private" not in str(err.value)


@pytest.mark.parametrize(
    "options",
    [
        'preferred="unknown"',
        'preferred="engine"\nfallback=["engine"]',
        'preferred="engine"\nfallback=["loop","loop"]',
        'preferred="remote"',
        'preferred="engine"\nroute="cloud_only"',
        'preferred="engine"\nfallback=["remote"]\nallow_cross_domain=true',
        'route="prefer_local"\npreferred="engine"\nfallback=["remote"]',
        'route="prefer_cloud"\npreferred="remote"\nfallback=["engine"]',
        'route="cloud_only"\npreferred="remote"\nfallback=["engine"]\nallow_cross_domain=true',
        'preferred="engine"\nallow_cross_domain="false"',
    ],
)
def test_forbid_invalid_or_unauthorized_chains(tmp_path, options):
    with pytest.raises(SuiError, match="^asr_config_invalid$"):
        config(tmp_path, options)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://192.168.0.12",
        "http://example.org",
        "http://127.0.0.1.evil.example",
        "https://127.0.0.1@example.org",
        "http://localhost",
        "http://127.0.0.1:70000",
        "http://127.0.0.1:",
        "http://[::1]example.org",
        "http://127.0.0.1/?key=demo",
        "file:///tmp",
        "https://example.org",
    ],
)
def test_local_only_requires_real_loopback_literal(tmp_path, endpoint):
    with pytest.raises(SuiError, match="^asr_config_invalid$"):
        config(tmp_path, 'preferred="loop"', LOOPBACK.replace("http://127.0.0.1:9100", endpoint))


def test_ipv6_endpoint_and_strict_policy_preserve_credential_reference(tmp_path):
    conf = config(tmp_path, 'preferred="loop"', LOOPBACK.replace("127.0.0.1", "[::1]") + CLOUD)
    assert conf.providers["loop"].local
    assert not conf.providers["remote"].local
    assert conf.providers["remote"].credential_ref == "private-asr-key"
    assert "remote" not in str(describe(conf))


@pytest.mark.parametrize(
    "provider",
    [
        LOCAL.replace("D:/Tools/Speech/engine.exe", "engine.exe"),
        LOCAL.replace("D:/Tools/Speech/engine.exe", "//share/path/run.exe"),
        LOCAL + "timeout_sec = 0",
        LOCAL + 'api_key = "demo"',
        CLOUD.replace("https://", "http://"),
        CLOUD.replace("https://", "https://user:pass@"),
        CLOUD.replace("/v1", "/v1?token=demo"),
    ],
)
def test_reject_untrusted_or_ambiguous_provider(tmp_path, provider):
    with pytest.raises(SuiError, match="^asr_config_invalid$"):
        config(tmp_path, 'route="disabled"', provider)


@pytest.mark.asyncio
async def test_select_local_executable_and_model_without_code_changes(tmp_path):
    fake = Fake()
    for version in ("a", "b"):
        conf = config(
            tmp_path,
            'preferred="engine"\ntrigger="always"',
            LOCAL.replace("model-a", f"model-{version}").replace("Tools", version),
        )
        result = await transcribe(conf, Path("clip.wav"), {"engine": fake}, has_subtitles=True)
        audio, selected = fake.calls[-1]
        assert audio == Path("clip.wav")
        assert selected.executable == f"D:/{version}/Speech/engine.exe"
        assert selected.model == f"model-{version}"
        assert result.model_dump(mode="json") == {
            "source": "asr",
            "provider": "engine",
            "language": "zh",
            "segments": [{"start_ms": 100, "end_ms": 120, "text": "测试"}],
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route,preferred,fallback,cross",
    [
        ("local_only", "engine", "loop", False),
        ("prefer_local", "loop", "remote", True),
        ("prefer_cloud", "remote", "loop", True),
    ],
)
async def test_explicit_retry_chain(tmp_path, route, preferred, fallback, cross):
    conf = config(
        tmp_path,
        f'route="{route}"\npreferred="{preferred}"\nfallback=["{fallback}"]\n'
        f"allow_cross_domain={str(cross).lower()}",
    )
    primary, secondary = Fake(BackendUnavailable()), Fake()
    result = await transcribe(
        conf, Path("clip.wav"), {preferred: primary, fallback: secondary}, has_subtitles=False
    )
    assert result.provider == fallback
    assert len(primary.calls) == len(secondary.calls) == 1


@pytest.mark.asyncio
async def test_cloud_only_never_spills_to_local_or_echoes_raw_errors(tmp_path):
    conf = config(tmp_path, 'route="cloud_only"\npreferred="remote"')
    local = Fake()
    for failure, code in [
        (BackendUnavailable("secret"), "asr_unavailable"),
        (RuntimeError("secret"), "asr_backend_error"),
    ]:
        with pytest.raises(SuiError, match=f"^{code}$"):
            await transcribe(
                conf,
                Path("clip.wav"),
                {"remote": Fake(failure), "engine": local},
                has_subtitles=False,
            )
    assert not local.calls


@pytest.mark.asyncio
async def test_missing_adapter_does_not_imply_permission_to_send_audio_elsewhere(tmp_path):
    conf = config(
        tmp_path,
        'route="prefer_local"\npreferred="loop"\nfallback=["remote"]\nallow_cross_domain=true',
    )
    remote = Fake()
    with pytest.raises(SuiError, match="^asr_backend_missing$"):
        await transcribe(conf, Path("clip.wav"), {"remote": remote}, has_subtitles=False)
    assert not remote.calls


@pytest.mark.asyncio
async def test_cancel_propagates_without_sending_audio_elsewhere(tmp_path):
    conf = config(
        tmp_path,
        'route="prefer_local"\npreferred="loop"\nfallback=["remote"]\nallow_cross_domain=true',
    )
    remote = Fake()
    with pytest.raises(asyncio.CancelledError):
        await transcribe(
            conf,
            Path("clip.wav"),
            {"loop": Fake(asyncio.CancelledError()), "remote": remote},
            has_subtitles=False,
        )
    assert not remote.calls


@pytest.mark.parametrize(
    "start,end,text",
    [
        (-1, 5, "a"),
        (1, 1, "a"),
        (0, 1.5, "a"),
        (False, 1, "a"),
        (0, 1, "  "),
        (12, 13, "乱序"),
    ],
)
def test_result_timestamps_have_valid_order_and_units(start, end, text):
    with pytest.raises(ValueError):
        Recognition(
            language="zh",
            segments=[
                dict(start_ms=start, end_ms=end, text=text),
                dict(start_ms=10, end_ms=20, text="ok"),
            ],
        )
