"""Decode static cover images and render in-memory contact sheets."""

import asyncio
import re
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .contracts import ReadingApi, SuiError
from .cover_links import CoverLinks, cover_key

_BVID = re.compile(r"BV[A-Za-z0-9]{10}")
_SHEET_SIZE = 9


async def fetch_image(api: ReadingApi, key: str | None, *, large: bool = False):
    return _decode(await api.cover(key, large=large), large) if key else None


def _decode(body: bytes | None, large: bool):
    if not body:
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
    columns = 2 if len(items) == 4 else min(3, len(items))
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
        label = str(item["index"])
        width = max(36, round(draw.textlength(label, font=font)) + 14)
        draw.rounded_rectangle((x, y + 185, x + width - 1, y + 209), radius=5, fill="#81ead5")
        draw.text((x + width // 2, y + 197), label, font=font, anchor="mm", fill="#09262b")
        draw.text((x + width + 10, y + 197), item["bvid"], font=font, anchor="lm", fill="#f4f7fa")
    return sheet


async def render(api: ReadingApi, bvids: list[str], links: CoverLinks) -> dict:
    if not bvids or not all(isinstance(bv, str) and _BVID.fullmatch(bv) for bv in bvids):
        raise SuiError("INVALID_REQUEST")
    single = len(bvids) == 1
    photos = {}
    records = {}
    limit = asyncio.Semaphore(3)
    throttled = asyncio.Event()
    failures = {}
    # An anonymous detail lookup may change the LRU mid-request. Resolve the
    # whole requested set against the same recent list before doing any I/O.
    last = {bv: i for i, bv in enumerate(bvids)}
    known = links.snapshot(last)
    keys = {bv: cover_key(url) for bv, url in known.items()}
    until = {keys[bv]: i for i, bv in enumerate(bvids) if keys[bv]}
    # Pin existing compressed hits before early misses can evict later hits.
    cached = {key: links.image(key, single) for key in until}

    async def missing_link(bv):
        async with links.loading(bv):
            # Another call may have filled the gap while we waited.
            url = links.get(bv)
            if url or throttled.is_set():
                return url
            return links.remember(await api.detail(bv)).get("cover_url")

    async def photo(key):
        if throttled.is_set():
            return "RATE_LIMITED"
        if key in photos:
            return "ok"
        if key in failures:
            return failures[key]
        body = cached.get(key) or links.image(key, single)
        fetched = _decode(body, single) if body else await fetch_image(api, key, large=single)
        if fetched is None:
            failures[key] = "unavailable"
            return "unavailable"
        pic, data = fetched
        if not body:
            links.remember_image(key, single, data)
        with pic:
            photos[key] = pic.convert("RGB")
        return "ok"

    async def load(bv):
        row = records[bv] = {"bvid": bv, "status": "unavailable", "cover_url": known[bv]}
        async with limit:
            key = None
            try:
                if not row["cover_url"] and not throttled.is_set():
                    row["cover_url"] = await missing_link(bv)
                    keys[bv] = cover_key(row["cover_url"])
                if throttled.is_set():
                    row["status"] = "RATE_LIMITED"
                    return
                key = keys[bv]
                if not key:
                    return
                until[key] = max(until.get(key, 0), last[bv])
                async with links.loading(key, single):
                    row["status"] = await photo(key)
            except SuiError as exc:
                row["status"] = exc.code
                if key:
                    failures[key] = exc.code
                if exc.code == "RATE_LIMITED":
                    throttled.set()

    # Nine is a layout choice, not a request limit. Keep decoded images only
    # through their last appearance, including duplicates on later sheets.
    items, sheets, images = [], [], []
    for start in range(0, len(bvids), _SHEET_SIZE):
        group = bvids[start : start + _SHEET_SIZE]
        await asyncio.gather(*(load(bv) for bv in dict.fromkeys(group) if bv not in records))
        rows = [dict(index=i, **records[bv]) for i, bv in enumerate(group, start=start + 1)]
        items.extend(rows)
        visible = {bv: photos[keys[bv]] for bv in group if records[bv]["status"] == "ok"}
        if visible:
            image = visible[group[0]] if single else _sheet(rows, visible)
            output = BytesIO()
            image.save(output, "JPEG", quality=88, subsampling=0)
            images.append(output.getvalue())
            sheets.append({"first": start + 1, "last": len(items)})
            if not single:
                image.close()
        for key in {keys[bv] for bv in visible}:
            if until[key] < len(items):
                photos.pop(key).close()
    result = {"mode": "single" if single else "grid", "items": items}
    if len(items) > _SHEET_SIZE:
        result["sheets"] = sheets
        if images:
            result["jpegs"] = images
    elif images:
        result["jpeg"] = images[0]
    return result
