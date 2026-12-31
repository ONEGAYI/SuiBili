"""A single checked review, shared by the native and browser adapters."""

import re

from .contracts import SuiError
from .desktop.live import Feed, duration
from .favorite_folders import CheckedFolder, Stale, require
from .library import folder_visibility

_RECHECK = {
    "INVALID_REQUEST",
    "RATE_LIMITED",
    "SESSION_BUSY",
    "BAD_RESPONSE",
    "NETWORK_ERROR",
    "NETWORK_TIMEOUT",
}


def blocked(code, key=None, *, can_reject=False):
    return {
        "status": "blocked",
        "code": code,
        "canReject": can_reject,
        "canReload": code in _RECHECK,
        "id": key,
    }


def indices(values, size):
    require(isinstance(values, list))
    require(all(type(i) is int and 0 <= i < size for i in values))
    require(len(set(values)) == len(values))
    return sorted(values)


def folder_id(value: object) -> int:
    """JavaScript passes decimal text; native Python callers may still pass integers."""
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value):
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise SuiError("INVALID_REQUEST")
    return value


def _display_change(change):
    # Never rewrite the engine's numeric snapshot or the MCP projection.
    row = dict(change)
    for field in ("source", "target"):
        if type(row.get(field)) is int:
            row[field] = str(row[field])
    if row.get("original"):
        row["original"] = _display_change(row["original"])
    return row


def display_receipt(receipt):
    result = dict(receipt)
    if "items" in result:
        result["items"] = [_display_change(item) for item in result["items"]]
    return result


def _original(item):
    return item.original if isinstance(item, Stale) else item


async def _targets(checker, rows):
    """Only verified, usable destinations. The engine rechecks any requested change."""
    if not any(r["action"] in {"add", "move", "copy"} for r in rows):
        return []
    deleted = {r["source"]["id"] for r in rows if r["action"] == "delete_folder"}
    catalog = await checker.api.get("folders", up_mid=checker.mid)
    if not isinstance(catalog.get("list"), list):
        raise SuiError("BAD_RESPONSE")
    targets = []
    for row in catalog["list"]:
        if not isinstance(row, dict):
            raise SuiError("BAD_RESPONSE")
        fid = row.get("id")
        visibility = folder_visibility(row.get("attr"))
        if (
            type(fid) is int
            and 0 < fid < 2**63
            and str(fid) not in deleted
            and type(row.get("mid")) is int
            and row["mid"] == checker.mid
            and not row.get("is_kid_playlist")
            and visibility
            and isinstance(row.get("title"), str)
            and row["title"].strip()
        ):
            targets.append(
                {
                    "id": str(fid),
                    "title": row["title"],
                    "visibility": "私密" if visibility == "private" else "公开",
                }
            )
    return targets


class Review:
    """The caller serializes edits. A successful revision replaces the whole snapshot."""

    def __init__(self, checker, *, editable):
        self.checker = checker
        self.editable = editable
        self.edit = 0
        self.state = None
        self.images = Feed()

    async def open(self):
        if self.state is None:
            await self._display(await self.checker.open())
        return self.state

    async def _display(self, result):
        self.state = None
        self.images.close()
        self.images = Feed()
        if result["status"] != "pending":
            self.state = display_receipt(result)
            return
        rows = [_display_change(row) for row in result["rows"]]
        targets = await _targets(self.checker, rows) if self.editable else []
        self.images.plan_id = result.get("id")
        for row, checked in zip(rows, self.checker.checked, strict=True):
            item = _original(checked)
            if isinstance(item, CheckedFolder):
                for member in item.members:
                    self.images.keys[member.image_id] = member.cover_key
            elif item is not None:
                self.images.keys[row["bvid"]] = item.cover_key
                row["time"] = duration(item.duration)
        self.state = {**result, "rows": rows, "edit": self.edit, "targets": targets}

    def _pending(self):
        if not self.state or self.state["status"] != "pending":
            raise SuiError("SESSION_BUSY")

    def save_selection(self, values, serial):
        self._pending()
        if type(serial) is not int or serial <= self.edit:
            return False
        chosen = self.checker.save_selection(indices(values, len(self.checker.checked)))
        self.edit = serial
        self.state = {**self.state, "selected": chosen, "edit": serial}
        return True

    async def revise(self, values, action, target):
        self._pending()
        if not self.editable:
            raise SuiError("ACCESS_DENIED")
        chosen = indices(values, len(self.checker.checked))
        require(chosen and (action is not None or target is not None))
        require(action in (None, "copy", "move"))
        if target is not None:
            target = folder_id(target)
            require(any(t["id"] == str(target) for t in self.state["targets"]))
        # A network failure can occur after a revision was persisted.
        # Never approve from the preceding screen, even if the client retries.
        self.state = None
        result = await self.checker.revise(chosen, action=action, target=target)
        await self._display(result)
        return self.state

    def selection(self, values):
        self._pending()
        if not self.editable:
            raise SuiError("ACCESS_DENIED")
        chosen = indices(values, len(self.checker.checked))
        require(chosen)
        if chosen != sorted(self.state.get("selected", [])):
            raise SuiError("SESSION_BUSY")
        return chosen

    def folder_contents(self, index, page, query):
        """Filtering only changes this view, never the approved member set."""
        require(type(index) is int and 0 <= index < len(self.checker.checked))
        require(type(page) is int and page >= 0 and isinstance(query, str))
        item = _original(self.checker.checked[index])
        require(isinstance(item, CheckedFolder) and item.change.action == "delete_folder")
        hits = item.members
        term = query.strip().casefold()
        if term:
            hits = [m for m in hits if term in f"{m.title} {m.uploader} {m.label}".casefold()]
        size = 12
        return dict(
            total=len(hits),
            pages=(len(hits) + size - 1) // size,
            items=[
                dict(
                    id=m.image_id,
                    title=m.title,
                    uploader=m.uploader,
                    label=m.label,
                    invalid=m.invalid,
                    time=duration(m.duration),
                )
                for m in hits[page * size : (page + 1) * size]
            ],
        )

    def close(self):
        self.images.close()
        self.checker.cancel()
