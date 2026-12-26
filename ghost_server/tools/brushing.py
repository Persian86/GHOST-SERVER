"""Toothbrush mode on a tablet (brushing.py)."""
from __future__ import annotations

from . import Ctx, tool


@tool("toothbrush_mode", """Two minutes of brushing teeth along with Ghost: he brushes on the tablet's screen, a song
plays and a sticker is earned at the end. Use for 'toothbrush mode', 'time to brush my teeth', 'start the toothbrush
timer', 'brush teeth with me'. It has its own two-minute timer, so never set one as well. action='progress' answers
'how many stickers do I have?' or 'have I brushed my teeth?'. screen = a tablet's name when they name one; leave it
empty for this one.""",
      {"type": "OBJECT", "properties": {
          "action": {"type": "STRING", "description": "start (default) | progress"},
          "screen": {"type": "STRING", "description": "Optional: which tablet"}}})
def toothbrush_mode(args: dict, ctx: Ctx) -> str:
    from .. import access, brushing, store
    from ..hub import find_device, hub
    if str(args.get("action") or "").lower().startswith(("prog", "stat", "stick")):
        return brushing.spoken()
    can = lambda did: hub.is_online(did) and "open_brushing" in {c.get("name") for c in hub.conns[did].capabilities}
    want = str(args.get("screen") or "").strip()
    here = access.parent(ctx.device_id)
    if want:
        dev = find_device(want)
        if not dev:
            return f"No connected tablet is called {want}."
        did = dev["id"]
    elif here and can(here):
        did = here
    else:
        ready = [d for d in store.devices() if can(d["id"])]
        if not ready:
            return "Toothbrush mode needs a Ghost tablet that's switched on and up to date, and none is connected."
        if len(ready) > 1:
            return "Which screen? " + " or ".join(d["name"] for d in ready) + "."
        did = ready[0]["id"]
    row = store.device(did)
    if not can(did):
        return f"{row['name']} can't do toothbrush mode yet. Its Ghost app needs an update."
    res = hub.call_sync(did, "open_brushing", {"path": "/brush/" + brushing.issue(), "start": True}, timeout=8)
    if not res.get("ok"):
        return f"{row['name']} couldn't open it: {res.get('error', 'no answer')}"
    return f"Toothbrush mode is starting on {row['name']}. Toothpaste on!"
