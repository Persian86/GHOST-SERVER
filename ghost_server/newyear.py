"""New Year's Eve: Ghost counts down to midnight on the tablets, then fireworks.

It opens by itself at five to midnight on 31 December, on the same kind of private page as Toothbrush mode
(brushing.py), and can be asked for at any time: "start the New Year countdown now" is a one-minute one, for
anybody who'll be asleep by midnight.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import time

from . import quiet, store

EARLY = 300                 # opens this long before midnight
SHORT = 60                  # the "do it now" countdown
AFTER = 900                 # how long the page may stay open afterwards
_shown: set[tuple[int, str]] = set()          # (year, device) already opened by itself


def midnight(now: float | None = None) -> float:
    """The next New Year's midnight here."""
    here = quiet._local(time.time() if now is None else now)
    return dt.datetime(here.year + 1, 1, 1, tzinfo=quiet._tz()).timestamp()


def year(now: float | None = None) -> int:
    """The year being welcomed in, also when it's asked for again just after midnight."""
    return (quiet._local(time.time() if now is None else now) + dt.timedelta(days=180)).year


def can_show(did: str) -> bool:
    from .hub import hub
    return hub.is_online(did) and "open_brushing" in {c.get("name") for c in hub.conns[did].capabilities}


def bedroom(d: dict) -> bool:
    """By its name, or because it runs the bedroom hub's own app, whatever it's called."""
    from . import app_updates
    seen = (store.get(app_updates.SEEN) or {}).get(d["id"]) or {}
    return "bed" in d["name"].lower() or "bedroom" in str(seen.get("package") or "")


def screens() -> list[dict]:
    """The tablets it opens on by itself: the ones named on the admin page, or all but the bedrooms."""
    named = [n.strip().lower() for n in str(store.get("newyear_screens") or "").split(",") if n.strip()]
    return [d for d in store.devices() if can_show(d["id"])
            and (d["name"].strip().lower() in named if named else not bedroom(d))]


def start(did: str, at: float) -> dict:
    """Open the countdown to [at] on this tablet. Silent if the house or the tablet is in quiet mode."""
    from . import brushing
    from .hub import hub
    row, now = store.device(did), time.time()
    sound = not quiet.device_quiet(row["kind"], now, row["name"])
    tok = brushing.issue(party={"at": at, "year": year(now), "sound": sound}, until=at + AFTER)
    return hub.call_sync(did, "open_brushing", {"path": "/brush/" + tok, "start": True}, timeout=8)


def due(now: float | None = None) -> list[dict]:
    """The tablets it should open on right now."""
    now = time.time() if now is None else now
    left = midnight(now) - now
    if not store.get("newyear_auto") or not 20 < left <= EARLY:
        return []
    return [d for d in screens() if (year(now), d["id"]) not in _shown]


def tick() -> None:
    for d in due():
        now = time.time()
        if start(d["id"], midnight(now)).get("ok"):          # if not, it's tried again in a few seconds
            _shown.add((year(now), d["id"]))


async def loop(every: float = 10) -> None:
    while True:
        try:
            await asyncio.to_thread(tick)
        except Exception as e:  # noqa: BLE001
            print(f"[Ghost Server] New Year: {type(e).__name__}")
        await asyncio.sleep(every)
