"""WBI request signing, adapted from agy-bili (© 2026 agy-bili Contributors, MIT)."""

import hashlib
import re
import time
from urllib.parse import quote, urlencode

from suibili.contracts import SuiError

# Only the first 32 positions are used by Bilibili's mixin key.
_MIXIN = (
    46,
    47,
    18,
    2,
    53,
    8,
    23,
    32,
    15,
    50,
    10,
    31,
    58,
    3,
    45,
    35,
    27,
    43,
    5,
    49,
    33,
    9,
    42,
    19,
    29,
    28,
    14,
    39,
    12,
    38,
    41,
    13,
)
_STRIP = str.maketrans("", "", "!'()*")


def mixin(data: dict) -> str:
    """Extract public key identifiers, never fetch the supplied image URLs."""
    images = data.get("wbi_img")
    if not isinstance(images, dict):
        raise SuiError("BAD_RESPONSE")
    keys = ""
    for field in ("img_url", "sub_url"):
        url = images.get(field)
        match = isinstance(url, str) and re.search(r"/([0-9a-fA-F]{32})\.\w+(?:\?.*)?$", url)
        if not match:
            raise SuiError("BAD_RESPONSE")
        keys += match[1]
    return "".join(keys[i] for i in _MIXIN)


def sign(params: dict[str, str], key: str) -> str:
    """Keep the submitted query identical to the signed one (spaces as %20)."""
    fields = {k: v.translate(_STRIP) for k, v in params.items()}
    fields["wts"] = str(int(time.time()))
    query = urlencode(sorted(fields.items()), quote_via=quote)
    signature = hashlib.md5((query + key).encode()).hexdigest()
    return f"{query}&w_rid={signature}"
