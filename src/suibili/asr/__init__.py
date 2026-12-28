"""Public interface for the SuiBili ASR pipeline."""

from .backends import build_backends
from .config import AsrConfig, HttpService, LocalCli, ProviderConfig, describe, load_config
from .router import Backend, BackendUnavailable, Recognition, Segment, Transcript, transcribe

__all__ = [
    "AsrConfig",
    "Backend",
    "BackendUnavailable",
    "HttpService",
    "LocalCli",
    "ProviderConfig",
    "Recognition",
    "Segment",
    "Transcript",
    "build_backends",
    "describe",
    "load_config",
    "transcribe",
]
