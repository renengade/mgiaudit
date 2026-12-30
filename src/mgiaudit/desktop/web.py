"""Browser web mode helpers: static SPA assets and lightweight auth.

The browser UI is served by the same Python daemon that powers the desktop
client.  Web deployment is single-user per instance; a reverse proxy (Caddy /
Nginx / SSO) can sit in front of it.  When ``MGIAUDIT_WEB_PASSWORD`` or
``MGIAUDIT_WEB_TOKEN`` is configured, all data APIs require either a signed
session cookie, the bearer token, or the WPS add-in token.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

WEB_DIR = Path(__file__).with_name("web")
COOKIE_NAME = "mgiaudit_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
STATIC_TYPES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "wordmark.js": "application/javascript; charset=utf-8",
    "i18n.js": "application/javascript; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
    "favicon.svg": "image/svg+xml",
    "brand-logo.png": "image/png",
}
_PUBLIC_STATIC = {
    "",
    "/",
    "/index.html",
    "/app.js",
    "/wordmark.js",
    "/i18n.js",
    "/styles.css",
    "/favicon.svg",
    "/brand-logo.png",
}


def web_mode_enabled() -> bool:
    return os.environ.get("MGIAUDIT_WEB_MODE", "").strip() == "1"


def static_asset(path: str) -> tuple[bytes, str] | None:
    """Return ``(bytes, content_type)`` for a known SPA asset, else ``None``."""
    clean = str(path or "").strip()
    if clean not in _PUBLIC_STATIC:
        return None
    name = "index.html" if clean in {"", "/"} else clean.lstrip("/")
    if name not in STATIC_TYPES:
        return None
    target = WEB_DIR / name
    if not target.is_file():
        return None
    return target.read_bytes(), STATIC_TYPES[name]


def _desktop_home() -> Path:
    from mgiaudit.desktop.settings import desktop_home

    return desktop_home()


def _load_or_create_secret() -> bytes:
    override = os.environ.get("MGIAUDIT_WEB_SECRET", "").strip()
    if override:
        return override.encode("utf-8")
    path = _desktop_home() / "web_secret"
    try:
        raw = path.read_text(encoding="utf-8").strip()
        if len(raw) >= 32:
            return raw.encode("utf-8")
    except OSError:
        pass
    value = secrets.token_hex(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value)
    except OSError:
        pass
    return value.encode("utf-8")


class WebAuth:
    """Signed-cookie authentication for the browser deployment."""

    def __init__(self) -> None:
        self.password = os.environ.get("MGIAUDIT_WEB_PASSWORD", "")
        self.token = os.environ.get("MGIAUDIT_WEB_TOKEN", "")
        # Personal / single-user deployments open directly without a login
        # page.  Token/password auth is opt-in for shared or exposed instances.
        auth_opt_in = os.environ.get("MGIAUDIT_WEB_AUTH", "").strip() == "1"
        self.disabled = (
            os.environ.get("MGIAUDIT_WEB_AUTH_DISABLED", "").strip() == "1"
            or not auth_opt_in
        )
        self.required = not self.disabled
        self.enabled = self.required and bool(self.password or self.token)
        self.public_origin = (
            os.environ.get("MGIAUDIT_WEB_PUBLIC_ORIGIN", "").strip().rstrip("/")
        )
        self.secret = _load_or_create_secret()
        material = self.secret + b"|" + (self.password or self.token).encode("utf-8")
        self.key = hashlib.sha256(material).digest()
        self.cookie_secure = (
            os.environ.get("MGIAUDIT_WEB_COOKIE_SECURE", "").strip() == "1"
        )
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    # -- cookie handling -------------------------------------------------
    def make_cookie(self) -> str:
        exp = int(time.time()) + SESSION_TTL_SECONDS
        nonce = secrets.token_hex(8)
        body = f"v1.{exp}.{nonce}"
        sig = hmac.new(self.key, body.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{body}.{sig}"

    def verify_cookie(self, value: str | None) -> bool:
        raw = str(value or "").strip()
        parts = raw.split(".")
        if len(parts) != 4 or parts[0] != "v1":
            return False
        try:
            exp = int(parts[1])
        except ValueError:
            return False
        if exp < int(time.time()):
            return False
        body = ".".join(parts[:3])
        expected = hmac.new(self.key, body.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, parts[3])

    def cookie_value(self, headers: Any) -> str:
        raw = str(headers.get("Cookie", "") or "")
        if not raw:
            return ""
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:  # noqa: BLE001 - malformed cookies are ignored
            return ""
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel is not None else ""

    def cookie_header(
        self, value: str, *, max_age: int = SESSION_TTL_SECONDS, secure: bool = False
    ) -> str:
        parts = [
            f"{COOKIE_NAME}={value}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={int(max_age)}",
        ]
        if self.cookie_secure or secure:
            parts.append("Secure")
        return "; ".join(parts)

    def clear_cookie_header(self, *, secure: bool = False) -> str:
        return self.cookie_header("", max_age=0, secure=secure)

    # -- request auth ----------------------------------------------------
    def bearer_ok(self, headers: Any) -> bool:
        if not self.token:
            return False
        raw = str(headers.get("Authorization", "") or "").strip()
        if not raw.lower().startswith("bearer "):
            return False
        provided = raw[7:].strip()
        return bool(provided) and hmac.compare_digest(provided, self.token)

    def authenticated(self, headers: Any) -> bool:
        if self.disabled:
            return True
        if not self.enabled:
            # Auth was requested but no password/token was configured: fail closed.
            return False
        if self.bearer_ok(headers):
            return True
        return self.verify_cookie(self.cookie_value(headers))

    def same_origin(self, origin: str, host: str) -> bool:
        value = str(origin or "").strip()
        if not value:
            return False
        if (
            self.public_origin
            and value.rstrip("/").lower() == self.public_origin.lower()
        ):
            return True
        parsed = urllib.parse.urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return False
        expected_host = str(host or "").strip().lower()
        return bool(expected_host) and parsed.netloc.lower() == expected_host

    # -- login throttling ------------------------------------------------
    def _throttled(self, ip: str) -> bool:
        now = time.time()
        with self._lock:
            bucket = [t for t in self._attempts.get(ip, []) if now - t < 60.0]
            if len(bucket) >= 10:
                self._attempts[ip] = bucket
                return True
            bucket.append(now)
            self._attempts[ip] = bucket
        return False

    def login(self, password: str, ip: str) -> tuple[bool, str]:
        if self.disabled:
            return True, ""
        if not self.enabled:
            return False, "未配置登录凭据。"
        if self._throttled(ip):
            return False, "登录尝试过于频繁，请一分钟后再试。"
        expected = self.password or self.token
        if not expected:
            return False, "未配置登录凭据。"
        if not hmac.compare_digest(str(password or ""), expected):
            return False, "密码不正确。"
        return True, ""

    def proxy_origin_allowed(self, origin: str, host: str) -> bool:
        """Return True for same-origin, configured public origin, or WPS file."""
        value = str(origin or "").strip()
        if not value:
            return False
        if value == "null" or value.lower().startswith("file://"):
            return True
        return self.same_origin(value, host)


def _hostname_of(value: str) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw if "://" in raw else "//" + raw)
        return str(parsed.hostname or "").strip().lower()
    except ValueError:
        return ""


def host_allowed(
    host: str,
    *,
    web_mode: bool = False,
    public_origin: str = "",
    allowed_hosts: str = "",
) -> bool:
    """Validate the HTTP Host header to block DNS-rebinding attacks."""
    hostname = _hostname_of(host)
    if not hostname:
        return False
    if hostname == "localhost" or hostname.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_loopback:
            return True
        return bool(web_mode)
    if public_origin:
        if hostname == _hostname_of(public_origin):
            return True
    for item in str(allowed_hosts or "").split(","):
        item = item.strip()
        if not item:
            continue
        if hostname == _hostname_of(item):
            return True
    return False


def request_host(headers: Any) -> str:
    forwarded = str(headers.get("X-Forwarded-Host", "") or "").strip()
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return str(headers.get("Host", "") or "").strip()


def is_secure_request(headers: Any) -> bool:
    proto = str(headers.get("X-Forwarded-Proto", "") or "").strip().lower()
    return proto.split(",", 1)[0].strip() == "https"
