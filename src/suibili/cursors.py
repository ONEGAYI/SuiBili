"""Keep private paging state opaque and invalidate it when the login changes."""

from base64 import urlsafe_b64encode

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .contracts import SuiError


class PrivateCursors:
    def __init__(self, ticket: str, collection: str):
        purpose = f"suibili/private-list/v1/{collection}".encode()
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=purpose)
        self._box = Fernet(urlsafe_b64encode(key.derive(ticket.encode())))

    def seal(self, cursor: str) -> str:
        return self._box.encrypt(cursor.encode()).decode("ascii")

    def open(self, cursor: str) -> str:
        if len(cursor) > 4096:
            raise SuiError("INVALID_CURSOR")
        try:
            return self._box.decrypt(cursor.encode("ascii")).decode()
        except (InvalidToken, UnicodeError):
            raise SuiError("INVALID_CURSOR") from None
