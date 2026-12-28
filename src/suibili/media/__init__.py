"""Bounded media operations; providers must never receive Bilibili credentials."""

from suibili.contracts import SuiError


def check_resolver(resolver: str, *, account: bool) -> None:
    """Check caller intent before touching a session, and again at the transport boundary."""
    if resolver not in ("native", "yt-dlp") or (resolver == "yt-dlp" and account):
        raise SuiError("INVALID_REQUEST")
