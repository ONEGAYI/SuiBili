"""Query-bound positions within server pages and parsed timelines."""

import base64
import json
import re
from dataclasses import dataclass
from hashlib import blake2s

from suibili.contracts import SuiError

PAGE_SIZE = 20


def require(condition: object) -> None:
    if not condition:
        raise SuiError("INVALID_REQUEST")


def rows(container: dict, key: str) -> list[dict]:
    if key not in container:
        raise SuiError("BAD_RESPONSE")
    value = container[key]
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
        raise SuiError("BAD_RESPONSE")
    return value


def text(value: object, maximum: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", value).split())[:maximum]


def natural(value: object) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**63 else None


def _scope(context: tuple) -> str:
    return blake2s(json.dumps(context).encode(), digest_size=12).hexdigest()


@dataclass(frozen=True)
class Page:
    scope: str
    number: int = 1
    skip: int = 0
    # Only reply/wbi/main uses a string offset. None selects v2/reply.
    offset: str | None = ""

    @classmethod
    def parse(cls, cursor: str | None, *context: object, legacy: tuple | None = None) -> "Page":
        # Bind a continuation to the query without including the query in cleartext.
        scope = _scope(context)
        if cursor is None:
            return cls(scope)
        try:
            if not isinstance(cursor, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,4096}={0,2}", cursor
            ):
                raise ValueError
            payload = json.loads(base64.urlsafe_b64decode(cursor).decode())
            if not isinstance(payload, list):
                raise ValueError
            tag, page, skip, offset = payload
            if tag != scope and (legacy is None or tag != _scope(legacy)):
                raise ValueError
            if (
                type(page) is not int
                or not 1 <= page <= 10000
                or type(skip) is not int
                or not 0 <= skip <= 1_000_000
                or (context[0] != "comments" and offset != "")
                or (offset is not None and not _valid_offset(offset))
            ):
                raise ValueError
        except (ValueError, RecursionError):
            raise SuiError("INVALID_CURSOR") from None
        return cls(scope, page, skip, offset)

    def slice(
        self, rows: list[dict], limit: int, *, more: bool = False, offset: str | None = ""
    ) -> dict:
        stop = self.skip + limit
        if stop < len(rows):
            state = (self.scope, self.number, stop, self.offset)
        elif more and self.number < 10000:
            state = (self.scope, self.number + 1, 0, offset)
        else:
            state = None
        token = None
        if state:
            raw = json.dumps(state, separators=(",", ":"), ensure_ascii=False).encode()
            token = base64.urlsafe_b64encode(raw).decode()
        return {"items": rows[self.skip : stop], "next_cursor": token}


def _valid_offset(offset: object) -> bool:
    # Offsets are numeric or compact JSON, not server URLs or arbitrary response text.
    return (
        isinstance(offset, str)
        and len(offset) <= 1024
        and offset.isascii()
        and offset.isprintable()
        and "://" not in offset
    )


def reply_offset(data: dict, current: str = "") -> str:
    cursor = data.get("cursor")
    if not isinstance(cursor, dict) or cursor.get("is_end"):
        return ""
    pagination = cursor.get("pagination_reply")
    value = pagination.get("next_offset") if isinstance(pagination, dict) else None
    if value is None:
        value = ""
    if not _valid_offset(value):
        raise SuiError("BAD_RESPONSE")
    if not value.strip() or value == current:
        # An explicit continuation must not be reported as a completed list.
        if cursor.get("is_end") is False:
            raise SuiError("BAD_RESPONSE")
        return ""
    return value
