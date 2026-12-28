"""ASR registration, selection and normalized transcripts."""

from .config import AsrConfig, HttpService, LocalCli, ProviderConfig, describe, load_config
from .providers import transcribe
from .result import Recognition, Segment, Transcript

__all__ = [
    "AsrConfig",
    "HttpService",
    "LocalCli",
    "ProviderConfig",
    "Recognition",
    "Segment",
    "Transcript",
    "describe",
    "load_config",
    "transcribe",
]
