"""MCP delivery guard, optional advice and read-only waiting on an existing id."""

import asyncio
import base64
import json
import re
from functools import wraps

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import ValidationError

from . import diagnostics, mcp_access
from .access_policy import DEPENDENTS
from .contracts import SuiError
from .explore.search_flow import SearchPage


def _console(boot: dict | None) -> dict | None:
    if boot is None:
        return None
    url = boot.get("url")
    if isinstance(url, str) and (
        match := re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/", url)
    ):
        if int(match[1]) <= 65535:
            return {"available": True, "url": url}
    code = boot.get("error")
    if code not in (
        "WEB_PORT_IN_USE",
        "WEB_START_FAILED",
        "SESSION_BUSY",
        "INVALID_REQUEST",
        "asr_config_syntax",
    ):
        code = "WEB_UNAVAILABLE"
    return {
        "available": False,
        "error": code,
        "next_action": "启动时未能连接管理台。请本人用 suibili desk web 核对端口和配置。",
    }


async def wait_for_status(read, wait_ms: int) -> dict:
    if type(wait_ms) is not int or not 0 <= wait_ms <= 30_000:
        raise SuiError("INVALID_REQUEST")
    if not wait_ms:
        return await read()
    latest = None
    try:
        async with asyncio.timeout(wait_ms / 1000):
            while True:
                latest = await read()
                if latest.get("status") not in ("pending", "running"):
                    return latest
                await asyncio.sleep(min(0.25, max(0.01, wait_ms / 5000)))
    except TimeoutError:
        if latest is None:
            return {
                "error": "NETWORK_TIMEOUT",
                "next_action": "未取得状态，按原编号查询，不重新投递。",
            }
        return latest


def _covers(result: dict) -> CallToolResult:
    images = result.pop("jpegs", [])
    if "jpeg" in result:
        images.append(result.pop("jpeg"))
    content = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
    for jpeg in images:
        content.append(
            ImageContent(
                type="image",
                mimeType="image/jpeg",
                data=base64.b64encode(jpeg).decode("ascii"),
            )
        )
    return CallToolResult(content=content, structuredContent=result)


def _required(name: str, args: dict) -> list[str]:
    if name.startswith("bili_fav_"):
        return ["favorites", "favorite_proposals"]
    if name == "bili_list":
        return [args["source"]]
    scopes = []
    if name in ("bili_note", "bili_find"):
        scopes.append("notes")
    if (
        name in ("bili_media", "bili_covers")
        or args.get("frames")
        or args.get("timestamps_ms") is not None
    ):
        scopes.append("media")
    if name == "bili_transcribe" or args.get("asr_fallback"):
        scopes.append("asr")
    if args.get("account"):
        scopes.append("content")
    return scopes


def _denial(view: mcp_access.View, scope: str) -> dict:
    if view.source == "unavailable":
        return {"error": view.error, "message": "客户端绑定不可用。请本人核对宿主配置与存储。"}
    if scope not in view.limit:
        return {
            "error": "ACCESS_DENIED",
            "scope": scope,
            "message": "宿主强制限制此权限，无法申请。",
        }
    if view.source == "startup":
        return {
            "error": "ACCESS_DENIED",
            "message": "请本人先在管理台 → Agent 管理中登记此客户端。",
        }
    if view.error:
        return {"error": view.error}
    if view.source == "legacy":
        return {"error": "ACCESS_DENIED"}
    result = {"error": "ACCESS_DENIED", "scope": scope, "message": "此客户端尚未获得本项授权。"}
    if scope in DEPENDENTS and "favorites" not in view.grants:
        result["message"] = "此权限需要先获准读取公开收藏。"
    else:
        result["requestable"] = scope not in view.blocked
    return result


def _private_miss(result: dict, args: dict) -> bool:
    # More permissions cannot add hits to a caller-selected set of public folders.
    if args.get("target") is not None or args.get("folder_ids") is not None:
        return False
    if args.get("public_only") or result.get("favorites_scope") != "public_only":
        return False
    lane = result.get("coverage", {}).get("favorites")
    if lane is not None:
        return bool(lane.get("complete") and not lane.get("matched") and not lane.get("error"))
    return result.get("items") == [] and not any(
        result.get(k) for k in ("has_more", "next_cursor", "error", "partial_error")
    )


def _receipt_action(name: str, result: dict) -> str | None:
    """Acceptance and per-row evidence take precedence over a transport error."""
    unknown = result.get("acceptance") == "unknown"
    if not unknown and name not in ("bili_fav_status", "bili_fav_open"):
        return None
    errors = {result.get("error"), result.get("partial_error")}
    limited = "RATE_LIMITED" in errors
    wait = "暂停请求，待限流解除后" if limited else ""
    login = "确认登录后，" if errors.intersection({"LOGIN_REQUIRED", "SESSION_EXPIRED"}) else ""
    if unknown:
        return (
            "权限或账号已变化，受理情况未知，不得自动重投。"
            f"{wait}请本人{login}按来源、时间和内容核对原单，找回完整编号。"
        )
    rows = result.get("results", ())
    unresolved = result.get("status") == "uncertain" or "uncertain" in rows
    if not unresolved and not limited:
        return None
    if result.get("status") == "pending" and rows and all(row == "not_sent" for row in rows):
        return f"预检受限，未发送写入。{wait}请本人{login}按原编号重新核对并确认，不要重投。"
    detail = "有写入结果尚未核实。" if unresolved else ""
    if result.get("partial_error") == "RATE_LIMITED":
        detail += "去向核对受限，已核实的逐项结果不变。"
    if login:
        wait += "请本人" + login
    return f"{detail}{wait}只按原编号查状态，不得重发或重投。"


def _search_errors(view, result):
    """A logged-out managed client has no active grants. Report the actual reason per lane."""
    for scope, lane in result.get("coverage", {}).items():
        if scope not in ("history", "favorites", "toview"):
            continue
        if lane.get("error") != "ACCESS_DENIED" or scope in view.grants:
            continue
        denial = _denial(view, scope)
        lane.update(denial)
        for field in ("error", "partial_error"):
            if result.get(field) == "ACCESS_DENIED":
                result[field] = denial["error"]


class PolicyServer(FastMCP):
    """A stdio connection owns this advice set; no process-global or persistent flags."""

    def __init__(self, *args, connection: mcp_access.Connection, web: dict | None, **kwargs):
        super().__init__(*args, **kwargs)
        self.connection = connection
        self._web = _console(web)
        self._seen = set()

    async def call_tool(self, name, arguments):
        try:
            return await super().call_tool(name, arguments)
        except ToolError as exc:
            # FastMCP wraps pydantic errors with raw argument values. Never forward these.
            invalid = exc.__cause__ is None or isinstance(exc.__cause__, ValidationError)
            result = {"error": "INVALID_REQUEST" if invalid else "INTERNAL_ERROR"}
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(result))],
                structuredContent=result,
                isError=True,
            )

    def _advise(self, view, name, args, result):
        def hint(topic, text):
            marker = (view.generation, topic)
            if marker not in self._seen:
                self._seen.add(marker)
                result["hint"] = text

        if name == "bili_doctor" and not result.get("error"):
            result["mcp_policy"] = view.describe()
            if self._web is not None:
                result["web"] = self._web
        if name == "bili_search":
            _search_errors(view, result)
        for entry in (result, *result.get("coverage", {}).values()):
            if entry.get("requestable"):
                hint(
                    "request:" + entry["scope"],
                    "确有需要时先征得用户同意，再用 bili_access_request 申请。",
                )
                break
        if name == "bili_fav_propose" and result.get("id") and view.source == "legacy":
            result["message"] = "未登记客户端仅可在本连接按原编号回查，断线后请本人到审批中心续办。"
        if name.startswith("bili_access_"):
            if result.get("status") == "pending":
                result["next_action"] = (
                    "等待本人在管理台 → Agent 管理处理。按原编号查询，不重复申请。"
                )
            elif result.get("status") == "rejected":
                result["next_action"] = "本人已拒绝，停止申请。"
        failure = result.get("error") or result.get("partial_error")
        if self._web and (
            (name == "bili_access_request" and result.get("status") == "pending")
            or (view.source == "startup" and failure == "ACCESS_DENIED")
            or (view.source == "management" and failure in ("LOGIN_REQUIRED", "SESSION_EXPIRED"))
        ):
            result["web"] = self._web
        if action := _receipt_action(name, result):
            result["next_action"] = action
        elif failure == "INVALID_CURSOR":
            result["next_action"] = "续点失效，请按当前范围从首页重新查询。"
        elif failure == "RATE_LIMITED":
            result["next_action"] = (
                "停止请求，限流解除后用 next_cursor 续查。"
                if result.get("next_cursor")
                else "停止请求，限流解除后再查。"
            )
        elif failure in ("LOGIN_REQUIRED", "SESSION_EXPIRED") and name == "bili_search":
            result["next_action"] = "请本人确认登录后，按当前范围从首页重新查询。"
        elif failure in ("LOGIN_REQUIRED", "SESSION_EXPIRED") and view.source == "management":
            result["next_action"] = "请本人在管理台确认登录后再查询。"
        elif failure in ("asr_disabled", "asr_config_missing", "asr_provider_unknown"):
            hint(
                "asr:" + failure,
                "请本人核对语音识别设置，用 bili_doctor 查看生效服务，不自动更换服务。",
            )
        if _private_miss(result, args) and "favorites_private" not in view.grants | view.blocked:
            if "favorites_private" not in view.limit:
                hint("private", "宿主仅允许公开收藏，不能申请私密收藏。")
            elif view.source == "management":
                hint(
                    "private",
                    "若确需私密收藏，先询问用户再申请 favorites_private。本人可在管理台 → Agent 管理收回。",
                )
            elif view.source == "legacy":
                hint(
                    "private",
                    "仅查公开收藏。若确需私密收藏，请本人核对宿主的 favorites_private 授权。",
                )

    async def _invoke(self, fn, args: dict, view: mcp_access.View):
        name = fn.__name__
        result = {}
        payload = None
        try:
            required = _required(name, args)
            missing = next((s for s in required if s not in view.grants), None)
            if name == "bili_access_request" and args["scope"] in mcp_access.SCOPES:
                if (
                    args["scope"] not in view.limit
                    or view.source == "startup"
                    or (args["scope"] in DEPENDENTS and "favorites" not in view.grants)
                ):
                    missing = args["scope"]
            if missing:
                result = _denial(view, missing)
            else:
                payload = await fn(**args)
                result = dict(payload)
                if required or name in (
                    "bili_doctor",
                    "bili_search",
                    "bili_access_request",
                    "bili_access_status",
                ):
                    view = mcp_access.recheck()
        except SuiError as exc:
            accepted = result.get("id")
            if name == "bili_search" and isinstance(payload, SearchPage):
                result = payload.public_only(exc.code)
                if exc.code == "ACCESS_DENIED" and ("partial_error" in result or "error" in result):
                    result["next_action"] = "账号或权限已变化，请按当前范围从首页重新查询。"
            else:
                result = {"error": exc.code}
            if name in ("bili_fav_propose", "bili_access_request") and accepted:
                result.update(acceptance="unknown", retry_allowed=False)
        self._advise(view, name, args, result)
        return _covers(result) if name == "bili_covers" else result

    def guarded_tool(self, *, annotations):
        def register(fn):
            @wraps(fn)
            async def guarded(**args):
                with diagnostics.mcp_call(), self.connection.call() as view:
                    return await self._invoke(fn, args, view)

            return self.tool(annotations=annotations)(guarded)

        return register
