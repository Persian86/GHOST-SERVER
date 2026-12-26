"""Spotify for the whole house, through Spotify's own Web API (needs Premium).

The owner makes a free Spotify developer app, pastes its Client ID on the admin page and signs
in once ("Connect Spotify"). Ghost Server keeps the sign-in and refreshes it, so every Ghost
device can show what's playing, search, play, pause, skip and move the music between speakers
without the Spotify app opening over Ghost.

Sign-in uses Authorization Code with PKCE: no client secret is stored anywhere. The sign-in is
kept in `spotify_auth` (never shown on the admin page or included in settings backups).

Speakers are Spotify Connect devices: Echos and Alexa groups linked to Spotify, PCs, and phones
and tablets while the Spotify app is running on them.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from urllib.parse import urlencode

from . import store

ACCOUNTS = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"
SCOPES = ("user-read-playback-state user-modify-playback-state user-read-currently-playing "
          "playlist-read-private playlist-read-collaborative user-library-read "
          "user-library-modify playlist-modify-private playlist-modify-public")
WRITE_SCOPES = {"user-library-modify", "playlist-modify-private"}
CALLBACK = "/spotify/callback"
STATE_CACHE = 1.5          # seconds: several screens polling share one Spotify call

_pending: dict[str, tuple[str, str, float]] = {}      # state → (verifier, redirect, expires)
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "value": None}


class SpotifyError(Exception):
    """Something to show the person as is."""


# ── sign-in ───────────────────────────────────────────────────────────────────
def client_id() -> str:
    return str(store.get("spotify_client_id") or "").strip()


def connected() -> bool:
    return bool(client_id() and (store.get("spotify_auth") or {}).get("refresh_token"))


def redirect_uri(host: str, https_port: int = 8781) -> str:
    """Spotify only accepts HTTPS redirects (or 127.0.0.1), so it's always Ghost's HTTPS port."""
    host = (host or "").split(":")[0] or "127.0.0.1"
    return f"https://{host}:{https_port}{CALLBACK}"


PASTE_REDIRECT = "http://127.0.0.1:8888/callback"   # backup sign-in: works from any browser, address pasted back


def finish_from_address(address: str, http=None) -> None:
    """The backup sign-in: the person pastes the 127.0.0.1 address Spotify sent their browser to."""
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(str(address or "").strip()).query)
    if q.get("error"):
        raise SpotifyError(f"Spotify sign-in was cancelled ({q['error'][0]}).")
    if not q.get("code") or not q.get("state"):
        raise SpotifyError("That isn't the address Spotify sent you to. Copy the whole address from the browser's address bar.")
    finish_login(q["code"][0], q["state"][0], http)


def login_url(redirect: str) -> str:
    cid = client_id()
    if not cid:
        raise SpotifyError("Paste your Spotify app's Client ID first.")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if v[2] < now]:
            _pending.pop(k, None)
        _pending[state] = (verifier, redirect, now + 600)
    return ACCOUNTS + "/authorize?" + urlencode({
        "client_id": cid, "response_type": "code", "redirect_uri": redirect, "state": state,
        "scope": SCOPES, "code_challenge_method": "S256", "code_challenge": challenge})


def _token(form: dict, http=None) -> dict:
    import httpx
    r = (http or httpx).post(ACCOUNTS + "/api/token", data=form, timeout=15,
                             headers={"Content-Type": "application/x-www-form-urlencoded"})
    if r.status_code != 200:
        try:
            why = r.json().get("error_description") or r.json().get("error")
        except Exception:  # noqa: BLE001
            why = r.text[:120]
        raise SpotifyError(f"Spotify refused the sign-in ({why}).")
    data = r.json()
    old = store.get("spotify_auth") or {}
    auth = {"access_token": data["access_token"],
            "refresh_token": data.get("refresh_token") or old.get("refresh_token", ""),
            "expires": time.time() + int(data.get("expires_in") or 3600) - 60,
            "scope": data.get("scope") or old.get("scope", "")}
    store.put("spotify_auth", auth)
    return auth


def finish_login(code: str, state: str, http=None) -> None:
    """The browser came back from Spotify. `state` proves it's the sign-in the admin started."""
    with _lock:
        pending = _pending.pop(state or "", None)
    if not pending or pending[2] < time.time():
        raise SpotifyError("That sign-in link has expired. Start again from the admin page.")
    verifier, redirect, _ = pending
    _token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
            "client_id": client_id(), "code_verifier": verifier}, http)
    _cache["at"] = 0


def can_save() -> bool:
    """Signed in with permission to like songs and add to playlists (sign-ins before Dec 2026 weren't)."""
    granted = set(str((store.get("spotify_auth") or {}).get("scope") or "").split())
    return WRITE_SCOPES <= granted


def disconnect() -> None:
    store.put("spotify_auth", {})
    _cache["at"] = 0


def _access(http=None) -> str:
    auth = store.get("spotify_auth") or {}
    if not auth.get("refresh_token") or not client_id():
        raise SpotifyError("Spotify isn't connected. Connect it on the Ghost Server admin page (Music).")
    if float(auth.get("expires") or 0) > time.time() and auth.get("access_token"):
        return auth["access_token"]
    with _lock:
        auth = store.get("spotify_auth") or {}
        if float(auth.get("expires") or 0) > time.time() and auth.get("access_token"):
            return auth["access_token"]
        return _token({"grant_type": "refresh_token", "refresh_token": auth["refresh_token"],
                       "client_id": client_id()}, http)["access_token"]


# ── the Web API ───────────────────────────────────────────────────────────────
def _api(method: str, path: str, http=None, **kw):
    import httpx
    client = http or httpx
    for attempt in (0, 1):
        r = client.request(method, API + path, timeout=15,
                           headers={"Authorization": f"Bearer {_access(http)}"}, **kw)
        if r.status_code == 401 and attempt == 0:          # expired early: refresh once
            auth = store.get("spotify_auth") or {}
            store.put("spotify_auth", {**auth, "expires": 0})
            continue
        break
    if r.status_code == 204 or not r.content:
        return None
    if r.status_code == 429:
        raise SpotifyError("Spotify is busy — try again in a moment.")
    if r.status_code >= 400:
        try:
            err = r.json().get("error") or {}
            reason, message = err.get("reason", ""), err.get("message", "")
        except Exception:  # noqa: BLE001
            reason, message = "", r.text[:120]
        if reason == "NO_ACTIVE_DEVICE" or r.status_code == 404 and "device" in message.lower():
            raise SpotifyError("No speaker is playing Spotify right now — pick one to play on.")
        if r.status_code == 403 and "scope" in message.lower():
            raise SpotifyError("Ghost needs permission for that — press Connect Spotify again on the admin page.")
        if reason == "PREMIUM_REQUIRED":
            raise SpotifyError("Playing from Ghost needs Spotify Premium.")
        raise SpotifyError(f"Spotify said: {message or r.status_code}")
    return r.json()


def _art(images: list | None, want: int = 300) -> str:
    images = [i for i in (images or []) if i.get("url")]
    if not images:
        return ""
    big_enough = [i for i in images if (i.get("width") or 0) >= want]
    return (min(big_enough, key=lambda i: i.get("width") or 0) if big_enough else images[0])["url"]


# track → its album, from search results and Now Playing, so a song is played inside its album
_albums: dict[str, str] = {}


def _album_of(track_uri: str, http=None) -> str:
    if track_uri in _albums:
        return _albums[track_uri]
    try:
        t = _api("GET", "/tracks/" + track_uri.rsplit(":", 1)[-1], http) or {}
        return (t.get("album") or {}).get("uri", "")
    except Exception:  # noqa: BLE001 — not worth failing the play over
        return ""


def _play_body(uri: str, http=None) -> dict:
    """A song on its own stops dead when it ends (Spotify's autoplay only follows an album or
    playlist), so a song is played inside its album: it carries on through the album, then
    Spotify's autoplay keeps similar music going."""
    if not uri:
        return {}
    if not uri.startswith("spotify:track:"):
        return {"context_uri": uri}
    album = _album_of(uri, http)
    if album:
        return {"context_uri": album, "offset": {"uri": uri}}
    return {"uris": [uri]}


def _item(t: dict) -> dict:
    kind = t.get("type", "")
    album = t.get("album") or {}
    people = t.get("artists") or ([{"name": (t.get("owner") or {}).get("display_name", "")}] if kind == "playlist" else [])
    if kind == "track" and album.get("uri") and t.get("uri"):
        _albums[t["uri"]] = album["uri"]
        if len(_albums) > 500:
            _albums.pop(next(iter(_albums)))
    return {"uri": t.get("uri", ""), "kind": kind, "title": t.get("name", ""),
            "artist_uri": next((a.get("uri", "") for a in (t.get("artists") or []) if a.get("uri")), ""),
            "subtitle": ", ".join(a.get("name", "") for a in people if a.get("name")),
            "album": album.get("name", ""), "art": _art(album.get("images") or t.get("images")),
            "duration_ms": int(t.get("duration_ms") or 0)}


def _device(d: dict) -> dict:
    return {"id": d.get("id") or "", "name": d.get("name", ""), "type": d.get("type", ""),
            "active": bool(d.get("is_active")), "volume": d.get("volume_percent"),
            "can_volume": bool(d.get("supports_volume", True)), "restricted": bool(d.get("is_restricted"))}


def state(http=None, fresh: bool = False) -> dict:
    """What's playing, for the Now Playing bar: {"playing": bool, "item": {...}|None, ...}."""
    if not connected():
        return {"connected": False}
    now = time.time()
    if not fresh and _cache["value"] is not None and now - _cache["at"] < STATE_CACHE:
        return _cache["value"]
    p = _api("GET", "/me/player", http) or {}
    item = p.get("item")
    out = {"connected": True, "playing": bool(p.get("is_playing")), "item": _item(item) if item else None,
           "progress_ms": int(p.get("progress_ms") or 0), "shuffle": bool(p.get("shuffle_state")),
           "repeat": p.get("repeat_state", "off"), "device": _device(p["device"]) if p.get("device") else None,
           "at": now}
    _cache.update(at=now, value=out)
    return out


def devices(http=None) -> list[dict]:
    return [_device(d) for d in ((_api("GET", "/me/player/devices", http) or {}).get("devices") or [])]


def search(query: str, http=None, clean: bool = False) -> dict:
    """[clean]: leave out songs Spotify marks explicit (it doesn't mark albums, artists or playlists)."""
    query = " ".join(str(query or "").split())[:200]
    if not query:
        return {"tracks": [], "artists": [], "albums": [], "playlists": []}
    # Development Mode apps get at most 10 results per type (Spotify, Feb 2026).
    data = _api("GET", "/search", http, params={"q": query, "type": "track,artist,album,playlist", "limit": 10}) or {}
    return {k: [_item(i) for i in ((data.get(k) or {}).get("items") or []) if i and not (clean and i.get("explicit"))]
            for k in ("tracks", "artists", "albums", "playlists")}


def playlists(http=None) -> list[dict]:
    return [_item(p) for p in ((_api("GET", "/me/playlists", http, params={"limit": 30}) or {}).get("items") or []) if p]


def find_device(name: str, http=None) -> dict | None:
    """A speaker by what people call it: 'kitchen echo', 'everywhere', 'this tablet's name'."""
    n = " ".join(str(name or "").lower().replace("'s", "").split())
    if not n:
        return None
    devs = devices(http)
    for d in devs:
        if d["name"].lower() == n:
            return d
    words = set(n.split()) - {"the", "on", "speaker", "speakers", "echo", "group"}
    best = None
    for d in devs:
        dn = d["name"].lower()
        if n in dn or (words and words <= set(dn.replace("'s", "").split())):
            if best is None or len(dn) < len(best["name"]):
                best = d
    return best


def control(action: str, uri: str = "", device_id: str = "", volume: int | None = None,
            position_ms: int | None = None, http=None) -> str:
    """Play / pause / skip / volume / move to another speaker. Returns a short summary."""
    action = str(action or "").lower()
    q = f"?{urlencode({'device_id': device_id})}" if device_id else ""
    _cache["at"] = 0
    if action == "play":
        body = _play_body(uri, http)
        _api("PUT", "/me/player/play" + q, http, json=body or None)
        return "Playing."
    if action == "resume":
        _api("PUT", "/me/player/play" + q, http)
        return "Playing."
    if action == "pause":
        _api("PUT", "/me/player/pause" + q, http)
        return "Paused."
    if action in ("next", "previous"):
        _api("POST", f"/me/player/{action}" + q, http)
        return "Skipped." if action == "next" else "Back one."
    if action == "volume":
        v = max(0, min(100, int(volume if volume is not None else 50)))
        _api("PUT", f"/me/player/volume?{urlencode({'volume_percent': v, **({'device_id': device_id} if device_id else {})})}", http)
        return f"Volume {v}%."
    if action == "seek":
        _api("PUT", f"/me/player/seek?{urlencode({'position_ms': max(0, int(position_ms or 0))})}", http)
        return "OK."
    if action == "shuffle":
        cur = state(http, fresh=True)
        _api("PUT", f"/me/player/shuffle?{urlencode({'state': 'false' if cur.get('shuffle') else 'true'})}", http)
        return "Shuffle " + ("off." if cur.get("shuffle") else "on.")
    if action == "transfer":
        if not device_id:
            raise SpotifyError("Pick a speaker.")
        _api("PUT", "/me/player", http, json={"device_ids": [device_id], "play": True})
        return "Moved."
    raise SpotifyError(f"Unknown music action '{action}'.")


def best(query: str, http=None, clean: bool = False) -> dict | None:
    """What 'play <query>' most likely means: an exact artist, playlist or album name, else the top song."""
    found = search(query, http, clean=True) if clean else search(query, http)
    q = " ".join(str(query or "").lower().split())
    for kind in ("artists", "playlists", "albums"):
        for item in found[kind]:
            if item["title"].lower() == q:
                return item
    # a song asked for by name (or by name and artist) is that song; anything vaguer
    # ("some jazz", "chill music") is a playlist, which keeps going
    want = set(q.replace("'s", "").split()) - _FILLER
    for item in found["tracks"][:5]:
        words = set((item["title"] + " " + item["subtitle"]).lower().replace("'s", "").replace(",", " ").split())
        if want and want <= words:
            return item
    for kind in ("playlists", "albums", "tracks", "artists"):
        if found[kind]:
            return found[kind][0]
    return None


_FILLER = {"some", "music", "songs", "song", "by", "the", "a", "play", "me", "please", "tunes", "-"}


# ── extras: like, add to a playlist, more like this ─────────────────────────────
def _current(http=None) -> dict:
    st = state(http, fresh=True)
    if not st.get("connected"):
        raise SpotifyError("Spotify isn't connected. Connect it on the Ghost Server admin page (Music).")
    if not st.get("item"):
        raise SpotifyError("Nothing is playing on Spotify right now.")
    return st


def like_current(http=None) -> str:
    st = _current(http)
    _api("PUT", "/me/library?" + urlencode({"uris": st["item"]["uri"]}), http)
    return f"Saved {st['item']['title']} to your Liked Songs."


def add_current_to(playlist: str, http=None) -> str:
    st = _current(http)
    want = " ".join(str(playlist or "").lower().split())
    if not want:
        raise SpotifyError("Which playlist?")
    mine = playlists(http)
    hit = next((p for p in mine if p["title"].lower() == want), None) or \
        next((p for p in mine if want in p["title"].lower()), None)
    if hit is None:
        raise SpotifyError(f"I can't find a playlist called {playlist}.")
    pid = hit["uri"].rsplit(":", 1)[-1]
    _api("POST", f"/playlists/{pid}/items", http, json={"uris": [st["item"]["uri"]]})
    return f"Added {st['item']['title']} to {hit['title']}."


def more_like_current(http=None) -> str:
    """Spotify's recommendations aren't open to apps like Ghost any more, so: more from this artist."""
    st = _current(http)
    artist = st["item"].get("artist_uri")
    if not artist:
        raise SpotifyError("I can't tell who this is by, so I can't find more like it.")
    control("play", artist, (st.get("device") or {}).get("id", ""), http=http)
    return f"Playing more from {st['item']['subtitle'] or 'this artist'}."

