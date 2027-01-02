"""
Everything Ghost Server remembers, in one SQLite file (/data/ghost.db).

    settings     key → JSON value (API keys, integration addresses, owner name…)
    devices      paired agents: id, name, kind, key hash, capabilities, last seen
    pair_codes   short-lived pairing codes shown on the admin page
    facts        what Ghost knows about the household (shared by every agent)
    rules        standing instructions ("always use Celsius")
    turns        conversation log posted by agents (for summaries and recall)
    events       things agents report: notifications, battery, sensor changes
    files        documents Ghost made, downloadable from any device
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from . import config

_local = threading.local()
_init_lock = threading.Lock()
_db_path: Path | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY, name TEXT, kind TEXT, key_hash TEXT UNIQUE,
    capabilities TEXT DEFAULT '[]', info TEXT DEFAULT '{}',
    created_at REAL, last_seen REAL, revoked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS pair_codes (code TEXT PRIMARY KEY, expires REAL, kind TEXT);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, section TEXT, text TEXT, source TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS rules (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, role TEXT, text TEXT, at REAL);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, type TEXT, data TEXT, at REAL);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY, name TEXT, path TEXT, device_id TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS security_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, what TEXT, ip TEXT, level TEXT, device_id TEXT);
CREATE INDEX IF NOT EXISTS turns_at ON turns(at);
CREATE INDEX IF NOT EXISTS security_at ON security_events(at);
CREATE INDEX IF NOT EXISTS events_at ON events(at);
"""


def init(path: Path | None = None) -> None:
    """Open (and create) the database. Tests pass a temporary path."""
    global _db_path
    with _init_lock:
        config.ensure_dirs() if path is None else path.parent.mkdir(parents=True, exist_ok=True)
        _db_path = path or config.DB_PATH
        _local.__dict__.clear()
        con = _con()
        con.executescript(SCHEMA)
        have = {r[1] for r in con.execute("PRAGMA table_info(devices)")}
        for col, ddl in _DEVICE_COLUMNS.items():
            if col not in have:                     # older databases: devices already paired stay approved
                con.execute(f"ALTER TABLE devices ADD COLUMN {col} {ddl}")
        if "level" not in {r[1] for r in con.execute("PRAGMA table_info(turns)")}:
            con.execute("ALTER TABLE turns ADD COLUMN level TEXT DEFAULT ''")      # what child safety allowed when it was said (recall.py)
        con.commit()


_DEVICE_COLUMNS = {
    "approved": "INTEGER DEFAULT 1",      # new devices wait for the owner when approve_new_devices is on
    "key_at": "REAL DEFAULT 0",           # when the current key was issued (pairing or renewal)
    "prev_key_hash": "TEXT DEFAULT ''",   # the key before the last renewal, still valid briefly
    "prev_until": "REAL DEFAULT 0",
    "ips": "TEXT DEFAULT '[]'",           # addresses this device has used (for "new address" alerts)
}


def _con() -> sqlite3.Connection:
    con = getattr(_local, "con", None)
    if con is None or getattr(_local, "path", None) != _db_path:
        if _db_path is None:
            init()
        con = sqlite3.connect(str(_db_path), timeout=15, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        _local.con, _local.path = con, _db_path
    return con


def q(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    return _con().execute(sql, args).fetchall()


def x(sql: str, args: tuple = ()) -> int:
    con = _con()
    cur = con.execute(sql, args)
    con.commit()
    return cur.lastrowid


# ── settings ─────────────────────────────────────────────────────────────────
DEFAULTS: dict[str, Any] = {
    "handoff_enabled": False,
    "child_safety": False,      # G rated unless a known adult is here (childsafe.py)
    "learn_mistakes": True,     # write down what Ghost gets wrong, for Claude to suggest improvements when asked (learn.py)
    "child_watch": True,        # with child safety on: tell the parent's phone what a child says that they'd want to know (childwatch.py)
    "child_alert_phone": "",    # the phone that gets Approve / Reject (empty = the owner's phones)
    "household_access": False,  # opt-in; admin assigns device access ceilings
    "owner_name": "",
    "assistant_name": "Ghost",
    "city": "Melbourne",
    "news_country": "Australia",
    "timezone": "Australia/Melbourne",
    "anthropic_api_key": "",
    "claude_model": "claude-sonnet-5-5",
    "claude_fast_model": "claude-haiku-5-5",
    "google_maps_key": "",                 # Maps JavaScript API key for the live family map (optional)
    "gemini_api_key": "",
    "gemini_live_model": "gemini-3.1-flash-live-preview",
    "local_eyes_all": False,               # every camera described on this PC, day and night (eyes.py)
    "local_eyes": False,                   # camera pictures described by a model on this PC (eyes.py)
    "local_eyes_door": True,               # the front door in daylight; off = Gemini looks at every outside camera
    "bed_watch": False,                    # tell the owner's phone when somebody is out of bed at night (bedwatch.py)
    "bed_cameras": "",                     # bedroom cameras: only ever looked at by the model on this PC
    "bed_from": "22:00",
    "bed_to": "06:00",
    "local_eyes_night": False,             # after dark too; otherwise Gemini has the nights
    "local_eyes_model": "qwen3-vl:4b-instruct",
    "local_brain_devices": "",             # devices that think on this PC instead of with Gemini (local_brain.py); empty = none
    "local_brain_model": "gemma4:12b",
    "local_brain_url": "http://127.0.0.1:11435",
    "newyear_auto": True,                  # the midnight countdown opens by itself on New Year's Eve (newyear.py)
    "newyear_screens": "",                 # tablets it opens on; empty = all but the bedrooms
    "gemini_live_try": "",                 # devices already on live.NEW while the rest stay on the model above
    "gemini_voice": "Fenrir",
    "gemini_backup": True,                 # Gemini answers when Claude can't (spare.py), camera pictures included
    "share_gemini_key": False,          # fallback when ephemeral tokens fail
    "away_mode": False,
    # phone presence automations: plain-English instructions Ghost carries out (Claude + server tools)
    "camera_webrtc_enabled": False,
    "camera_go2rtc_url": "http://127.0.0.1:1984",
    "camera_direct_streams": "",
    "camera_names_seen": {},
    "camera_aliases": {},               # names cameras had before (camera_links.py), so saved choices still find them
    "camera_main_streams": "",
    "rtsp_cameras": "",                 # extra cameras / NVR channels: one "Name = rtsp://user:pass@ip:554/…" per line
    "tablet_entities": "",              # Ghost Hub tiles: Home Assistant entity ids (empty = pick automatically)
    "on_left_home": "",
    "on_approaching_home": "",
    "on_arrived_home": "",                 # give phones/tablets the Gemini key so they keep working away from home
    # Do Not Disturb ("me" = the owner's phone + PC, "house" = every device)
    "quiet_me_until": 0, "quiet_house_until": 0,            # epoch seconds; -1 = until turned off
    "quiet_me_schedule": "", "quiet_house_schedule": "",    # "22:00-06:30"
    "quiet_me_skip_until": 0, "quiet_house_skip_until": 0,  # switched off during tonight's schedule
    "quiet_me_devices": "",                                 # which devices are "mine" (empty = every phone + PC)
    "quiet_favourites": "",                                 # names who always get through
    "quiet_favourites_phone": [],                           # the phone's starred contacts (it reports them)
    "quiet_words": "",                                      # empty = the built-in emergency words
    "quiet_android_sync": True,                             # mirror into the phone's own Do Not Disturb
    "safety_alerts": True,                                  # smoke / CO / gas / leak / alarm → every device, always
    "tracking_enabled": True,                               # "where's Alex?" + live map from Home Assistant (tracking.py)
    "fire_alerts": True,                                    # VicEmergency warnings and fires near home (firewatch.py)
    "fire_radius_km": 5,                                   # how far from home counts as "near"
    "fire_home": "",                                        # "lat, lon" of home; empty = the household city
    "fire_district": "Central",                             # CFA fire district for the danger rating on the tablet
    "fire_seen": {},                                        # announced warnings/fires (internal)
    "ha_url": "http://192.168.80.244:8123",
    "ha_token": "",
    "marquee_url": "http://192.168.80.45:8420",
    "spotify_client_id": "",                                # Spotify developer app (PKCE, no secret)
    "marquee_app_url": "",                                    # optional address reachable by tablets
    "marquee_key": "",
    "calendars": "",
    "recall_hours": 24,                                     # how long Ghost carries on a conversation; each line is forgotten this long after it was said (recall.py)
    "conversation_days": 90,                                # older conversations are deleted; 0 = keep them all
    "local_commands": True,                                 # simple commands without the AI (and without the internet)
    "ears_url": "127.0.0.1:10301",                          # a better Whisper and the Kokoro voice, used first if they're running
    "kokoro_url": "http://127.0.0.1:8880", "kokoro_voice": "bm_fable+am_michael",
    "whisper_url": "", "piper_url": "",                     # speech on the AI PC; blank = this machine (10300 / 10200)
    "calendar_add_to": "",                                  # Home Assistant calendar for new events (blank = the only one)
    "faces_enabled": False,                                 # Visual ID: recognise people set up on the admin page
    "photo_folder": "/photos",                              # the tablet's photo frame (map a NAS share here)
    "photo_frame_after": 5,                                 # minutes idle before the tablet shows photos (0 = never)
    "admin_password_hash": "",
    # meal planner (meals.py)
    "meal_serves": 4,
    "meal_preferences": "",                                 # e.g. "kid-friendly, no seafood, one vegetarian night"
    "meal_pantry": "salt, pepper, olive oil, vegetable oil, water",   # never added to the shopping list
    # seasonal themes (theme.py)
    "theme_mode": "auto",                                   # auto | off | a theme id to preview it
    "theme_off": "australia_day",                           # holidays NOT to dress up for (comma separated ids)
    "theme_seasons": True,                                  # a gentle seasonal look on ordinary days
    "theme_effects": True,                                  # falling bats / snow / hearts on the screens
    "theme_hemisphere": "south",                            # south (Australia) | north — for the seasons
    "theme_birthdays": "",                                  # "Alex 14/03, Jane 2/7"
    "battery_ignore": "",                                   # batteries never to warn about: names or entity ids, comma-separated
    # front door (door.py)
    "door_cameras": "",                                     # camera name(s) that see the front door
    "door_bell_entities": "",                               # HA entities that change when the bell is pressed
    "camera_callers": "",                                   # call buttons: entity = camera = what to say (callers.py)
    "door_announce": "near",                                # near = rooms where someone is | everywhere
    "door_watch": True,                                     # also notice visitors/deliveries without a press
    # security
    "approve_new_devices": True,                            # newly paired devices wait on the admin page
    "security_alerts": True,                                # failed logins, new devices, new addresses → my phone
    "key_rotate_days": 30,                                  # devices swap their key for a fresh one this often
    "admin_idle_hours": 12,                                 # admin page signs out after this long unused (if auto-lock is off)
    "admin_lock_minutes": 15,                               # auto-lock: the admin page locks after this long untouched (0 = off)
    "https_only": False,                                    # turn off the plain-HTTP API (after devices moved over)
    "approve_from": "",                                     # devices allowed to approve new ones from a notification
                                                            # ("" = my devices from Do Not Disturb, else every phone/PC)
    "admin_totp_secret": "",                                # two-step login (authenticator app)
    "admin_totp_since": 0,
    "admin_backup_codes": [],                               # hashed one-time codes
    "admin_passkeys": [],                                   # passkey sign-in: public keys only (passkeys.py)
    "admin_passkey_user": "",
}
# never changed through the settings form — each has its own flow
PROTECTED_KEYS = {"admin_password_hash", "admin_totp_secret", "admin_totp_since", "admin_backup_codes",
                  "admin_passkeys", "admin_passkey_user",
                  "spotify_auth"}                      # Spotify sign-in: its own flow, never shown
SECRET_KEYS = {"anthropic_api_key", "gemini_api_key", "ha_token", "marquee_key", "calendars", "rtsp_cameras", "camera_direct_streams", "camera_main_streams",
               "admin_password_hash", "admin_totp_secret"}


def get(key: str, default: Any = None) -> Any:
    rows = q("SELECT v FROM settings WHERE k = ?", (key,))
    if rows:
        try:
            return json.loads(rows[0]["v"])
        except Exception:
            return rows[0]["v"]
    return DEFAULTS.get(key, default) if default is None else default


def put(key: str, value: Any) -> None:
    x("INSERT OR REPLACE INTO settings (k, v) VALUES (?, ?)", (key, json.dumps(value)))


def all_settings(reveal: bool = False) -> dict:
    out = dict(DEFAULTS)
    for r in q("SELECT k, v FROM settings"):
        try:
            out[r["k"]] = json.loads(r["v"])
        except Exception:
            out[r["k"]] = r["v"]
    if not reveal:
        for k in SECRET_KEYS:
            v = str(out.get(k) or "")
            out[k] = ("•••" + v[-4:]) if v else ""
    for k in PROTECTED_KEYS:
        out.pop(k, None)
    return out


# ── devices ──────────────────────────────────────────────────────────────────
def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_pair_code(minutes: int = 10) -> str:
    code = "".join(secrets.choice("23456789") for _ in range(6))
    x("DELETE FROM pair_codes WHERE expires < ?", (time.time(),))
    x("INSERT OR REPLACE INTO pair_codes (code, expires, kind) VALUES (?, ?, ?)",
      (code, time.time() + minutes * 60, "device"))
    return code


def redeem_pair_code(code: str, name: str, kind: str, info: dict | None = None) -> tuple[str, str] | None:
    """(device_id, device_key) or None. The key is shown to the device ONCE."""
    rows = q("SELECT * FROM pair_codes WHERE code = ? AND expires > ?", (str(code).strip(), time.time()))
    if not rows:
        return None
    x("DELETE FROM pair_codes WHERE code = ?", (code,))
    device_id = "dev_" + secrets.token_hex(5)
    key = "gk_" + secrets.token_urlsafe(32)
    approved = 0 if get("approve_new_devices") else 1
    x("INSERT INTO devices (id, name, kind, key_hash, info, created_at, last_seen, approved, key_at) "
      "VALUES (?,?,?,?,?,?,?,?,?)",
      (device_id, (name or kind or "device")[:60], (kind or "agent")[:30], _hash(key),
       json.dumps(info or {}), time.time(), time.time(), approved, time.time()))
    from . import access
    access.initial(device_id)
    return device_id, key


def device_by_key(key: str) -> sqlite3.Row | None:
    if not key:
        return None
    h = _hash(key)
    rows = q("SELECT * FROM devices WHERE revoked = 0 AND (key_hash = ? OR (prev_key_hash = ? AND prev_until > ?))",
             (h, h, time.time()))
    return rows[0] if rows else None


def rotate_key(device_id: str, grace: float = 86400) -> str:
    """A fresh key for the device. The old one keeps working for `grace` seconds, in case the
    reply never reached it (Wi-Fi dropped mid-renewal)."""
    cur = device(device_id)
    key = "gk_" + secrets.token_urlsafe(32)
    x("UPDATE devices SET prev_key_hash = ?, prev_until = ?, key_hash = ?, key_at = ? WHERE id = ?",
      (cur["key_hash"] if cur else "", time.time() + grace, _hash(key), time.time(), device_id))
    return key


def approve_device(device_id: str) -> None:
    x("UPDATE devices SET approved = 1 WHERE id = ?", (device_id,))


def note_ip(device_id: str, ip: str) -> bool:
    """Remember an address; True if this device has used other addresses before but never this one."""
    cur = device(device_id)
    if not cur or not ip:
        return False
    seen = json.loads(cur["ips"] or "[]")
    if ip in seen:
        return False
    x("UPDATE devices SET ips = ? WHERE id = ?", (json.dumps((seen + [ip])[-10:]), device_id))
    return bool(seen)


def device(device_id: str) -> sqlite3.Row | None:
    rows = q("SELECT * FROM devices WHERE id = ?", (device_id,))
    return rows[0] if rows else None


def devices(include_revoked: bool = False) -> list[dict]:
    rows = q("SELECT * FROM devices" + ("" if include_revoked else " WHERE revoked = 0") + " ORDER BY created_at")
    out = []
    for r in rows:
        d = dict(r)
        d.pop("key_hash", None)
        d.pop("prev_key_hash", None)
        d["ips"] = json.loads(d.get("ips") or "[]")
        d["capabilities"] = json.loads(d.get("capabilities") or "[]")
        d["info"] = json.loads(d.get("info") or "{}")
        out.append(d)
    return out


TOUCH_EVERY = 15             # s: "last seen" needn't be exact, and every write waits for the disk
_touched: dict[tuple[str, str], float] = {}


def touch_device(device_id: str, capabilities: list | None = None, info: dict | None = None) -> None:
    if capabilities is not None:
        x("UPDATE devices SET capabilities = ?, last_seen = ? WHERE id = ?",
          (json.dumps(capabilities), time.time(), device_id))
    if info is not None:
        cur = device(device_id)
        merged = json.loads(cur["info"] or "{}") if cur else {}
        merged.update(info)
        x("UPDATE devices SET info = ? WHERE id = ?", (json.dumps(merged), device_id))
    who, now = (str(_db_path), device_id), time.time()
    if 0 <= now - _touched.get(who, 0) < TOUCH_EVERY:
        return
    _touched[who] = now
    x("UPDATE devices SET last_seen = ? WHERE id = ?", (now, device_id))


def rename_device(device_id: str, name: str) -> None:
    x("UPDATE devices SET name = ? WHERE id = ?", (name[:60], device_id))


def revoke_device(device_id: str) -> None:
    x("UPDATE devices SET revoked = 1, prev_until = 0 WHERE id = ?", (device_id,))


# ── security log ─────────────────────────────────────────────────────────────
def add_security_event(what: str, ip: str = "", level: str = "ok", device_id: str = "") -> None:
    x("INSERT INTO security_events (at, what, ip, level, device_id) VALUES (?,?,?,?,?)",
      (time.time(), what[:200], ip[:60], level, device_id))
    x("DELETE FROM security_events WHERE at < ?", (time.time() - 180 * 86400,))


def security_events(limit: int = 50, since: float = 0) -> list[dict]:
    return [dict(r) for r in q("SELECT * FROM security_events WHERE at >= ? ORDER BY id DESC LIMIT ?",
                               (since, limit))]


# ── memory ───────────────────────────────────────────────────────────────────
def add_fact(text: str, section: str = "Notes", source: str = "") -> bool:
    text = " ".join(str(text).split())[:500]
    if not text or q("SELECT 1 FROM facts WHERE lower(text) = lower(?)", (text,)):
        return False
    x("INSERT INTO facts (section, text, source, created_at) VALUES (?,?,?,?)",
      ((section or "Notes").title()[:40], text, source, time.time()))
    return True


def facts() -> list[dict]:
    return [dict(r) for r in q("SELECT * FROM facts ORDER BY section, id")]


def forget_facts(match: str) -> int:
    rows = q("SELECT id FROM facts WHERE lower(text) LIKE ?", (f"%{match.lower()}%",))
    for r in rows:
        x("DELETE FROM facts WHERE id = ?", (r["id"],))
    return len(rows)


def add_rule(text: str) -> bool:
    text = " ".join(str(text).split())[:300]
    if not text or q("SELECT 1 FROM rules WHERE lower(text) = lower(?)", (text,)):
        return False
    x("INSERT INTO rules (text, created_at) VALUES (?, ?)", (text, time.time()))
    return True


def rules() -> list[dict]:
    return [dict(r) for r in q("SELECT * FROM rules ORDER BY id")]


def remove_rules(match: str) -> int:
    rows = q("SELECT id FROM rules WHERE lower(text) LIKE ? OR id = ?",
             (f"%{match.lower()}%", match if str(match).isdigit() else -1))
    for r in rows:
        x("DELETE FROM rules WHERE id = ?", (r["id"],))
    return len(rows)


def conversation_days() -> int:
    """How long conversations are kept. 0 = for ever, which is also what anything unreadable means:
    a typing mistake on the admin page must never delete history."""
    try:
        n = int(str(get("conversation_days")).strip())
    except (TypeError, ValueError):
        return 0
    return max(7, min(3650, n)) if n > 0 else 0


def prune_turns(now: float | None = None) -> int:
    """Delete conversations past their limit → how many lines. Facts, rules and reminders are never touched."""
    days = conversation_days()
    if not days:
        return 0
    before = (time.time() if now is None else now) - days * 86400
    n = q("SELECT count(*) AS n FROM turns WHERE at < ?", (before,))[0]["n"]
    if n:
        x("DELETE FROM turns WHERE at < ?", (before,))
    return n


# ── turns & events ───────────────────────────────────────────────────────────
def add_turn(device_id: str, role: str, text: str) -> None:
    if text and text.strip():
        from . import childwatch, crosstalk, recall
        if crosstalk.is_echo(device_id, role[:12], text):      # it heard another Ghost, not a person
            childwatch.heard(device_id, role, text)            # still looked at: safety never depends on this guess
            crosstalk.hush(device_id)
            return
        x("INSERT INTO turns (device_id, role, text, at, level) VALUES (?,?,?,?,?)",
          (device_id, role[:12], text[:4000], time.time(), recall.level_now(device_id)))
        childwatch.heard(device_id, role, text)
        from . import learn
        learn.heard(device_id, role, text)


def recent_turns(limit: int = 20, device_id: str | None = None) -> list[dict]:
    if device_id:
        rows = q("SELECT * FROM turns WHERE device_id = ? ORDER BY id DESC LIMIT ?", (device_id, limit))
    else:
        rows = q("SELECT * FROM turns ORDER BY id DESC LIMIT ?", (limit,))
    return [dict(r) for r in reversed(rows)]


def add_event(device_id: str, type_: str, data: dict) -> None:
    x("INSERT INTO events (device_id, type, data, at) VALUES (?,?,?,?)",
      (device_id, type_[:40], json.dumps(data)[:20000], time.time()))
    x("DELETE FROM events WHERE at < ?", (time.time() - 7 * 86400,))


def recent_events(limit: int = 30, type_: str | None = None) -> list[dict]:
    if type_:
        rows = q("SELECT * FROM events WHERE type = ? ORDER BY id DESC LIMIT ?", (type_, limit))
    else:
        rows = q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        d = dict(r)
        d["data"] = json.loads(d["data"] or "{}")
        out.append(d)
    return out


# ── files ────────────────────────────────────────────────────────────────────
def add_file(name: str, path: Path, device_id: str = "") -> str:
    fid = secrets.token_urlsafe(9)
    x("INSERT INTO files (id, name, path, device_id, created_at) VALUES (?,?,?,?,?)",
      (fid, name, str(path), device_id, time.time()))
    return fid


def file(fid: str) -> dict | None:
    rows = q("SELECT * FROM files WHERE id = ?", (fid,))
    return dict(rows[0]) if rows else None


def files(limit: int = 50) -> list[dict]:
    return [dict(r) for r in q("SELECT * FROM files ORDER BY created_at DESC LIMIT ?", (limit,))]


