"""Toothbrush mode on a tablet (brushing.py)."""
from __future__ import annotations

from . import Ctx, tool


def pick(args: dict, ctx: Ctx, what: str) -> tuple[str, str]:
    """(tablet, "") or ("", why not): the one they named, else this one, else the only one there is."""
    from .. import access, newyear, store
    from ..hub import find_device
    can, want, here = newyear.can_show, str(args.get("screen") or "").strip(), access.parent(ctx.device_id)
    if want:
        dev = find_device(want)
        if not dev:
            return "", f"No connected tablet is called {want}."
        return (dev["id"], "") if can(dev["id"]) else ("", f"{dev['name']} can't do {what[0].lower() + what[1:] if what[0] == 'T' else what} yet. Its Ghost app needs an update.")
    if here and can(here):
        return here, ""
    ready = [d for d in store.devices() if can(d["id"])]
    if not ready:
        return "", f"{what} needs a Ghost tablet that's switched on and up to date, and none is connected."
    if len(ready) > 1:
        return "", "Which screen? " + " or ".join(d["name"] for d in ready) + "."
    return ready[0]["id"], ""


@tool("toothbrush_mode", """Two minutes of brushing teeth along with Ghost: he brushes on the tablet's screen, a song
plays and a sticker is earned at the end. Use for 'toothbrush mode', 'time to brush my teeth', 'start the toothbrush
timer', 'brush teeth with me'. It has its own two-minute timer, so never set one as well. action='progress' answers
'how many stickers do I have?' or 'have I brushed my teeth?'. screen = a tablet's name when they name one; leave it
empty for this one.""",
      {"type": "OBJECT", "properties": {
          "action": {"type": "STRING", "description": "start (default) | progress"},
          "screen": {"type": "STRING", "description": "Optional: which tablet"}}})
def toothbrush_mode(args: dict, ctx: Ctx) -> str:
    from .. import brushing, store
    from ..hub import hub
    if str(args.get("action") or "").lower().startswith(("prog", "stat", "stick")):
        return brushing.spoken()
    did, why = pick(args, ctx, "Toothbrush mode")
    if why:
        return why
    row = store.device(did)
    res = hub.call_sync(did, "open_brushing", {"path": "/brush/" + brushing.issue(), "start": True}, timeout=8)
    if not res.get("ok"):
        return f"{row['name']} couldn't open it: {res.get('error', 'no answer')}"
    return f"Toothbrush mode is starting on {row['name']}. Toothpaste on!"


@tool("new_year_countdown", """A New Year countdown with Ghost on a tablet's screen, then fireworks. when='midnight' counts down to
the real midnight on New Year's Eve; when='now' is a one-minute countdown straight away, for children who'll be asleep by then or a
practice run ('do the New Year countdown now', 'early countdown for the kids'). It also opens by itself just before midnight.""",
      {"type": "OBJECT", "properties": {
          "when": {"type": "STRING", "description": "midnight (default) | now"},
          "screen": {"type": "STRING", "description": "Optional: which tablet"}}})
def new_year_countdown(args: dict, ctx: Ctx) -> str:
    import time

    from .. import newyear, store
    now, soon = time.time(), str(args.get("when") or "").lower().startswith("now")
    if not soon and newyear.midnight(now) - now > 86400:
        return "New Year's Eve isn't today. Ask for the countdown 'now' to see it anyway."
    did, why = pick(args, ctx, "The New Year countdown")
    if why:
        return why
    res, name = newyear.start(did, now + newyear.SHORT + 4 if soon else newyear.midnight(now)), store.device(did)["name"]
    if not res.get("ok"):
        return f"{name} couldn't open it: {res.get('error', 'no answer')}"
    return f"The countdown is starting on {name}. One minute to go!" if soon else f"Counting down to midnight on {name}."
