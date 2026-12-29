"""Host-only MCP grants. Tool arguments must never set or extend this list."""

import argparse
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

SCOPES = (
    "history",
    "toview",
    "favorites",
    "content",
    "media",
    "notes",
    "asr",
    "favorite_proposals",
)
_override: ContextVar[frozenset[str] | None] = ContextVar("mcp_access", default=None)


def _split(value: str) -> frozenset[str]:
    return frozenset(item.strip() for item in value.split(","))


class _Access(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error("--access 只能指定一次")
        scopes = _split(values)
        if not scopes.issubset(SCOPES):
            parser.error("--access 需要非空、逗号分隔的授权项：" + ",".join(SCOPES))
        setattr(namespace, self.dest, scopes)


def add_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--access",
        action=_Access,
        metavar="SCOPES",
        help="以逗号分隔，覆盖 SUIBILI_MCP_ACCESS。可选：" + ",".join(SCOPES),
    )


@contextmanager
def override(scopes: frozenset[str] | None) -> Iterator[None]:
    token = _override.set(scopes)
    try:
        yield
    finally:
        _override.reset(token)


def effective() -> list[str]:
    scopes = _override.get()
    if scopes is None:
        # Legacy hosts may supply other names. Never grant or echo unknown values.
        scopes = _split(os.environ.get("SUIBILI_MCP_ACCESS", ""))
    return [scope for scope in SCOPES if scope in scopes]
