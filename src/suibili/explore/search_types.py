"""Shared search query and page contract, separate from the legacy discovery API."""

from dataclasses import dataclass, field
from datetime import datetime
from time import monotonic
from typing import Literal, get_args

from suibili.contracts import SuiError

from .pages import require

Scope = Literal["site", "history", "favorites", "toview", "popular"]
Duration = Literal["under_10m", "10_to_30m", "30_to_60m", "over_60m"]
Sort = Literal["relevance", "views", "published_at", "danmaku", "favorite_count", "watched_at"]
Extra = Literal["tags", "description", "flags", "uploader_avatar"]
PERSONAL = frozenset({"history", "favorites", "toview"})


@dataclass(frozen=True)
class Query:
    scopes: tuple[str, ...] = ("site",)
    query: str | None = None
    uploader_ids: tuple[int, ...] = ()
    folder_ids: tuple[int, ...] = ()
    category_id: int | None = None
    duration: str | None = None
    published_from: int | None = None
    published_before: int | None = None
    sort: str | None = None
    include: tuple[str, ...] = ()


@dataclass
class Batch:
    items: list[dict]
    next_position: object | None = None
    reported_total: int | None = None
    fetched: float = field(default_factory=monotonic, init=False, compare=False, repr=False)


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def _ids(values: list[int] | None) -> tuple[int, ...]:
    if values is None:
        return ()
    require(isinstance(values, list) and bool(values) and all(map(_positive, values)))
    return tuple(dict.fromkeys(values))


def _seconds(value: str | None) -> int | None:
    if value is None:
        return None
    require(isinstance(value, str))
    try:
        parsed = datetime.fromisoformat(value)
        require(parsed.tzinfo is not None and not parsed.microsecond)
        return int(parsed.timestamp())
    except (ValueError, OSError, OverflowError):
        raise SuiError("INVALID_REQUEST") from None


def normalize(
    *,
    scopes: list[str] | None = None,
    query: str | None = None,
    uploader_ids: list[int] | None = None,
    folder_ids: list[int] | None = None,
    category_id: int | None = None,
    duration: str | None = None,
    published_from: str | None = None,
    published_before: str | None = None,
    sort: str | None = None,
    include: list[str] | None = None,
) -> Query:
    """Keep user scope priority. Never turn an explicitly empty selection into all sources."""
    if scopes is None:
        scopes = ["site"]
    require(isinstance(scopes, list) and bool(scopes) and all(s in get_args(Scope) for s in scopes))
    order = tuple(dict.fromkeys(scopes))
    if query is not None:
        require(isinstance(query, str) and bool(query.strip()))
        query = query.strip()
    authors = _ids(uploader_ids)
    folders = _ids(folder_ids)
    require("site" not in order or bool(query or authors))
    require(not folders or "favorites" in order)
    require(category_id is None or _positive(category_id))
    require(duration is None or duration in get_args(Duration))
    start, end = _seconds(published_from), _seconds(published_before)
    require(start is None or end is None or start < end)
    if sort is not None:
        require(sort in get_args(Sort))
        if sort == "watched_at":
            require(order == ("history",))
        else:
            require(
                order == ("site",)
                and (not authors or (len(authors) == 1 and sort == "published_at"))
            )
    require(
        include is None
        or (isinstance(include, list) and all(i in get_args(Extra) for i in include))
    )
    return Query(
        order,
        query,
        authors,
        folders,
        category_id,
        duration,
        start,
        end,
        sort,
        tuple(dict.fromkeys(include or [])),
    )
