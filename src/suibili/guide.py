"""Read bundled documentation only. No session, network, config or dynamic paths."""

import re
from functools import cache
from importlib.resources import files

from .contracts import SuiError

URI = "suibili://guide/tutorial"
LAYOUT_URI = "suibili://guide/layout"


@cache
def _chapters() -> dict[str, str]:
    text = files("suibili").joinpath("tutorial.md").read_text(encoding="utf-8")
    headings = list(re.finditer(r"^## ([a-z]+) · ", text, re.MULTILINE))
    result = {}
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        result[heading[1]] = text[heading.start() : end].rstrip() + "\n"
    result["all"] = text
    return result


def topics() -> list[str]:
    return list(_chapters())


def read(topic: str) -> str:
    try:
        return _chapters()[topic]
    except KeyError:
        raise SuiError("INVALID_REQUEST") from None
