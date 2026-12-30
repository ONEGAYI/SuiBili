"""Session-local search state. A login or grant change invalidates all private projections."""

import asyncio
from collections import deque
from contextlib import contextmanager

from suibili.contracts import SuiError
from suibili.cursors import PrivateCursors

from .personal import LibraryCache
from .search_flow import SearchFlow
from .search_types import PERSONAL


class SearchSession:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.public = SearchFlow()
        self.discovery = {}
        self.uploaders = {}
        self.private = SearchFlow()
        self.invalidate()

    def invalidate(self):
        # Keep the flow object: an in-flight mixed query may still have public hits to emit.
        for name in PERSONAL:
            self.private.invalidate(name)
        self.library = LibraryCache()
        self._revision = self.library.revision
        self._marker = None
        self._grants = frozenset()
        self._completed = deque(maxlen=24)  # Same retention as the local inbox.

    def bind(self, ticket: str | None, grants: frozenset[str]) -> LibraryCache:
        # Check identity without retaining the ticket, its derived key, or an API client.
        if not ticket:
            if self._marker is not None:
                self.invalidate()
            return self.library
        scope = PrivateCursors(ticket, "search-session")
        if self._marker and grants == self._grants:
            try:
                scope.open(self._marker)
            except SuiError:
                pass
            else:
                return self.library
        self.invalidate()
        self._marker = scope.seal("search")
        self._grants = grants
        return self.library

    @contextmanager
    def reading(self, scope: str, recent=None):
        """Process identity and directory changes even when projecting a later row fails."""
        try:
            yield self.library
        except SuiError as exc:
            if exc.code == "SESSION_EXPIRED":
                self.invalidate()
                if recent is not None:
                    recent.clear()
            elif exc.code == "ACCESS_DENIED":
                self.library.discard(scope)
                self.private.invalidate(scope)
                if scope == "favorites" and recent is not None:
                    recent.clear()
            raise
        finally:
            if scope == "favorites":
                self.check_directory()

    def check_directory(self):
        # A page tail can contain favorites even when the next fetch would be local.
        if self._revision != self.library.revision:
            self.private.invalidate("favorites")
            self._revision = self.library.revision

    def observe_receipt(self, result: dict) -> bool:
        """Discard pre-write data, but not fresh reads between polls of a final receipt."""
        if not any(r in {"applied", "copied", "uncertain"} for r in result.get("results", ())):
            return False
        key = result.get("id")
        if key and result.get("status") not in (None, "pending", "running"):
            if key in self._completed:
                return False
            self._completed.append(key)
        self.library.invalidate_favorites()
        self.check_directory()
        return True
