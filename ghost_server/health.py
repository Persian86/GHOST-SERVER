"""Ghost's daily health check: what's quietly broken, before you find out the hard way.

Every morning (HEALTH_TIME, default 08:00) Ghost looks over the things that fail silently —
Home Assistant, Spotify, the cameras, device batteries, Ghost's own devices and room screens,
the nightly backup, disk space, the AI brain — and sends one notification listing only what's
wrong. Nothing wrong: no message. "Is everything working?" runs the same check on demand, and
the admin page shows it at /admin/api/health.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import shutil
import time
from pathlib import Path

from . import config, store

LOW_BATTERY = 20            # %
OFFLINE_AFTER = 6 * 3600    # a Ghost device not seen for this long counts as offline
BACKUP_STALE = 2 * 86400    # the nightly backup writes its stamp; older than this = not running
LOW_DISK = 0.10             # free share of the data disk


def _check(name: str, ok: bool, detail: str, fix: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail, "fix": fix}


def _names(items: list[str], n: int = 4) -> str:
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def check_home_assistant(states: list | None, error: str) -> list[dict]:
    if not store.get("ha_token"):
        return [_check("Home Assistant", True, "not set up")]
    if states is None:
        return [_check("Home Assistant", False, f"Ghost can't reach Home Assistant ({error or 'no answer'}).",
                       "Check Home Assistant is running on the AI PC (port 8123).")]
    out = [_check("Home Assistant", True, f"{len(states)} entities")]

    def name(s):
        return str((s.get("attributes") or {}).get("friendly_name") or s["entity_id"])
    cams = [name(s) for s in states if s["entity_id"].startswith("camera.") and s.get("state") == "unavailable"
            and "map" not in s["entity_id"]]
    out.append(_check("Cameras", not cams, f"Not responding: {_names(cams)}." if cams else "all responding",
                      "Check their power and Wi-Fi, or restart the Reolink hub." if cams else ""))
    low = []
    for s in states:
        a = s.get("attributes") or {}
        if a.get("device_class") != "battery" or not s["entity_id"].startswith("sensor."):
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
    gone = []
    for d in store.devices():
        if not d.get("approved", 1) or d["id"] in online:
            continue
        seen = float(d.get("last_seen") or 0)
        if seen and now - seen > OFFLINE_AFTER:
            gone.append(f"{d.get('name') or d['id']} (last seen {_ago(now - seen)})")
    return [_check("Ghost devices", not gone, f"Offline: {_names(gone)}." if gone else "all online",
                   "Check they're powered on and on Wi-Fi." if gone else "")]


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
           + check_backup(now) + check_disk() + check_brain() + check_offline())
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


async def health_loop() -> None:
    from .morning import _now
    from .security import notify
    await asyncio.sleep(120)                         # let devices reconnect after a restart
    while True:
        try:
            now = _now()
            if due(now, str(store.get("health_last") or "")):
                store.put("health_last", now.date().isoformat())
                checks = await asyncio.to_thread(run)
                store.put("health_report", {"at": time.time(), "checks": checks})
                if problems(checks):
                    notify(summary(checks), title="Ghost daily check", data={"level": "info", "urgent": False})
        except Exception as e:  # noqa: BLE001 — keep the loop alive
            print(f"[Ghost Server] health check: {type(e).__name__}: {e}")
        await asyncio.sleep(60)
