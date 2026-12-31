"""Loopback owner UI: one packaged document and an authenticated JSON surface."""

import asyncio
import json
import re
import secrets
from contextlib import asynccontextmanager
from importlib.resources import files
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from suibili import app as service
from suibili import diagnostics, preferences
from suibili.contracts import SuiError
from suibili.favorite_review import folder_id

_BOOTSTRAP = {"auth.status", "auth.start", "auth.poll", "auth.cancel"}
_ACCOUNT = {"auth.logout", "auth.revoke"}
_ACCESS = {"access.list", "access.update", "access.decide"}
_REVIEW = {
    "review.list",
    "review.clear",
    "review.open",
    "review.contents",
    "review.covers",
    "review.select",
    "review.revise",
    "review.execute",
    "review.decline",
    "review.status",
    "review.reconcile",
}
_ACTIONS = (
    _BOOTSTRAP
    | _ACCOUNT
    | _ACCESS
    | _REVIEW
    | {
        "settings.get",
        "settings.update",
        "library.list",
    }
)
_LIMIT = 128 * 1024
_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}


def _error(code: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=_HEADERS)


def _html() -> str:
    source = files("suibili.desktop").joinpath("index.html").read_text(encoding="utf-8")
    # Desktop needs eval for the native proxy. HTTP has no such proxy, and uses a
    # nonce instead. The original meta policy forbids even same-origin fetch().
    source = re.sub(r'<meta http-equiv="Content-Security-Policy"[^>]*>', "", source)
    return source.replace("<html ", '<html data-suibili="web" ', 1).replace(
        "<title>SuiBili · 收藏整理</title>", "<title>SuiBili · 本地管理台</title>"
    )


def _document(template: str) -> HTMLResponse:
    nonce = secrets.token_urlsafe(24)
    html = template.replace('<script type="module"', f'<script type="module" nonce="{nonce}"')
    policy = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
        "img-src data: blob: https://i0.hdslb.com https://i1.hdslb.com https://i2.hdslb.com; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return HTMLResponse(html, headers={**_HEADERS, "Content-Security-Policy": policy})


async def _library(data: dict) -> dict:
    target, cursor = data.get("target"), data.get("cursor")
    if data.keys() - {"target", "cursor"} or (cursor is not None and not isinstance(cursor, str)):
        raise SuiError("INVALID_REQUEST")
    if target is not None:
        target = folder_id(target)
    result = await service.list_videos(source="favorites", target=target, cursor=cursor, limit=40)
    if "items" in result:
        result = {**result, "has_more": bool(result.get("next_cursor"))}
        if target is None:
            result["items"] = [{**row, "media_id": str(row["media_id"])} for row in result["items"]]
    return result


async def _body(request: Request) -> dict:
    if request.headers.get("content-type", "").partition(";")[0].strip() != "application/json":
        raise SuiError("INVALID_REQUEST")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > _LIMIT:
            raise SuiError("INVALID_REQUEST")
        body.extend(part)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise SuiError("INVALID_REQUEST") from None
    if not isinstance(data, dict):
        raise SuiError("INVALID_REQUEST")
    return data


def create_app(home: Path, port: int, *, identity=None, reviews=None, health=None) -> Starlette:
    if identity is None:
        from .identity import Identity

        identity = Identity(home)
    if reviews is None:
        from .review import Reviews

        reviews = Reviews(home)

    host = f"127.0.0.1:{port}"
    origin = "http://" + host
    template = _html()

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await reviews.close()
            await identity.close()

    def valid_host(request):
        return request.headers.getlist("host") == [host]

    async def index(request):
        if not valid_host(request):
            return _error("ACCESS_DENIED", 403)
        return _document(template)

    async def ready(request):
        nonce = request.headers.get("x-suibili-probe", "")
        if health is None or not valid_host(request) or not re.fullmatch("[0-9a-f]{48}", nonce):
            return _error("INVALID_REQUEST", 404)
        return JSONResponse({"proof": health(nonce)}, headers=_HEADERS)

    async def dispatch(action, data, device, generation):
        if action in _BOOTSTRAP and not (action == "auth.start" and data.get("switch")):
            return await identity.dispatch(action, data, device)
        if not generation or await identity.generation(device) != generation:
            raise SuiError("SESSION_EXPIRED")
        if action in _ACCOUNT or action == "auth.start":
            return await identity.dispatch(action, data, device, expected_generation=generation)
        space = await identity.authorize(device)
        if action in _ACCESS:
            from . import access

            result = await access.dispatch(action, data, space)
        elif action in _REVIEW:
            result = await reviews.dispatch(action, data, space, generation)
        elif action == "library.list":
            result = await _library(data)
        else:
            from suibili.auth.storage import backend_name

            if action == "settings.update":
                result = await asyncio.to_thread(preferences.update_settings, home, data)
            else:
                result = preferences.read_settings(home)
            result.update(session_store=backend_name(home), active_port=port)
        # An account switch or unpairing can race with a slow folder load.
        if await identity.generation(device) != generation:
            raise SuiError("SESSION_EXPIRED")
        return result

    async def rpc(request):
        action = request.path_params["action"]
        if action not in _ACTIONS:
            return _error("INVALID_REQUEST", 404)
        headers = request.headers
        device = headers.get("x-suibili-device", "")
        if (
            not valid_host(request)
            or headers.getlist("origin") != [origin]
            or headers.get("sec-fetch-site", "same-origin") != "same-origin"
            or len(headers.getlist("x-suibili-device")) != 1
            or not re.fullmatch("[0-9a-f]{64}", device)
        ):
            return _error("ACCESS_DENIED", 403)
        try:
            with diagnostics.web_call():
                result = await dispatch(
                    action, await _body(request), device, headers.get("x-suibili-session", "")
                )
            return JSONResponse(result, headers=_HEADERS)
        except SuiError as exc:
            return _error(
                exc.code,
                {
                    "ACCESS_DENIED": 403,
                    "SESSION_EXPIRED": 401,
                    "LOGIN_REQUIRED": 401,
                    "SESSION_BUSY": 409,
                }.get(exc.code, 400),
            )
        except Exception:
            # The underlying exception or traceback may contain a credential.
            return _error("INTERNAL_ERROR", 500)

    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", index, methods=["GET"]),
            Route("/_ready", ready, methods=["GET"]),
            Route("/api/{action}", rpc, methods=["POST"]),
        ],
    )
