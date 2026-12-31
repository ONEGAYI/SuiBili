"""One ownership and visibility rule for browsing, search and MCP proposals."""

from enum import StrEnum

from . import diagnostics, mcp_access
from .contracts import SuiError


class Scope(StrEnum):
    PUBLIC = "public_only"
    PRIVATE = "including_private"
    OWNER = "owner"

    def allows(self, visibility: str | None) -> bool:
        return (
            self is Scope.OWNER
            or visibility == "public"
            or (self is Scope.PRIVATE and visibility == "private")
        )


def current_scope(public_only: bool = False) -> Scope:
    if public_only:
        return Scope.PUBLIC
    if not diagnostics.is_mcp():
        return Scope.OWNER
    if "favorites_private" in mcp_access.effective():
        return Scope.PRIVATE
    return Scope.PUBLIC


def generation() -> str:
    """The MCP host binds a snapshot to the call and checks it again on delivery."""
    return mcp_access.generation() if diagnostics.is_mcp() else "owner"


def folder_visibility(attr: object) -> str | None:
    """Only bit 0 of the folder flags indicates privacy. Video flags are unrelated."""
    if type(attr) is not int or attr < 0:
        return None
    return "private" if attr & 1 else "public"


def _same_id(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _owned(row: dict, mid: int) -> bool:
    upper = row.get("upper", {})
    return (
        _same_id(row.get("mid", mid), mid)
        and isinstance(upper, dict)
        and _same_id(upper.get("mid", mid), mid)
    )


def visible_folders(mid: int, rows: list[dict], scope: Scope) -> dict[int, dict]:
    """Called only with the created/list-all response for the verified profile.

    The account-scoped endpoint supplies ownership for abbreviated records. Reject
    conflicting owner fields and ambiguous IDs even if only one copy is visible.
    """
    visible = {}
    seen = set()
    for row in rows:
        fid = row.get("id")
        allowed = _owned(row, mid) and scope.allows(folder_visibility(row.get("attr")))
        if type(fid) is not int or not 0 < fid < 2**63:
            if allowed:
                raise SuiError("BAD_RESPONSE")
            continue
        if fid in seen:
            visible.pop(fid, None)
            continue
        seen.add(fid)
        if allowed:
            visible[fid] = row
    return visible


def page_agrees(info: object, mid: int, target: int, scope: Scope) -> bool:
    """A resource page may contradict its directory. It can never grant access."""
    if info is None:
        return True
    if not isinstance(info, dict) or not _same_id(info.get("id", target), target):
        return False
    return _owned(info, mid) and (
        "attr" not in info or scope.allows(folder_visibility(info["attr"]))
    )


async def check_changes(changes) -> None:
    """Validate the entire proposal against one fresh directory, before enqueueing."""
    from . import app, library

    if not diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")
    app._grant("favorite_proposals")
    auth, cookies = await app._access("favorites")
    api = app.Api(app.Network(), cookies)
    with app.track_expiry(cookies, auth.expire_if_current):
        async with api.pool():
            mid, rows = await library.folder_index(api)
    visible = visible_folders(mid, rows, current_scope())
    for change in changes:
        for fid in (change.source, getattr(change, "target", None)):
            if fid is not None and fid not in visible:
                raise SuiError("ACCESS_DENIED")
        if change.action in ("delete_folder", "rename_folder"):
            row = visible[change.source]
            if not row["attr"] & 2 or row.get("is_kid_playlist"):
                raise SuiError("ACCESS_DENIED")
