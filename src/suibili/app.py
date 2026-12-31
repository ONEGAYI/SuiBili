"""Shared application boundary. Only return public fields and stable failure codes."""

import os
import shutil
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from functools import partial, wraps
from pathlib import Path
from typing import Any, ParamSpec

from . import __version__, asr, covers, diagnostics, mcp_access
from .auth import Session, storage
from .contracts import ReadingApi, SuiError
from .cover_links import CoverLinks
from .cursors import PrivateCursors
from .explore.search_types import PERSONAL, normalize
from .explore.session import SearchSession
from .favorite_access import Scope, current_scope, generation
from .favorite_hints import RecentFavorites
from .media import check_resolver
from .network import Api, Network
from .network.api import track_expiry

P = ParamSpec("P")
Result = dict[str, Any]


def _profile() -> Path:
    try:
        profile = Path.home()
    except RuntimeError:
        profile = None
    if profile is not None and profile.is_absolute():
        return profile

    # Some Windows stdio hosts omit USERPROFILE and HOMEPATH. Ask Windows for
    # the same user's profile, never the working directory or a temp folder.
    if os.name != "nt":
        raise SuiError("INVALID_HOME")
    import pywintypes
    from win32com.shell import shell

    try:
        return Path(shell.SHGetKnownFolderPath(shell.FOLDERID_Profile))
    except (OSError, pywintypes.com_error, pywintypes.error):
        raise SuiError("INVALID_HOME") from None


def home() -> Path:
    override = os.environ.get("SUIBILI_HOME")
    try:
        path = Path(override).expanduser() if override else _profile() / ".suibili"
    except RuntimeError:
        raise SuiError("INVALID_HOME") from None
    if not path.is_absolute():
        raise SuiError("INVALID_HOME")
    return path


def session() -> Session:
    return Session(home(), Network())


def public(action: Callable[P, Awaitable[Result]]) -> Callable[P, Awaitable[Result]]:
    @wraps(action)
    async def safe(*args: P.args, **kwargs: P.kwargs) -> Result:
        try:
            with diagnostics.operation(home(), action.__name__):
                return await action(*args, **kwargs)
        except SuiError as exc:
            return {"error": exc.code}
        except Exception:
            # Raw transport exceptions can include URLs, headers and process arguments.
            return {"error": "INTERNAL_ERROR"}

    return safe


@public
async def status(*, verify: bool = False) -> Result:
    return await session().status(verify=verify)


@public
async def video(url: str, *, account: bool = False) -> Result:
    network = Network()
    if not account:
        return await network.video(url)
    auth = Session(home(), network)
    cookies = await auth.cookies()
    if not cookies:
        raise SuiError("LOGIN_REQUIRED")
    with track_expiry(cookies, auth.expire_if_current):
        return await network.video(url, cookies=cookies)


@public
async def doctor() -> Result:
    from .preferences import smart_count

    diagnostics.stage("asr_config")
    settings = _settings()
    result = {
        "version": __version__,
        "log_retention_days": diagnostics.RETENTION_DAYS,
        "session_store": storage.backend_name(home()),
        "asr": asr.describe(settings, show_names=_permitted("asr")),
        "asr_engines_installed_by_suibili": False,
        "media": {
            "ffmpeg": bool(shutil.which("ffmpeg")),
            "yt_dlp": bool(shutil.which("yt-dlp")),
            "count": smart_count(home()),
        },
    }
    if diagnostics.is_mcp():
        result["mcp_access"] = mcp_access.effective()
    return result


def _settings() -> asr.AsrConfig:
    path = home() / "config.toml"
    return asr.load_config(path if path.exists() else None)


def _permitted(scope: str) -> bool:
    return not diagnostics.is_mcp() or scope in mcp_access.effective()


def _grant(scope: str) -> None:
    if not _permitted(scope):
        raise SuiError("ACCESS_DENIED")


def _library_grants() -> frozenset[str]:
    scopes = PERSONAL | {"favorite_proposals", "favorites_private"}
    return scopes.intersection(mcp_access.effective()) if diagnostics.is_mcp() else scopes


def _optional_asr(enabled: bool, provider: str | None) -> asr.AsrConfig | None:
    if not enabled:
        if provider is not None:
            raise SuiError("INVALID_REQUEST")
        return None
    return _settings().select(provider)


async def _access(scope: str) -> tuple[Session, dict[str, str]]:
    """Account access is explicit in the CLI and separately granted by the MCP host."""
    mcp = diagnostics.is_mcp()
    _grant(scope)
    auth = session()
    cookies = await auth.cookies(refresh=not mcp)
    if not cookies:
        raise SuiError("LOGIN_REQUIRED")
    return auth, cookies


async def _content(account: bool) -> ReadingApi:
    if not account:
        return Api(Network())
    auth, cookies = await _access("content")
    return Api(Network(), cookies, on_expired=auth.expire_if_current)


async def _favorite_hints(recent: RecentFavorites | None, auth: Session, ticket: str):
    if recent is None or not diagnostics.is_mcp() or not _permitted("favorite_proposals"):
        return None
    try:
        space = await auth.note_space(expected_ticket=ticket)
    except SuiError:
        # A legacy/unbound session may read its list without a proposal partition.
        return None
    return partial(recent.remember, space)


@public
async def list_videos(
    *,
    source: str,
    target: int | None = None,
    limit: int = 10,
    cursor: str | None = None,
    include_cover: bool = False,
    public_only: bool = False,
    recent: RecentFavorites | None = None,
    searches: SearchSession | None = None,
) -> Result:
    if (
        source not in {"history", "toview", "favorites"}
        or type(public_only) is not bool
        or ((target is not None or public_only) and source != "favorites")
    ):
        raise SuiError("INVALID_REQUEST")
    auth, cookies = await _access(source)
    from . import library

    favorites = current_scope(public_only) if source == "favorites" else None
    epoch = generation()
    scope = PrivateCursors(cookies["SESSDATA"], f"{source}:{target}:{favorites}:{epoch}")
    if cursor is not None and not isinstance(cursor, str):
        raise SuiError("INVALID_CURSOR")
    position = scope.open(cursor) if cursor is not None else None
    state = searches or SearchSession()
    state.bind(cookies["SESSDATA"], _library_grants(), generation=epoch, favorites=favorites)
    if recent is not None:
        recent.bind(favorites)
    directory = (
        recent.directory_for(cursor)
        if recent and source == "favorites" and target is None
        else None
    )
    remember = None
    if source == "favorites" and target is not None:
        if collect := await _favorite_hints(recent, auth, cookies["SESSDATA"]):
            remember = partial(collect, target)

    api = Api(Network(), cookies)
    # Reuse one transport across upstream pages. A directory continuation
    # already in memory should need no transport at all.
    # A nav response can mark the profile logged out even under a success code.
    with state.reading(source, recent) as cache, track_expiry(cookies, auth.expire_if_current):
        async with nullcontext() if directory and directory.rows else api.pool():
            result = await library.list_videos(
                api,
                source=source,
                target=target,
                limit=limit,
                cursor=position,
                include_cover=include_cover,
                remember=remember,
                directory=directory,
                cache=cache,
            )
    if favorites is not None and favorites != Scope.OWNER:
        result["favorites_scope"] = favorites.value
    if result.get("partial_error"):
        diagnostics.partial_error(result["partial_error"])
    if result.get("next_cursor") is not None:
        result["next_cursor"] = scope.seal(result["next_cursor"])
    if directory is not None:
        directory.cursor = result["next_cursor"]
        recent.directory = directory if directory.cursor else None
    return result


class Timelines:
    """Per-server continuations. Don't keep a ticket or mix private and public tracks."""

    def __init__(self):
        self.subtitles = {}
        self.danmaku = {}
        self.comments = {}
        self._private = {}
        self._marker = None

    def for_login(self, ticket: str, kind: str = "subtitles") -> dict:
        scope = PrivateCursors(ticket, f"reading-continuation:{generation()}")
        if self._marker:
            try:
                scope.open(self._marker)
            except SuiError:
                pass
            else:
                return self._private.setdefault(kind, {})
        self._marker = scope.seal("reading")
        self._private = {}
        return self._private.setdefault(kind, {})


@public
async def extract(
    url: str, *, account: bool = False, timelines: Timelines | None = None, **filters
) -> Result:
    from . import reading

    if account and timelines is not None:
        auth, cookies = await _access("content")
        api = Api(Network(), cookies, on_expired=auth.expire_if_current)
        cache = timelines.for_login(cookies["SESSDATA"])
    else:
        api = await _content(account)
        cache = timelines.subtitles if timelines is not None else None
    return await reading.extract(api, url, cache=cache, **filters)


def _search_result(result: Result) -> Result:
    if failure := result.get("error") or result.get("partial_error"):
        diagnostics.partial_error(failure)
    return result


@public
async def discover(
    *,
    source: str | None = None,
    uid: int | None = None,
    query: str | None = None,
    limit: int = 10,
    cursor: str | None = None,
    public_only: bool = False,
    searches: SearchSession | None = None,
    recent: RecentFavorites | None = None,
    **filters,
) -> Result:
    from . import explore
    from .explore import native, personal

    if type(public_only) is not bool:
        raise SuiError("INVALID_REQUEST")
    if not public_only and not any(value is not None for value in filters.values()):
        api = Api(Network())
        async with api.pool():
            result = await explore.discover(
                api,
                source="search" if source is None else source,
                query=query,
                uid=uid,
                limit=limit,
                cursor=cursor,
                cache=searches.discovery if searches else None,
            )
        return _search_result(result)
    if source is not None or uid is not None or type(limit) is not int or limit < 1:
        raise SuiError("INVALID_REQUEST")
    q = normalize(query=query, **filters)
    state = searches or SearchSession()
    requested = PERSONAL.intersection(q.scopes)
    if public_only and "favorites" not in requested:
        raise SuiError("INVALID_REQUEST")
    grants = _library_grants()
    favorites = current_scope(public_only) if "favorites" in requested & grants else None
    network = Network()
    anonymous = Api(network)
    private = None
    remember = None
    login_error = "LOGIN_REQUIRED"
    flow = state.public
    if requested:
        allowed = requested & grants
        ticket = None
        if allowed:
            try:
                auth, cookies = await _access(next(iter(allowed)))
            except SuiError as exc:
                login_error = exc.code
            else:
                ticket = cookies["SESSDATA"]
                private = Api(network, cookies)
                if "favorites" in allowed:
                    remember = await _favorite_hints(recent, auth, ticket)
        state.bind(ticket, grants, generation=generation(), favorites=favorites)
        if recent is not None:
            recent.bind(favorites)
        if private is None and len(requested) == len(q.scopes):
            raise SuiError(login_error if allowed else mcp_access.denial_code(requested))
        flow = state.private

    async def fetch(scope: str, position):
        if scope not in PERSONAL:
            return await native.fetch(anonymous, q, scope, position)
        if scope not in grants:
            raise SuiError(mcp_access.denial_code({scope}))
        if private is None:
            raise SuiError(login_error)
        with state.reading(scope, recent) as cache, track_expiry(cookies, auth.expire_if_current):
            return await personal.fetch(private, q, scope, position, cache, remember=remember)

    async with network.pool():
        result = await flow.run(q, fetch, limit=limit, cursor=cursor)
    if favorites is not None and favorites != Scope.OWNER:
        result["favorites_scope"] = favorites.value
    return _search_result(result)


@public
async def search_uploaders(
    *, query: str, limit: int = 10, cursor: str | None = None, cache: dict | None = None
) -> Result:
    from .explore import native

    api = Api(Network())
    async with api.pool():
        result = await native.uploaders(api, query=query, limit=limit, cursor=cursor, cache=cache)
    return _search_result(result)


@public
async def comments(
    url: str, *, account: bool = False, timelines: Timelines | None = None, **filters
) -> Result:
    from . import explore

    if account and timelines is not None:
        auth, cookies = await _access("content")
        api = Api(Network(), cookies, on_expired=auth.expire_if_current)
        cache = timelines.for_login(cookies["SESSDATA"], "comments")
    else:
        api = await _content(account)
        cache = timelines.comments if timelines is not None else None
    return await explore.comments(api, url, cache=cache, **filters)


@public
async def danmaku(url: str, *, timelines: Timelines | None = None, **filters) -> Result:
    from . import explore

    cache = timelines.danmaku if timelines is not None else None
    return await explore.danmaku(await _content(False), url, cache=cache, **filters)


@public
async def video_covers(bvids: list[str], links: CoverLinks) -> Result:
    _grant("media")
    diagnostics.stage("covers")
    api = Api(Network())
    async with api.pool():
        return await covers.render(api, bvids, links)


@public
async def media(
    url: str,
    *,
    account: bool = False,
    query: str | None = None,
    terms: list[str] | None = None,
    asr_fallback: bool = False,
    provider: str | None = None,
    **options,
) -> Result:
    _grant("media")
    check_resolver(options.get("resolver", "native"), account=account)
    if options.get("count") is None:
        if options.get("mode") == "smart":
            from .preferences import smart_count

            options["count"] = smart_count(home())
        else:
            options["count"] = 6
    if options.get("mode") == "smart":
        if asr_fallback:
            _grant("asr")
        from .media import smart

        smart.validate(options, query, terms)
        settings = _optional_asr(asr_fallback, provider)
        return await smart.capture(
            await _content(account),
            url,
            home(),
            query=query,
            terms=terms or [],
            config=settings,
            **options,
        )
    if query is not None or terms is not None or asr_fallback or provider is not None:
        raise SuiError("INVALID_REQUEST")
    from .media.pipeline import capture

    return await capture(await _content(account), url, home(), **options)


@public
async def transcribe(
    url: str, *, account: bool = False, force: bool = False, provider: str | None = None, **options
) -> Result:
    _grant("asr")
    check_resolver(options.get("resolver", "native"), account=account)
    if force and diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")
    settings = _settings()
    if not settings.enabled:
        raise SuiError("asr_disabled")
    settings = settings.select(provider)
    from .media.pipeline import recognize

    return await recognize(await _content(account), url, home(), settings, force=force, **options)


def _library_path(library: str | None) -> Path:
    if library is None:
        return home() / "notes"
    if diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")
    path = Path(library)
    if not path.is_absolute() or ".." in path.parts:
        raise SuiError("INVALID_REQUEST")
    return path


@public
async def note(
    url: str,
    *,
    account: bool = False,
    library: str | None = None,
    start_ms: int = 0,
    duration_ms: int | None = None,
    frames: bool = False,
    count: int | None = None,
    timestamps_ms: list[int] | None = None,
    lead: str = "",
    points: list[str] | None = None,
    new_version: bool = False,
    asr_fallback: bool = False,
    provider: str | None = None,
) -> Result:
    _grant("notes")
    if frames or timestamps_ms is not None:
        _grant("media")
    if asr_fallback:
        _grant("asr")
    if account:
        _grant("content")
    from .notes import service

    if type(new_version) is not bool:
        raise SuiError("INVALID_REQUEST")
    root = _library_path(library)
    annotations = service.validate(
        start_ms, duration_ms, frames, count, timestamps_ms, lead, points, asr_fallback
    )
    settings = _optional_asr(asr_fallback, provider)
    if account:
        auth, cookies = await _access("content")
        ticket = cookies["SESSDATA"]
        scope = await auth.note_space(allow_lookup=True, expected_ticket=ticket)
    else:
        cookies = None
        scope = "public"

    async def verify() -> None:
        if account and await auth.note_space(expected_ticket=ticket) != scope:
            raise SuiError("SESSION_BUSY")

    return await service.export(
        root / scope,
        Api(Network(), cookies, on_expired=auth.expire_if_current if account else None),
        url,
        start_ms=start_ms,
        duration_ms=duration_ms,
        count=(count or 6) if frames else len(timestamps_ms or []),
        marks=timestamps_ms,
        lead=lead,
        points=annotations,
        new_version=new_version,
        config=settings,
        verify=verify,
    )


async def _saved_library(library: str | None, account: bool) -> Path:
    root = _library_path(library)
    if not account:
        return root / "public"
    _grant("content")
    return root / await session().note_space()


@public
async def find(
    query: str,
    *,
    account: bool = False,
    library: str | None = None,
    limit: int = 10,
    cursor: str | None = None,
) -> Result:
    _grant("notes")
    from .notes import index

    return index.search_page(
        await _saved_library(library, account), query, limit=limit, cursor=cursor
    )


@public
async def reindex(*, account: bool = False, library: str | None = None) -> Result:
    if diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")
    from .notes import service

    return service.rebuild(await _saved_library(library, account))
