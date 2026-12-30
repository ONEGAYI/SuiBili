"""Public cover references and bounded, in-memory contact sheets."""

import asyncio
import re
from collections import OrderedDict
from io import BytesIO
from time import monotonic

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .contracts import SuiError

_BVID = re.compile(r"BV[A-Za-z0-9]{10}")
_FILE = r"[a-fA-F0-9]{32,64}\.(?:jpe?g|png|webp)"
_ARCHIVE = re.compile(rf"(?:https?:)?//(i[012])\.hdslb\.com/bfs/archive/({_FILE})")
_KEY = re.compile(rf"i[012]/{_FILE}")


def cover_key(value: object) -> str | None:
    match = _ARCHIVE.fullmatch(value) if isinstance(value, str) else None
    return "/".join(match.groups()) if match else None


def _address(key: str) -> str:
    server, name = key.split("/")
    return f"https://{server}.hdslb.com/bfs/archive/{name}"


def cover_url(value: object) -> str | None:
    key = cover_key(value)
    return _address(key) if key else None


class CoverLinks:
    """Short-lived public CDN hints per stdio server. No titles, account IDs or image data."""

    def __init__(self):
        self._recent: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def remember(self, result: dict) -> dict:
        for item in result.get("items", [result]):
            bv = item.get("bvid")
            url = item.get("cover_url")
            if bv and url:
                self._recent[bv] = (monotonic(), url)
                self._recent.move_to_end(bv)
                if len(self._recent) > 128:
                    self._recent.popitem(last=False)
        return result

    def get(self, bv: str) -> str | None:
        hit = self._recent.get(bv)
        return hit[1] if hit and monotonic() - hit[0] < 300 else None


async def fetch_image(network, key, *, large=False):
    """Only a static Bilibili archive key can select the anonymous image request."""
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        return None
    suffix = "@960w.webp" if large else "@320w_180h_1c.webp"
    limit = 1024 * 1024 if large else 256 * 1024
    async with network._open("GET", _address(key) + suffix, timeout=7) as response:
        if response.status_code != 200:
            return None
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=16384):
            body.extend(chunk)
            if len(body) > limit:
                return None
    try:
        pic = Image.open(BytesIO(body), formats=["WEBP", "JPEG", "PNG"])
        if max(pic.size) > (1600 if large else 640) or getattr(pic, "is_animated", False):
            pic.close()
            return None
        pic.load()
        return pic, body
    except (OSError, ValueError, Image.DecompressionBombError, KeyError):
        return None


def _sheet(items, photos):
    """Reserve the same cell for each input, including unavailable covers."""
    columns = 2 if len(items) in (2, 4) else 3
    rows = (len(items) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * 330 + 10, rows * 222 + 10), "#101923")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=16)
    for i, item in enumerate(items):
        x, y = 10 + i % columns * 330, 10 + i // columns * 222
        draw.rectangle((x, y, x + 319, y + 179), fill="#263440")
        image = photos.get(item["bvid"])
        if image is not None:
            tile = ImageOps.contain(image, (320, 180), Image.Resampling.LANCZOS)
            sheet.paste(tile, (x + (320 - tile.width) // 2, y + (180 - tile.height) // 2))
        else:
            draw.text((x + 160, y + 90), "Unavailable", font=font, anchor="mm", fill="#bac5d1")
        draw.rounded_rectangle((x, y + 185, x + 35, y + 209), radius=5, fill="#81ead5")
        draw.text((x + 18, y + 197), str(i + 1), font=font, anchor="mm", fill="#09262b")
        draw.text((x + 46, y + 197), item["bvid"], font=font, anchor="lm", fill="#f4f7fa")
    return sheet


async def render(network, bvids: list[str], links: CoverLinks) -> dict:
    if not 1 <= len(bvids) <= 9 or not all(_BVID.fullmatch(bv) for bv in bvids):
        raise SuiError("INVALID_REQUEST")
    single = len(bvids) == 1
    photos = {}
    records = {}
    limit = asyncio.Semaphore(3)
    throttled = asyncio.Event()

    async def load(bv):
        row = records[bv] = {"bvid": bv, "status": "unavailable", "cover_url": links.get(bv)}
        async with limit:
            try:
                if not row["cover_url"] and not throttled.is_set():
                    detail = await network.video(bv)
                    row["cover_url"] = detail.get("cover_url")
                if throttled.is_set():
                    row["status"] = "RATE_LIMITED"
                    return
                fetched = await fetch_image(network, cover_key(row["cover_url"]), large=single)
                if fetched is not None:
                    pic, _ = fetched
                    with pic:
                        photos[bv] = pic.convert("RGB")
                    row["status"] = "ok"
            except SuiError as exc:
                row["status"] = exc.code
                if exc.code == "RATE_LIMITED":
                    throttled.set()

    async with network.pool():
        await asyncio.gather(*(load(bv) for bv in dict.fromkeys(bvids)))
    items = [dict(index=i, **records[bv]) for i, bv in enumerate(bvids, start=1)]
    result = {"mode": "single" if single else "grid", "items": items}
    if photos:
        image = photos[bvids[0]] if single else _sheet(items, photos)
        output = BytesIO()
        image.save(output, "JPEG", quality=88, subsampling=0)
        result["jpeg"] = output.getvalue()
    return result
