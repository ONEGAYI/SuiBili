"""Persistent local Bilibili QR login store and automatic Cookie refresh."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx
import qrcode
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}

# Bilibili's official public RSA key used to derive CorrespondPath for cookie/refresh
_BILI_REFRESH_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----"""

_REFRESH_CHECK_INTERVAL_SEC = 12 * 3600
_CORRESPOND_CSRF_RE = re.compile(r'<div id="1-name">([^<]+)</div>')


def get_data_dir() -> Path:
    """Return local state directory (`~/.agy-bili` or `$AGY_BILI_HOME`)."""
    env_dir = os.environ.get("AGY_BILI_HOME")
    base = Path(env_dir).expanduser() if env_dir else Path.home() / ".agy-bili"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_proxy_settings() -> dict[str, Any]:
    """Resolve Bilibili HTTP proxy policy.

    Defaults to `direct` (`trust_env=False`) so overseas system proxies (e.g. Clash/VPN
    nodes) do not trigger Bilibili `-352`/`-412` rate-limit checks.
    Override with `AGY_BILI_PROXY=system` or an explicit URL like `http://127.0.0.1:7897`.
    """
    raw = (os.environ.get("AGY_BILI_PROXY") or "direct").strip()
    lower = raw.lower()
    if lower in ("", "direct", "none", "off", "0"):
        return {"mode": "direct", "trust_env": False, "proxy": None}
    if lower in ("system", "env", "auto"):
        return {"mode": "system", "trust_env": True, "proxy": None}
    return {"mode": "custom", "trust_env": False, "proxy": raw}


def make_httpx_client(
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    follow_redirects: bool = True,
) -> httpx.AsyncClient:
    """Create an httpx.AsyncClient honoring `AGY_BILI_PROXY` (direct-first by default)."""
    cfg = get_proxy_settings()
    kwargs: dict[str, Any] = {
        "headers": headers if headers is not None else dict(DEFAULT_HEADERS),
        "timeout": timeout,
        "follow_redirects": follow_redirects,
        "trust_env": cfg["trust_env"],
    }
    if cfg["proxy"]:
        kwargs["proxy"] = cfg["proxy"]
    return httpx.AsyncClient(**kwargs)


def compute_correspond_path(timestamp_ms: int | None = None) -> str:
    """Compute Bilibili's RSA-OAEP-SHA256 CorrespondPath for cookie refresh."""
    ts = int(time.time() * 1000) if timestamp_ms is None else int(timestamp_ms)
    pub_key = serialization.load_pem_public_key(_BILI_REFRESH_PUBLIC_KEY_PEM)
    plaintext = f"refresh_{ts}".encode()
    encrypted = pub_key.encrypt(
        plaintext,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return encrypted.hex()


@dataclass
class LoginState:
    cookies: dict[str, str] = field(default_factory=dict)
    refresh_token: str = ""
    uname: str = ""
    mid: int = 0
    vip_status: int = 0
    saved_at: float = 0.0
    last_checked_at: float = 0.0
    last_refreshed_at: float = 0.0

    @property
    def is_logged_in(self) -> bool:
        return bool(self.cookies.get("SESSDATA") and self.cookies.get("bili_jct"))

    def cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items() if v)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LoginState:
        return cls(
            cookies=dict(data.get("cookies") or {}),
            refresh_token=str(data.get("refresh_token") or ""),
            uname=str(data.get("uname") or ""),
            mid=int(data.get("mid") or 0),
            vip_status=int(data.get("vip_status") or 0),
            saved_at=float(data.get("saved_at") or 0.0),
            last_checked_at=float(data.get("last_checked_at") or 0.0),
            last_refreshed_at=float(data.get("last_refreshed_at") or 0.0),
        )


class AuthManager:
    """Manages local Bilibili QR login, credential persistence, and silent auto-refresh."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir if data_dir is not None else get_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "login-state.json"
        self.anon_fp_path = self.data_dir / "anon-fp.json"
        self.pending_qr_path = self.data_dir / "pending-qr.json"
        self.qr_image_path = self.data_dir / "login-qr.png"

    def load_anon_cookies(self) -> dict[str, str]:
        if not self.anon_fp_path.is_file():
            return {}
        try:
            raw = json.loads(self.anon_fp_path.read_text(encoding="utf-8"))
            if (time.time() - float(raw.get("saved_at", 0))) < 7 * 86400:
                return dict(raw.get("cookies") or {})
        except Exception:
            pass
        return {}

    async def ensure_anon_cookies(self) -> dict[str, str]:
        cached = self.load_anon_cookies()
        if cached.get("buvid3"):
            return cached
        cookies: dict[str, str] = {}
        try:
            async with make_httpx_client(timeout=10.0) as client:
                spi = await client.get("https://api.bilibili.com/x/frontend/finger/spi")
                spi_data = spi.json().get("data") or {}
                if spi_data.get("b_3"):
                    cookies["buvid3"] = str(spi_data["b_3"])
                if spi_data.get("b_4"):
                    cookies["buvid4"] = str(spi_data["b_4"])
        except Exception:
            pass
        if cookies:
            self.anon_fp_path.write_text(
                json.dumps({"saved_at": time.time(), "cookies": cookies}, ensure_ascii=False),
                encoding="utf-8",
            )
        return cookies

    def load_state(self) -> LoginState:
        if not self.state_path.is_file():
            return LoginState()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            return LoginState.from_dict(raw)
        except Exception:
            return LoginState()

    def save_state(self, state: LoginState) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(state.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if os.name != "nt":
            try:
                os.chmod(self.state_path, 0o600)
            except OSError:
                pass

    def logout(self) -> dict[str, Any]:
        removed = False
        for path in (self.state_path, self.pending_qr_path, self.qr_image_path):
            if path.is_file():
                path.unlink()
                removed = True
        return {
            "status": "logged_out",
            "removed_local_state": removed,
            "message": "Local Bilibili login credentials removed. Subsequent requests will run anonymously.",
        }

    def build_client(
        self,
        state: LoginState | None = None,
        *,
        timeout: float = 20.0,
        extra_cookies: dict[str, str] | None = None,
    ) -> httpx.AsyncClient:
        st = state if state is not None else self.load_state()
        merged: dict[str, str] = {}
        if extra_cookies:
            merged.update(extra_cookies)
        if st.cookies:
            merged.update(st.cookies)
        headers = dict(DEFAULT_HEADERS)
        if merged:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in merged.items() if v)
        return make_httpx_client(
            headers=headers,
            follow_redirects=True,
            timeout=timeout,
        )

    async def start_qr_login(self) -> dict[str, Any]:
        """Request a Bilibili Web QR code and save PNG + ASCII representation locally."""
        async with make_httpx_client(timeout=15.0) as client:
            resp = await client.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
            )
            resp.raise_for_status()
            payload = resp.json()

        if payload.get("code") != 0 or not payload.get("data"):
            raise RuntimeError(f"Failed to generate QR code: {payload}")

        qr_url = str(payload["data"]["url"])
        qrcode_key = str(payload["data"]["qrcode_key"])

        qr = qrcode.QRCode(border=2, box_size=8)
        qr.add_data(qr_url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        img.save(self.qr_image_path)

        matrix = qr.get_matrix()
        ascii_lines: list[str] = []
        for r in range(0, len(matrix), 2):
            line_chars: list[str] = []
            top_row = matrix[r]
            bot_row = matrix[r + 1] if r + 1 < len(matrix) else [False] * len(top_row)
            for top_dark, bot_dark in zip(top_row, bot_row, strict=False):
                if top_dark and bot_dark:
                    line_chars.append("█")
                elif top_dark:
                    line_chars.append("▀")
                elif bot_dark:
                    line_chars.append("▄")
                else:
                    line_chars.append(" ")
            ascii_lines.append("".join(line_chars))

        pending = {
            "qrcode_key": qrcode_key,
            "qr_url": qr_url,
            "created_at": time.time(),
        }
        self.pending_qr_path.write_text(
            json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        return {
            "status": "pending_scan",
            "qrcode_key": qrcode_key,
            "qr_image_path": str(self.qr_image_path),
            "qr_ascii": "\n".join(ascii_lines),
            "instructions": (
                "Open the QR image locally and scan with the Bilibili mobile app, "
                "confirm login on your phone, then call bili_login(action='poll'). "
                "Never share login-state.json or login-qr.png publicly."
            ),
        }

    async def poll_qr_login(self, qrcode_key: str | None = None) -> dict[str, Any]:
        """Poll Bilibili QR status; on success persist cookies + refresh_token locally."""
        key = qrcode_key
        if not key and self.pending_qr_path.is_file():
            try:
                key = json.loads(self.pending_qr_path.read_text(encoding="utf-8")).get(
                    "qrcode_key"
                )
            except Exception:
                key = None
        if not key:
            return {
                "status": "no_pending_qr",
                "message": "No pending QR session found. Call bili_login(action='start') first.",
            }

        async with make_httpx_client(timeout=15.0) as client:
            resp = await client.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                params={"qrcode_key": key},
            )
            resp.raise_for_status()
            payload = resp.json()
            data = payload.get("data") or {}
            code = int(data.get("code", -1))

            if code == 86101:
                return {"status": "waiting_scan", "code": code, "message": "QR code not scanned yet."}
            if code == 86090:
                return {
                    "status": "scanned_waiting_confirm",
                    "code": code,
                    "message": "QR code scanned. Please tap Confirm in the Bilibili app.",
                }
            if code == 86038:
                return {
                    "status": "expired",
                    "code": code,
                    "message": "QR code expired. Call bili_login(action='start') to generate a new one.",
                }
            if code != 0:
                return {
                    "status": "error",
                    "code": code,
                    "message": data.get("message") or "Unexpected QR poll status.",
                }

            cookies: dict[str, str] = {}
            for k, v in resp.cookies.items():
                cookies[k] = v

            # Fallback: parse cookies embedded in redirect URL if Set-Cookie omitted any
            redir_url = str(data.get("url") or "")
            if redir_url and "?" in redir_url:
                from urllib.parse import parse_qs, urlparse

                qs = parse_qs(urlparse(redir_url).query)
                for k in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5"):
                    if k not in cookies and k in qs and qs[k]:
                        cookies[k] = qs[k][0]

            refresh_token = str(data.get("refresh_token") or "")

            # Fetch buvid3 / buvid4 fingerprint cookies to reduce -352 risk
            try:
                spi = await client.get("https://api.bilibili.com/x/frontend/finger/spi")
                spi_data = spi.json().get("data") or {}
                if spi_data.get("b_3"):
                    cookies["buvid3"] = str(spi_data["b_3"])
                if spi_data.get("b_4"):
                    cookies["buvid4"] = str(spi_data["b_4"])
            except Exception:
                pass

            # Verify logged-in profile metadata
            now = time.time()
            state = LoginState(
                cookies=cookies,
                refresh_token=refresh_token,
                saved_at=now,
                last_checked_at=now,
                last_refreshed_at=now,
            )

            try:
                nav_resp = await client.get(
                    "https://api.bilibili.com/x/web-interface/nav",
                    headers={**DEFAULT_HEADERS, "Cookie": state.cookie_header()},
                )
                nav_data = nav_resp.json().get("data") or {}
                state.uname = str(nav_data.get("uname") or "")
                state.mid = int(nav_data.get("mid") or 0)
                state.vip_status = int(nav_data.get("vipStatus") or 0)
            except Exception:
                pass

            self.save_state(state)
            for tmp in (self.pending_qr_path, self.qr_image_path):
                if tmp.is_file():
                    tmp.unlink()

            return {
                "status": "logged_in",
                "uname": state.uname,
                "mid": state.mid,
                "has_refresh_token": bool(state.refresh_token),
                "state_path": str(self.state_path),
                "message": "Login saved locally with auto-refresh token enabled.",
            }

    async def get_status(self, *, verify_remote: bool = True) -> dict[str, Any]:
        """Inspect local login state and optionally verify with Bilibili nav API."""
        state = self.load_state()
        if not state.is_logged_in:
            return {
                "logged_in": False,
                "mode": "anonymous",
                "state_path": str(self.state_path),
                "message": "Not logged in. Public metadata works, but full subtitles and latest comments require QR login.",
            }

        result: dict[str, Any] = {
            "logged_in": True,
            "uname": state.uname,
            "mid": state.mid,
            "has_refresh_token": bool(state.refresh_token),
            "saved_at": state.saved_at,
            "last_refreshed_at": state.last_refreshed_at,
            "state_path": str(self.state_path),
        }

        if verify_remote:
            try:
                async with self.build_client(state, timeout=12.0) as client:
                    nav = await client.get("https://api.bilibili.com/x/web-interface/nav")
                    nav_data = nav.json().get("data") or {}
                    remote_ok = bool(nav_data.get("isLogin"))
                    result["remote_valid"] = remote_ok
                    if remote_ok:
                        state.uname = str(nav_data.get("uname") or state.uname)
                        state.mid = int(nav_data.get("mid") or state.mid)
                        state.vip_status = int(nav_data.get("vipStatus") or state.vip_status)
                        result["uname"] = state.uname
                        result["mid"] = state.mid
                        self.save_state(state)
            except Exception as exc:
                result["remote_valid"] = None
                result["remote_error"] = str(exc)

        return result

    async def ensure_fresh_session(self, *, force: bool = False) -> tuple[LoginState, dict[str, Any]]:
        """Check whether Bilibili requests a cookie refresh and silently rotate credentials."""
        state = self.load_state()
        if not state.is_logged_in:
            return state, {"refreshed": False, "reason": "anonymous"}

        now = time.time()
        if not force and (now - state.last_checked_at) < _REFRESH_CHECK_INTERVAL_SEC:
            return state, {"refreshed": False, "reason": "recently_checked"}

        csrf = state.cookies.get("bili_jct", "")
        try:
            async with self.build_client(state, timeout=15.0) as client:
                info_resp = await client.get(
                    "https://passport.bilibili.com/x/passport-login/web/cookie/info",
                    params={"csrf": csrf},
                )
                info_json = info_resp.json()
                info_data = info_json.get("data") or {}
                state.last_checked_at = now

                if info_json.get("code") == -101:
                    self.save_state(state)
                    return state, {
                        "refreshed": False,
                        "reason": "session_expired",
                        "message": "Session expired. Please run bili_login(action='start') again.",
                    }

                needs_refresh = bool(info_data.get("refresh"))
                if not needs_refresh and not force:
                    self.save_state(state)
                    return state, {"refreshed": False, "reason": "still_fresh"}

                if not state.refresh_token:
                    self.save_state(state)
                    return state, {
                        "refreshed": False,
                        "reason": "missing_refresh_token",
                        "message": "Cookie refresh needed but no refresh_token stored.",
                    }

                timestamp_ms = int(info_data.get("timestamp") or int(now * 1000))
                correspond_path = compute_correspond_path(timestamp_ms)
                corr_resp = await client.get(
                    f"https://www.bilibili.com/correspond/1/{correspond_path}"
                )
                corr_resp.raise_for_status()
                m = _CORRESPOND_CSRF_RE.search(corr_resp.text)
                if not m:
                    self.save_state(state)
                    return state, {
                        "refreshed": False,
                        "reason": "correspond_csrf_not_found",
                    }

                refresh_csrf = m.group(1).strip()
                old_refresh_token = state.refresh_token

                rot_resp = await client.post(
                    "https://passport.bilibili.com/x/passport-login/web/cookie/refresh",
                    data={
                        "csrf": csrf,
                        "refresh_csrf": refresh_csrf,
                        "source": "main_web",
                        "refresh_token": old_refresh_token,
                    },
                )
                rot_json = rot_resp.json()
                if rot_json.get("code") != 0:
                    self.save_state(state)
                    return state, {
                        "refreshed": False,
                        "reason": "refresh_api_error",
                        "code": rot_json.get("code"),
                        "message": rot_json.get("message", ""),
                    }

                new_cookies = dict(state.cookies)
                for k, v in rot_resp.cookies.items():
                    new_cookies[k] = v
                new_refresh_token = str(
                    (rot_json.get("data") or {}).get("refresh_token") or old_refresh_token
                )

                new_csrf = new_cookies.get("bili_jct", csrf)
                state.cookies = new_cookies
                state.refresh_token = new_refresh_token
                state.last_refreshed_at = now
                state.last_checked_at = now
                self.save_state(state)

                # Confirm refresh to finalize rotation cleanly
                try:
                    await client.post(
                        "https://passport.bilibili.com/x/passport-login/web/confirm/refresh",
                        headers={**DEFAULT_HEADERS, "Cookie": state.cookie_header()},
                        data={"csrf": new_csrf, "refresh_token": old_refresh_token},
                    )
                except Exception:
                    pass

                return state, {
                    "refreshed": True,
                    "reason": "rotated",
                    "message": "Bilibili session cookie silently refreshed.",
                }
        except Exception as exc:
            return state, {"refreshed": False, "reason": "exception", "error": str(exc)}
