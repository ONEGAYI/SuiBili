"""Entry point for the detached loopback owner console."""

import asyncio
import secrets

import uvicorn
from filelock import FileLock, Timeout

from suibili import app
from suibili.preferences import review_config

from .host import Instance, _listener, _record
from .http import create_app


async def _run(instance: Instance):
    with _listener(instance.port) as listener:
        api = create_app(instance.home, instance.port, health=instance.proof)
        server = uvicorn.Server(
            uvicorn.Config(
                api,
                log_config=None,
                access_log=False,
                log_level="critical",
                proxy_headers=False,
                ws="none",
                server_header=False,
                timeout_keep_alive=3,
            )
        )
        instance.stop_file.unlink(missing_ok=True)
        instance.publish()

        async def watch():
            while True:
                await asyncio.sleep(0.5)
                if _record(instance.home) != instance:
                    server.should_exit = True
                    return
                try:
                    requested = instance.stop_file.read_text("ascii")
                except FileNotFoundError:
                    continue
                except (OSError, UnicodeError):
                    requested = ""
                if requested == instance.proof("stop"):
                    server.should_exit = True
                    return

        watchdog = asyncio.create_task(watch())
        try:
            await server.serve(sockets=[listener])
        finally:
            watchdog.cancel()
            if _record(instance.home) == instance:
                instance.stop_file.unlink(missing_ok=True)
                instance.state.unlink(missing_ok=True)


def main():
    home = app.home().resolve()
    instance = Instance(home, review_config(home).port, secrets.token_bytes(32))
    try:
        with FileLock(str(home / "web" / "server.lock"), timeout=0, mode=0o600):
            asyncio.run(_run(instance))
    except Timeout:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
