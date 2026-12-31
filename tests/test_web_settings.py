"""Observable settings: saved preferences are effective, redacted and conflict-aware."""

import tomllib

import pytest

from suibili import asr
from suibili.contracts import SuiError


def test_review_only_does_not_require_speech_registration(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[review]\nmode="web"\nport=23879\n', encoding="utf8")
    assert not asr.load_config(path).enabled
    from suibili.preferences import review_config

    cfg = review_config(tmp_path)
    assert (cfg.mode, cfg.port) == ("web", 23879)


def test_preferences_preserve_registration_and_detect_conflict(tmp_path):
    from suibili.preferences import read_settings, smart_count, update_settings

    path = tmp_path / "config.toml"
    path.write_text(
        '# keep this\n[asr]\nenabled=false\n[asr.providers.voice]\ntype="cli"\n'
        'executable="/opt/DO_NOT_EXPOSE"\n[custom]\nfield="untouched"\n',
        encoding="utf8",
    )
    initial = read_settings(tmp_path)
    assert "DO_NOT_EXPOSE" not in str(initial)
    assert initial["asr"]["providers"] == ["voice"]
    delta = {
        "revision": initial["revision"],
        "mode": "web",
        "port": 21011,
        "asr": {"enabled": True, "default": "voice", "trigger": "always"},
        "media": {"count": 8},
    }
    updated = update_settings(tmp_path, delta)
    assert updated["revision"] != delta["revision"]
    assert asr.load_config(path).default == "voice" and asr.load_config(path).enabled
    assert smart_count(tmp_path) == 8
    saved = path.read_text("utf8")
    assert "# keep this" in saved and tomllib.loads(saved)["custom"]["field"] == "untouched"
    with pytest.raises(SuiError, match="SESSION_BUSY"):
        update_settings(tmp_path, {**delta, "port": 21122})
    assert saved == path.read_text("utf8")


def test_settings_cannot_register_program_or_secret(tmp_path):
    from suibili.preferences import read_settings, update_settings

    before = read_settings(tmp_path)
    request = {
        "revision": before["revision"],
        "mode": "auto",
        "port": 18765,
        "asr": {"enabled": False, "default": ""},
        "media": {"count": 6},
    }
    for change in (
        {"asr": {"enabled": True, "default": "missing"}},
        {"asr": {"enabled": False, "default": "", "providers": {}}},
        {"media": {"count": True}},
        {"mode": "invalid"},
        {"port": 0},
        {"credentials": {"backend": "none"}},
    ):
        with pytest.raises(SuiError):
            update_settings(tmp_path, {**request, **change})
        assert not (tmp_path / "config.toml").exists()
    result = update_settings(tmp_path, request)
    assert result["mode"] == "auto" and not result["asr"]["enabled"]


def test_settings_failure_cleans_temporary_copy(tmp_path, monkeypatch):
    from suibili.preferences import read_settings, update_settings

    path = tmp_path / "config.toml"
    path.write_text("[media]\ncount=4\n", encoding="utf8")
    state = read_settings(tmp_path)

    def fail(_):
        raise OSError("test disk fault")

    monkeypatch.setattr("suibili.preferences.os.fsync", fail)
    with pytest.raises(SuiError, match="STORE_ERROR"):
        update_settings(
            tmp_path,
            {
                "revision": state["revision"],
                "mode": "web",
                "port": 18765,
                "asr": {"enabled": False, "default": ""},
                "media": {"count": 7},
            },
        )
    assert path.read_text("utf8") == "[media]\ncount=4\n"
    assert {file.name for file in tmp_path.iterdir()} <= {"config.toml", "config.lock"}
