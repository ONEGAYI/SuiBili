"""Lightweight 127.0.0.1 HTTP server for the agy-bili Antigravity UI Sidecar.

Zero external web-framework dependencies (stdlib ThreadingHTTPServer + asyncio bridge).
100% read-only Bilibili API surface, loopback-only binding, CSRF token guard, and strict
media/thumbnail path allowlisting.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import mimetypes
import os
import secrets
import signal
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from agy_bili import __version__
from agy_bili.client import BiliClient

_MAX_BODY_BYTES = 512 * 1024
_ALLOWED_THUMB_SUFFIXES = (".hdslb.com", ".bilibili.com", ".biliimg.com")


def _default_index_html_path() -> Path:
    # Support both source repo (`src/agy_bili/...`) and installed plugin layouts
    candidates = [
        Path(__file__).resolve().parent.parent.parent / "sidecars" / "bili_pane" / "index.html",
        Path.cwd() / "index.html",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return candidates[0]


def _is_allowed_thumb_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return any(host == suf.lstrip(".") or host.endswith(suf) for suf in _ALLOWED_THUMB_SUFFIXES)


def _is_allowed_origin(origin: str) -> bool:
    if not origin:
        return True
    low = origin.strip().lower()
    if low == "null":
        return True
    if low.startswith(("vscode-webview://", "antigravity://", "sidecar://")):
        return True
    parsed = urlparse(low)
    return parsed.hostname in ("127.0.0.1", "localhost", "::1")


def _inject_boot(html: str, token: str, version: str) -> str:
    payload = json.dumps({"token": token, "version": version}, ensure_ascii=False).replace("<", "\\u003c")
    script = f"<script>window.__SIDECAR_BOOT__={payload};</script>"
    if "</head>" in html:
        return html.replace("</head>", f"{script}\n</head>", 1)
    return script + html


class _AsyncRunner:
    """Dedicated background asyncio event loop for thread-safe HTTP handler calls."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name="agy-bili-sidecar-loop")
        self._thread.start()

    def run(self, coro: Any, timeout: float = 90.0) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2.0)


class SidecarApp:
    """Encapsulates state, tokens, and loopback HTTP server for the Bili Sidecar."""

    def __init__(
        self,
        *,
        client: BiliClient | None = None,
        index_html_path: Path | None = None,
        port: int | None = None,
        side_token: str | None = None,
    ) -> None:
        self.client = client or BiliClient()
        self.index_html_path = index_html_path or _default_index_html_path()
        self.runner = _AsyncRunner()

        self.generated_token = side_token or secrets.token_hex(32)
        env_tokens = [
            os.environ.get("ANTIGRAVITY_SIDECAR_UI_TOKEN", "").strip(),
            os.environ.get("ANTIGRAVITY_SIDECAR_AUTH_TOKEN", "").strip(),
            os.environ.get("ANTIGRAVITY_SIDECAR_WEB_TOKEN", "").strip(),
        ]
        self.valid_tokens = [t for t in [self.generated_token, *env_tokens] if t]

        if port is not None:
            listen_port = int(port)
        else:
            raw_port = (
                os.environ.get("ANTIGRAVITY_SIDECAR_WEB_PORT")
                or os.environ.get("ANTIGRAVITY_SIDECAR_PORT")
                or os.environ.get("PORT")
                or "0"
            ).strip()
            listen_port = int(raw_port) if raw_port.isdigit() else 0

        self.server = ThreadingHTTPServer(("127.0.0.1", listen_port), self._make_handler())
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        self.origin = f"http://127.0.0.1:{self.port}"

    def _token_ok(self, provided: str) -> bool:
        if not provided:
            return False
        return any(hmac.compare_digest(provided, expected) for expected in self.valid_tokens)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                # Keep stdout clean for Antigravity host handshake
                return

            def _send_bytes(
                self,
                status: int,
                body: bytes,
                content_type: str,
                *,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, raw, "application/json; charset=utf-8")

            def _read_json_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0:
                    return {}
                if length > _MAX_BODY_BYTES:
                    raise ValueError("Request body too large.")
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object.")
                return data

            def _check_api_auth(self, query: dict[str, list[str]]) -> bool:
                origin = self.headers.get("Origin", "")
                if not _is_allowed_origin(origin):
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Disallowed Origin"})
                    return False
                hdr_tok = (self.headers.get("X-Sidecar-Token") or "").strip()
                q_tok = (query.get("token", [""])[0] or "").strip()
                if not (app._token_ok(hdr_tok) or app._token_ok(q_tok)):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Invalid X-Sidecar-Token"})
                    return False
                return True

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)

                try:
                    if path == "/healthz":
                        self._send_json(
                            HTTPStatus.OK,
                            {"ok": True, "plugin": "agy-bili", "version": __version__},
                        )
                        return

                    if path in ("/", "/index.html"):
                        if app.index_html_path.is_file():
                            raw_html = app.index_html_path.read_text(encoding="utf-8")
                        else:
                            raw_html = "<!doctype html><html><body><h3>AGY Bili UI not found</h3></body></html>"
                        q_tok = (query.get("token", [""])[0] or "").strip()
                        boot_tok = q_tok if app._token_ok(q_tok) else app.generated_token
                        rendered = _inject_boot(raw_html, boot_tok, __version__).encode("utf-8")
                        self._send_bytes(HTTPStatus.OK, rendered, "text/html; charset=utf-8")
                        return

                    if not self._check_api_auth(query):
                        return

                    if path == "/api/status":
                        doc = app.runner.run(app.client.doctor(), timeout=30.0)
                        self._send_json(HTTPStatus.OK, {"ok": True, "version": __version__, **doc})
                        return

                    if path == "/api/list":
                        source = (query.get("source", ["history"])[0] or "history").strip()
                        target = (query.get("target", [""])[0] or "").strip() or None
                        sort = (query.get("sort", ["latest"])[0] or "latest").strip()
                        limit = max(1, min(int(query.get("limit", ["18"])[0] or "18"), 30))
                        page = max(1, int(query.get("page", ["1"])[0] or "1"))
                        res = app.runner.run(
                            app.client.list_videos(source=source, target=target, sort=sort, limit=limit, page=page),
                            timeout=30.0,
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, **res})
                        return

                    if path == "/api/search":
                        keyword = (query.get("keyword", [""])[0] or "").strip()
                        if not keyword:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Missing keyword"})
                            return
                        sort = (query.get("sort", ["relevance"])[0] or "relevance").strip()
                        limit = max(1, min(int(query.get("limit", ["15"])[0] or "15"), 30))
                        res = app.runner.run(
                            app.client.search_videos(keyword, sort=sort, limit=limit),
                            timeout=30.0,
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, **res})
                        return

                    if path == "/api/media-file":
                        rel = (query.get("rel", [""])[0] or "").strip().replace("\\", "/")
                        if not rel or ".." in rel or rel.startswith("/"):
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid rel path"})
                            return
                        base_dir = app.client.media_dir.resolve()
                        target_file = (base_dir / rel).resolve()
                        if not target_file.is_relative_to(base_dir) or not target_file.is_file():
                            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Media file not found"})
                            return
                        mime = mimetypes.guess_type(target_file.name)[0] or "application/octet-stream"
                        self._send_bytes(HTTPStatus.OK, target_file.read_bytes(), mime)
                        return

                    if path == "/api/thumb":
                        img_url = (query.get("url", [""])[0] or "").strip()
                        if img_url.startswith("//"):
                            img_url = "https:" + img_url
                        if not _is_allowed_thumb_url(img_url):
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Disallowed image host"})
                            return
                        data, ctype = app.runner.run(app._fetch_thumb(img_url), timeout=15.0)
                        self._send_bytes(
                            HTTPStatus.OK,
                            data,
                            ctype,
                            extra_headers={"Cache-Control": "private, max-age=1800"},
                        )
                        return

                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                if not self._check_api_auth(query):
                    return

                try:
                    body = self._read_json_body()

                    if path == "/api/login/start":
                        res = app.runner.run(app.client.auth.start_qr_login(), timeout=20.0)
                        qr_png = Path(str(res.get("qr_png_path") or ""))
                        if qr_png.is_file():
                            b64 = base64.b64encode(qr_png.read_bytes()).decode("ascii")
                            res["qr_data_uri"] = f"data:image/png;base64,{b64}"
                        self._send_json(HTTPStatus.OK, {"ok": True, **res})
                        return

                    if path == "/api/login/poll":
                        qr_key = body.get("qrcode_key")
                        res = app.runner.run(app.client.auth.poll_qr_login(qrcode_key=qr_key), timeout=20.0)
                        self._send_json(HTTPStatus.OK, {"ok": True, **res})
                        return

                    if path == "/api/login/refresh":
                        _, info = app.runner.run(app.client.auth.ensure_fresh_session(force=True), timeout=25.0)
                        self._send_json(HTTPStatus.OK, {"ok": True, **info})
                        return

                    if path == "/api/login/logout":
                        res = app.client.auth.logout()
                        self._send_json(HTTPStatus.OK, {"ok": True, **res})
                        return

                    if path == "/api/inspect":
                        url = str(body.get("url") or "").strip()
                        if not url:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Missing url"})
                            return
                        res = app.runner.run(app._inspect_video(url), timeout=45.0)
                        self._send_json(HTTPStatus.OK, {"ok": True, **res})
                        return

                    if path == "/api/storyboard":
                        url = str(body.get("url") or "").strip()
                        mode = str(body.get("mode") or "peaks").strip().lower()
                        if mode not in ("peaks", "storyboard"):
                            mode = "peaks"
                        count = max(2, min(int(body.get("count") or 6), 9))
                        if not url:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Missing url"})
                            return
                        res = app.runner.run(
                            app.client.extract_media(url, mode=mode, count=count),
                            timeout=120.0,
                        )
                        out_path = Path(str(res["path"])).resolve()
                        rel = out_path.relative_to(app.client.media_dir.resolve()).as_posix()
                        res["image_url"] = f"/api/media-file?rel={rel}"
                        self._send_json(HTTPStatus.OK, {"ok": True, **res})
                        return

                    if path == "/api/note":
                        url = str(body.get("url") or "").strip()
                        if not url:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Missing url"})
                            return
                        save_local = bool(body.get("save_local", True))
                        res = app.runner.run(
                            app.client.export_markdown_note(url, include_comments=True),
                            timeout=45.0,
                        )
                        saved_path: str | None = None
                        if save_local:
                            notes_dir = app.client.data_dir / "notes"
                            notes_dir.mkdir(parents=True, exist_ok=True)
                            filename = f"{res['bvid']}_p{res['part']}.md"
                            dest = notes_dir / filename
                            dest.write_text(str(res["markdown"]), encoding="utf-8")
                            saved_path = str(dest)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "bvid": res["bvid"],
                                "title": res["title"],
                                "filename": f"{res['bvid']}_p{res['part']}.md",
                                "saved_path": saved_path,
                                "markdown": res["markdown"],
                            },
                        )
                        return

                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

        return Handler

    async def _fetch_thumb(self, url: str) -> tuple[bytes, str]:
        state = self.client.auth.load_state()
        async with self.client.auth.build_client(state, timeout=12.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "image/jpeg").split(";", 1)[0].strip()
            return resp.content, ctype

    async def _inspect_video(self, url: str) -> dict[str, Any]:
        video = await self.client.extract_video(url, overview=True, max_chars=3000)
        hot_task = self.client.fetch_comments(url, sort="hot", limit=8, include_replies=True, replies_per_comment=2)
        latest_task = self.client.fetch_comments(url, sort="latest", limit=10, include_replies=False)
        hot_res, latest_res = await asyncio.gather(hot_task, latest_task, return_exceptions=True)
        return {
            "video": video,
            "hot_comments": hot_res if isinstance(hot_res, dict) else {"error": str(hot_res), "comments": []},
            "latest_comments": latest_res if isinstance(latest_res, dict) else {"error": str(latest_res), "comments": []},
        }

    def serve_forever(self) -> None:
        print(
            f"[agy-bili/bili_pane] listening on {self.origin} (pid={os.getpid()})",
            flush=True,
        )
        try:
            self.server.serve_forever(poll_interval=0.4)
        finally:
            self.close()

    def close(self) -> None:
        try:
            self.server.shutdown()
        except Exception:
            pass
        try:
            self.server.server_close()
        except Exception:
            pass
        self.runner.stop()


def run_sidecar(*, port: int | None = None) -> int:
    app = SidecarApp(port=port)

    def _handle_signal(_signum: int, _frame: Any) -> None:
        threading.Thread(target=app.close, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass

    app.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_sidecar())
