"""
Ghost Server — HTTP + WebSocket API and the admin page.

    Agents  (Authorization: Bearer <device key>)
      POST /api/v1/pair            {code, name, kind, info}  → {device_id, device_key}   (no key needed)
      GET  /api/v1/session                                    → everything to start Gemini Live
      POST /api/v1/tools/call      {name, args}               → {result}
      POST /api/v1/chat            {text}                     → {text, tools}
      POST /api/v1/assist          {text, room, satellite}    → {text, tools}   (room speakers via Home Assistant)
      POST /api/v1/turns           {turns:[{role,text}]}      → log conversation for shared context
      POST /api/v1/events          {type, data}               → notifications, battery, alerts
      GET  /api/v1/devices                                    → the household's devices
      GET/POST /api/v1/timers, /lists, /notes                 → shared timers, lists, notes
      POST /api/v1/faces/identify {image}  /faces/enroll      → Visual ID
      GET  /api/v1/photos, /photos/{n}?w=&k=                  → the photo frame
      WS   /api/v1/agent?key=…                                → live link (see PROTOCOL.md)
      GET  /files/{id}?d=&e=&s= (signed link) or Bearer key   → documents Ghost made

    Admin (cookie from /admin/login) — the web page at /
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from . import (__version__, callers, cameras, chat, cloudlog, config, dashboard, door, faces, household, live, meals, modes, photos,
               prompt, quiet, security, store, theme, tools, voices)
from . import news_feed  # registers the server-only, masked GNews setting
from .hub import AgentConn, hub

from contextlib import asynccontextmanager


_SECRET_PARAM = re.compile(r"([?&](?:key|k)=)[^&\s\"']+")


class _RedactKeys(logging.Filter):
    """Device keys can arrive in the address (/api/v1/agent?key=…, /files/x?k=…). The access
    log writes addresses out in full, which would put live keys in `docker logs`. Masks them."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(_SECRET_PARAM.sub(r"\1***", a) if isinstance(a, str) else a
                                for a in record.args)
        if isinstance(record.msg, str) and "=" in record.msg:
            record.msg = _SECRET_PARAM.sub(r"\1***", record.msg)
        return True


def _install_log_redaction() -> None:
    for name in ("uvicorn.access", "uvicorn.error", "uvicorn"):
        lg = logging.getLogger(name)
        if not any(isinstance(f, _RedactKeys) for f in lg.filters):
            lg.addFilter(_RedactKeys())


_install_log_redaction()


@asynccontextmanager
async def _lifespan(_app):
    _install_log_redaction()            # again, after uvicorn has set its logging up
    if store._db_path is None:          # tests (and embedders) may have opened another database
        store.init()
    tools.load()
    from . import camera_media
    camera_media.recover()
    from . import routines, breakin, checkins, testcalls, firewatch, morning, watering, health, screen_firmware, app_updates
    routines.recover()
    breakin.recover()
    checkins.recover()
    testcalls.recover()
    hub.loop = asyncio.get_running_loop()
    from . import guard
    guard.boot()                        # back on if it was on; on by itself when everyone leaves
    print(f"[Ghost Server] v{__version__} — data in {config.DATA_DIR}")
    bg = [asyncio.create_task(quiet.quiet_loop()), asyncio.create_task(quiet.safety_loop()),
          asyncio.create_task(household.timer_loop()), asyncio.create_task(door.door_loop()), asyncio.create_task(callers.loop()), asyncio.create_task(_alarm.loop()), asyncio.create_task(_battery.loop()),
          asyncio.create_task(theme.theme_loop()), asyncio.create_task(breakin.deadline_loop()),
          asyncio.create_task(checkins.scheduler_loop()), asyncio.create_task(testcalls.safety_loop()),
          asyncio.create_task(firewatch.fire_loop()), asyncio.create_task(live.token_loop()),
          asyncio.create_task(morning.morning_loop()),
          asyncio.create_task(watering.valve_loop()), asyncio.create_task(health.health_loop()),
          asyncio.create_task(screen_firmware.loop()), asyncio.create_task(app_updates.loop())]
    yield
    await camera_media.shutdown()
    for t in bg:
        t.cancel()


app = FastAPI(title="Ghost Server", version=__version__, lifespan=_lifespan)
from . import away as _away
from . import alarm as _alarm
from . import battery as _battery
app.add_middleware(_away.TunnelGuard)          # through Cloudflare: the away phone's API only (away.py)

# plain HTTP stays open for these even in "HTTPS only", so a device can fetch the certificate
_PLAIN_OK = ("/api/v1/health", "/api/v1/tls", "/ghost-server.crt")


@app.middleware("http")
async def _https_only(request: Request, call_next):
    if store.get("https_only") and request.url.scheme == "http" and not request.url.path.startswith(_PLAIN_OK):
        from . import tls
        if tls.pem():
            host = (request.url.hostname or "localhost")
            if request.url.path in ("/", "") and request.method == "GET":
                from fastapi.responses import RedirectResponse
                return RedirectResponse(f"https://{host}:{tls.PORT}/", status_code=307)
            return JSONResponse({"detail": f"Use HTTPS: https://{host}:{tls.PORT} (GET /api/v1/tls for the certificate)",
                                 "https_port": tls.PORT}, status_code=426)
    return await call_next(request)
STATIC = Path(__file__).parent / "static"


# ─────────────────────────────────────────────────────────────────────────────
#  Auth helpers
# ─────────────────────────────────────────────────────────────────────────────
def _key_from(authorization: str | None, k: str | None = None) -> str:
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:].strip()
    return (k or "").strip()


def _ip(request) -> str:
    return getattr(getattr(request, "client", None), "host", "") or ""


from . import access

def _close_device_link(did, code=1000, reason="access policy changed"):
    conn = hub.conns.get(did)
    if conn is not None and hub.loop is not None:
        asyncio.run_coroutine_threadsafe(conn.ws.close(code=code,reason=reason),hub.loop)

WAITING = "Waiting for approval — approve this device on the Ghost Server admin page (Security)"


def _check_device(row, ip: str, secure: bool | None = None) -> None:
    """Shared by the HTTP API and the live link: approval, "used from a new address" alerts, and
    remembering whether the device has moved to HTTPS (shown on the Security tab)."""
    if not row["approved"]:
        raise HTTPException(403, WAITING)
    if secure is not None:
        info = json.loads(row["info"] or "{}")
        if info.get("https") != secure:
            store.touch_device(row["id"], info={"https": secure})
    if ip and store.note_ip(row["id"], ip):
        security.log(f"{row['name']} connected from a new address", ip, "warn", row["id"],
                     alert=f"{row['name']} just connected from a new address ({ip}). If that wasn't you, "
                           "remove it on the admin page.", alert_key="ip:" + row["id"], every=3600)


def device_auth(request: Request, authorization: str | None = Header(None)) -> dict:
    row = store.device_by_key(_key_from(authorization))
    if row is None:
        raise HTTPException(401, "Unknown or revoked device key — pair this device again")
    _check_device(row, _ip(request), request.url.scheme == "https")
    try:
        access.check_route(row["id"],request.method,request.url.path)
    except PermissionError as exc:
        raise HTTPException(403,str(exc))
    store.touch_device(row["id"])
    return {"id": row["id"], "name": row["name"], "kind": row["kind"]}


def _pw_hash(pw: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${h}"


def _pw_ok(pw: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(_pw_hash(pw, salt), stored)
    except ValueError:
        return False


def admin_auth(request: Request) -> bool:
    # the page's own background refresh says X-Ghost-Passive: it mustn't keep an unattended page unlocked
    passive = request.headers.get("x-ghost-passive") == "1"
    if not security.session_ok(request.cookies.get("ghost_admin", ""), touch=not passive):
        raise HTTPException(401, "Admin login needed")
    # another web page can't make your browser change things here: it can't add this header
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-ghost-admin") != "1":
        raise HTTPException(403, "Missing X-Ghost-Admin header")
    return True


def _admin_password_check(pw: str, code: str, ip: str, what: str) -> None:
    """Password (+ two-step code if on) for actions outside the admin page, e.g. adding a
    person on the tablet. Wrong tries count towards the same lockout as the login page."""
    left = security.locked_for("admin", ip)
    if left:
        raise HTTPException(429, f"Too many wrong tries — wait {security.lock_words(left)}")
    stored = str(store.get("admin_password_hash") or "")
    ok = bool(stored) and _pw_ok(pw, stored)
    if ok and security.two_step_on():
        ok = bool(security.check_second_step(code))
    if not ok:
        if security.fail("admin", ip):
            security.log(f"Admin page locked for 15 minutes ({what})", ip, "bad",
                         alert="Too many wrong admin passwords — the admin page is locked for 15 minutes.",
                         alert_key="lock:admin")
        else:
            security.log(f"Wrong admin password or code ({what})", ip, "bad",
                         alert="Someone typed a wrong Ghost admin password.", alert_key="fail:admin")
        raise HTTPException(403, "That isn't the admin password" +
                            (" and code" if security.two_step_on() else ""))
    security.clear("admin", ip)


# ─────────────────────────────────────────────────────────────────────────────
#  Agents
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/api/v1/tls")
def tls_info():
    """Public: the server's certificate, for devices to pin (see tls.py)."""
    from . import tls
    return tls.info()


@app.get("/ghost-server.crt")
def tls_cert():
    """The certificate as a file, to install on a PC so the browser trusts the admin page."""
    from fastapi.responses import Response
    from . import tls
    if not tls.pem():
        raise HTTPException(404, "HTTPS isn't set up")
    return Response(tls.pem(), media_type="application/x-x509-ca-cert",
                    headers={"Content-Disposition": "attachment; filename=ghost-server.crt"})


@app.get("/api/v1/theme")
def theme_now(dev: dict = Depends(device_auth)):
    return theme.current()


@app.get("/admin/api/themes")
def admin_themes(_: bool = Depends(admin_auth)):
    """For the admin card: every theme, which holidays exist, and today's."""
    return {"themes": {k: {"name": v["name"], "emoji": v["emoji"]} for k, v in theme.THEMES.items()},
            "holidays": theme.HOLIDAYS, "today": theme.current()}


@app.get("/api/v1/health")
def health():
    from .local_llm import status as brain_status
    return {"ok": True, "app": "ghost-server", "version": __version__, "online": len(hub.conns),
            "brain": "local (Claude unreachable)" if brain_status()["claude_unreachable"] else "claude"}


@app.post("/api/v1/pair")
async def pair(body: dict, request: Request):
    ip = _ip(request)
    left = security.locked_for("pair", ip)
    if left:
        raise HTTPException(429, f"Pairing is paused after too many wrong codes — try again in "
                                 f"{security.lock_words(left)}")
    got = store.redeem_pair_code(str(body.get("code", "")), str(body.get("name", "")),
                                 str(body.get("kind", "agent")), body.get("info") or {})
    if not got:
        if security.fail("pair", ip):
            security.log("Wrong pairing codes, pairing paused for 10 minutes", ip, "bad",
                         alert="Several wrong pairing codes were tried — pairing is paused for 10 minutes.",
                         alert_key="lock:pair")
        else:
            security.log("Wrong pairing code", ip, "bad")
        raise HTTPException(400, "That pairing code is wrong or has expired — make a new one on the admin page")
    security.clear("pair", ip)
    did, key = got
    name = str(body.get("name") or body.get("kind") or "device")[:60]
    store.note_ip(did, ip)
    approved = bool(store.device(did)["approved"])
    if approved:
        security.log(f"{name} paired", ip, "ok", did)
    else:
        security.log(f"{name} asked to join (waiting)", ip, "warn", did,
                     alert=f"{name} wants to join Ghost — approve or reject it on the admin page (Security).",
                     alert_key="join:" + did,
                     # the owner's phone can answer it straight from the notification (after fingerprint)
                     alert_data={"action": "approve_device", "device_id": did, "device_name": name,
                                 "device_kind": str(body.get("kind") or "")[:30], "ip": ip})
    return {"device_id": did, "device_key": key, "assistant_name": store.get("assistant_name"),
            "approved": approved, **({} if approved else {"message": WAITING})}


# ── Security Guard mode ─────────────────────────────────────────────────────
@app.get("/api/v1/guard")
async def guard_get(dev: dict = Depends(device_auth)):
    from . import guard
    return {**guard.state(), "settings": guard.settings()}


@app.post("/api/v1/guard")
async def guard_set(body: dict, dev: dict = Depends(device_auth)):
    """{on: true|false} from a phone/tablet Guard button."""
    from . import guard
    if body.get("on"):
        return await asyncio.to_thread(guard.start, dev["name"])
    return await asyncio.to_thread(guard.stop, dev["name"])


# ── Music (Spotify Connect) ─────────────────────────────────────────────────
def _spotify(fn, *a, **kw):
    from . import spotify
    try:
        return fn(*a, **kw)
    except spotify.SpotifyError as e:
        raise HTTPException(409, str(e))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 — network trouble reaching Spotify
        raise HTTPException(502, f"Couldn't reach Spotify ({type(e).__name__}).")


@app.get("/api/v1/music")
async def music_state(dev: dict = Depends(device_auth)):
    """What's playing, for the Now Playing bar. Cheap to poll: several screens share one Spotify call."""
    from . import spotify
    return await asyncio.to_thread(_spotify, spotify.state)


@app.get("/api/v1/music/devices")
async def music_devices(dev: dict = Depends(device_auth)):
    from . import spotify
    return {"devices": await asyncio.to_thread(_spotify, spotify.devices)}


@app.get("/api/v1/music/search")
async def music_search(q: str = "", dev: dict = Depends(device_auth)):
    from . import spotify
    return await asyncio.to_thread(_spotify, spotify.search, q)


@app.get("/api/v1/music/playlists")
async def music_playlists(dev: dict = Depends(device_auth)):
    from . import spotify
    return {"items": await asyncio.to_thread(_spotify, spotify.playlists)}


@app.post("/api/v1/music")
async def music_control(body: dict, dev: dict = Depends(device_auth)):
    """{"action": play|resume|pause|next|previous|volume|seek|shuffle|transfer, "uri", "device_id", "volume", "position_ms"}"""
    from . import spotify
    vol, pos = body.get("volume"), body.get("position_ms")
    said = await asyncio.to_thread(_spotify, spotify.control, str(body.get("action") or ""), str(body.get("uri") or ""),
                                   str(body.get("device_id") or ""), int(vol) if vol is not None else None,
                                   int(pos) if pos is not None else None)
    return {"ok": True, "said": said, "state": await asyncio.to_thread(_spotify, spotify.state, None, True)}


@app.get("/admin/api/health")
def admin_health(_: bool = Depends(admin_auth)):
    """Run the health check now (the admin page's Health panel)."""
    from . import health
    checks = health.run()
    store.put("health_report", {"at": time.time(), "checks": checks})
    return {"checks": checks, "summary": health.summary(checks),
            "time": store.get("health_time") or "08:00", "on": store.get("health_check") is not False}


@app.put("/admin/api/health")
def admin_health_set(body: dict, _: bool = Depends(admin_auth)):
    import re as _re
    if "on" in body:
        store.put("health_check", bool(body["on"]))
    if "time" in body:
        t = str(body["time"]).strip()
        if not _re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", t):
            raise HTTPException(400, "Time must be HH:MM")
        store.put("health_time", t)
@app.get("/admin/api/watering")
def admin_watering(_: bool = Depends(admin_auth)):
    from . import watering
    return {"schedule": watering.schedule(), "rain_skip": store.get("watering_rain_skip") is not False}


@app.put("/admin/api/watering")
def admin_watering_set(body: dict, _: bool = Depends(admin_auth)):
    import re as _re
    import uuid as _uuid
    from . import watering
    if "rain_skip" in body:
        store.put("watering_rain_skip", bool(body["rain_skip"]))
    if "schedule" in body:
        out = []
        for w in body.get("schedule") or []:
            t = str(w.get("time") or "")
            if not _re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
                raise HTTPException(400, f"Bad time: {t}")
            out.append({"id": str(w.get("id") or _uuid.uuid4().hex[:8])[:12], "tap": str(w.get("tap") or "sprinklers")[:40],
                        "time": t, "minutes": watering.minutes(w.get("minutes")), "days": watering.parse_days(w.get("days"))})
        store.put(watering.SCHEDULE, out)
@app.get("/admin/api/update")
def admin_update_status(_: bool = Depends(admin_auth)):
    """The one-tap updater's progress (tools_build/updater.sh writes it on the AI PC)."""
    path = config.DATA_DIR / "update_status.json"
    try:
        st = json.loads(path.read_text())
    except (OSError, ValueError):
        return {"installed": False, "state": "", "message": "", "version": ""}
    return {"installed": True, "pending": (config.DATA_DIR / "update_request").exists(), **st}


@app.post("/admin/api/update")
def admin_update(_: bool = Depends(admin_auth)):
    """Ask the AI PC to update Ghost. Only a fixed request file: the host script decides what runs."""
    if not (config.DATA_DIR / "update_status.json").exists():
        raise HTTPException(409, "One-tap update isn't set up yet. On the AI PC run once: "
                                 "sudo bash /opt/ghost/src/tools_build/updater.sh install")
    (config.DATA_DIR / "update_request").write_text(str(time.time()))
    store.add_security_event("update requested from the admin page", level="ok")
    return {"ok": True}


@app.get("/admin/api/morning")
def admin_morning(_: bool = Depends(admin_auth)):
    from . import morning
    devs = [{"id": d["id"], "name": d["name"]} for d in store.devices() if d["kind"] not in ("phone", "homeassistant")]
    return {"settings": morning.settings(), "devices": devs}


@app.put("/admin/api/morning")
def admin_morning_set(body: dict, _: bool = Depends(admin_auth)):
    from . import morning
    try:
        return {"settings": morning.save(body)}
    except (ValueError, TypeError):
        raise HTTPException(400, "Times are like 06:45; volumes 0-100.")


@app.post("/admin/api/morning/run")
async def admin_morning_run(_: bool = Depends(admin_auth)):
    from . import morning
    asyncio.get_running_loop().run_in_executor(None, morning.run)
    return {"ok": True, "said": "Starting the morning routine now."}


@app.get("/admin/api/rooms")
def admin_rooms(_: bool = Depends(admin_auth)):
    """Which room each tablet, hub and PC is in (phones move with you, so they have none)."""
    from . import rooms
    known = rooms.known_rooms()
    chosen = store.get("device_rooms") or {}
    devs = [{"id": d["id"], "name": d["name"], "kind": d["kind"], "room": rooms.device_room(d),
             "set": d["id"] in chosen, "guess": rooms.guess(d["name"], known)}
            for d in store.devices() if d["kind"] not in ("phone", "homeassistant")]
    speakers, names = {}, []
    try:
        from . import follow, spotify
        if spotify.connected():
            found = spotify.devices()
            names = [d["name"] for d in found]
            for r in sorted({d["room"] for d in devs if d["room"]} | set(known)):
                hit = follow.speaker_for(r, found)
                speakers[r] = hit["name"] if hit else ""
    except Exception:  # noqa: BLE001 — Spotify unreachable: rooms still work
        pass
    return {"devices": devs, "rooms": known, "now": rooms.where_now(), "speakers": speakers,
            "speaker_names": names, "follow": bool(store.get("music_follow"))}


@app.put("/admin/api/room-speaker")
def admin_room_speaker(body: dict, _: bool = Depends(admin_auth)):
    room, name = " ".join(str(body.get("room") or "").split())[:60], " ".join(str(body.get("speaker") or "").split())[:80]
    if "follow" in body:
        store.put("music_follow", bool(body["follow"]))
        if not room:
            return {"ok": True}
    if not room:
        raise HTTPException(400, "Which room?")
    chosen = dict(store.get("room_speakers") or {})
    if name:
        chosen[room] = name
    else:
        chosen.pop(room, None)
    store.put("room_speakers", chosen)
    return {"ok": True}


@app.put("/admin/api/rooms")
def admin_rooms_set(body: dict, _: bool = Depends(admin_auth)):
    from . import rooms
    did = str(body.get("device_id") or "")
    if store.device(did) is None:
        raise HTTPException(404, "No such device")
    rooms.set_room(did, str(body.get("room") or ""))
    return {"ok": True, "room": rooms.device_room(dict(store.device(did)))}


@app.get("/admin/api/spotify")
def admin_spotify(request: Request, _: bool = Depends(admin_auth)):
    from . import spotify
    return {"client_id": spotify.client_id(), "connected": spotify.connected(), "can_save": spotify.can_save(),
            "redirect_uri": spotify.redirect_uri(request.url.hostname or ""), "paste_redirect": spotify.PASTE_REDIRECT}


@app.post("/admin/api/spotify/login")
def admin_spotify_login(body: dict, request: Request, _: bool = Depends(admin_auth)):
    from . import spotify
    cid = str(body.get("client_id") or "").strip()
    if cid:
        if not cid.isalnum() or len(cid) > 64:
            raise HTTPException(400, "That doesn't look like a Spotify Client ID.")
        store.put("spotify_client_id", cid)
    try:
        url = spotify.login_url(spotify.PASTE_REDIRECT if body.get("paste") else spotify.redirect_uri(request.url.hostname or ""))
    except spotify.SpotifyError as e:
        raise HTTPException(400, str(e))
    security.log("Spotify sign-in started", _ip(request), "ok")
    return {"url": url}


@app.post("/admin/api/spotify/finish")
def admin_spotify_finish(body: dict, request: Request, _: bool = Depends(admin_auth)):
    """Backup sign-in: the 127.0.0.1 address from the browser, pasted on the admin page."""
    from . import spotify
    try:
        spotify.finish_from_address(str(body.get("address") or ""))
    except spotify.SpotifyError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Couldn't reach Spotify ({type(e).__name__}).")
    security.log("Spotify connected", _ip(request), "ok")
    return {"ok": True}


@app.post("/admin/api/spotify/disconnect")
def admin_spotify_disconnect(request: Request, _: bool = Depends(admin_auth)):
    from . import spotify
    spotify.disconnect()
    security.log("Spotify disconnected", _ip(request), "ok")
    return {"ok": True}


@app.get("/spotify/callback", response_class=HTMLResponse)
def spotify_callback(code: str = "", state: str = "", error: str = ""):
    """Spotify sends the browser back here. The one-time `state` from the admin's own sign-in
    proves it's genuine (the admin cookie is strict, so it isn't sent on this redirect)."""
    from . import spotify
    import html as _html
    if error:
        msg, ok = f"Spotify sign-in was cancelled ({error}).", False
    else:
        try:
            spotify.finish_login(code, state)
            msg, ok = "Spotify is connected. Ghost can play music on your speakers now.", True
        except spotify.SpotifyError as e:
            msg, ok = str(e), False
        except Exception as e:  # noqa: BLE001
            msg, ok = f"Couldn't reach Spotify ({type(e).__name__}). Try again.", False
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<title>Ghost · Spotify</title><body style='font:16px system-ui;background:#110924;color:#eee;"
            "display:grid;place-items:center;min-height:90vh'><div style='max-width:28em;text-align:center'>"
            f"<h2>{'✓' if ok else '✗'} {_html.escape(msg)}</h2><p><a style='color:#c9a8ff' href='/'>Back to the admin page</a>"
            "</p></div>")


@app.get("/api/v1/modes")
async def modes_get(dev: dict = Depends(device_auth), x_ghost_firmware: str | None = Header(None)):
    """The two household modes, for the switches on phones and tablets. Room screens also send
    their firmware version here and get an approved update offered (screen_firmware.py)."""
    from . import guard, screen_firmware
    st = guard.state()
    gs = guard.settings()
    extra = {}
    if x_ghost_firmware:
        screen_firmware.seen(dev, x_ghost_firmware)
        fw = screen_firmware.offer(dev, x_ghost_firmware)
        if fw:
            extra["firmware"] = fw
    return {**extra, "guard": st["on"], "guard_auto": gs["auto_away"], "guard_night": gs["night"],
            "guard_night_hours": f"{gs['night_start']}–{gs['night_end']}", "guard_reason": st.get("reason", ""),
            "guard_since": st["since"],
            "guard_people": len(st["people"]), "unplugged": bool(store.get("unplugged")),
            "unplugged_hat": str(store.get("unplugged_hat") or "plug_beanie"),
            "brain": cloudlog.status(), "brain_summary": cloudlog.summary()}


@app.get("/api/v1/firmware/{version}/app.bin")
def firmware_image(version: str, request: Request, authorization: str | None = Header(None)):
    """An approved update for a room screen. Any approved room screen may fetch it, whatever its
    household profile: keeping screens up to date is never a "feature" to restrict."""
    from . import screen_firmware
    row = store.device_by_key(_key_from(authorization))
    if row is None:
        raise HTTPException(401, "Unknown or revoked device key — pair this device again")
    _check_device(row, _ip(request), request.url.scheme == "https")
    if row["kind"] != "room":
        raise HTTPException(403, "Only room screens take screen firmware")
    t = screen_firmware.target()
    path = screen_firmware.image_path(version)
    if not t or t["version"] != version or path is None:
        raise HTTPException(404, "That version isn't approved for the screens")
    store.touch_device(row["id"])
    return FileResponse(path, media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.get("/api/v1/app-update")
def app_update_check(package: str, version_code: int, can_install: bool = True, problem: str = "",
                     dev: dict = Depends(device_auth)):
    """The Ghost apps ask whether an approved, newer build of themselves is waiting."""
    from . import app_updates
    app_updates.seen(dev, package, version_code, can_install, problem)
    return app_updates.offer(package, version_code) or {}


@app.get("/api/v1/apps/{package}/{code}.apk")
def app_update_apk(package: str, code: int, request: Request, authorization: str | None = Header(None)):
    """An approved app build. Any approved device may fetch it whatever its household profile:
    keeping the apps up to date is never a feature to restrict. Android installs it only if it's
    signed with the same key as the app already there."""
    from . import app_updates
    row = store.device_by_key(_key_from(authorization))
    if row is None:
        raise HTTPException(401, "Unknown or revoked device key — pair this device again")
    _check_device(row, _ip(request), request.url.scheme == "https")
    path = app_updates.apk_path(package, code)
    if path is None:
        raise HTTPException(404, "That build isn't approved")
    store.touch_device(row["id"])
    return FileResponse(path, media_type="application/vnd.android.package-archive",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.get("/admin/api/app-updates")
def admin_app_updates(_: bool = Depends(admin_auth)):
    from . import app_updates
    return app_updates.overview()


@app.post("/admin/api/app-updates")
async def admin_app_updates_set(body: dict, _: bool = Depends(admin_auth)):
    """{token: "..."} save the read-only GitHub token ("" removes it); {check: true} look now;
    {approve: {package: version_code|0}}; {auto: bool}."""
    from . import app_updates
    if "token" in body:
        t = str(body["token"] or "").strip()
        if t and (len(t) > 300 or not re.fullmatch(r"[A-Za-z0-9_]+", t)):
            raise HTTPException(400, "That doesn't look like a GitHub token")
        store.put(app_updates.TOKEN, t)
        store.add_security_event("GitHub token for app updates " + ("saved" if t else "removed"), level="ok")
    if "approve" in body:
        if not isinstance(body["approve"], dict):
            raise HTTPException(400, "approve must map a package to a build number")
        appr = dict(store.get(app_updates.APPROVED) or {})
        for pkg, code in body["approve"].items():
            if not app_updates._known(pkg) or type(code) is not int:
                raise HTTPException(400, "Unknown app or build")
            if code and not any(m["version_code"] == code for m in app_updates.available(pkg)):
                raise HTTPException(400, "That build hasn't been downloaded")
            appr[pkg] = code
            store.add_security_event(f"{pkg} build {code or 'updates'} {'approved' if code else 'paused'}", level="ok")
        store.put(app_updates.APPROVED, appr)
        for pkg, code in body["approve"].items():
            if code:
                app_updates.nudge(pkg)              # devices that are online update now
    if "auto" in body:
        if type(body["auto"]) is not bool:
            raise HTTPException(400, "auto must be true or false")
        store.put(app_updates.AUTO, body["auto"])
        if body["auto"]:
            for a in app_updates.APPS:
                app_updates.nudge(a["package"])
    if body.get("check") or body.get("token"):
        await asyncio.to_thread(app_updates.check, True)
    return app_updates.overview()


@app.get("/admin/api/screen-firmware")
def admin_screen_firmware(_: bool = Depends(admin_auth)):
    from . import screen_firmware
    return screen_firmware.overview()


@app.post("/admin/api/screen-firmware")
async def admin_screen_firmware_set(body: dict, _: bool = Depends(admin_auth)):
    """{check?: true} look on GitHub now; {approve: "0.4.1"|""} offer that version (or stop
    offering); {auto: bool} always offer the newest."""
    from . import screen_firmware
    if body.get("check"):
        await asyncio.to_thread(screen_firmware.check, True)
    if "approve" in body:
        v = str(body["approve"] or "")
        if v and not screen_firmware.image_path(v):
            raise HTTPException(400, "That version hasn't been downloaded")
        store.put(screen_firmware.APPROVED, v)
        store.add_security_event(f"room screen firmware {v or 'updates'} {'approved' if v else 'paused'}", level="ok")
    if "auto" in body:
        if type(body["auto"]) is not bool:
            raise HTTPException(400, "auto must be true or false")
        store.put(screen_firmware.AUTO, body["auto"])
    return screen_firmware.overview()


@app.post("/api/v1/modes")
async def modes_set(body: dict, dev: dict = Depends(device_auth)):
    """{guard?: bool, guard_auto?: bool, guard_night?: bool, unplugged?: bool} — whole-household switches, not for restricted devices."""
    from . import guard
    if access.limited(dev["id"]):
        raise HTTPException(403, "This device can't change household modes")
    for k in ("guard", "guard_auto", "guard_night", "unplugged"):
        if k in body and type(body[k]) is not bool:
            raise HTTPException(400, f"{k} must be true or false")
    if "unplugged" in body:
        if body["unplugged"] and not str(store.get("local_llm_url") or "").strip():
            raise HTTPException(400, "Set the local model's address on the admin page first")
        if body["unplugged"] and not store.get("unplugged"):
            cloudlog.reset()
        store.put("unplugged", body["unplugged"])
        modes.broadcast()
    if "guard_auto" in body:
        guard.save_settings({"auto_away": body["guard_auto"]})
    if "guard_night" in body:
        guard.save_settings({"night": body["guard_night"]})
    if "guard" in body:
        await asyncio.to_thread(guard.start if body["guard"] else guard.stop, dev["name"])
    return await modes_get(dev)


@app.get("/admin/api/brain-status")
def admin_brain_status(_: bool = Depends(admin_auth)):
    """Proof of who's answering: local vs cloud counts, and blocked cloud attempts while unplugged."""
    return {**cloudlog.status(), "summary": cloudlog.summary()}


@app.get("/admin/api/guard")
def admin_guard_get(_: bool = Depends(admin_auth)):
    from . import guard
    return {**guard.state(), "settings": guard.settings()}


@app.post("/admin/api/guard")
def admin_guard_set(body: dict, _: bool = Depends(admin_auth)):
    """{on?: bool, settings?: {auto_away, cameras, describe, ha_notify, night, night_start, night_end,
    night_cameras, vehicles, vehicle_cameras}}"""
    from . import guard
    if isinstance(body.get("settings"), dict):
        try:
            guard.save_settings(body["settings"])
        except ValueError as e:
            raise HTTPException(400, str(e))
    if "on" in body:
        guard.start("Admin page") if body["on"] else guard.stop("Admin page")
    return {**guard.state(), "settings": guard.settings()}


@app.get("/admin/api/frigate")
def admin_frigate_get(_: bool = Depends(admin_auth)):
    from . import frigate
    return frigate.status()


@app.post("/admin/api/frigate")
def admin_frigate_set(body: dict, _: bool = Depends(admin_auth)):
    """{enabled?: bool, plates?: "Name = PLATE" lines, excluded?: "Camera, Camera", push?: true}"""
    from . import frigate
    if "plates" in body:
        try:
            frigate.save_plates(str(body["plates"])[:2000])
        except ValueError as e:
            raise HTTPException(400, str(e))
    if "enabled" in body:
        store.put(frigate.ENABLED, bool(body["enabled"]))
    if "excluded" in body:
        frigate.save_excluded(str(body["excluded"]))
    out = {}
    if body.get("push"):
        try:
            out = frigate.push()
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Couldn't reach Frigate at {frigate.base_url()}: {type(e).__name__}")
    return {**frigate.status(), **out}


# ── Announcements in Ghost's voice when no conversation is open (ghost_server/speech.py) ──
@app.get("/api/v1/speech")
async def speech_get(text: str = "", dev: dict = Depends(device_auth)):
    from . import speech
    try:
        audio = await asyncio.to_thread(speech.make, text)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001 — the device falls back to its own voice
        raise HTTPException(503, f"Ghost's voice isn't available ({type(e).__name__}).")
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "private, max-age=3600"})


# ── The house alarm on the phone (ghost_server/alarm.py) ────────────────────
@app.get("/api/v1/alarm")
async def alarm_get(dev: dict = Depends(device_auth)):
    try:
        return await asyncio.to_thread(_alarm.status)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Couldn't reach Home Assistant ({type(e).__name__}).")


@app.post("/api/v1/alarm/arm")
async def alarm_arm(body: dict, dev: dict = Depends(device_auth)):
    """{mode: away|home}: turn the alarm on. Phones can't turn it off from here."""
    try:
        return await asyncio.to_thread(_alarm.arm, str((body or {}).get("mode") or "away"), dev["name"])
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Couldn't reach Home Assistant ({type(e).__name__}).")


@app.get("/api/v1/security")
async def security_summary(dev: dict = Depends(device_auth)):
    """A tablet's Security page: the alarm, smoke/SOS/door checks and low batteries."""
    try:
        return await asyncio.to_thread(_alarm.summary)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Couldn't reach Home Assistant ({type(e).__name__}).") from e


@app.get("/api/v1/today")
async def seen_today_link(dev: dict = Depends(device_auth)):
    """A tablet's "Seen today" button: a fresh one-hour link to the timeline page, plus the spoken summary."""
    from . import today
    items = await asyncio.to_thread(today.gather)
    return {"path": "/cam/" + today.issue(), "summary": today.summary(items)}


@app.get("/admin/api/alarm")
def admin_alarm_get(_: bool = Depends(admin_auth)):
    return {"panel": store.get(_alarm.PANEL) or "", **_alarm.last()}


@app.post("/admin/api/alarm")
def admin_alarm_set(body: dict, _: bool = Depends(admin_auth)):
    try:
        _alarm.save_panel((body or {}).get("panel", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"panel": store.get(_alarm.PANEL) or ""}


@app.get("/api/v1/away")
def away_config(request: Request, dev: dict = Depends(device_auth)):
    """The away address and Cloudflare token, for a phone allowed away — handed out at home only."""
    return _away.config_for(store.device(dev["id"]), _away.via_tunnel(request.headers))


@app.get("/admin/api/away")
def admin_away_get(_: bool = Depends(admin_auth)):
    return {"url": _away.url(), "devices": store.get(_away.DEVICES) or "",
            "has_token": bool(store.get(_away.CF_ID) and store.get(_away.CF_SECRET))}


@app.post("/admin/api/away")
def admin_away_set(body: dict, _: bool = Depends(admin_auth)):
    """{url?, devices?: "Adam Mobile", client_id?, client_secret?}"""
    import re as _re
    if "url" in body:
        u = str(body["url"] or "").strip().rstrip("/")
        if u and not u.startswith("https://"):
            u = "https://" + u
        store.put(_away.URL, u)
        if u and not _away.url():
            raise HTTPException(400, "Use the plain address, e.g. https://ghostai.jp.net")
    if "devices" in body:
        store.put(_away.DEVICES, ", ".join(n.strip() for n in str(body["devices"]).split(",") if n.strip())[:300])
    for k, key in (("client_id", _away.CF_ID), ("client_secret", _away.CF_SECRET)):
        if k in body:
            v = str(body[k] or "").strip()
            if v and not _re.fullmatch(r"[A-Za-z0-9._-]{8,200}", v):
                raise HTTPException(400, "That doesn't look like a Cloudflare service token value")
            store.put(key, v)
    store.add_security_event("Away-from-home settings changed", level="warn")
    return admin_away_get(True)


@app.get("/api/v1/key")
def key_info(dev: dict = Depends(device_auth)):
    """How old this device's key is, and how often the server wants it renewed."""
    d = store.device(dev["id"])
    return {"rotate_days": int(store.get("key_rotate_days") or 30),
            "age_days": round((time.time() - float(d["key_at"] or d["created_at"] or 0)) / 86400, 1)}


@app.post("/api/v1/devices/{did}/approve")
def device_approve_from_owner(did: str, body: dict, request: Request, dev: dict = Depends(device_auth)):
    """Approve or reject a waiting device from the owner's own phone or PC (the app asks for the
    fingerprint / phone PIN first). Only for devices still waiting — never to undo a removal or
    approve something already removed."""
    if access.enabled() and access.role(dev["id"]) != "owner":
        raise HTTPException(403,"Only an owner-profile device can approve devices")
    allowed = [x.strip().lower() for x in str(store.get("approve_from") or "").split(",") if x.strip()]
    ok = (any(a == dev["name"].lower() or a in dev["name"].lower() for a in allowed) if allowed
          else quiet.is_mine(dev["kind"], dev["name"]))
    if access.enabled(): ok = access.role(dev["id"]) == "owner"
    if dev["kind"] not in ("phone", "desktop", "laptop") or not ok:
        raise HTTPException(403, "Only the owner's own phone or PC can approve devices")
    cur = store.device(did)
    if cur is None or cur["revoked"]:
        raise HTTPException(404, "That device has already been removed")
    if cur["approved"]:
        return {"ok": True, "already": True, "name": cur["name"]}
    ip = _ip(request)
    if body.get("approve"):
        store.approve_device(did)
        store.x("UPDATE devices SET key_at = ? WHERE id = ? AND key_at = 0", (time.time(), did))
        security.log(f"{cur['name']} approved from {dev['name']}", ip, "ok", did)
    else:
        store.revoke_device(did)
        security.log(f"{cur['name']} rejected from {dev['name']}", ip, "ok", did)
    return {"ok": True, "approved": bool(body.get("approve")), "name": cur["name"]}


@app.post("/api/v1/key/rotate")
def key_rotate(request: Request, dev: dict = Depends(device_auth)):
    """The device swaps its key for a fresh one (apps do this every key_rotate_days). The old
    key keeps working for a day in case this reply is lost."""
    key = store.rotate_key(dev["id"])
    security.log(f"{dev['name']} renewed its key", _ip(request), "ok", dev["id"])
    return {"device_key": key, "rotate_days": int(store.get("key_rotate_days") or 30)}


@app.get("/api/v1/session")
async def session(dev: dict = Depends(device_auth)):
    d = dict(store.device(dev["id"]))
    creds = await asyncio.to_thread(live.credentials)
    out = {
        "device": {"id": d["id"], "name": d["name"], "kind": d["kind"]},
        "assistant_name": store.get("assistant_name"),
        "owner_name": store.get("owner_name"),
        "system_instruction": prompt.build(d),
        "server_tools": [t for t in tools.declarations("live") if access.tool_allowed(d["id"],t["name"])],
        "access": {"enabled":access.enabled(),"role":access.role(d["id"])},
        "gemini": creds,
        "server_time": time.time(),
        "key": {"rotate_days": int(store.get("key_rotate_days") or 30),
                "age_days": round((time.time() - float(d.get("key_at") or d.get("created_at") or 0)) / 86400, 1)},
    }
    if access.limited(d["id"]) and "api_key" in creds:
        creds.pop("api_key",None)
        creds["error"] = "A short-lived voice token is required for this restricted device."
    if access.limited(d["id"]):
        out["owner_name"] = ""
        if not creds.get("token"):
            out["gemini"] = {"model":creds.get("model"),"voice":creds.get("voice"),
                             "api_version":creds.get("api_version"),"error":"Restricted devices require a short-lived voice token."}
    # Away mode: phones and tablets keep a copy of the Gemini key so they can still
    # talk (with their own tools + web search) when they can't reach the server.
    key = str(store.get("gemini_api_key") or "").strip()
    out["unplugged"] = bool(store.get("unplugged"))
    if not out["unplugged"] and not access.limited(d["id"]) and store.get("away_mode") and key \
            and d.get("kind") in ("phone", "tablet"):
        out["offline"] = {"api_key": key, "model": store.get("gemini_live_model"),
                          "voice": store.get("gemini_voice")}
    return out


@app.post("/api/v1/tools/call")
async def tool_call(body: dict, dev: dict = Depends(device_auth)):
    name = str(body.get("name", ""))
    ctx = tools.Ctx(dev["id"], dev["name"], "live", extra={"request_id": body.get("request_id", "")})
    result = await asyncio.to_thread(tools.run, name, body.get("args") or {}, ctx)
    from . import action_feedback
    return {"name": name, "result": result, "feedback": action_feedback.public(ctx)}


@app.post("/api/v1/chat")
async def chat_ep(body: dict, dev: dict = Depends(device_auth)):
    text = str(body.get("text", "")).strip()
    if not text:
        raise HTTPException(400, "text is empty")
    try:
        return await asyncio.to_thread(chat.reply, dev, text)
    except RuntimeError as e:
        return {"text": str(e), "tools": []}


@app.post("/api/v1/assist")
async def assist_ep(body: dict, dev: dict = Depends(device_auth)):
    """A spoken request from a room speaker behind a hub (the Home Assistant
    integration): answered for speech, aware of the room, with its own history."""
    text = str(body.get("text", "")).strip()
    if not text:
        raise HTTPException(400, "text is empty")
    room_dev = chat.room_device(dev, str(body.get("room") or ""), str(body.get("satellite") or ""))
    try:
        out = await asyncio.to_thread(chat.reply, room_dev, text, True)
    except RuntimeError as e:
        out = {"text": str(e), "tools": []}
    out["conversation_id"] = body.get("conversation_id") or room_dev["id"]
    return out


# ── household: timers, lists, notes ──────────────────────────────────────────
@app.get("/api/v1/timers")
async def timers_get(dev: dict = Depends(device_auth)):
    return await asyncio.to_thread(household.timers_snapshot)


@app.post("/api/v1/timers")
async def timers_set(body: dict, dev: dict = Depends(device_auth)):
    """From a screen: {seconds, label} for a timer, or {alarm: '6:30am', days, label}."""
    if body.get("alarm"):
        r = await asyncio.to_thread(household.set_alarm, str(body["alarm"]), str(body.get("label") or ""),
                                    str(body.get("days") or ""), dev["id"], "")
        if not r:
            raise HTTPException(400, "I couldn't read that alarm time")
        return r
    secs = float(body.get("seconds") or 0)
    if secs <= 0:
        raise HTTPException(400, "seconds must be more than 0")
    return await asyncio.to_thread(household.set_timer, secs, str(body.get("label") or ""), dev["id"], "")


@app.post("/api/v1/timers/{tid}")
async def timers_edit(tid: str, body: dict, dev: dict = Depends(device_auth)):
    """{action: stop | cancel | add, seconds}"""
    a = str(body.get("action") or "stop")
    if a == "add":
        ok = await asyncio.to_thread(household.add_time, tid, float(body.get("seconds") or 60))
    elif a == "cancel":
        await asyncio.to_thread(household.cancel_alarm_forever, tid)
        ok = True
    else:
        ok = await asyncio.to_thread(household.stop, tid)
    return {"ok": ok}


@app.get("/api/v1/lists")
async def lists_get(dev: dict = Depends(device_auth)):
    return await asyncio.to_thread(household.lists_snapshot)


@app.post("/api/v1/lists")
async def lists_add(body: dict, dev: dict = Depends(device_auth)):
    added = await asyncio.to_thread(household.add_items, str(body.get("list") or "shopping"),
                                    str(body.get("text") or ""), str(body.get("by") or dev["name"]))
    return {"added": added}


@app.post("/api/v1/lists/item/{iid}")
async def lists_item(iid: int, body: dict, dev: dict = Depends(device_auth)):
    ok = await asyncio.to_thread(household.set_item, iid, bool(body.get("done")), bool(body.get("delete")))
    return {"ok": ok}


@app.get("/api/v1/notes")
async def notes_get(dev: dict = Depends(device_auth), who: str = ""):
    return {"type": "notes", "items": await asyncio.to_thread(household.notes, who)}


@app.post("/api/v1/notes")
async def notes_add(body: dict, dev: dict = Depends(device_auth)):
    """A note: typed or dictated text, and/or a handwritten drawing (base64 PNG in "ink")."""
    from . import ink
    text = str(body.get("text") or "").strip()
    ink_name = ""
    if body.get("ink"):
        try:
            png = ink.decode_png(str(body["ink"]))
        except ValueError as e:
            raise HTTPException(400, str(e))
        ink_name = await asyncio.to_thread(ink.save_ink, png)
        if not text:          # Ghost reads the handwriting once so it can say what the note says
            text = await asyncio.to_thread(ink.read_handwriting, png, "note") or "Handwritten note"
    if not text:
        raise HTTPException(400, "the note is empty")
    return await asyncio.to_thread(household.leave_note, text, str(body.get("to") or ""),
                                   str(body.get("from") or ""), ink_name, str(body.get("color") or ""))


@app.get("/api/v1/notes/ink/{name}")
async def notes_ink(name: str, dev: dict = Depends(device_auth)):
    from . import ink
    p = ink.ink_path(name)
    if not p:
        raise HTTPException(404, "no such drawing")
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/v1/handwriting")
async def handwriting(body: dict, dev: dict = Depends(device_auth)):
    """Read handwriting from the tablet: {"png": base64, "mode": "list"|"note"} → text (+ items for a list)."""
    from . import ink
    try:
        png = ink.decode_png(str(body.get("png") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    mode = "list" if body.get("mode") == "list" else "note"
    text = await asyncio.to_thread(ink.read_handwriting, png, mode)
    if not text:
        raise HTTPException(503, "Couldn't read the handwriting just now — try again, or type it")
    return {"text": text, "items": ink.list_items(text) if mode == "list" else []}


@app.get("/api/v1/calendar")
async def calendar_range(start: str = "", days: int = 7, dev: dict = Depends(device_auth)):
    """The family calendar for the tablet: each day's events with who they belong to and their colour."""
    import datetime as dt
    from . import family_calendar
    from .tools.web import today
    try:
        first = dt.date.fromisoformat(start) if start else today()
    except ValueError:
        raise HTTPException(400, "start must be YYYY-MM-DD")
    return await asyncio.to_thread(family_calendar.days, first, days)


@app.get("/api/v1/pantry")
async def pantry_get(dev: dict = Depends(device_auth)):
    from . import ink
    return await asyncio.to_thread(ink.pantry)


@app.post("/api/v1/pantry")
async def pantry_add(body: dict, dev: dict = Depends(device_auth)):
    """Add your own item to the pantry picker: {name, category, emoji}."""
    from . import ink
    try:
        return await asyncio.to_thread(ink.add_custom, str(body.get("name") or ""), str(body.get("category") or ""),
                                       str(body.get("emoji") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/v1/notes/{nid}")
async def notes_done(nid: int, dev: dict = Depends(device_auth)):
    return {"ok": await asyncio.to_thread(household.done_note, nid)}


# ── Visual ID ────────────────────────────────────────────────────────────────
def _personal(name: str) -> dict:
    """What the tablet shows when it recognises someone: their notes and their own calendar."""
    out = {"notes": household.notes(name)}
    p = faces.person(name)
    if p and p.get("calendar"):
        import httpx
        from .tools.web import events_on, today
        try:
            ics = httpx.get(p["calendar"].replace("webcal://", "https://"), timeout=8, follow_redirects=True).text
            out["agenda"] = [{"time": t, "title": s} for t, s in events_on(ics, today())[:8]]
        except Exception:  # noqa: BLE001
            out["agenda"] = []
    return out


@app.post("/api/v1/faces/identify")
async def faces_identify(body: dict, dev: dict = Depends(device_auth)):
    if not store.get("faces_enabled"):
        return {"people": [], "guests": 0, "faces": 0, "disabled": True}
    try:
        r = await asyncio.to_thread(faces.identify, body.get("image") or "", dev)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001 — models missing or broken
        raise HTTPException(503, f"Visual ID isn't working on the server: {e}")
    if r.get("for"):
        r.update(await asyncio.to_thread(_personal, r["for"]))
    return r


# ── front door ───────────────────────────────────────────────────────────────
@app.get("/api/v1/door")
def door_history(limit: int = 20, dev: dict = Depends(device_auth)):
    """Who came to the door lately: [{at, camera, summary, picture, kind}] newest first."""
    st = door.status()
    return {"items": door.history(max(1, min(int(limit), 60))), "cameras": st["cameras"], "bells": st["bells"]}


# ── meal planner ─────────────────────────────────────────────────────────────
@app.get("/api/v1/meals")
def meals_week(days: int = 7, dev: dict = Depends(device_auth)):
    return {"days": meals.week(days=max(1, min(int(days), 14)))}


@app.post("/api/v1/meals")
async def meals_set(body: dict, dev: dict = Depends(device_auth)):
    """{"day": "thursday", "title": "Tacos"} (ingredients looked up), or {"day": …, "clear": true}."""
    d = meals.parse_day(str(body.get("day") or "today"))
    if d is None:
        raise HTTPException(400, "Which day?")
    if body.get("clear") or not str(body.get("title") or "").strip():
        await asyncio.to_thread(meals.clear, d)
    else:
        ing = body.get("ingredients")
        await asyncio.to_thread(meals.set_meal, d, str(body["title"]),
                                [str(x) for x in ing] if isinstance(ing, list) else None, dev["name"])
    return {"days": meals.week()}


@app.post("/api/v1/meals/shop")
async def meals_shop(body: dict, dev: dict = Depends(device_auth)):
    """Put the coming week's (or the given days') ingredients on the shopping list."""
    days = [meals.parse_day(x) for x in (body.get("days") or [])] or \
        [meals.today() + __import__("datetime").timedelta(days=i) for i in range(7)]
    r = await asyncio.to_thread(meals.shop, [d for d in days if d], dev["name"])
    return {**r, "days": meals.week()}


_enrol_tickets: dict[str, tuple[str, float]] = {}


@app.post("/api/v1/faces/enroll")
async def faces_enroll(body: dict, request: Request, dev: dict = Depends(device_auth)):
    """Adding a person needs the admin password, so a visitor can't teach Ghost to call them you."""
    # the first photo needs the password (+ code); the rest of that session uses the ticket it gets back,
    # because a two-step code can only be used once
    tk = str(body.get("ticket") or "")
    held = _enrol_tickets.get(tk)
    if not (held and held[0] == dev["id"] and held[1] > time.time()):
        await asyncio.to_thread(_admin_password_check, str(body.get("admin_password") or ""),
                                str(body.get("admin_code") or ""), _ip(request), "adding a person")
        tk = secrets.token_urlsafe(16)
        for k in [k for k, v in _enrol_tickets.items() if v[1] < time.time()]:
            _enrol_tickets.pop(k, None)
        _enrol_tickets[tk] = (dev["id"], time.time() + 600)
    try:
        r = await asyncio.to_thread(faces.enroll, str(body.get("name") or ""), body.get("image") or "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"Visual ID isn't working on the server: {e}")
    if r.get("ok"):
        security.log(f"Visual ID: {str(body.get('name') or 'someone')[:40]} added on {dev['name']}", _ip(request), "ok",
                     dev["id"])
    if r.get("ok") and not store.get("faces_enabled"):
        store.put("faces_enabled", True)
    if r.get("ok"):
        person = faces.person(str(body.get("name") or ""))
        if person:
            r["voice_ticket"] = voices.ticket(dev["id"], person["id"])
            r["voice_enrolled"] = any(p["person_id"] == person["id"] and p["device_id"] == dev["id"] for p in voices.profiles())
    return {**r, "ticket": tk}


# Voice ID is household personalisation, not proof of identity for permissions.
@app.post("/api/v1/voices/enroll/start")
async def voice_enroll_start(body: dict, request: Request, dev: dict = Depends(device_auth)):
    name = str(body.get("name") or "").strip()
    person = await asyncio.to_thread(faces.person, name)
    if not person:
        raise HTTPException(400, "Add this person with Visual ID first")
    token = str(body.get("ticket") or "")
    try:
        if not token:
            await asyncio.to_thread(_admin_password_check, str(body.get("admin_password") or ""),
                                    str(body.get("admin_code") or ""), _ip(request), "voice enrolment")
            token = voices.ticket(dev["id"], person["id"])
        return await asyncio.to_thread(voices.begin, token, dev["id"], name)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Voice ID is unavailable: {exc}")


@app.post("/api/v1/voices/enroll/sample")
async def voice_enroll_sample(body: dict, dev: dict = Depends(device_auth)):
    try:
        if body.get("sample_rate", 16000) != 16000:
            raise ValueError("Use 16 kHz mono PCM")
        return await asyncio.to_thread(voices.enroll, str(body.get("ticket") or ""), dev["id"],
                                       int(body.get("index", -1)), body.get("pcm") or "")
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(503, f"Voice ID is unavailable: {exc}")


@app.post("/api/v1/voices/identify")
async def voice_identify(body: dict, dev: dict = Depends(device_auth)):
    try:
        if body.get("sample_rate", 16000) != 16000:
            raise ValueError("Use 16 kHz mono PCM")
        return await asyncio.to_thread(voices.identify, body.get("pcm") or "", dev["id"])
    except ValueError:
        return {"person": None, "reason": "unclear_audio"}
    except Exception:
        # A missing model never turns an unrecognised voice into a known person.
        return {"person": None, "reason": "unavailable"}


@app.post("/admin/api/people/{pid}/voice/delete")
def voice_delete(pid: int, _: bool = Depends(admin_auth)):
    voices.delete(pid)
    return {"ok": True}


# ── photo frame ──────────────────────────────────────────────────────────────
@app.get("/api/v1/photos")
async def photos_list(dev: dict = Depends(device_auth)):
    return await asyncio.to_thread(photos.listing)


@app.get("/photos/{n}")
async def photo(n: int, request: Request, k: str = "", w: int = 1600, authorization: str | None = Header(None)):
    row = store.device_by_key(_key_from(authorization, k))
    if row is None:
        raise HTTPException(401, "Unknown device key")
    _check_device(row, _ip(request))          # a device still waiting for approval gets nothing
    try: access.check_route(row["id"],"GET","/photos/")
    except PermissionError as exc: raise HTTPException(403,str(exc))
    data = await asyncio.to_thread(photos.image, n, w)
    if data is None:
        raise HTTPException(404, "No such photo")
    from fastapi.responses import Response
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.post("/api/v1/llm")
async def llm(body: dict, dev: dict = Depends(device_auth)):
    """One-shot generation on the server's Claude, for an agent's background
    work (reading a screenshot, writing code, summarising a file). Messages use
    the OpenAI shape; images as data-URI image_url parts are accepted."""
    from .tools.brain import claude
    messages = body.get("messages") or []
    if not isinstance(messages, list) or not messages:
        raise HTTPException(400, "messages is empty")
    fast = str(body.get("tier", "")).lower() == "fast"
    max_tokens = max(16, min(int(body.get("max_tokens") or 4096), 16000))

    def run():
        text, _ = claude(fast=fast).complete(messages, timeout=float(body.get("timeout") or 180),
                                             temperature=body.get("temperature"), max_tokens=max_tokens)
        return text
    try:
        return {"text": await asyncio.to_thread(run)}
    except RuntimeError as e:
        raise HTTPException(503, str(e))


@app.post("/api/v1/turns")
async def turns(body: dict, dev: dict = Depends(device_auth)):
    n = 0
    for t in (body.get("turns") or [])[:50]:
        role = "assistant" if str(t.get("role")) in ("assistant", "model", "ghost") else "user"
        store.add_turn(dev["id"], role, str(t.get("text", "")))
        n += 1
    return {"ok": True, "saved": n}


@app.post("/api/v1/events")
async def events(body: dict, dev: dict = Depends(device_auth)):
    store.add_event(dev["id"], str(body.get("type", "event")), body.get("data") or {})
    if body.get("type") == "status":
        store.touch_device(dev["id"], info=body.get("data") or {})
    if body.get("type") == "presence" and not access.limited(dev["id"]):
        state = str((body.get("data") or {}).get("state", ""))
        if state in PRESENCE and str(store.get(f"on_{state}") or "").strip():
            asyncio.get_running_loop().run_in_executor(None, run_presence, dict(store.device(dev["id"])), state)
            return {"ok": True, "automation": True}
    return {"ok": True}


PRESENCE = {"left_home": "just left home", "approaching_home": "is a couple of km from home",
            "arrived_home": "just got home"}


def run_presence(dev: dict, state: str) -> str:
    """A phone said it left / is nearly / got home: carry out the household's instruction for that."""
    instruction = str(store.get(f"on_{state}") or "").strip()
    if not instruction:
        return ""
    who = store.get("owner_name") or "The owner"
    prompt = (f"[AUTOMATION — not a person talking] {who} ({dev['name']}) {PRESENCE[state]}. "
              f"Carry out this standing instruction now, without asking questions: {instruction}\n"
              "Never unlock doors, open garage doors or disarm alarms from an automation; if the instruction asks "
              "for that, skip it and say so. Then reply with one short sentence saying what you did.")
    try:
        text = chat.reply(dev, prompt).get("text", "")
    except Exception as e:  # noqa: BLE001 — automations must never break the events endpoint
        text = f"Couldn't run the '{state.replace('_', ' ')}' automation: {e}"
    if text:
        hub.send_sync(dev["id"], {"type": "task_done", "status": "done", "text": text})
    return text


@app.get("/api/v1/dashboard")
async def dashboard_ep(partial: bool = False, dev: dict = Depends(device_auth)):
    """The Ghost Hub tablet's always-on screen: weather, calendar, home tiles, headlines."""
    return await asyncio.to_thread(dashboard.build, partial)


@app.get("/api/v1/marquee/launch")
async def marquee_launch_ep(dev: dict = Depends(device_auth)):
    """Marquee signs the user in itself; Ghost's assistant key is never shared."""
    from . import access, marquee_launch
    if not access.tool_allowed(dev['id'],'marquee'):
        raise HTTPException(403,'Marquee is not allowed for this device')
    return marquee_launch.public_launch()


@app.get("/api/v1/home/entities")
async def home_entities(dev: dict = Depends(device_auth)):
    """What can be pinned as a favourite on a phone."""
    try:
        return await asyncio.to_thread(dashboard.entities)
    except Exception as e:  # noqa: BLE001
        return {"connected": False, "entities": [], "error": str(e)}


@app.get("/api/v1/home/tiles")
async def home_tiles_for(ids: str = "", dev: dict = Depends(device_auth)):
    """Tiles for a phone's favourites (?ids=light.kitchen,scene.movie)."""
    want = [i for i in re.split(r"[,\s]+", ids) if re.fullmatch(r"[a-z_]+\.[A-Za-z0-9_]+", i)]
    try:
        return await asyncio.to_thread(dashboard.tiles_for, want) if want else \
            await asyncio.to_thread(dashboard.home_tiles)
    except Exception as e:  # noqa: BLE001
        return {"connected": False, "tiles": [], "error": str(e)}


@app.post("/api/v1/home/lights-off")
async def home_lights_off(dev: dict = Depends(device_auth)):
    denial = access.authorize_action(dev["id"],"home_lights_off",{})
    if denial: return {"ok":False,"error":denial}
    try:
        return await asyncio.to_thread(dashboard.all_lights_off)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


@app.post("/api/v1/home/switch")
async def home_switch(body: dict, dev: dict = Depends(device_auth)):
    """A tap on a home tile. Lights, switches, fans, scenes only — never locks, alarms or doors."""
    eid = str(body.get("entity_id", ""))
    if not re.fullmatch(r"[a-z_]+\.[A-Za-z0-9_]+", eid):
        raise HTTPException(400, "bad entity_id")
    denial = access.authorize_action(dev["id"],"home_tile",{"entity_id":eid,"action":str(body.get("action","toggle"))})
    if denial: return {"ok":False,"error":denial}
    try:
        return await asyncio.to_thread(dashboard.switch, eid, str(body.get("action", "toggle")))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


# ── security cameras ─────────────────────────────────────────────────────────
@app.get("/api/v1/cameras")
async def cameras_list(dev: dict = Depends(device_auth)):
    cams = await asyncio.to_thread(cameras.all_cameras)
    return {"cameras": [{"id": c.id, "name": c.name, "source": c.source} for c in cams]}


@app.get("/api/v1/cameras/status")
async def cameras_status(dev: dict = Depends(device_auth)):
    """For the Cameras screen: the cameras, what Ghost is watching, and the latest alerts (with pictures)."""
    from . import watcher
    cams = await asyncio.to_thread(cameras.all_cameras)
    watches = [{"camera": w.cam.name, "until": w.until, "look_for": w.look_for, "alerts": w.alerts,
                "seen": [s for _, s in w.recent[-3:]], "problem": w.error} for w in list(watcher.WATCHES.values())]
    alerts = [{"camera": e["data"].get("camera", ""), "summary": e["data"].get("summary", ""),
               "picture": e["data"].get("picture", ""), "at": e["at"]}
              for e in store.recent_events(10, "camera_alert")]
    return {"cameras": [{"id": c.id, "name": c.name, "source": c.source} for c in cams],
            "watching": watches, "alerts": alerts, "door": cameras.front_door(cams)}


# ── Do Not Disturb ───────────────────────────────────────────────────────────
@app.get("/api/v1/quiet")
async def quiet_get(dev: dict = Depends(device_auth)):
    return quiet.snapshot(dev["kind"], dev["name"])


@app.post("/api/v1/quiet")
async def quiet_set(body: dict, dev: dict = Depends(device_auth)):
    """{"scope": "me"|"house", "on": bool, "minutes"?: n, "until"?: "7am"} and/or settings:
    {"me_schedule": "22:00-06:30", "house_schedule": "", "favourites_phone": [...], "android_sync": bool,
     "safety": bool}"""
    try:
        if "on" in body:
            quiet.set_quiet(str(body.get("scope") or "me"), bool(body["on"]),
                            minutes=body.get("minutes"), until=body.get("until"))
        for scope in quiet.SCOPES:
            if f"{scope}_schedule" in body:
                quiet.set_schedule(scope, str(body[f"{scope}_schedule"] or ""))
        if "favourites_phone" in body:
            names = [str(n).strip() for n in (body.get("favourites_phone") or []) if str(n).strip()][:100]
            store.put("quiet_favourites_phone", names)
        if "android_sync" in body:
            store.put("quiet_android_sync", bool(body["android_sync"]))
        if "safety" in body:
            store.put("safety_alerts", bool(body["safety"]))
    except ValueError as e:
        raise HTTPException(400, str(e))
    await quiet.tick(force=True)
    return quiet.snapshot(dev["kind"], dev["name"])


from .camera_media import router as camera_media_router
app.include_router(camera_media_router)


# ── family locations & fire warnings for the phone app's Tools screen ───────
def _may_track(dev: dict) -> None:
    if not access.tool_allowed(dev["id"], "where_is"):
        raise HTTPException(403, "This device's household access profile does not allow family locations")
    if not store.get("tracking_enabled"):
        raise HTTPException(403, "Family locations are turned off in Ghost's settings")


@app.get("/api/v1/people")
async def people_list(dev: dict = Depends(device_auth)):
    """Everyone with a Home Assistant person entity: where they are, moving, distance and drive time home."""
    _may_track(dev)
    from . import tracking

    def load():
        states = tracking._ha("GET", "/api/states").json()
        return [tracking.snapshot(p, states) | {"text": None} for p in tracking.people(states)]
    try:
        people = await asyncio.to_thread(load)
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Home Assistant didn't answer")
    for p in people:
        p["text"] = tracking.describe(p)
    return {"people": people}


@app.post("/api/v1/people/track")
async def people_track(body: dict, dev: dict = Depends(device_auth)):
    """A live map link (/track/<token>) for one person; the phone opens it like a camera view."""
    _may_track(dev)
    from . import tracking

    def make():
        states = tracking._ha("GET", "/api/states").json()
        p = tracking.find_person(str(body.get("person") or ""), states) or next(
            (s for s in states if s.get("entity_id") == body.get("person")), None)
        if not p:
            return None
        tracking.ping(p, every=0)
        name = str(p["attributes"].get("friendly_name") or p["entity_id"])
        store.add_event(dev["id"], "location_viewed", {"person": name, "by": dev["name"]})
        return {"path": "/track/" + tracking.issue(p["entity_id"], dev["name"]), "title": f"{name} · live"}
    try:
        out = await asyncio.to_thread(make)
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Home Assistant didn't answer")
    if out is None:
        raise HTTPException(404, "No one by that name in Home Assistant")
    return out


@app.get("/api/v1/fires")
async def fires_list(radius_km: float | None = None, dev: dict = Depends(device_auth)):
    """VicEmergency warnings and fires near home, most serious first."""
    from . import firewatch
    km = max(1.0, min(200.0, float(radius_km or firewatch.radius())))
    try:
        home = await asyncio.to_thread(firewatch.home)
        items = await asyncio.to_thread(firewatch.items_near, km) if home else []
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "VicEmergency didn't answer")
    for i in items:
        i["text"] = firewatch.describe(i)
    return {"radius_km": km, "alerts_on": bool(store.get("fire_alerts")), "home_known": bool(home), "items": items,
            "alert_km": firewatch.FIRE_ALERT_KM}


@app.post("/api/v1/cameras/view")
async def cameras_view(body: dict, dev: dict = Depends(device_auth)):
    """A short-lived link (/cam/<token>) that shows one camera, or 'all' as a grid."""
    cams = await asyncio.to_thread(cameras.find, str(body.get("camera") or "all"))
    if not cams:
        raise HTTPException(404, "no camera matches that — or none are set up yet")
    return {"path": "/cam/" + cameras.issue(cams), "title": cams[0].name if len(cams) == 1 else "Cameras",
            "count": len(cams)}


@app.get("/track/{tok}", response_class=HTMLResponse)
async def track_page(tok: str):
    from . import tracking
    if tracking.link(tok) is None:
        return HTMLResponse("<body style='background:#0f1216;color:#9aa4b2;font-family:sans-serif;padding:40px'>"
                            "This live location link has ended. Ask Ghost again to see where they are.</body>", 410)
    return HTMLResponse(tracking.page(tok), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.get("/track/{tok}/live")
async def track_live(tok: str):
    from . import tracking
    if tracking.link(tok) is None:
        raise HTTPException(410, "expired")
    try:
        data = await asyncio.to_thread(tracking.live, tok)
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Home Assistant didn't answer")
    if data is None:
        raise HTTPException(410, "expired")
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.get("/cam/{tok}", response_class=HTMLResponse)
async def cam_page(tok: str, request: Request):
    if tok.startswith("today-"):                       # "Seen today" (ghost_server/today.py)
        import asyncio
        from . import today
        if not today.valid(tok):
            return HTMLResponse("<body style='background:#0f1216;color:#9aa4b2;font-family:sans-serif;padding:40px'>"
                                "This link has ended. Ask Ghost what happened today again.</body>", 410)
        items = await asyncio.to_thread(today.gather)
        return HTMLResponse(today.page(tok, items), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    cams = cameras.view(tok)
    if cams is None:
        return HTMLResponse("<body style='background:#000;color:#aaa;font-family:sans-serif;padding:40px'>"
                            "This camera link has expired — ask Ghost to show the cameras again.</body>", 410)
    # Away from home (through Cloudflare) the direct WebRTC video can't connect: go straight to the
    # picture stream that works through the tunnel, instead of trying WebRTC for 12 s first.
    from .away import via_tunnel                       # (imported here: tests/rtc_smoke.py runs this route alone)
    away_view = via_tunnel({k.lower(): v for k, v in request.headers.items()})
    return HTMLResponse(cameras.page(tok, cams, direct=not away_view), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.get("/cam/{tok}/pic/{pic}")
async def today_picture(tok: str, pic: str):
    from . import today
    if not tok.startswith("today-") or not today.valid(tok) or not re.fullmatch(r"(fr-[0-9.]+-[a-z0-9]+|f-[A-Za-z0-9_-]+)", pic):
        raise HTTPException(404, "expired")
    jpg = await asyncio.to_thread(today.picture, pic)
    if not jpg:
        raise HTTPException(404, "no picture")
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})


@app.post("/cam/{tok}/webrtc/{i}")
async def cam_webrtc(tok: str, i: int, request: Request, quality: str = "preview"):
    from . import camera_rtc
    from urllib.parse import urlsplit
    cams = cameras.view(tok)
    if cams is None or not 0 <= i < len(cams):
        raise HTTPException(410, "Camera link expired. Open Cameras again.")
    origin = request.headers.get("origin")
    if request.headers.get("x-ghost-camera") != "1" or (origin and urlsplit(origin).netloc != request.headers.get("host")):
        raise HTTPException(403, "Open this camera inside Ghost.")
    try:
        offer = await camera_rtc.read_offer(request)
        answer = await camera_rtc.answer(cams[i], offer, quality)
    except camera_rtc.CameraRTCError as exc:
        raise HTTPException(502, str(exc)) from None
    return Response(answer, media_type="application/sdp", headers={"Cache-Control": "no-store"})


@app.get("/cam/{tok}/live")
async def cam_live(tok: str, only: str | None = None):
    from fastapi.responses import StreamingResponse
    from .camera_live import wall
    cams = cameras.view(tok)
    if cams is None:
        raise HTTPException(410, "expired")
    indices = None
    if only is not None:
        try:
            indices = sorted(set(int(n) for n in only.split(",") if n != ""))
        except ValueError:
            raise HTTPException(400, "Invalid camera selection")
        if len(indices) > len(cams) or any(i < 0 or i >= len(cams) for i in indices):
            raise HTTPException(400, "Invalid camera selection")
    return StreamingResponse(wall(cams, cameras.remaining(tok), indices=indices), media_type="application/octet-stream",
                             headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})


@app.get("/cam/{tok}/stream/{i}")
async def cam_stream(tok: str, i: int):
    from fastapi.responses import StreamingResponse
    cams = cameras.view(tok)
    if cams is None or not 0 <= i < len(cams):
        raise HTTPException(404, "expired")
    try:
        ctype, body = await cameras.mjpeg(cams[i])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"camera unavailable: {e}")
    return StreamingResponse(body, media_type=ctype, headers={"Cache-Control": "no-store"})


@app.get("/cam/{tok}/snap/{i}")
async def cam_snap(tok: str, i: int):
    from fastapi.responses import Response
    cams = cameras.view(tok)
    if cams is None or not 0 <= i < len(cams):
        raise HTTPException(404, "expired")
    try:
        jpg = await asyncio.to_thread(cameras.snapshot, cams[i])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"camera unavailable: {cameras.redact(str(e))}")
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


MAX_UPLOAD = 40 * 1024 * 1024


@app.post("/api/v1/files")
async def upload_file(request: Request, name: str = "file", dev: dict = Depends(device_auth)):
    """A device shares a file (a photo from the phone…). Raw body. Returns its /files/<id> path, which any
    paired device can download with its own key — e.g. send it to the PC with device_action receive_file."""
    import re
    try:
        if int(request.headers.get("content-length") or 0) > MAX_UPLOAD:
            raise HTTPException(413, "file too big (40 MB max)")
    except ValueError:
        raise HTTPException(400, "bad Content-Length")
    # Read it in pieces and stop as soon as it's too big, so a huge upload can't fill the memory.
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_UPLOAD:
            raise HTTPException(413, "file too big (40 MB max)")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(400, "empty file")
    safe = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(name).name)[:120] or "file"
    folder = config.FILES_DIR / time.strftime("%Y-%m")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{secrets.token_hex(4)}-{safe}"
    path.write_bytes(data)
    fid = store.add_file(safe, path, dev["id"])
    return {"id": fid, "name": safe, "path": f"/files/{fid}", "bytes": len(data)}


@app.get("/api/v1/devices")
async def devices_ep(dev: dict = Depends(device_auth)):
    return {"devices": [{"id": d["id"], "name": d["name"], "kind": d["kind"], "online": hub.is_online(d["id"]),
                         "capabilities": [c.get("name") for c in (hub.conns[d["id"]].capabilities
                                                                    if hub.is_online(d["id"]) else d["capabilities"])]}
                        for d in store.devices()]}


def _signed_file_device(fid: str, d: str, e: str, s: str):
    """A /files link a device made for another app (?d=&e=&s=): signed with the device's key for this
    one file, for at most an hour, so the key itself never sits in a browser's history."""
    try:
        exp = int(e)
    except (TypeError, ValueError):
        return None
    now = time.time()
    if not (d and s) or exp < now or exp > now + 3600:
        return None
    row = store.device(d)
    if row is None or row["revoked"] or not row["key_hash"]:
        return None
    want = hmac.new(str(row["key_hash"]).encode(), f"{fid}|{exp}".encode(), hashlib.sha256).hexdigest()
    return row if hmac.compare_digest(want, str(s).lower()) else None


@app.get("/files/{fid}")
async def get_file(fid: str, request: Request, d: str = "", e: str = "", s: str = "",
                   authorization: str | None = Header(None)):
    # The key itself only in the Authorization header: a link (?d=&e=&s=) is signed for one file and
    # expires, so one left in a browser's history or synced to the cloud is no use later.
    device = store.device_by_key(_key_from(authorization)) or _signed_file_device(fid, d, e, s)
    if device is not None:
        _check_device(device, _ip(request))   # a device still waiting for approval gets nothing
        try: access.check_route(device["id"],"GET","/files/")
        except PermissionError as exc: raise HTTPException(403,str(exc))
    ok = device is not None
    if not ok:
        ok = security.session_ok(request.cookies.get("ghost_admin", ""))
    if not ok:
        raise HTTPException(401, "Not allowed")
    f = store.file(fid)
    if not f or not Path(f["path"]).exists():
        raise HTTPException(404, "No such file")
    # downloaded, never shown as a page on Ghost's own address (an uploaded .html can't run here)
    return FileResponse(f["path"], filename=f["name"], headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox", "Cache-Control": "private, no-store"})


@app.websocket("/api/v1/room-voice")
async def room_voice_ws(ws: WebSocket, continuous: bool = False, wake: float | None = None):
    from . import room_voice
    await ws.accept()
    if store.get("https_only") and ws.url.scheme != "wss":
        await ws.close(code=4426, reason="use HTTPS")
        return
    row = store.device_by_key(_key_from(ws.headers.get("authorization")))
    try:
        room_voice.policy(row)
        _check_device(row, _ip(ws), ws.url.scheme == "wss")
    except (PermissionError, HTTPException):
        await ws.close(code=4403 if row else 4401, reason="pair and approve this device")
        return
    await room_voice.serve(ws, row, lambda fresh: _check_device(fresh, "", None), continuous=continuous, wake=wake)


@app.websocket("/api/v1/agent")
async def agent_ws(ws: WebSocket, key: str = ""):
    row = store.device_by_key(key or _key_from(ws.headers.get("authorization")))
    # accept first so the app sees a close code it understands (a refused handshake is just "HTTP 403")
    if store.get("https_only") and ws.url.scheme == "ws":
        await ws.accept()
        await ws.close(code=4426, reason="use HTTPS (wss) — GET /api/v1/tls")
        return
    if row is None:
        await ws.accept()
        await ws.close(code=4401, reason="bad device key")
        return
    try:
        _check_device(row, _ip(ws), ws.url.scheme == "wss")
    except HTTPException:
        await ws.accept()
        await ws.close(code=4403, reason="waiting for approval")
        return
    await ws.accept()
    conn = AgentConn(device_id=row["id"], name=row["name"], kind=row["kind"], ws=ws,
                     capabilities=json.loads(row["capabilities"] or "[]"))
    hub.attach(conn)
    store.touch_device(row["id"])
    await ws.send_json({"type": "welcome", "device_id": row["id"], "name": row["name"],
                        "assistant_name": store.get("assistant_name")})
    if not access.limited(row["id"]):
        await ws.send_json(quiet.snapshot(row["kind"], row["name"]))
    for snap in (household.timers_snapshot, household.lists_snapshot, household.notes_snapshot, meals.snapshot,
                 theme.current, modes.snapshot):
        try:
            if access.limited(row["id"]): continue
            await ws.send_json(await asyncio.to_thread(snap))
        except Exception:  # noqa: BLE001
            pass
    try:
        while True:
            msg = await ws.receive_json()
            current_device = store.device(row["id"])
            if current_device is None or current_device["revoked"] or not current_device["approved"]:
                await ws.close(code=4401,reason="device no longer approved")
                break
            kind = msg.get("type")
            if kind == "hello":
                caps = [c for c in (msg.get("capabilities") or []) if isinstance(c, dict) and c.get("name")][:60]
                conn.capabilities, conn.info = caps, msg.get("info") or {}
                store.touch_device(row["id"], capabilities=caps, info=conn.info)
                await ws.send_json({"type": "ready", "server_tools": [t["name"] for t in tools.declarations("live") if access.tool_allowed(row["id"],t["name"])]})
            elif kind == "result":
                hub.resolve(msg, row["id"])
            elif kind == "event":
                store.add_event(row["id"], str(msg.get("event", "event")), msg.get("data") or {})
            elif kind == "wake_claim":
                async def _answer(m=msg, ws=ws, did=row["id"]):
                    from .wake import arbiter
                    go = await arbiter.claim(did, m.get("score") or 0)
                    try:
                        await ws.send_json({"type": "wake_result", "id": m.get("id"), "go": go})
                    except Exception:  # noqa: BLE001 — the device fails open if this is lost
                        pass
                    if go:                      # music follows you, when that's turned on
                        from . import follow
                        await asyncio.to_thread(follow.on_wake, did)
                asyncio.create_task(_answer())
            elif kind == "water" and not access.limited(row["id"]):
                # the Rooms card's tap buttons, via Home Assistant's ghost.water service
                async def _water(m=msg, ws=ws):
                    from . import watering
                    try:
                        out = await asyncio.to_thread(watering.request, m.get("entity_id"), m.get("minutes"),
                                                      bool(m.get("add")))
                        reply = {"type": "result", "id": m.get("id"), "ok": True, "result": out}
                    except Exception as e:  # noqa: BLE001
                        reply = {"type": "result", "id": m.get("id"), "ok": False, "error": str(e)}
                    if m.get("id"):
                        try:
                            await ws.send_json(reply)
                        except Exception:  # noqa: BLE001
                            pass
                asyncio.create_task(_water())
            elif kind == "ping":
                store.touch_device(row["id"])
                await ws.send_json({"type": "pong", "t": time.time()})
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"[Ghost Server] agent {row['name']} dropped: {e}")
    finally:
        hub.detach(row["id"], ws)


# ─────────────────────────────────────────────────────────────────────────────
#  Admin
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def admin_page():
    return (STATIC / "admin.html").read_text(encoding="utf-8")


@app.get("/admin/state")
def admin_state(request: Request):
    return {"needs_setup": not store.get("admin_password_hash"),
            "logged_in": security.session_ok(request.cookies.get("ghost_admin", ""), touch=False),
            "two_step": security.two_step_on(),
            "lock_minutes": float(store.get("admin_lock_minutes") or 0)}


def _locked_out(ip: str) -> None:
    left = security.locked_for("admin", ip)
    if left:
        raise HTTPException(429, f"Too many wrong tries — the admin page is locked for {security.lock_words(left)}")


def _wrong(ip: str, what: str) -> None:
    if security.fail("admin", ip):
        security.log("Admin page locked for 15 minutes after wrong tries", ip, "bad",
                     alert="Too many wrong admin passwords — the admin page is locked for 15 minutes.",
                     alert_key="lock:admin")
    else:
        security.log(what, ip, "bad", alert="Someone typed a wrong Ghost admin password.", alert_key="fail:admin")
    time.sleep(1)


@app.post("/admin/login")
def admin_login(body: dict, request: Request):
    ip = _ip(request)
    _locked_out(ip)
    pw = str(body.get("password", ""))
    stored = store.get("admin_password_hash")
    how = "password"
    if not stored:
        if len(pw) < 8:
            raise HTTPException(400, "Choose a password of at least 8 characters")
        store.put("admin_password_hash", _pw_hash(pw))
        security.log("Admin password set", ip)
    elif not _pw_ok(pw, stored):
        _wrong(ip, "Wrong admin password")
        raise HTTPException(401, "Wrong password")
    elif security.two_step_on():
        code = str(body.get("code") or "").strip()
        if not code:
            return {"ok": False, "need_code": True}
        how = security.check_second_step(code)
        if not how:
            _wrong(ip, "Wrong 2-step code")
            raise HTTPException(401, "That code isn't right — check the time on your phone, or use a backup code")
        how = "2-step code" if how == "app" else "a backup code"
    security.clear("admin", ip)
    tok = security.new_session(ip, request.headers.get("user-agent", ""))
    security.log(f"Admin signed in with {how}", ip, "ok")
    if how == "a backup code":
        security.notify(f"A backup code was used to sign in to the Ghost admin page. "
                        f"{security.backup_left()} left.")
    r = JSONResponse({"ok": True})
    r.set_cookie("ghost_admin", tok, max_age=security.TTL, httponly=True, samesite="strict",
                 secure=request.url.scheme == "https")
    return r


@app.post("/admin/logout")
def admin_logout(request: Request):
    security.end_session(request.cookies.get("ghost_admin", ""))
    r = JSONResponse({"ok": True})
    r.delete_cookie("ghost_admin")
    return r


@app.post("/admin/api/password")
def admin_password(body: dict, request: Request, _: bool = Depends(admin_auth)):
    ip = _ip(request)
    _locked_out(ip)
    if not _pw_ok(str(body.get("current") or ""), str(store.get("admin_password_hash") or "")):
        _wrong(ip, "Wrong admin password (changing password)")
        raise HTTPException(403, "The current password isn't right")
    new = str(body.get("new") or "")
    if len(new) < 8:
        raise HTTPException(400, "Choose a password of at least 8 characters")
    store.put("admin_password_hash", _pw_hash(new))
    n = security.end_others(request.cookies.get("ghost_admin", ""))
    security.log("Admin password changed", ip, "ok", alert="The Ghost admin password was changed.")
    return {"ok": True, "signed_out": n}


# ── security tab ─────────────────────────────────────────────────────────────
@app.get("/admin/api/security")
def admin_security(request: Request, _: bool = Depends(admin_auth)):
    return security.overview(request.cookies.get("ghost_admin", ""))


@app.post("/admin/api/2fa/start")
def twofa_start(request: Request, _: bool = Depends(admin_auth)):
    return security.start_setup(request.cookies.get("ghost_admin", ""))


@app.post("/admin/api/2fa/enable")
def twofa_enable(body: dict, request: Request, _: bool = Depends(admin_auth)):
    codes = security.finish_setup(request.cookies.get("ghost_admin", ""), str(body.get("code") or ""))
    if codes is None:
        raise HTTPException(400, "That code isn't right — scan the QR code again and type the 6 digits you see")
    security.log("Two-step login turned on", _ip(request), "ok", alert="Two-step login was turned on for the admin page.")
    return {"ok": True, "backup_codes": codes}


def _reauth(body: dict, request: Request, what: str) -> None:
    ip = _ip(request)
    _locked_out(ip)
    ok = _pw_ok(str(body.get("password") or ""), str(store.get("admin_password_hash") or ""))
    if ok and security.two_step_on():
        ok = bool(security.check_second_step(str(body.get("code") or "")))
    if not ok:
        _wrong(ip, f"Wrong password or code ({what})")
        raise HTTPException(403, "Password or code isn't right")


@app.post("/admin/api/2fa/disable")
def twofa_disable(body: dict, request: Request, _: bool = Depends(admin_auth)):
    _reauth(body, request, "turning off 2-step login")
    security.turn_off()
    security.log("Two-step login turned off", _ip(request), "warn",
                 alert="Two-step login was turned OFF for the Ghost admin page.")
    return {"ok": True}


@app.post("/admin/api/2fa/backup-codes")
def twofa_backup(body: dict, request: Request, _: bool = Depends(admin_auth)):
    _reauth(body, request, "new backup codes")
    if not security.two_step_on():
        raise HTTPException(400, "Two-step login is off")
    security.log("New backup codes made (old ones stop working)", _ip(request), "ok")
    return {"ok": True, "backup_codes": security.new_backup_codes()}


@app.post("/admin/api/sessions/others")
def sessions_others(request: Request, _: bool = Depends(admin_auth)):
    n = security.end_others(request.cookies.get("ghost_admin", ""))
    security.log(f"Signed out {n} other browser{'s' if n != 1 else ''}", _ip(request), "ok")
    return {"ok": True, "signed_out": n}


@app.post("/admin/api/sessions/{sid}/end")
def session_end(sid: str, request: Request, _: bool = Depends(admin_auth)):
    full = security.session_by_short(sid)
    if not full or not security.end_session(sid=full):
        raise HTTPException(404, "No such browser")
    security.log("Signed out a browser", _ip(request), "ok")
    return {"ok": True}


@app.get("/admin/api/overview")
def overview(_: bool = Depends(admin_auth)):
    from .tools.tasks import TASKS
    devs = store.devices()
    for d in devs:
        d["access_role"] = access.role(d["id"],configured=True)
        d["online"] = hub.is_online(d["id"])
        if d["online"]:
            d["capabilities"] = hub.conns[d["id"]].capabilities
    return {"settings": store.all_settings(), "devices": devs, "facts": store.facts(), "rules": store.rules(),
            "events": store.recent_events(25), "files": store.files(20), "turns": store.recent_turns(30),
            "tasks": [{"id": k, **{x: v[x] for x in ("goal", "status", "result", "started")}, "steps": len(v["log"])}
                      for k, v in list(TASKS.items())[-10:]],
            "tools": [t["name"] for t in tools.declarations("live")], "version": __version__}


def _check_settings(body: dict) -> None:
    """The type checks every way into the settings (the form, an imported backup) shares."""
    if "household_access" in body and not isinstance(body["household_access"],bool):
        raise HTTPException(400,"Household access must be on or off")
    if "handoff_enabled" in body and type(body["handoff_enabled"]) is not bool:
        raise HTTPException(400,"Conversation handoff must be on or off")
    if "camera_webrtc_enabled" in body and type(body["camera_webrtc_enabled"]) is not bool:
        raise HTTPException(400, "Direct camera playback must be on or off")
    if "local_llm_mode" in body and body["local_llm_mode"] not in ("off", "fallback", "only"):
        raise HTTPException(400, "Local AI mode must be off, fallback or only")
    if "unplugged_hat" in body and body["unplugged_hat"] not in ("plug_beanie", "tinfoil_hat", "bucket_hat",
                                                                 "miner_helmet", "none"):
        raise HTTPException(400, "Unknown unplugged hat")
    if "unplugged" in body and type(body["unplugged"]) is not bool:
        raise HTTPException(400, "Unplugged must be on or off")


def _apply_settings(body: dict, request: Request, how: str = "Settings changed") -> list[str]:
    """Saves settings and runs everything that has to follow a change. Returns the changed names."""
    _check_settings(body)
    changed = []
    for k, v in body.items():
        if k not in store.DEFAULTS or k in store.PROTECTED_KEYS:
            continue
        if k in store.SECRET_KEYS and (v is None or str(v).startswith("•••")):
            continue                      # untouched masked secret
        if store.get(k) != v:
            changed.append(k)
        store.put(k, v)
    if set(changed) & {"gnews_api_key", "news_country", "city"}:
        with dashboard._lock:
            dashboard._cache.pop("headlines", None)
    if "handoff_enabled" in changed:
        from . import handoff
        handoff.clear()
    if any(k.startswith("theme_") for k in changed):
        theme.push_soon()                 # the new look on every screen now
    if "unplugged" in body:
        if body["unplugged"]:
            cloudlog.reset()
        modes.broadcast()                 # Ghost changes hats
    if "household_access" in changed:
        access.invalidate()
        for conn in list(hub.conns.values()):
            _close_device_link(conn.device_id)
    if changed:                           # names only — never the values (keys, tokens)
        sec = {"household_access", "approve_new_devices", "security_alerts"}
        off = [k for k in sec & set(changed) if not body.get(k)]
        security.log(f"{how}: " + ", ".join(sorted(changed))[:180], _ip(request),
                     "warn" if off else "ok",
                     alert=("Security setting turned off: " + ", ".join(off)) if off else "")
    if any(k.startswith(("quiet_", "safety_")) for k in body):
        quiet.tick_soon()
    return changed


@app.put("/admin/api/settings")
def save_settings(body: dict, request: Request, _: bool = Depends(admin_auth)):
    _apply_settings(body, request)
    return {"ok": True, "settings": store.all_settings()}


# ── settings backup & transfer (backup.py) ───────────────────────────────────
@app.post("/admin/api/backup/export")
def backup_export(body: dict, request: Request, _: bool = Depends(admin_auth)):
    """Every setting and key in one password-locked file. Needs the admin password
    (and 2-step code) again: the file holds every key this server has."""
    _reauth(body, request, "settings backup")
    from . import backup
    try:
        text, n = backup.export(str(body.get("backup_password") or ""))
    except backup.BackupError as e:
        raise HTTPException(400, str(e))
    security.log(f"Settings backup downloaded ({n} settings)", _ip(request), "warn",
                 alert="A full settings backup (with your keys) was downloaded from the Ghost admin page.")
    return {"ok": True, "count": n, "content": text,
            "filename": f"ghost-server-settings-{time.strftime('%Y-%m-%d')}.json"}


@app.post("/admin/api/backup/import")
def backup_import(body: dict, request: Request, _: bool = Depends(admin_auth)):
    """Restores a backup file's settings into this server (admin sign-in is never touched)."""
    _reauth(body, request, "settings restore")
    from . import backup
    try:
        settings = backup.read(str(body.get("file") or ""), str(body.get("backup_password") or ""))
    except backup.BackupError as e:
        raise HTTPException(400, str(e))
    usable, skipped = backup.plan(settings)
    changed = _apply_settings(usable, request, how="Settings restored from a backup")
    security.log(f"Settings restored from a backup ({len(usable)} settings, {len(changed)} changed)",
                 _ip(request), "warn", alert="Settings were restored from a backup file on the Ghost admin page.")
    return {"ok": True, "restored": len(usable), "changed": len(changed), "skipped": skipped,
            "settings": store.all_settings()}



@app.get("/admin/api/action-approvals")
def action_approvals(_:bool=Depends(admin_auth)):
    return {"enabled":access.enabled(),"requests":access.pending()}

@app.post("/admin/api/action-approvals/{token}")
def action_decide(token:str,body:dict,request:Request,_:bool=Depends(admin_auth)):
    if not isinstance(body.get("approve"),bool):raise HTTPException(400,"Choose approve or decline")
    try: access.decide(token,body["approve"])
    except ValueError as exc:raise HTTPException(409,str(exc))
    security.log("Action request "+token+(" approved" if body["approve"] else " declined"),_ip(request))
    return {"ok":True,"executed":False}

@app.post("/admin/api/pair-code")
def pair_code(request: Request, _: bool = Depends(admin_auth)):
    security.log("Pairing code made", _ip(request))
    return {"code": store.new_pair_code(10), "expires_in": 600,
            "needs_approval": bool(store.get("approve_new_devices"))}


@app.post("/admin/api/devices/{did}")
def device_edit(did: str, body: dict, request: Request, _: bool = Depends(admin_auth)):
    cur = store.device(did)
    if cur is None:
        raise HTTPException(404, "No such device")
    if "access_role" in body:
        try: access.set_role(did,str(body["access_role"]))
        except ValueError as exc: raise HTTPException(400,str(exc))
        access.invalidate()
        security.log(f"Device access profile changed to {body['access_role']}",_ip(request),"warn",did)
        _close_device_link(did,reason="access profile changed")
    if body.get("approve") and not body.get("revoke"):
        store.approve_device(did)
        store.x("UPDATE devices SET key_at = ? WHERE id = ? AND key_at = 0", (time.time(), did))
        security.log(f"{cur['name']} approved", _ip(request), "ok", did)
    if body.get("revoke"):
        security.log(f"{cur['name']} {'rejected' if not cur['approved'] else 'removed'}", _ip(request), "ok", did)
        store.revoke_device(did)
        c = hub.conns.get(did)
        if c:
            _close_device_link(did,code=4401,reason="revoked")
    if body.get("name"):
        store.rename_device(did, str(body["name"]))
    return {"ok": True}


@app.post("/admin/api/devices/{did}/say")
async def device_say(did: str, body: dict, _: bool = Depends(admin_auth)):
    msg = {"type": "say", "text": str(body.get("text", "")), "from": "admin"}
    ok = await (hub.broadcast(msg) if did == "all" else hub.send(did, msg))
    return {"ok": bool(ok)}


@app.post("/admin/api/memory")
def memory_edit(body: dict, _: bool = Depends(admin_auth)):
    if body.get("add_fact"):
        store.add_fact(body["add_fact"], body.get("section") or "Notes", "admin")
    if body.get("delete_fact"):
        store.x("DELETE FROM facts WHERE id = ?", (int(body["delete_fact"]),))
    if body.get("add_rule"):
        store.add_rule(body["add_rule"])
    if body.get("delete_rule"):
        store.x("DELETE FROM rules WHERE id = ?", (int(body["delete_rule"]),))
    return {"ok": True}


@app.post("/admin/api/test/{what}")
async def test(what: str, _: bool = Depends(admin_auth)):
    def run():
        try:
            if what == "claude":
                from .claude import AnthropicLLM
                key = store.get("anthropic_api_key")
                if not key:
                    return False, "Add the Anthropic key first."
                t, _ = AnthropicLLM({"api_key": key, "routing": "", "model": store.get("claude_fast_model")}).complete(
                    [{"role": "user", "content": "Reply with: ok"}], timeout=20, max_tokens=5)
                return True, f"Claude answered: {t.strip()}"
            if what == "local":
                from .local_llm import OllamaLLM, DEFAULT_MODEL
                return OllamaLLM({"url": store.get("local_llm_url"),
                                  "model": store.get("local_llm_model") or DEFAULT_MODEL}).probe()
            if what == "speech":
                from . import local_voice
                r = asyncio.run(local_voice.probe())
                ok = r.get("stt") == "ok" and r.get("tts") == "ok"
                return ok, ("Whisper and Piper both answered." if ok else
                            f"Hearing (Whisper): {r.get('stt')}. Speaking (Piper): {r.get('tts')}.")
            if what == "gemini":
                c = live.credentials()
                return ("error" not in c), c.get("error") or ("Ephemeral token OK" if c.get("token") else c.get("note"))
            if what == "ha":
                from .tools import home
                n = len(home._req("GET", "/api/states").json())
                return True, f"Home Assistant: {n} entities"
            if what == "camera_relay":
                from . import camera_rtc
                return camera_rtc.check_relay()
            if what == "marquee":
                from .tools.marquee import _req
                d = _req("GET", "/ext/v1/me").json()
                return True, f"Marquee: {d.get('serverName')} as {d.get('profile', {}).get('name')}"
            if what == "briefing":
                from .tools.web import briefing_parts
                p = briefing_parts()
                return bool(p), " | ".join(f"{k}: {v[:60]}" for k, v in p.items())
            return False, "unknown test"
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
    ok, msg = await asyncio.to_thread(run)
    return {"ok": ok, "message": msg}





@app.get("/admin/api/routine-home-options")
async def routine_home_options(_:bool=Depends(admin_auth)):
    from .tools import home
    try:
        def read():
            states=home._req("GET","/api/states").json()
            return [{"id":x["entity_id"],"name":str((x.get("attributes") or {}).get("friendly_name") or x["entity_id"])} for x in states if str(x.get("entity_id","")).split('.')[0] in ("light","fan","media_player")]
        return {"connected":True,"items":await asyncio.to_thread(read)}
    except Exception:return {"connected":False,"items":[],"error":"Home Assistant controls could not be loaded."}

@app.get("/admin/api/routines")
def admin_routines(_:bool=Depends(admin_auth)):
    from . import routines
    return {"routines":routines.definitions(),"runs":routines.runs(),
            "devices":[{"id":d["id"],"name":d["name"],"permitted":bool(d["approved"] and access.tool_allowed(d["id"],"routines"))} for d in store.devices() if d["id"]!="dev_admin"],
            "access_enforced":access.enabled()}

@app.post("/admin/api/routines")
def routine_create(body:dict,request:Request,_:bool=Depends(admin_auth)):
    from . import routines
    try: rid=routines.save(body)
    except (ValueError,PermissionError) as exc:raise HTTPException(400,str(exc))
    security.log("Routine created "+rid,_ip(request));return {"ok":True,"id":rid}

@app.put("/admin/api/routines/{rid}")
def routine_save(rid:str,body:dict,request:Request,_:bool=Depends(admin_auth)):
    from . import routines
    try: routines.save(body,rid)
    except (ValueError,PermissionError) as exc:raise HTTPException(400,str(exc))
    security.log("Routine updated "+rid,_ip(request));return {"ok":True}

@app.delete("/admin/api/routines/{rid}")
def routine_delete(rid:str,request:Request,_:bool=Depends(admin_auth)):
    from . import routines
    try: routines.delete(rid)
    except ValueError as exc:raise HTTPException(404,str(exc))
    security.log("Routine deleted "+rid,_ip(request));return {"ok":True}

@app.post("/admin/api/routines/{rid}/start")
def routine_start(rid:str,body:dict,request:Request,_:bool=Depends(admin_auth)):
    from . import routines
    if set(body)!={"device_id"}:raise HTTPException(400,"Choose the source device")
    try: result=routines.start(rid,body["device_id"])
    except (ValueError,PermissionError) as exc:raise HTTPException(400,str(exc))
    security.log("Routine started "+result["id"],_ip(request),device_id=result["device_id"]);return result

@app.post("/admin/api/routine-runs/{run_id}/{action}")
def routine_control(run_id:str,action:str,request:Request,_:bool=Depends(admin_auth)):
    from . import routines
    if action not in ("resume","cancel"):raise HTTPException(400,"Choose resume or cancel")
    try: result=(routines.resume if action=="resume" else routines.cancel)(run_id)
    except (ValueError,PermissionError) as exc:raise HTTPException(400,str(exc))
    security.log("Routine "+action+" "+run_id,_ip(request),device_id=result["device_id"]);return result

@app.get("/admin/api/personal")
def personal_get(_:bool=Depends(admin_auth)):
    from . import personal
    return personal.snapshot()

@app.post("/admin/api/personal/people")
def personal_create(body:dict,request:Request,_:bool=Depends(admin_auth)):
    from . import personal
    try: person=personal.create(body.get("name",""))
    except ValueError as exc:raise HTTPException(400,str(exc))
    security.log("Personal reply profile created",_ip(request))
    return person

@app.put("/admin/api/personal/people/{pid}")
def personal_save(pid:int,body:dict,request:Request,_:bool=Depends(admin_auth)):
    from . import personal
    try: result=personal.save(pid,body)
    except ValueError as exc:raise HTTPException(400,str(exc))
    security.log("Personal reply preferences updated",_ip(request))
    return {"ok":True,"preferences":result}

@app.delete("/admin/api/personal/people/{pid}")
def personal_reset(pid:int,request:Request,_:bool=Depends(admin_auth)):
    from . import personal
    try: personal.reset(pid)
    except ValueError as exc:raise HTTPException(400,str(exc))
    security.log("Personal reply preferences reset",_ip(request))
    return {"ok":True}

@app.put("/admin/api/personal/devices/{did}")
def personal_assign(did:str,body:dict,request:Request,_:bool=Depends(admin_auth)):
    from . import personal
    if set(body)!={"person_id"}:raise HTTPException(400,"Choose a person or shared/unassigned")
    try: personal.assign(did,body["person_id"])
    except ValueError as exc:raise HTTPException(400,str(exc))
    security.log("Personal reply assignment updated",_ip(request),device_id=did)
    return {"ok":True}

@app.get("/admin/api/people")
def admin_people(_: bool = Depends(admin_auth)):
    return {"people": faces.people(), "seen": faces.last_seen(), "enabled": bool(store.get("faces_enabled"))}


@app.post("/admin/api/people/{pid}")
def admin_person(pid: int, body: dict, _: bool = Depends(admin_auth)):
    if body.get("delete"):
        faces.delete_person(pid)
    else:
        faces.edit_person(pid, body.get("name"), body.get("calendar"))
    return {"people": faces.people()}


@app.post("/admin/api/chat")
async def admin_chat(body: dict, _: bool = Depends(admin_auth)):
    """Talk to Ghost from the admin page (as a pseudo-device)."""
    rows = store.q("SELECT * FROM devices WHERE id = 'dev_admin'")
    if not rows:
        store.x("INSERT INTO devices (id, name, kind, key_hash, created_at, last_seen) VALUES (?,?,?,?,?,?)",
                ("dev_admin", "Admin page", "web", "admin-" + secrets.token_hex(8), time.time(), time.time()))
    try:
        return await asyncio.to_thread(chat.reply, {"id": "dev_admin", "name": "Admin page", "kind": "web"},
                                       str(body.get("text", "")))
    except RuntimeError as e:
        return {"text": str(e), "tools": []}


def main() -> None:
    """HTTP on 8780 and HTTPS on 8781, one process (see tls.py)."""
    import uvicorn
    from . import tls
    config.ensure_dirs()
    servers = [uvicorn.Server(uvicorn.Config("ghost_server.app:app", host="0.0.0.0", port=config.PORT,
                                             log_level="info"))]
    try:
        if tls.ensure():
            servers.append(uvicorn.Server(uvicorn.Config(
                "ghost_server.app:app", host="0.0.0.0", port=tls.PORT, log_level="info",
                ssl_certfile=str(tls.cert_path()), ssl_keyfile=str(tls.key_path()))))
            print(f"[Ghost Server] HTTPS on port {tls.PORT} — certificate {tls.fingerprint(True)[:39]}…")
    except Exception as e:  # noqa: BLE001 — HTTPS is extra; never stop the server over it
        print(f"[Ghost Server] HTTPS not started: {e}")

    async def both():
        # one app, two listeners: lifespan (background loops) must only run once
        for extra in servers[1:]:
            extra.config.lifespan = "off"
        await asyncio.gather(*(s.serve() for s in servers))
    asyncio.run(both())


if __name__ == "__main__":
    main()






# Manual Help uses device credentials and owner-configured lists, never a model tool.
async def _help_call(fn,*args):
    try:return await asyncio.to_thread(fn,*args)
    except PermissionError as exc:raise HTTPException(403,str(exc))
    except ValueError as exc:raise HTTPException(400,str(exc))


@app.post("/api/v1/help/register")
async def help_register(dev: dict = Depends(device_auth)):
    from . import emergency
    return await _help_call(emergency.register,dev['id'])


@app.get("/api/v1/help")
async def help_inbox(dev: dict = Depends(device_auth)):
    from . import emergency
    return await _help_call(emergency.inbox,dev['id'])


@app.post("/api/v1/help")
async def help_start(body: dict,dev: dict = Depends(device_auth)):
    from . import emergency
    return await _help_call(emergency.start,dev['id'],body)


@app.post("/api/v1/help/{token}/{action}")
async def help_action(token: str,action: str,dev: dict = Depends(device_auth)):
    from . import emergency
    return await _help_call(emergency.mark,token,dev['id'],action)


@app.get("/admin/api/help")
async def help_admin(_: bool = Depends(admin_auth)):
    from . import emergency
    return await _help_call(emergency.admin_snapshot)


@app.put("/admin/api/help")
async def help_config(body: dict,request: Request,_: bool = Depends(admin_auth)):
    from . import emergency
    result=await _help_call(emergency.configure,body)
    security.log("Help configuration changed",_ip(request))
    return {'ok':True,'settings':result}


@app.post('/api/v1/breakin/register')
async def breakin_register(dev: dict = Depends(device_auth)):
    from . import breakin
    return await _help_call(breakin.register,dev['id'])


@app.get('/api/v1/breakin')
async def breakin_inbox(dev: dict = Depends(device_auth)):
    from . import breakin
    return await _help_call(breakin.inbox,dev['id'])


@app.post('/api/v1/breakin/prepare')
async def breakin_prepare(body: dict,dev: dict = Depends(device_auth)):
    from . import breakin
    return await _help_call(breakin.prepare,dev['id'],body)


@app.post('/api/v1/breakin')
async def breakin_start(body: dict,dev: dict = Depends(device_auth)):
    from . import breakin
    return await _help_call(breakin.start,dev['id'],body)


@app.post('/api/v1/breakin/{token}/{action}')
async def breakin_action(token: str,action: str,dev: dict = Depends(device_auth)):
    from . import breakin
    return await _help_call(breakin.mark,token,dev['id'],action)


@app.get('/admin/api/breakin')
async def breakin_admin(_: bool = Depends(admin_auth)):
    from . import breakin
    return await _help_call(breakin.admin_snapshot)


@app.get('/admin/api/breakin/targets')
async def breakin_targets(_: bool = Depends(admin_auth)):
    from . import breakin
    return await _help_call(breakin.check_targets)


@app.put('/admin/api/breakin')
async def breakin_config(body: dict,request: Request,_: bool = Depends(admin_auth)):
    from . import breakin
    result=await _help_call(breakin.configure,body)
    security.log('Break-in configuration changed',_ip(request))
    return {'ok':True,'settings':result}


@app.post('/admin/api/breakin/{token}/stop')
async def breakin_admin_stop(token: str,request: Request,_: bool = Depends(admin_auth)):
    from . import breakin
    result=await _help_call(breakin.stop,token)
    security.log('Break-in stop requested by owner',_ip(request))
    return result

# Check-ins are explicitly scheduled by a person, never by a model tool.
@app.post('/api/v1/checkins/register')
async def checkin_register(dev: dict = Depends(device_auth)):
    from . import checkins
    return await _help_call(checkins.register,dev['id'])


@app.get('/api/v1/checkins')
async def checkin_inbox(dev: dict = Depends(device_auth)):
    from . import checkins
    return await _help_call(checkins.inbox,dev['id'])


@app.post('/api/v1/checkins')
async def checkin_start(body: dict,dev: dict = Depends(device_auth)):
    from . import checkins
    return await _help_call(checkins.start,dev['id'],body)


@app.post('/api/v1/checkins/{token}/{action}')
async def checkin_action(token: str,action: str,body: dict,dev: dict = Depends(device_auth)):
    from . import checkins
    return await _help_call(checkins.mark,token,dev['id'],action,body)


@app.get('/admin/api/checkins')
async def checkin_admin(_: bool = Depends(admin_auth)):
    from . import checkins
    return await _help_call(checkins.admin_snapshot)


@app.put('/admin/api/checkins')
async def checkin_config(body: dict,request: Request,_: bool = Depends(admin_auth)):
    from . import checkins
    result=await _help_call(checkins.configure,body)
    security.log('Check-in configuration changed',_ip(request))
    return {'ok':True,'settings':result}


@app.post('/admin/api/checkins/{token}/cancel')
async def checkin_admin_cancel(token: str,request: Request,_: bool = Depends(admin_auth)):
    from . import checkins
    result=await _help_call(checkins.cancel_by_owner,token)
    security.log('Check-in cancelled by owner',_ip(request))
    return result

# Stage 7D: telephone test controls; no model tool can initiate a call.
@app.post('/api/v1/testcalls/register')
async def testcall_register(dev: dict = Depends(device_auth)):
    from . import testcalls
    return await _help_call(testcalls.register,dev['id'])


@app.get('/api/v1/testcalls')
async def testcall_inbox(dev: dict = Depends(device_auth)):
    from . import testcalls
    return await _help_call(testcalls.inbox,dev['id'])


@app.post('/api/v1/testcalls')
async def testcall_start(body: dict,request: Request,dev: dict = Depends(device_auth)):
    from . import testcalls
    return await _help_call(testcalls.start,dev['id'],body,request.url.scheme=='https')


@app.post('/api/v1/testcalls/{token}/stop')
async def testcall_stop(token: str,dev: dict = Depends(device_auth)):
    from . import testcalls
    return await _help_call(testcalls.stop,token,dev['id'])


@app.get('/admin/api/testcalls')
async def testcall_admin(_: bool = Depends(admin_auth)):
    from . import testcalls
    return await _help_call(testcalls.admin_snapshot)


@app.put('/admin/api/testcalls')
async def testcall_config(body: dict,request: Request,_: bool = Depends(admin_auth)):
    from . import testcalls
    if body.get('enabled') and body.get('dry_run') is False and request.url.scheme!='https':
        raise HTTPException(403,'Use HTTPS to allow real telephone tests.')
    result=await _help_call(testcalls.configure,body)
    security.log('Telephone test configuration changed',_ip(request))
    return {'ok':True,'settings':result}


@app.post('/admin/api/testcalls/{token}/stop')
async def testcall_admin_stop(token: str,request: Request,_: bool = Depends(admin_auth)):
    from . import testcalls
    result=await _help_call(testcalls.stop,token)
    security.log('Telephone test end requested by owner',_ip(request))
    return result


@app.post('/api/v1/testcalls/provider/{token}/{endpoint:path}')
async def testcall_provider(token: str,endpoint: str,request: Request):
    from urllib.parse import parse_qsl
    from . import testcalls
    try:
        if (not re.fullmatch(r'tc_[a-f0-9]{24}',token) or
            not re.fullmatch(r'answer|consent|status|turn/[0-4]',endpoint) or request.url.query or
            request.headers.get('content-type','').split(';')[0].strip()!='application/x-www-form-urlencoded'):
            raise ValueError()
        raw=bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw)>8192:raise ValueError()
        pairs=parse_qsl(raw.decode('utf-8'),keep_blank_values=True,errors='strict',max_num_fields=40)
        params=dict(pairs)
        if len(params)!=len(pairs):raise ValueError()
        if not testcalls.validate_signature(token,endpoint,params,request.headers.get('X-Twilio-Signature','')):
            raise ValueError()
        xml=await asyncio.to_thread(testcalls.provider,token,endpoint,params)
        return Response(xml,media_type='application/xml',headers={'Cache-Control':'no-store'})
    except (ValueError,PermissionError):
        raise HTTPException(403,'Invalid provider callback.')



