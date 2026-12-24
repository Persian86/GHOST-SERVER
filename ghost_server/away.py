"""Ghost away from home, through a Cloudflare Tunnel (docs/AWAY.md).

cloudflared on the AI PC connects out to Cloudflare; Cloudflare Access only lets a request through
with the service token's two headers, which only the phones listed here are given. Everything that
arrives through the tunnel carries Cloudflare's Cf-Connecting-Ip header, and this module's middleware
then allows only:
  · GET /api/v1/health,
  · /cam/… and /files/… (Ghost's own short-lived signed links: camera views and pictures),
  · /api/v1/… with the device key of a phone that's allowed away.
The admin page, pairing and every other device stay home-only, even if Cloudflare were misconfigured.
The phone is given the away address and the Cloudflare token only at home, never through the tunnel.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from . import store

URL = "away_url"
CF_ID = "cf_access_client_id"
CF_SECRET = "cf_access_key"            # the service token's Client Secret
DEVICES = "away_devices"
store.SECRET_KEYS.update({CF_ID, CF_SECRET})


def url() -> str:
    u = str(store.get(URL) or "").strip().rstrip("/")
    p = urlsplit(u)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.path not in ("", "/") or p.query:
        return ""
    return u


def allowed_names() -> list[str]:
    return [n.strip().lower() for n in str(store.get(DEVICES) or "").split(",") if n.strip()]


def device_allowed(row) -> bool:
    names = allowed_names()
    return bool(row) and bool(row["approved"]) and str(row["name"]).strip().lower() in names


def config_for(row, via_tunnel: bool) -> dict:
    """What a phone needs to reach Ghost away: only for listed phones, only asked from home."""
    if via_tunnel or not device_allowed(row) or not url():
        return {}
    cid, sec = str(store.get(CF_ID) or ""), str(store.get(CF_SECRET) or "")
    if not cid or not sec:
        return {}
    return {"url": url(), "cf_access_client_id": cid, "cf_access_client_secret": sec}


def via_tunnel(headers) -> bool:
    return any(k.lower() in ("cf-connecting-ip", "cf-ray") for k in headers)


_OPEN = re.compile(r"^/(cam|files|track|family)/[A-Za-z0-9_./=-]+$")


def permitted(path: str, query: str, headers: dict) -> bool:
    """For a request that came through Cloudflare."""
    if path == "/api/v1/health":
        return True
    if _OPEN.match(path) and ".." not in path:
        return True
    if not path.startswith("/api/v1/") or path.startswith(("/api/v1/pair", "/api/v1/tls")):
        return False
    key = ""
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        key = auth[7:].strip()
    if not key:
        key = (parse_qs(query).get("key") or [""])[0]
    return bool(key) and device_allowed(store.device_by_key(key))


class TunnelGuard:
    """ASGI middleware: requests and websockets that came through Cloudflare get the rules above."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
            if via_tunnel(headers) and not permitted(scope.get("path", ""), scope.get("query_string", b"").decode(), headers):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 4403})
                    return
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"detail":"Not available away from home"}'})
                return
        await self.app(scope, receive, send)
