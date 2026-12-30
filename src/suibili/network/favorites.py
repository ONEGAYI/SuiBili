"""Typed video and folder changes for the local approval desk."""

from suibili import diagnostics
from suibili.contracts import SuiError

from . import Network, _cookie_header
from .api import _envelope, _object


class Rejected(SuiError):
    """The service explicitly rejected a mutation, even if its code is unfamiliar."""


async def _post(network: Network, cookies: dict[str, str], operation: str, fields: dict) -> None:
    if diagnostics.is_mcp() or not cookies.get("SESSDATA") or not cookies.get("bili_jct"):
        raise SuiError("ACCESS_DENIED")
    stage = "favorite_" + operation.rsplit("/", 1)[-1].replace("-", "_")
    with diagnostics.endpoint(stage):
        response = await network._send(
            "POST",
            "https://api.bilibili.com/x/v3/fav/" + operation,
            data={**fields, "csrf": cookies["bili_jct"]},
            headers=_cookie_header(("SESSDATA", "bili_jct"), cookies),
        )
        # Batch acknowledgements may carry data=0; validate only the envelope.
        try:
            _envelope(response.content, sent_ticket=True)
        except SuiError as exc:
            if exc.code == "BAD_RESPONSE":
                # Distinguish a nonzero business code from a lost or malformed
                # acknowledgement. Only the latter can be reconciled by reading.
                code = _object(response.content).get("code")
                if type(code) is int and code != 0:
                    raise Rejected(exc.code) from None
            raise


async def deal(network: Network, cookies: dict[str, str], aid: int, folder: int, add: bool) -> None:
    if type(add) is not bool or not all(type(v) is int and 0 < v < 2**63 for v in (aid, folder)):
        raise SuiError("INVALID_REQUEST")
    data = {
        "rid": str(aid),
        "type": "2",
        "add_media_ids" if add else "del_media_ids": str(folder),
    }
    await _post(network, cookies, "resource/deal", data)


async def write(network, cookies, mid, aids, source, target, *, move=False):
    """One POST per group. Never use whole-folder clean or silently replay a batch."""
    ids = [mid, *aids, *(v for v in (source, target) if v is not None)]
    if source == target or not all(type(v) is int and 0 < v < 2**63 for v in ids):
        raise SuiError("INVALID_REQUEST")
    if type(move) is not bool or (move and (source is None or target is None)):
        raise SuiError("INVALID_REQUEST")
    if not aids or len(set(aids)) != len(aids):
        raise SuiError("INVALID_REQUEST")
    if len(aids) == 1 and not move:
        return await deal(network, cookies, aids[0], target or source, target is not None)
    if source is None:
        raise SuiError("INVALID_REQUEST")
    fields = {"platform": "web", "resources": ",".join(f"{v}:2" for v in aids)}
    if target is None:
        await _post(network, cookies, "resource/batch-del", dict(fields, media_id=str(source)))
    else:
        await _post(
            network,
            cookies,
            "resource/move" if move else "resource/copy",
            dict(fields, mid=str(mid), src_media_id=str(source), tar_media_id=str(target)),
        )


class Writer:
    """Available only for the lifetime of the local account lease."""

    def __init__(self, network, cookies):
        self.network = network
        self.cookies = cookies

    async def __call__(self, mid, aids, source, target, *, move=False):
        await write(self.network, self.cookies, mid, aids, source, target, move=move)

    async def folders(self, items):
        if not items or not all(item.folder.attr & 2 for item in items):
            raise SuiError("INVALID_REQUEST")
        if all(item.change.action == "delete_folder" for item in items):
            fields = {
                "media_ids": ",".join(str(item.change.source) for item in items),
                "platform": "web",
            }
            return await _post(self.network, self.cookies, "folder/del", fields)
        if len(items) != 1 or items[0].change.action != "rename_folder":
            raise SuiError("INVALID_REQUEST")
        change, folder = items[0].change, items[0].folder
        await _post(
            self.network,
            self.cookies,
            "folder/edit",
            {
                "media_id": str(change.source),
                "title": change.new_title,
                "intro": folder.intro,
                "privacy": str(folder.attr & 1),
                "cover": folder.cover,
            },
        )
