"""Adapters are registered by the trusted host, never imported by path from TOML."""

from collections.abc import Callable, Mapping

from .config import AsrConfig
from .router import Backend
from .sensevoice import SenseVoiceDesktop


def build_backends(
    config: AsrConfig,
    *,
    factories: Mapping[str, Callable[[], Backend]] | None = None,
) -> dict[str, Backend]:
    """Bind configured aliases without probing binaries or invoking any provider."""
    if not config.active:
        return {}
    registry = {"sensevoice_desktop": SenseVoiceDesktop, **(factories or {})}
    selected = {}
    for name in (config.preferred, *config.fallback):
        adapter = config.providers[name].adapter
        if adapter in registry:
            selected[name] = registry[adapter]()
    return selected
