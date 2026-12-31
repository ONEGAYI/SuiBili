"""Trusted console routes. The web host authenticates the device before dispatch."""

import asyncio
from contextlib import ExitStack

from suibili import access_policy, app, diagnostics, mcp_access
from suibili.auth.storage import Store
from suibili.contracts import SuiError


def _dispatch(action: str, data: dict, space: str) -> dict:
    if diagnostics.is_mcp():
        raise SuiError("ACCESS_DENIED")
    if not isinstance(data, dict):
        raise SuiError("INVALID_REQUEST")
    home = app.home()
    if action == "access.list" and not data:
        state = access_policy.read(home)
        if mcp_access.active_space(home) != space:
            raise SuiError("ACCESS_DENIED")
        return state.describe(space)

    key = data.get("id")
    if not isinstance(key, str) or not key:
        raise SuiError("INVALID_REQUEST")
    with ExitStack() as stack:
        # Match logout's lock order. Even while a confirmed execution owns the
        # account lease we may safely remove rights, but never establish new ones.
        revoke_only = False
        try:
            stack.enter_context(Store(home).locked())
        except SuiError as exc:
            if exc.code != "SESSION_BUSY":
                raise
            revoke_only = True
        state = stack.enter_context(access_policy.edit(home))
        if mcp_access.active_space(home) != space:
            raise SuiError("ACCESS_DENIED")
        if action == "access.update" and data.keys() <= {"id", "grants", "revision"}:
            client = state.clients.get(key)
            before = client.saved(space) if client and client.registered else None
            state.update(space, key, data.get("grants"), data.get("revision"))
            if revoke_only and (before is None or set(client.saved(space)).difference(before)):
                raise SuiError("SESSION_BUSY")
        elif action == "access.decide" and data.keys() == {"id", "approve"}:
            if revoke_only and data["approve"]:
                raise SuiError("SESSION_BUSY")
            state.decide(space, key, data["approve"])
        else:
            raise SuiError("INVALID_REQUEST")
    return {"ok": True}


async def dispatch(action: str, data: dict, space: str) -> dict:
    return await asyncio.to_thread(_dispatch, action, data, space)
