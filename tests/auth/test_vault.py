"""Only synthetic data and an in-memory Secret Service. Never touch the user's vault."""

import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from suibili.auth import storage
from suibili.auth.storage import Credentials, Store
from suibili.contracts import SuiError


def _state():
    return Credentials(ticket="fake-ticket", csrf="fake-csrf", refresh_token="test", checked_at=1)


@pytest.fixture
def linux(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "_PLATFORM", "linux")
    return tmp_path / "isolated"


def _config(home, name):
    home.mkdir(mode=0o700, exist_ok=True)
    (home / "config.toml").write_text(f'[credentials]\nbackend = "{name}"\n', encoding="utf8")


def test_backend_diagnostic_is_passive_and_unknown_backends_stop(linux):
    assert storage.backend_name(linux) == "encrypted_file"
    assert not linux.exists()
    for name in ("untrusted", "windows_dpapi"):
        _config(linux, name)
        with pytest.raises(SuiError, match="STORE_UNAVAILABLE"), Store(linux).locked():
            pytest.fail("unusable backend")
        assert {p.name for p in linux.iterdir()} == {"config.toml"}


def test_partition_and_protected_objects_share_a_vault_not_interchangeable(linux):
    store = Store(linux)
    with store.locked():
        state = _state()
        state.note_space = store.partition(42)
        store.save(state)
    _config(linux, "secret_service")
    assert storage.backend_name(linux) == "encrypted_file"
    assert Store(linux).load().ticket == "fake-ticket"
    with store.locked():
        assert store.partition(42) == state.note_space
    for folder in ("web", "access", "favorite-proposals"):
        path = linux / folder / "sealed.dpapi"
        Store._seal(path, b"synthetic-private-value")
        assert b"synthetic-private-value" not in path.read_bytes()
        assert Store._unseal(path) == b"synthetic-private-value"
        # Authentication binds the logical record; a valid blob from another space is invalid.
        path.write_bytes(store.path.read_bytes())
        with pytest.raises(SuiError, match="STORE_ERROR"):
            Store._unseal(path)
    assert b"fake-ticket" not in store.path.read_bytes()
    if os.name == "posix":
        for entry in (linux, *linux.rglob("*")):
            if entry.name != "config.toml":
                limit = 0o700 if entry.is_dir() else 0o600
                assert stat.S_IMODE(entry.stat().st_mode) & ~limit == 0


@pytest.mark.parametrize("damage", ["lost", "truncated", "different", "metadata", "corrupt"])
def test_open_failure_preserves_original_and_refuses_new_writes(linux, damage):
    store = Store(linux)
    with store.locked():
        store.save(_state())
    key = linux / ".keys" / "master"
    if damage == "lost":
        key.unlink()
    elif damage == "truncated":
        key.write_bytes(b"x")
    elif damage == "different":
        key.write_bytes(b"x" * 32)
    elif damage == "metadata":
        (linux / ".keys" / "backend").unlink()
    else:
        store.path.write_bytes(store.path.read_bytes()[:-1] + b"x\x00")
    before = store.path.read_bytes()
    with pytest.raises(SuiError, match="STORE_ERROR|STORE_UNAVAILABLE"):
        store.load()
    with pytest.raises(SuiError, match="STORE_ERROR|STORE_UNAVAILABLE"):
        with store.locked():
            store.save(_state())
    assert store.path.read_bytes() == before
    if damage == "lost":
        assert not key.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX owner/mode checks")
def test_public_or_linked_key_is_never_used(linux):
    store = Store(linux)
    with store.locked():
        store.save(_state())
    key = linux / ".keys" / "master"
    key.chmod(0o644)
    with pytest.raises(SuiError, match="STORE_ERROR|STORE_UNAVAILABLE"):
        store.load()
    key.chmod(0o600)
    moved = key.rename(key.with_suffix(".backup"))
    key.symlink_to(moved)
    with pytest.raises(SuiError, match="STORE_ERROR|STORE_UNAVAILABLE"):
        store.load()


def test_parallel_initialization_uses_one_shared_key(linux):
    paths = [linux / name / "one.dpapi" for name in ("web", "access", "favorite-proposals")]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda p: Store._seal(p, b"test-record"), paths))
    assert [Store._unseal(p) for p in paths] == [b"test-record"] * 3


def test_competing_process_cannot_replace_session_during_lease(tmp_path):
    code = """
import sys
from pathlib import Path
from suibili.auth.storage import Store
from suibili.contracts import SuiError
try:
    with Store(Path(sys.argv[1])).locked():
        sys.exit(1)
except SuiError as err:
    sys.exit(0 if err.code == 'SESSION_BUSY' else 2)
"""
    with Store(tmp_path).locked():
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, str(tmp_path)],
            timeout=12,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
        )
    assert result.returncode == 0


def test_failed_replacement_does_not_lose_old_session_or_leave_partial_files(linux, monkeypatch):
    store = Store(linux)
    with store.locked():
        store.save(_state())
        before = store.path.read_bytes()
        names = set(linux.iterdir())
        monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("SENSITIVE")))
        with pytest.raises(SuiError, match="^STORE_ERROR$"):
            store.save(_state())
        assert set(linux.iterdir()) == names
        assert store.path.read_bytes() == before


def test_secret_service_lookup_no_prompt_regeneration_or_file_fallback(linux, monkeypatch):
    collection = Mock()
    collection.is_locked.return_value = False
    collection.search_items.return_value = []
    item = Mock()
    item.is_locked.return_value = False

    def create(label, attributes, secret, **kwargs):
        item.get_secret.return_value = secret
        collection.search_items.return_value = [item]
        return item

    collection.create_item.side_effect = create
    connection = Mock()
    monkeypatch.setitem(sys.modules, "secretstorage", SimpleNamespace(dbus_init=lambda: connection))
    monkeypatch.setitem(
        sys.modules,
        "secretstorage.collection",
        SimpleNamespace(get_collection_by_alias=lambda conn, alias: collection),
    )
    _config(linux, "secret_service")
    assert storage.backend_name(linux) == "secret_service"
    assert not connection.mock_calls
    store = Store(linux)
    with store.locked():
        store.save(_state())
    collection.create_item.assert_called_once()
    _config(linux, "encrypted_file")
    assert storage.backend_name(linux) == "secret_service"
    assert store.load().ticket == "fake-ticket"
    before = store.path.read_bytes()
    for locked, items in [(True, [item]), (False, []), (False, [item, item])]:
        collection.is_locked.return_value = locked
        collection.search_items.return_value = items
        with pytest.raises(SuiError, match="STORE_UNAVAILABLE"):
            store.load()
        with pytest.raises(SuiError, match="STORE_UNAVAILABLE"):
            store.save(_state())
        assert store.path.read_bytes() == before
    collection.create_item.assert_called_once()
    collection.unlock.assert_not_called()
    assert not (linux / ".keys" / "master").exists()
    connection.close.assert_called()
