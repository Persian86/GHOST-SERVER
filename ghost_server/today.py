"""Seen today: one timeline of who came and went.

  · the family arriving and leaving (Home Assistant's people), and the alarm being turned on and off;
  · the people and cars Frigate recognised — faces by name, family cars by plate — and plates it read;
  · Guard mode's sightings, doorbell presses and call buttons (Ghost's own camera events);
  · Ghost's security log (alarm turned on from a phone, low batteries…).

History (camera_history): the same sources over up to a week, with everyone the cameras saw — strangers,
cars, dogs and cats, parcels and sounds — so "did a parcel come today?" or "when did the car leave yesterday?"
can be answered.

"What happened today?" speaks a short summary and opens the page on the screen you asked from. The
page lives under /cam/today-<token> (a short-lived link, like a camera view) so the phone and tablet
apps open it in their camera viewer, and it works away from home through Cloudflare.
"""
from __future__ import annotations

import html
import re
import secrets
import threading
import time

from . import store

LINK_TTL = 3600
FACE_GAP = 15 * 60          # the same person on the same camera within this counts once
HISTORY_DAYS = 7            # Ghost keeps its own events a week; Frigate keeps snapshots a week
PETS = {"dog": "A dog", "cat": "A cat"}
SOUNDS = {"smoke_detector": "Smoke alarm sound", "fire_alarm": "Fire alarm sound", "glass": "Glass breaking",
          "shatter": "Something shattering", "scream": "Screaming"}
_links: dict[str, float] = {}
_lock = threading.Lock()


def midnight(now: float | None = None) -> float:
    t = time.localtime(now or time.time())
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


# ── gathering ────────────────────────────────────────────────────────────────
def _ha(path: str, **kw):
    from .tracking import _ha as ha
    return ha("GET", path, **kw).json()


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + "+00:00"


def _when(s: str) -> float:
    from .tracking import _when as w
    return w(s)


def from_home_assistant(since: float, states: list[dict]) -> list[dict]:
    people = [s["entity_id"] for s in states if s["entity_id"].startswith("person.")]
    from . import alarm
    panel = alarm.panel_entity(states)
    ids = people + ([panel] if panel else [])
    if not ids:
        return []
    names = {s["entity_id"]: (s.get("attributes") or {}).get("friendly_name") or s["entity_id"].split(".", 1)[1].title()
             for s in states}
    rows = _ha(f"/api/history/period/{_iso(since)}",
               params={"filter_entity_id": ",".join(ids), "minimal_response": "", "no_attributes": ""})
    out = []
    for series in rows or []:
        if not series:
            continue
        eid = series[0].get("entity_id")
        prev = series[0].get("state")
        for row in series[1:]:
            st, at = row.get("state"), _when(row.get("last_changed") or "")
            if st == prev or at < since or st in ("unknown", "unavailable"):
                prev = st if st not in ("unknown", "unavailable") else prev
                continue
            if eid.startswith("person."):
                n = names.get(eid, eid)
                if st == "home":
                    out.append({"at": at, "kind": "home", "icon": "🏠", "text": f"{n} got home"})
                elif prev == "home":
                    out.append({"at": at, "kind": "left", "icon": "🚗", "text": f"{n} left home"})
                elif st != "not_home":
                    out.append({"at": at, "kind": "place", "icon": "📍", "text": f"{n} arrived at {st}"})
            else:
                words = {"armed_away": "Alarm turned on (Away)", "armed_home": "Alarm turned on (Home)",
                         "armed_night": "Alarm turned on (Night)", "disarmed": "Alarm turned off",
                         "triggered": "ALARM went off", "arming": "", "pending": "Alarm entry countdown"}
                t = words.get(st, "")
                if t:
                    out.append({"at": at, "kind": "alarm", "icon": "🚨" if st == "triggered" else "🛡", "text": t})
            prev = st
    return out


def from_frigate(since: float, everyone: bool = False) -> list[dict]:
    """Faces Frigate knew, family cars and plates it read. everyone=True (history) adds strangers,
    other cars, dogs and cats and sounds, one line per camera per quarter hour."""
    from . import frigate
    if not frigate.enabled():
        return []
    names = frigate.camera_names()
    with frigate._http() as c:
        evs = c.get("/api/events", params={"after": int(since), "limit": 1000 if everyone else 300,
                                           "include_thumbnails": 0}).json()
    out, last = [], {}
    for e in sorted(evs or [], key=lambda e: e.get("start_time") or 0):
        cam = names.get(str(e.get("camera") or ""))
        if not cam or e.get("false_positive"):
            continue
        label = str(e.get("label") or "")
        sub = e.get("sub_label")
        who = (sub[0] if isinstance(sub, list) and sub else sub) or ""
        plate = str((e.get("data") or {}).get("recognized_license_plate") or e.get("recognized_license_plate") or "")
        at = float(e.get("start_time") or 0)
        if label == "person" and who:
            text, icon, key = f"{who} at the {cam}", "🙂", ("face", who, cam)
        elif label in ("car", "motorcycle") and (who or plate):
            text, icon, key = (f"{who} at the {cam}" if who else f"Car {plate} at the {cam}"), "🚙", ("car", who or plate, cam)
        elif everyone and label == "person":
            text, icon, key = f"Someone the cameras didn't know at the {cam}", "👤", ("person", "", cam)
        elif everyone and label in ("car", "motorcycle"):
            text, icon, key = f"A {label} at the {cam}", "🚙", ("car", "", cam)
        elif everyone and label in PETS:
            text, icon, key = f"{PETS[label]} at the {cam}", "🐾", ("pet", label, cam)
        elif everyone and label in SOUNDS:
            text, icon, key = f"{SOUNDS[label]} heard at the {cam}", "🔊", ("sound", label, cam)
        else:
            continue
        if at - last.get(key, 0) < FACE_GAP:
            last[key] = at
            continue
        last[key] = at
        eid = str(e.get("id") or "")
        out.append({"at": at, "kind": "seen", "icon": icon, "text": text,
                    "pic": ("fr-" + eid) if re.fullmatch(r"[0-9.]+-[a-z0-9]+", eid) and e.get("has_snapshot") else ""})
    return out


def from_ghost(since: float) -> list[dict]:
    out = []
    kinds = {"guard_sighting": "👀", "guard_vehicle": "🚗", "camera_alert": "🔔", "parcel": "📦", "sound_alert": "🔊"}
    for e in store.recent_events(2000):
        if e["at"] < since:
            break
        if e["type"] not in kinds:
            continue
        d = e.get("data") or {}
        text = str(d.get("text") or d.get("summary") or "")
        if not text:
            continue
        icon = "📞" if d.get("door") == "caller" else kinds[e["type"]]
        pic = str(d.get("picture") or "")
        out.append({"at": e["at"], "kind": e["type"], "icon": icon, "text": text[:220],
                    "pic": ("f-" + pic.rsplit("/", 1)[-1]) if pic.startswith("/files/") else ""})
    for s in store.security_events(100, since):
        w = str(s.get("what") or "")
        if re.search(r"alarm turned on|battery low|guard|not reported for|reporting again", w, re.I):
            out.append({"at": s["at"], "kind": "note", "icon": "🔋" if "attery" in w else "🛡", "text": w})
    return out


def gather(now: float | None = None, since: float | None = None, everyone: bool = False) -> list[dict]:
    since = midnight(now) if since is None else since
    items: list[dict] = []
    try:
        states = _ha("/api/states")
        items += from_home_assistant(since, states)
    except Exception:  # noqa: BLE001
        pass
    try:
        items += from_frigate(since, everyone)
    except Exception:  # noqa: BLE001
        pass
    items += from_ghost(since)
    # a phone-armed alarm shows both in Home Assistant and in Ghost's log: keep one
    items.sort(key=lambda i: i["at"])
    dedup: list[dict] = []
    for i in items:
        if i["kind"] == "note" and "alarm turned on" in i["text"].lower() and any(
                d["kind"] == "alarm" and abs(d["at"] - i["at"]) < 120 for d in dedup + items):
            continue
        dedup.append(i)
    return sorted(dedup, key=lambda i: i["at"], reverse=True)


def summary(items: list[dict]) -> str:
    if not items:
        return "Nothing to report today: nobody came or went that I saw."
    comings = [i for i in items if i["kind"] in ("home", "left", "place")]
    seen = [i for i in items if i["kind"] == "seen"]
    alerts = [i for i in items if i["kind"] in ("guard_sighting", "guard_vehicle", "camera_alert")]
    parcels = [i for i in items if i["kind"] == "parcel"]
    bits = []
    if comings:
        bits.append("; ".join(f"{i['text']} at {_clock(i['at'])}" for i in reversed(comings[:4])))
    if seen:
        who = sorted({i["text"].split(" at the ")[0] for i in seen})
        bits.append("cameras saw " + ", ".join(who[:6]))
    if alerts:
        bits.append(f"{len(alerts)} doorbell or guard alert{'s' if len(alerts) != 1 else ''} — "
                    f"the latest: {alerts[0]['text'].rstrip('.')}")
    if parcels:
        bits.append(f"{'a parcel was' if len(parcels) == 1 else f'{len(parcels)} parcels were'} left — "
                    f"the latest at {_clock(parcels[0]['at'])}")
    alarm = next((i for i in items if i["kind"] == "alarm"), None)
    if alarm:
        bits.append(f"{alarm['text'].lower()} at {_clock(alarm['at'])}")
    return "Today: " + ". ".join(b[0].upper() + b[1:] for b in bits) + "."


def _clock(t: float) -> str:
    return time.strftime("%-I:%M %p", time.localtime(t)).lower()


def history(days: int = 1, about: str = "everything", now: float | None = None, limit: int = 150) -> str:
    """The last `days` days (today = 1), oldest first, one line each — for Ghost to answer questions from."""
    days = max(1, min(int(days or 1), HISTORY_DAYS))
    now = time.time() if now is None else now
    since = midnight(now) - (days - 1) * 86400
    seen = lambda i, *icons: i["kind"] == "seen" and i["icon"] in icons   # noqa: E731
    topics = {
        "family": lambda i: i["kind"] in ("home", "left", "place") or seen(i, "🙂"),
        "people": lambda i: i["kind"] in ("home", "left", "guard_sighting") or seen(i, "🙂", "👤"),
        "cars": lambda i: i["kind"] == "guard_vehicle" or seen(i, "🚙"),
        "parcels": lambda i: i["kind"] == "parcel",
        "pets": lambda i: seen(i, "🐾"),
        "sounds": lambda i: i["kind"] == "sound_alert" or seen(i, "🔊"),
        "door": lambda i: i["kind"] in ("camera_alert", "parcel") or (i["kind"] == "seen" and re.search(r"door", i["text"], re.I)),
        "alarm": lambda i: i["kind"] in ("alarm", "note"),
    }
    keep = topics.get(str(about or "").lower(), lambda i: True)
    items = [i for i in reversed(gather(now, since, everyone=True)) if keep(i)]
    if not items:
        return f"Nothing about {about} in the last {days} day{'s' if days != 1 else ''}."
    more = len(items) - limit
    items = items[-limit:]
    lines = [time.strftime("%a %-d %b %-I:%M %p", time.localtime(i["at"])).replace("AM", "am").replace("PM", "pm")
             + " — " + i["text"] for i in items]
    head = f"({more} earlier events left out)\n" if more > 0 else ""
    return head + "\n".join(lines)


# ── the page ─────────────────────────────────────────────────────────────────
def issue() -> str:
    tok = "today-" + secrets.token_urlsafe(18)
    now = time.time()
    with _lock:
        for k in [k for k, v in _links.items() if v < now]:
            _links.pop(k, None)
        _links[tok] = now + LINK_TTL
    return tok


def valid(tok: str) -> bool:
    with _lock:
        return _links.get(tok, 0) > time.time()


def picture(pic: str) -> bytes:
    """A thumbnail on the page: fr-<frigate event> or f-<Ghost file id>."""
    if pic.startswith("fr-"):
        from . import frigate
        return frigate.snapshot(pic[3:], crop=True)
    if pic.startswith("f-"):
        row = store.file(pic[2:])
        if row and re.search(r"(guard|door|watch|parcel)-", str(row.get("name") or "")):
            try:
                from pathlib import Path
                return Path(row["path"]).read_bytes()
            except OSError:
                return b""
    return b""


def page(tok: str, items: list[dict]) -> str:
    rows = []
    for i in items:
        pic = (f'<img loading="lazy" src="/cam/{tok}/pic/{html.escape(i["pic"])}" alt="">' if i.get("pic") else "")
        rows.append(f'<li class="{i["kind"]}"><time>{_clock(i["at"])}</time><span class="ic">{i["icon"]}</span>'
                    f'<p>{html.escape(i["text"])}</p>{pic}</li>')
    day = time.strftime("%A %-d %B")
    body = "\n".join(rows) or '<li class="none"><p>Nothing yet today.</p></li>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="referrer" content="no-referrer">
<title>Seen today · Ghost</title><style>
:root{{--bg:#0f1216;--card:#171b21;--line:#262b33;--text:#f2f4f7;--dim:#9aa4b2;--accent:#FFB347}}
@media (prefers-color-scheme: light){{:root{{--bg:#eef1f5;--card:#fff;--line:#dde2e8;--text:#14181d;--dim:#5b6573}}}}
body{{margin:0;background:var(--bg);color:var(--text);font:15px/1.4 system-ui,-apple-system,"Segoe UI",sans-serif}}
header{{padding:20px 18px 6px;max-width:720px;margin:0 auto}}h1{{margin:0;font-size:24px}}header p{{margin:4px 0 0;color:var(--dim)}}
ul{{list-style:none;margin:0 auto;padding:8px 14px 40px;max-width:720px;position:relative}}
ul:before{{content:"";position:absolute;left:100px;top:14px;bottom:30px;width:2px;background:var(--line)}}
li{{display:grid;grid-template-columns:64px 30px 1fr;gap:4px 8px;align-items:start;padding:10px 0;position:relative}}
time{{color:var(--dim);font-size:13px;text-align:right;padding-top:4px;white-space:nowrap;font-variant-numeric:tabular-nums}}
.ic{{width:30px;height:30px;border-radius:50%;background:var(--card);border:1px solid var(--line);display:grid;place-items:center;font-size:15px;z-index:1}}
p{{margin:0;padding-top:4px}}img{{grid-column:3;width:100%;max-width:320px;border-radius:12px;border:1px solid var(--line);background:#000}}
li.guard_sighting p,li.guard_vehicle p{{color:var(--accent)}}li.none{{grid-template-columns:1fr}}li.none p{{color:var(--dim)}}
</style></head><body><header><h1>Seen today</h1><p>{html.escape(day)} · {len(items)} event{'s' if len(items) != 1 else ''}</p></header>
<ul>{body}</ul></body></html>"""
