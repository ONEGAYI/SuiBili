"""Invoke one trusted provider. Only the local configuration supplies the destination."""

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

import httpx

from suibili.contracts import SuiError

from ._process import execute
from .config import AsrConfig, HttpService, LocalCli
from .result import MAX_BYTES, Transcript, parse


def _local(path: Path) -> Path:
    if not path.is_absolute() or path.as_posix().startswith("//"):
        raise SuiError("asr_unsafe_path")
    resolved = path.resolve()
    if resolved.as_posix().startswith("//"):
        raise SuiError("asr_unsafe_path")
    return resolved


async def _cli(cfg: LocalCli, audio: Path) -> bytes:
    executable = _local(Path(cfg.executable))
    if os.name == "nt" and executable.suffix.lower() != ".exe":
        raise SuiError("asr_unsafe_path")
    if not executable.is_file():
        raise SuiError("asr_unavailable")
    scratch = _local(Path(tempfile.gettempdir()))
    with tempfile.TemporaryDirectory(prefix="asr-", dir=scratch) as work:
        source = Path(work) / "input.wav"
        shutil.copyfile(audio, source)
        args = [str(executable), *(str(source) if a == "{audio}" else a for a in cfg.args)]
        # Windows workers can hold cwd after their parent exits. Keep it out of scratch.
        with tempfile.TemporaryFile(dir=work) as output:
            await execute(args, executable.parent, stdout=output)
            output.seek(0)
            return output.read(MAX_BYTES + 1)


async def _http(cfg: HttpService, audio: Path) -> bytes:
    # Never reuse an authenticated client, environment proxy or B-site headers.
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=cfg.timeout_sec
    ) as client:
        with audio.open("rb") as wav:
            async with client.stream(
                "POST",
                cfg.endpoint,
                data=cfg.fields,
                files={"file": ("input.wav", wav, "audio/wav")},
            ) as response:
                if response.status_code != 200:
                    raise SuiError("asr_backend_error")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_BYTES:
                        raise SuiError("asr_result_invalid")
                    body.extend(chunk)
                return bytes(body)


async def transcribe(
    config: AsrConfig, audio: Path, *, has_subtitles: bool | None
) -> Transcript | None:
    if not config.enabled or (config.trigger == "when_no_subtitles" and has_subtitles is not False):
        return None
    name = config.default
    if name is None or name not in config.providers:
        raise SuiError("asr_provider_unknown")
    spec = config.providers[name]
    try:
        path = _local(audio.absolute())
        async with asyncio.timeout(spec.timeout_sec):
            raw = await _cli(spec, path) if isinstance(spec, LocalCli) else await _http(spec, path)
        result = parse(raw, spec.expect)
        return Transcript(provider=name, language=result.language, segments=result.segments)
    except (TimeoutError, httpx.TimeoutException, httpx.ConnectError):
        raise SuiError("asr_unavailable") from None
    except SuiError:
        raise
    except Exception:
        raise SuiError("asr_backend_error") from None
