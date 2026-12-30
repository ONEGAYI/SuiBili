"""Typed video changes for the local approval desk."""

from suibili import diagnostics
from suibili.contracts import SuiError

from . import Network, _cookie_header
from .api import _envelope


async def _post(network: Network, cookies: dict[str, str], operation: str, fields: dict) -> None:
    if diagnostics.is_mcp() or not cookies.get("SESSDATA") or not cookies.get("bili_jct"):
        raise SuiError("ACCESS_DENIED")
    with diagnostics.endpoint("favorite_" + operation.replace("-", "_")):
        response = await network._send(
            "POST",
            "https://api.bilibili.com/x/v3/fav/resource/" + operation,
            data={**fields, "csrf": cookies["bili_jct"]},
            headers=_cookie_header(("SESSDATA", "bili_jct"), cookies),
        )
        # Batch acknowledgements may carry data=0; validate only the envelope.
        _envelope(response.content, sent_ticket=True)


async def deal(network: Network, cookies: dict[str, str], aid: int, folder: int, add: bool) -> None:
    if type(add) is not bool or not all(type(v) is int and 0 < v < 2**63 for v in (aid, folder)):
        raise SuiError("INVALID_REQUEST")
    data = {
        "rid": str(aid),
        "type": "2",
        "add_media_ids" if add else "del_media_ids": str(folder),
    }
    await _post(network, cookies, "deal", data)


async def write(network, cookies, mid, aids, source, target, *, move=False):
    """One POST per group. Never use whole-folder clean or silently replay a batch."""
    ids = [mid, *aids, *(v for v in (source, target) if v is not None)]
    if source == target or not all(type(v) is int and 0 < v < 2**63 for v in ids):
        raise SuiError("INVALID_REQUEST")
    if type(move) is not bool or (move and (source is None or target is None)):
        raise SuiError("INVALID_REQUEST")
    if not 1 <= len(aids) <= 20 or len(set(aids)) != len(aids):
        raise SuiError("INVALID_REQUEST")
    if len(aids) == 1 and not move:
        return await deal(network, cookies, aids[0], target or source, target is not None)
    if source is None:
        raise SuiError("INVALID_REQUEST")
    fields = {"platform": "web", "resources": ",".join(f"{v}:2" for v in aids)}
    if target is None:
        await _post(network, cookies, "batch-del", dict(fields, media_id=str(source)))
    else:
        await _post(
            network,
            cookies,
            "move" if move else "copy",
            dict(fields, mid=str(mid), src_media_id=str(source), tar_media_id=str(target)),
        )
