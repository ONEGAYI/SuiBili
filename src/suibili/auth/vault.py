"""Local authenticated encryption. A vault pins the backend, never the user's config."""

import os
import re
import stat
import tomllib
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from filelock import FileLock, Timeout

from suibili.contracts import SuiError

_MAGIC = b"SuiBili\x01"
_AREAS = ("web", "access", "favorite-proposals")
_WINDOWS = "windows_dpapi"
_LINUX = ("encrypted_file", "secret_service")


def home_for(path: Path) -> Path:
    if path.name not in ("session.dpapi", "note-seed.dpapi") and path.parent.name in _AREAS:
        return path.parent.parent
    return path.parent


def _check(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or (not directory and info.st_nlink != 1):
        raise SuiError("STORE_ERROR")
    if os.name == "posix" and (
        info.st_uid != os.getuid() or info.st_mode & (0o077 if directory else 0o177)
    ):
        raise SuiError("STORE_ERROR")


def prepare(folder: Path) -> None:
    """Only create/tighten an owned private SuiBili directory, never a shared path."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        info = folder.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
            or folder in (Path.home(), folder.parent)
        ):
            raise SuiError("STORE_ERROR")
        if info.st_mode & 0o077:
            folder.chmod(info.st_mode & 0o700)
    _check(folder, directory=True)


def write(path: Path, raw: bytes) -> None:
    pending = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            pending = Path(tmp.name)
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
        pending.replace(path)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _descriptor(home: Path) -> tuple[str, bytes] | None:
    folder = home / ".keys"
    path = folder / "backend"
    if not folder.exists() and not folder.is_symlink():
        return None
    _check(folder, directory=True)
    if not path.exists() and not path.is_symlink():
        return None
    _check(path)
    match = re.fullmatch(rb"(encrypted_file|secret_service):([0-9a-f]{56})", path.read_bytes())
    if not match:
        raise SuiError("STORE_ERROR")
    return match[1].decode(), bytes.fromhex(match[2].decode())


def select(home: Path, platform: str) -> str:
    """No unlock, key creation, installation, or contact with Secret Service here."""
    try:
        if descriptor := _descriptor(home):
            return descriptor[0]
        # Never initialize over an orphaned key or an existing unrecognized database.
        for folder in (home, *(home / name for name in _AREAS)):
            if path := next(folder.glob("*.dpapi"), None):
                if path.is_symlink() or not path.is_file():
                    raise SuiError("STORE_ERROR")
                with path.open("rb") as stream:
                    if stream.read(len(_MAGIC)) == _MAGIC:
                        # Another process may have finished bootstrapping after our first check.
                        if descriptor := _descriptor(home):
                            return descriptor[0]
                        raise SuiError("STORE_ERROR")
                return _WINDOWS  # Existing DPAPI, including installations before Web.
        config = home / "config.toml"
        if config.exists():
            with config.open("rb") as stream:
                section = tomllib.load(stream).get("credentials", {})
            if not isinstance(section, dict):
                raise SuiError("STORE_UNAVAILABLE")
            name = section.get("backend", "auto")
            if name in (_WINDOWS, *_LINUX):
                return name
            if name != "auto":
                raise SuiError("STORE_UNAVAILABLE")
    except (OSError, ValueError):
        raise SuiError("STORE_ERROR") from None
    return {"win32": _WINDOWS, "linux": "encrypted_file"}.get(platform, "unsupported")


def _secret_service(key_id: bytes, new: bytes | None = None) -> bytes:
    try:
        from secretstorage import dbus_init
        from secretstorage.collection import get_collection_by_alias

        attrs = {"application": "SuiBili", "vault": key_id.hex()}
        with closing(dbus_init()) as connection:
            # get_default_collection may create a collection or display a prompt.
            collection = get_collection_by_alias(connection, "default")
            if collection.is_locked():
                raise SuiError("STORE_UNAVAILABLE")
            items = list(collection.search_items(attrs))
            if new is not None and not items:
                collection.create_item(
                    "SuiBili", attrs, new, replace=False, content_type="application/octet-stream"
                )
                return new
            if new is not None or len(items) != 1 or items[0].is_locked():
                raise SuiError("STORE_UNAVAILABLE")
            return items[0].get_secret()
    except Exception:
        raise SuiError("STORE_UNAVAILABLE") from None


def _read_key(home: Path, name: str, key_id: bytes) -> AESGCM:
    try:
        if name == "secret_service":
            key = _secret_service(key_id)
        else:
            path = home / ".keys" / "master"
            _check(path)
            key = path.read_bytes()
        if len(key) != 32:
            raise SuiError("STORE_UNAVAILABLE")
        cipher = AESGCM(key)
        # Authenticate the descriptor even on writes to a brand new record. Missing
        # or replaced keys must never split a vault between two keys.
        cipher.decrypt(key_id[:12], key_id[12:], _MAGIC + name.encode())
        return cipher
    except Exception:
        raise SuiError("STORE_UNAVAILABLE") from None


def cipher(home: Path, name: str, *, create: bool) -> AESGCM:
    if descriptor := _descriptor(home):
        return _read_key(home, *descriptor)
    if not create:
        raise SuiError("STORE_UNAVAILABLE")
    folder = home / ".keys"
    prepare(folder)
    try:
        with FileLock(folder / "init.lock", mode=0o600, timeout=2):
            if descriptor := _descriptor(home):
                return _read_key(home, *descriptor)
            if (folder / "master").exists() or name not in _LINUX or select(home, "linux") != name:
                raise SuiError("STORE_UNAVAILABLE")
            key = AESGCM.generate_key(bit_length=256)
            nonce = os.urandom(12)
            key_id = nonce + AESGCM(key).encrypt(nonce, b"", _MAGIC + name.encode())
            if name == "secret_service":
                _secret_service(key_id, key)
            else:
                write(folder / "master", key)
            write(folder / "backend", name.encode() + b":" + key_id.hex().encode())
            return AESGCM(key)
    except Timeout:
        raise SuiError("SESSION_BUSY") from None


def seal(path: Path, data: bytes, name: str) -> bytes:
    home = home_for(path)
    key = cipher(home, name, create=True)
    nonce = os.urandom(12)
    aad = _MAGIC + path.relative_to(home).as_posix().encode()
    return _MAGIC + nonce + key.encrypt(nonce, data, aad)


def unseal(path: Path, name: str) -> bytes:
    home = home_for(path)
    _check(home, directory=True)
    _check(path.parent, directory=True)
    _check(path)
    blob = path.read_bytes()
    if not blob.startswith(_MAGIC):
        raise SuiError("STORE_ERROR")
    body = blob[len(_MAGIC) :]
    aad = _MAGIC + path.relative_to(home).as_posix().encode()
    return cipher(home, name, create=False).decrypt(body[:12], body[12:], aad)
