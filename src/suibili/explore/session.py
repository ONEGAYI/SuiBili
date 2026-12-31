"""Session-local search state. A login or grant change invalidates all private projections."""

import asyncio
from collections import deque
from contextlib import contextmanager

from suibili.contracts import SuiError
from suibili.cursors import PrivateCursors
from suibili.favorite_access import Scope

from .personal import LibraryCache
from .search_flow import SearchFlow
from .search_types import PERSONAL


class SearchSession:
    def __init__(self, *, fixed_login: bool = False):
        self.lock = asyncio.Lock()
        self._fixed_login = fixed_login
        self.public = SearchFlow()
        self.discovery = {}
        self.uploaders = {}
        self.private = SearchFlow()
        self.invalidate()

    def invalidate(self, favorites: Scope = Scope.PUBLIC):
        # Keep the flow object: an in-flight mixed query may still have public hits to emit.
        for name in PERSONAL:
            self.private.invalidate(name)
        self.library = LibraryCache(favorites)
        self._revision = self.library.revision
        self._marker = None
        self._grants = frozenset()
        self._completed = deque(maxlen=24)  # Avoid repeated invalidation on terminal polls.

    def same_login(self, ticket: str, generation: str) -> bool:
        if not self._marker:
            return False
        try:
            PrivateCursors(ticket, f"search-session:{generation}").open(self._marker)
        except SuiError:
            return False
        return True

    def bind(
        self,
        ticket: str | None,
        grants: frozenset[str],
        *,
        generation: str = "",
        favorites: Scope | None = None,
    ) -> LibraryCache:
        # Check identity without retaining the ticket, its derived key, or an API client.
        if not ticket:
            if self._marker is not None:
                self.invalidate()
            return self.library
        if grants == self._grants and self.same_login(ticket, generation):
            if favorites is not None:
                self.library.restrict(favorites)
                self.check_directory()
            return self.library
        if self._fixed_login and self._marker:
            # A local preview is one owner's view, never a merge of two logins.
            raise SuiError("SESSION_EXPIRED")
        self.invalidate(favorites or Scope.PUBLIC)
        self._marker = PrivateCursors(ticket, f"search-session:{generation}").seal("search")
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
            elif exc.code == "ACCESS_DENIED" or (
                scope == "favorites" and exc.code == "BAD_RESPONSE"
            ):
                self.library.discard(scope)
                self.private.invalidate(scope)
                if scope == "favorites" and recent is not None:
                    recent.clear()
            raise
        finally:
            if scope == "favorites" and self.check_directory() and recent is not None:
                recent.directory = None

    def check_directory(self) -> bool:
        # A page tail can contain favorites even when the next fetch would be local.
        if self._revision != self.library.revision:
            self.private.invalidate("favorites")
            self._revision = self.library.revision
            return True
        return False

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
