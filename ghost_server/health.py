"""Ghost's daily health check: what's quietly broken, before you find out the hard way.

Every morning (HEALTH_TIME, default 08:00) Ghost looks over the things that fail silently —
Home Assistant, Spotify, the cameras, device batteries, Ghost's own devices and room screens,
the nightly backup, disk space, the AI brain — and sends one notification listing only what's
wrong. Nothing wrong: no message. "Is everything working?" runs the same check on demand, and
the admin page shows it at /admin/api/health.

In between, watch() looks every two minutes at the things that should never stop: Home Assistant,
the cameras, the tablets and room screens, Frigate and the disk. Something that has been down for
ten minutes sends one message, and one more when it's back. What drops out overnight, or in Do Not
Disturb, waits for the morning unless it's Home Assistant itself. The apps show the whole picture
from /api/v1/house-health.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import shutil
import threading
import time
from pathlib import Path

from . import config, store

LOW_BATTERY = 20            # %
OFFLINE_AFTER = 6 * 3600    # a Ghost device not seen for this long counts as offline
BACKUP_STALE = 2 * 86400    # the nightly backup writes its stamp; older than this = not running
LOW_DISK = 0.10             # free share of the data disk
ALWAYS_ON = {"tablet", "room"}   # kinds that never leave the house; phones and PCs come and go
WATCH_EVERY = 120
DOWN_FOR = 600              # out this long before it's worth a message
SILENT_FOR = 300            # a tablet or room screen checks in every minute or so
SAME_AGAIN = 6 * 3600       # something that keeps dropping out is mentioned once in this long
NIGHT = (22, 7)             # these hours wait for the morning


def _check(name: str, ok: bool, detail: str, fix: str = "", items: list | None = None) -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail, "fix": fix, **({"items": items} if items else {})}


def _names(items: list[str], n: int = 4) -> str:
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def _entity_name(s: dict) -> str:
    return str((s.get("attributes") or {}).get("friendly_name") or s["entity_id"])


def _cameras(states: list) -> list[dict]:
    return [s for s in states if s["entity_id"].startswith("camera.") and "map" not in s["entity_id"]]


def check_home_assistant(states: list | None, error: str) -> list[dict]:
    if not store.get("ha_token"):
        return [_check("Home Assistant", True, "not set up")]
    if states is None:
        return [_check("Home Assistant", False, f"Ghost can't reach Home Assistant ({error or 'no answer'}).",
                       "Check Home Assistant is running on the AI PC (port 8123).")]
    out = [_check("Home Assistant", True, f"{len(states)} entities")]

    name = _entity_name
    every = _cameras(states)
    cams = [name(s) for s in every if s.get("state") == "unavailable"]
    out.append(_check("Cameras", not cams, f"Not responding: {_names(cams)}." if cams else "all responding",
                      "Check their power and Wi-Fi, or restart the Reolink hub." if cams else "",
                      [{"name": name(s), "ok": s.get("state") != "unavailable",
                        "detail": "not responding" if s.get("state") == "unavailable" else "working"} for s in every]))
    from . import battery
    low = []
    for s in states:
        a = s.get("attributes") or {}
        if a.get("device_class") != "battery" or not s["entity_id"].startswith("sensor.") or battery.ignored(s):
            continue
        try:
            level = float(s.get("state"))
        except (TypeError, ValueError):
            continue
        if level < LOW_BATTERY:
            low.append(f"{name(s).replace(' Battery', '').replace(' battery', '')} {round(level)}%")
    out.append(_check("Batteries", not low, f"Low: {_names(low)}." if low else "all fine",
                      "Charge or replace them." if low else ""))
    taps = [name(s) for s in states if s["entity_id"].startswith(("valve.", "lock.")) and s.get("state") == "unavailable"]
    if taps:
        out.append(_check("Taps and locks", False, f"Not responding: {_names(taps)}.", "Check the device's battery and Wi-Fi."))
    return out


def check_spotify() -> list[dict]:
    from . import spotify
    try:
        if not spotify.connected():
            return [_check("Spotify", bool(not store.get("spotify_client_id")), "not connected",
                           "Press Connect Spotify on the admin page.")]
        if not spotify.can_save():
            return [_check("Spotify", False, "connected, but can't like songs or add to playlists",
                           "Press Connect Spotify again on the admin page.")]
    except Exception as e:  # noqa: BLE001
        return [_check("Spotify", False, f"Spotify isn't answering ({type(e).__name__}).", "Reconnect Spotify on the admin page.")]
    return [_check("Spotify", True, "connected")]


def check_devices(now: float, online: set[str]) -> list[dict]:
    """A tablet or room screen should always be there. A phone or PC only counts once it's been gone for hours."""
    gone, items = [], []
    for d in store.devices():
        if not d.get("approved", 1) or d.get("kind") == "manager":      # the Ghost PC app: only there while it's open
            continue
        name, seen = str(d.get("name") or d["id"]), float(d.get("last_seen") or 0)
        here = d["id"] in online or (seen and now - seen < SILENT_FOR)
        away = f"last seen {_ago(now - seen)} ago" if seen else "never connected"
        lost = not here and bool(seen) and now - seen > (DOWN_FOR if d.get("kind") in ALWAYS_ON else OFFLINE_AFTER)
        items.append({"name": name, "ok": not lost, "detail": "connected" if here else away})
        if lost:
            gone.append(f"{name} ({away})")
    return [_check("Ghost devices", not gone, f"Offline: {_names(gone)}." if gone else "all here",
                   "Check they're powered on and on Wi-Fi." if gone else "", items)]


def check_frigate() -> list[dict]:
    from . import frigate
    if not frigate.enabled():
        return []
    ok = frigate.healthy()
    return [_check("Camera detection", ok, "Frigate is watching" if ok else "Frigate isn't sending anything.",
                   "" if ok else "On the AI PC: cd /opt/ghost && sudo docker compose restart frigate")]


def check_backup(now: float, stamp: Path | None = None) -> list[dict]:
    stamp = stamp or (config.DATA_DIR / "last_backup")
    try:
        at = float(stamp.read_text().strip())
    except (OSError, ValueError):
        return [_check("Backups", False, "Nightly backups aren't switched on.",
                       "On the AI PC run: sudo bash /opt/ghost/src/tools_build/backup.sh install")]
    if now - at > BACKUP_STALE:
        return [_check("Backups", False, f"The last backup was {_ago(now - at)} ago.",
                       "On the AI PC run: sudo bash /opt/ghost/src/tools_build/backup.sh list")]
    return [_check("Backups", True, f"last one {_ago(now - at)} ago")]


def check_disk(path: Path | None = None) -> list[dict]:
    try:
        u = shutil.disk_usage(path or config.DATA_DIR)
    except OSError:
        return []
    free = u.free / u.total if u.total else 1
    return [_check("Disk space", free >= LOW_DISK, f"{free:.0%} free ({u.free / 1e9:.0f} GB)",
                   "" if free >= LOW_DISK else "Clear old recordings or downloads on the AI PC.")]


def check_brain() -> list[dict]:
    from .claude import status
    s = status()
    fix = ("Top up Claude's credit at console.anthropic.com → Billing." if s["out_of_credit"] else
           "Check the AI PC's internet connection and the Anthropic key.")
    return [_check("AI brain", s["answering"],
                   "online" if s["answering"] else f"Claude isn't answering: {s['error'][:120]}",
                   "" if s["answering"] else fix)]


def check_offline() -> list[dict]:
    """Would "turn off the lights" still work with the internet down?"""
    from . import local_commands, net, pc_speech
    out = [] if net.up() else [_check("Internet", False, "The internet is down.", "Check the modem and router.")]
    if not local_commands.available():
        return out
    got = asyncio.run(pc_speech.probe())
    bad = [k for k, v in got.items() if v != "ok"]
    return out + [_check("Without internet", not bad, "simple voice commands would still work" if not bad else
                         f"{' and '.join(b.capitalize() for b in bad)} isn't answering, so voice commands would stop if the internet went down.",
                         "On the AI PC: cd /opt/ghost && sudo docker compose up -d whisper piper" if bad else "")]


def _ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h"
    return f"{s // 86400} days"


def check_eyes() -> list[dict]:
    from . import eyes
    if not eyes.needed():
        return []
    err = eyes.last["error"]
    return [_check("Camera pictures on this PC", not err, err or eyes.model(), "On the AI PC: sudo docker start ollama" if err else "")]


def check_local_brain() -> list[dict]:
    from . import local_brain
    if not local_brain.needed():
        return []
    ok = local_brain.ready()
    return [_check("Thinking on this PC", ok, local_brain.model() if ok else local_brain._seen["why"] + " Claude is answering for those devices.",
                   "" if ok else "On the AI PC: sudo docker start ghost-brain")] + _check_pc_speech()


def _check_pc_speech() -> list[dict]:
    """The better hearing and voice fall back quietly, so a slow evening would otherwise be the only sign."""
    from . import pc_speech
    out = []
    for key, name, box in (("ears_url", "Hearing on the graphics card", "ghost-ears"), ("kokoro_url", "Voice on the graphics card", "ghost-voice")):
        if str(store.get(key) or "").strip():
            at, why = pc_speech.failed.get(key, (0.0, ""))
            bad = time.time() - at < 1800
            out.append(_check(name, not bad, f"It failed {_ago(time.time() - at)} ago ({why}). The slower one took over." if bad else "Working",
                              f"On the AI PC: sudo docker restart {box}" if bad else ""))
    return out


def check_voice() -> list[dict]:
    """Google retires voice models. Ghost moves on by himself, but it should be known."""
    from . import live
    if not live._usable_key():
        return []
    chosen = live._plain(store.get("gemini_live_model"))
    if chosen in live._gone:
        return [_check("Ghost's voice", False, f"Google has retired {chosen}, so Ghost now talks with {live.model_for()}.",
                       "On the admin page, press \"Use the new voice everywhere\".")]
    return [_check("Ghost's voice", True, chosen)]


def check_quiet() -> list[dict]:
    """House quiet mode switched on with no end is easy to forget, and it holds back everything but the doorbell and alarms."""
    from . import quiet
    if quiet.state("house")["until"] != -1:
        return []
    return [_check("Do Not Disturb", False, "House quiet mode is on until you turn it off, so visitors and messages aren't announced.",
                   "Say \"turn off house quiet mode\".")]


def run() -> list[dict]:
    """Every check, worst first."""
    from .hub import hub
    states, error = None, ""
    if store.get("ha_token"):
        try:
            from .tools.home import _states
            states = _states()
        except Exception as e:  # noqa: BLE001
            error = type(e).__name__
    now = time.time()
    out = (check_home_assistant(states, error) + check_spotify() + check_devices(now, set(hub.conns))
           + check_quiet() + check_voice() + check_eyes() + check_local_brain() + check_frigate() + check_backup(now) + check_disk() + check_brain() + check_offline())
    return sorted(out, key=lambda c: c["ok"])


def problems(checks: list[dict]) -> list[dict]:
    return [c for c in checks if not c["ok"]]


def summary(checks: list[dict]) -> str:
    bad = problems(checks)
    if not bad:
        return "Everything's working: " + ", ".join(c["name"] for c in checks) + "."
    return (f"{len(bad)} thing{'s' if len(bad) > 1 else ''} need{'' if len(bad) > 1 else 's'} a look. "
            + " ".join(f"{c['name']}: {c['detail']}" + (f" Fix: {c['fix']}" if c["fix"] else "") for c in bad))


def due(now: dt.datetime, last: str) -> bool:
    if store.get("health_check") is False:
        return False
    hh, _, mm = str(store.get("health_time") or "08:00").partition(":")
    try:
        at = now.replace(hour=int(hh), minute=int(mm or 0), second=0, microsecond=0)
    except ValueError:
        return False
    return now >= at and last != now.date().isoformat()


# ── between the daily checks ─────────────────────────────────────────────────
def outages(states: list | None, now: float, online: set[str]) -> dict[str, str]:
    """What's out right now, that never should be: {key: what to call it}. If Home Assistant is out, its cameras aren't
    listed as well: they come back with it."""
    out: dict[str, str] = {}
    if store.get("ha_token"):
        if states is None:
            out["ha"] = "Home Assistant"
        else:
            out.update({s["entity_id"]: _entity_name(s) for s in _cameras(states) if s.get("state") == "unavailable"})
    for d in store.devices():
        seen = float(d.get("last_seen") or 0)
        if d.get("approved", 1) and d.get("kind") in ALWAYS_ON and d["id"] not in online and seen and now - seen > SILENT_FOR:
            out["device:" + d["id"]] = str(d.get("name") or d["id"])
    if any(not c["ok"] for c in check_frigate()):
        out["frigate"] = "camera detection (Frigate)"
    if any(not c["ok"] for c in check_disk()):
        out["disk"] = "disk space on the AI PC"
    return out


class Watch:
    """Turns "it's out" and "it's back" into as few messages as possible. What has been said survives a restart, so an
    update doesn't announce the same broken camera again."""

    def __init__(self) -> None:
        self.since: dict[str, float] = {}

    def step(self, out: dict[str, str], now: float, hold: bool, blind: set[str] = frozenset()) -> list[str]:
        """[hold]: only Home Assistant may speak. [blind]: keys nobody can judge right now, so they're neither out nor back."""
        told: dict = dict(store.get("health_told") or {})
        before = {k: dict(v) for k, v in told.items()}
        for k in list(self.since):
            if k not in out and k not in blind:
                del self.since[k]
        for k in out:
            self.since.setdefault(k, now)
        new = [k for k in out if now - self.since[k] >= DOWN_FOR and not (told.get(k) or {}).get("out")
               and now - float((told.get(k) or {}).get("at") or 0) >= SAME_AGAIN and (k == "ha" or not hold)]
        # Back only counts once it has been said to be out, and not in the night either.
        back = [k for k, v in told.items() if v.get("out") and k not in out and k not in blind and (k == "ha" or not hold)]
        msgs = []
        if new:
            for k in new:
                told[k] = {"out": True, "at": now, "name": out[k]}
            low = "disk" in new
            stopped = [out[k] for k in new if k != "disk"]
            if stopped:
                msgs.append(f"{_names(stopped)} {'has' if len(stopped) == 1 else 'have'} stopped responding.")
            if low:
                msgs.append("The AI PC is running out of disk space.")
        if back:
            names = [str(told[k].get("name") or k) for k in back if k != "disk"]
            for k in back:
                told[k]["out"] = False
            if names:
                msgs.append(f"{_names(names)} {'is' if len(names) == 1 else 'are'} working again.")
        for k in [k for k, v in told.items() if not v.get("out") and now - float(v.get("at") or 0) > SAME_AGAIN]:
            del told[k]
        if told != before:
            store.put("health_told", told)
        return msgs


def held(now: dt.datetime) -> bool:
    from . import quiet
    return now.hour >= NIGHT[0] or now.hour < NIGHT[1] or quiet.device_quiet("phone")


watching = Watch()


def watch_once(now: dt.datetime) -> list[str]:
    from .hub import hub
    states = None
    if store.get("ha_token"):
        try:
            from .tools.home import _states
            states = _states()
        except Exception:  # noqa: BLE001 — that's the outage
            pass
    out = outages(states, time.time(), set(hub.conns))
    blind = {k for k in (store.get("health_told") or {}) if k.startswith("camera.")} | \
        {k for k in watching.since if k.startswith("camera.")} if "ha" in out else set()
    return watching.step(out, time.time(), held(now), blind)


# ── for the apps ─────────────────────────────────────────────────────────────
_report_lock = threading.Lock()


def report(max_age: float = 60) -> dict:
    """The latest full check, at most [max_age] seconds old, for the Health page. One check at a time however many ask."""
    with _report_lock:
        last = store.get("health_report") or {}
        if not last.get("checks") or not 0 <= time.time() - float(last.get("at") or 0) <= max_age:
            last = {"at": time.time(), "checks": run()}
            store.put("health_report", last)
    return {"at": last["at"], "checks": last["checks"], "problems": len(problems(last["checks"]))}


def headline() -> dict:
    """For the Home tile: how many things are out, from what's already known. Never runs a check itself."""
    told = [str(v.get("name") or "") for v in (store.get("health_told") or {}).values() if v.get("out")]
    return {"problems": len(told), "first": told[0] if told else ""}


async def health_loop() -> None:
    from .morning import _now
    from .security import notify
    await asyncio.sleep(120)                         # let devices reconnect after a restart
    watched = 0.0
    while True:
        try:
            now = _now()
            if due(now, str(store.get("health_last") or "")):
                store.put("health_last", now.date().isoformat())
                checks = await asyncio.to_thread(run)
                store.put("health_report", {"at": time.time(), "checks": checks})
                if problems(checks):
                    notify(summary(checks), title="Ghost daily check", data={"level": "health", "urgent": False})
            if store.get("health_watch") is not False and time.monotonic() - watched >= WATCH_EVERY:
                watched = time.monotonic()
                msgs = await asyncio.to_thread(watch_once, now)
                if msgs:
                    notify(" ".join(msgs), title="Ghost health", data={"level": "health", "urgent": False})
        except Exception as e:  # noqa: BLE001 — keep the loop alive
            print(f"[Ghost Server] health check: {type(e).__name__}: {e}")
        await asyncio.sleep(60)
