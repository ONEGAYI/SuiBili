"""Small private boundary between the session and network implementations."""

from collections.abc import Mapping
from typing import Protocol

import httpx

# This vocabulary is the only free-standing error information that can cross
# the CLI/MCP boundary or reach a diagnostic file. Keep upstream messages out.
_CODES = frozenset(
    """
    ACCESS_DENIED INVALID_CURSOR SUBTITLE_UNAVAILABLE
    AUTH_RESPONSE_INVALID BAD_RESPONSE CONFIRM_FAILED HTTP_ERROR INTERACTIVE_REQUIRED
    INTERNAL_ERROR INVALID_HOME INVALID_PAGE INVALID_REQUEST INVALID_VIDEO LOGIN_EXPIRED
    LOGIN_CANCELLED LOGIN_FAILED LOGIN_REQUIRED LOGIN_TIMEOUT LOG_UNAVAILABLE NETWORK_ERROR NETWORK_TIMEOUT
    QR_DISPLAY_UNAVAILABLE
    RATE_LIMITED REFRESH_FAILED SESSION_BUSY SESSION_EXPIRED SHORT_LINK_ERROR STORE_ERROR
    MEDIA_UNAVAILABLE MEDIA_TOO_LARGE MEDIA_SOURCE_REJECTED RESOLVER_UNAVAILABLE
    NOTE_UNSAFE_PATH NOTE_INVALID NOTE_WRITE_FAILED NOTE_CONFLICT NOTE_INDEX_MISSING NOTE_INDEX_ERROR
    FFMPEG_UNAVAILABLE MEDIA_FAILED MEDIA_TIMEOUT MEDIA_OUTPUT_ERROR
    asr_provider_unknown asr_unsafe_path asr_disabled
    STORE_UNAVAILABLE VIDEO_UNAVAILABLE
    asr_backend_error asr_config_invalid asr_config_missing
    asr_config_missing_section asr_config_syntax asr_config_unreadable asr_result_invalid
    asr_unavailable
    """.split()
)
_REASONS = {
    "MEDIA_REDIRECT_INVALID",
    "MEDIA_REDIRECT_UNTRUSTED",
    "MEDIA_REDIRECT_LOOP",
    "MEDIA_REDIRECT_LIMIT",
    "PROFILE_FLAG_INVALID",
    "QR_FIELDS_MISSING",
    "QR_HOST_REJECTED",
    "QR_KEY_MISMATCH",
    "QR_PATH_REJECTED",
    "QR_URL_MALFORMED",
}


class SuiError(Exception):
    """Only pass stable error codes here, never transport errors or response text."""

    def __init__(self, code: str, *, reason: str | None = None):
        self.code = code if code in _CODES else "INTERNAL_ERROR"
        self.reason = reason if reason in _REASONS else None
        super().__init__(self.code)


class AuthTransport(Protocol):
    async def request(
        self,
        method: str,
        endpoint: str,
        *,
        cookies: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
    ) -> httpx.Response: ...


class ReadingApi(Protocol):
    """Narrow, in-memory port for queries. Authentication stays in the transport."""

    @property
    def authenticated(self) -> bool: ...

    async def detail(self, url: str) -> dict: ...

    async def cover(self, key: str, *, large: bool = False) -> bytes | None: ...

    async def get(self, endpoint: str, **params: str | int) -> dict: ...

    async def subtitle(self, url: str) -> dict: ...

    async def danmaku(self, cid: int) -> bytes: ...
