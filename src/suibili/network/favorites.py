"""One fixed favorite mutation; no arbitrary URL, body, headers or redirects."""

from suibili import diagnostics
from suibili.contracts import SuiError

from . import Network, _cookie_header
from .api import _data


async def deal(network: Network, cookies: dict[str, str], aid: int, folder: int, add: bool) -> None:
    if diagnostics.is_mcp() or not cookies.get("SESSDATA") or not cookies.get("bili_jct"):
        raise SuiError("ACCESS_DENIED")
    if type(add) is not bool or not all(type(v) is int and 0 < v < 2**63 for v in (aid, folder)):
        raise SuiError("INVALID_REQUEST")
    data = {
        "rid": str(aid),
        "type": "2",
        "csrf": cookies["bili_jct"],
        "add_media_ids" if add else "del_media_ids": str(folder),
    }
    response = await network._send(
        "POST",
        "https://api.bilibili.com/x/v3/fav/resource/deal",
        data=data,
        headers=_cookie_header(("SESSDATA", "bili_jct"), cookies),
    )
    _data(response.content, sent_ticket=True)
