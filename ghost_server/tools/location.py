"""Where is everyone? — family locations from Home Assistant, with a live map."""
from __future__ import annotations

from . import Ctx, tool
from .. import store, tracking
from ..hub import find_device, hub


def _show(path: str, title: str, want: str, ctx: Ctx) -> str:
    """Open the live map on a screen. Returns a short note for Ghost to say (or '')."""
    dev = find_device(want) if want else {"id": ctx.device_id, "name": ctx.device_name}
    if not dev or not dev.get("id") or not hub.is_online(dev["id"]):
        return f" ({want or 'This device'} isn't connected, so I couldn't open the map.)" if want else ""
    caps = {c.get("name") for c in hub.conns[dev["id"]].capabilities}
    if "open_camera_view" in caps:
        res = hub.call_sync(dev["id"], "open_camera_view", {"path": path, "title": title}, timeout=8)
    elif "open_link" in caps:
        res = hub.call_sync(dev["id"], "open_link", {"url": path}, timeout=8)
    else:
        return ""                     # e.g. a room speaker: the spoken answer is enough
    return f" The live map is open on {dev['name']}." if res.get("ok") else ""


@tool("where_is", """Where a family member is right now, from their phone's location in Home Assistant —
"where's Alex?", "is Jane still at work?", "how far away is Alex?", "show me where Alex is", "open the map" or "show the family map" (person = everyone). Says the place,
whether they're moving, distance and driving time home, and opens a LIVE map on the screen (their dot moves in
real time, with an Open in Google Maps button). person = a name, or "everyone". device = another screen to show
the map on (empty = this device). show_map = false for a quick spoken answer only.""",
      {"type": "OBJECT", "properties": {
          "person": {"type": "STRING", "description": "Name, e.g. Alex, or 'everyone'"},
          "device": {"type": "STRING", "description": "Optional: which screen shows the map"},
          "show_map": {"type": "BOOLEAN", "description": "Open the live map (default true)"}},
       "required": ["person"]})
def where_is(args: dict, ctx: Ctx) -> str:
    if not store.get("tracking_enabled"):
        return "Location sharing is turned off in Ghost's settings."
    states = tracking._ha("GET", "/api/states").json()
    want = str(args.get("person") or "").strip()
    if want.lower() in ("", "everyone", "everybody", "all", "the family", "family", "map", "the map", "family map", "the family map"):
        ps = tracking.people(states)
        if not ps:
            return "Nobody is set up in Home Assistant yet — add people (Settings → People) and the Home Assistant app on their phones."
        text = "\n".join(tracking.describe(tracking.snapshot(p, states)) for p in ps)
        if args.get("show_map", True) is not False:
            from .. import access, family
            store.add_event(ctx.device_id, "location_viewed", {"person": "everyone", "by": ctx.device_name})
            tok = tracking.issue(family.NOW_ONLY if access.limited(ctx.device_id) else family.EVERYONE, ctx.device_name)
            text += _show("/family/" + tok, "Family", str(args.get("device") or "").strip(), ctx)
        return text
    p = tracking.find_person(want, states)
    if not p:
        names = ", ".join(str(x["attributes"].get("friendly_name") or x["entity_id"]) for x in tracking.people(states))
        return f"I don't know anyone called {want}. If it's a place and not a person, call show_place." + (f" People I can find: {names}." if names else "")
    snap = tracking.snapshot(p, states)
    store.add_event(ctx.device_id, "location_viewed", {"person": snap["name"], "by": ctx.device_name})
    text = tracking.describe(snap)
    if args.get("show_map", True) is not False and snap["lat"] is not None:
        tracking.ping(p, every=0)                # ask the phone for a fresh fix straight away
        path = "/track/" + tracking.issue(p["entity_id"], ctx.device_name)
        text += _show(path, f"{snap['name']} · live", str(args.get("device") or "").strip(), ctx)
    return text


@tool("show_place", """Show any place on a map on the screen: a shop, business, address, landmark, suburb, city or country, or the
nearest one of something — "show me Luna Park on a map", "where's Bunnings?", "find the nearest petrol station", "how far is
Bendigo?". Says where it is and how far from home, and opens a map with a pin, the drive and a Directions button. Always use
this for a place: never a page or another app. For where a PERSON is, or "the map" with no place named, use where_is. If they
want a location shown and haven't said which, ask. place = what they asked for with any suburb or town they said.""",
      {"type": "OBJECT", "properties": {
          "place": {"type": "STRING", "description": "The place, e.g. 'Bunnings Broadmeadows', 'petrol station' or 'Eiffel Tower'"},
          "device": {"type": "STRING", "description": "Optional: which screen shows the map"}},
       "required": ["place"]})
def show_place(args: dict, ctx: Ctx) -> str:
    from .. import places
    want = str(args.get("place") or "").strip()
    if len(places.tidy(want)) < 2:
        return "Which place? Ask them."
    try:
        found = places.find(want)
    except Exception as e:  # noqa: BLE001 — the map service or Home Assistant didn't answer
        return f"The place search didn't answer just now ({type(e).__name__}), so no map was opened. Say so."
    if not found:
        return f"I couldn't find {want} on the map, so nothing was opened. Ask for the suburb or street."
    best = found[0]
    text = f"{best['name']}, {best['where']}" + (f", {best['km']:g} km from home in a straight line" if best.get("km") else "") + "."
    if len(found) > 1:
        text += " Others found: " + "; ".join(f"{p['name']}, {p['where']}" + (f" ({p['km']:g} km)" if "km" in p else "") for p in found[1:4]) + "."
    shown = _show("/family/" + places.issue(found, ctx.device_name), best["name"], str(args.get("device") or "").strip(), ctx)
    return text + shown.replace("live map", "map")


@tool("seen_today", """What happened at home today, as a timeline: who left and got home, who the cameras saw (faces
and family cars by name, number plates), doorbell presses, call buttons, Guard mode's alerts and the alarm going
on and off — "what happened today?", "who came by?", "has anyone been at the door?", "when did Jane get home?".
Speaks a short summary and opens the full timeline (with pictures) on this screen, or on device. show = false to
only speak it.""",
      {"type": "OBJECT", "properties": {
          "device": {"type": "STRING", "description": "Optional: which screen shows the timeline"},
          "show": {"type": "BOOLEAN", "description": "Open the timeline page (default true)"}}})
def seen_today(args: dict, ctx: Ctx) -> str:
    from .. import today
    items = today.gather()
    text = today.summary(items)
    if args.get("show", True) is not False:
        text += _show("/cam/" + today.issue(), "Seen today", str(args.get("device") or "").strip(), ctx) \
            .replace("live map", "timeline")
    return text


@tool("camera_history", """Answer questions about what happened at home over the last few days, from the cameras and
Home Assistant: "did a parcel come today?", "when did the car leave yesterday?", "was anyone at the door while we
were out?", "has the dog been in the front yard?", "did the smoke alarm go off?". Returns a timeline (oldest first)
to answer from — strangers, family faces, cars and plates, parcels, dogs and cats, sounds, doorbell presses, the
alarm and who came and went. days: 1 = today (up to 7). about: everything, family, people, cars, parcels, pets,
sounds, door or alarm. Answer the question in a sentence or two; don't read the list out.""",
      {"type": "OBJECT", "properties": {
          "days": {"type": "INTEGER", "description": "How many days back, today = 1 (max 7)"},
          "about": {"type": "STRING", "description": "everything | family | people | cars | parcels | pets | sounds | door | alarm"}}})
def camera_history(args: dict, ctx: Ctx) -> str:
    from .. import today
    try:
        return today.history(int(args.get("days") or 1), str(args.get("about") or "everything"))
    except (TypeError, ValueError):
        return today.history(1, "everything")


@tool("home_summary", """The evening home summary (what happened today, the alarm, who's home, low batteries and
sensors that stopped reporting), sent to the owner's phone each evening. action: now (say it now), set_time
(with time "HH:MM", 24-hour, house time), off, on, status.""",
      {"type": "OBJECT", "properties": {
          "action": {"type": "STRING", "description": "now | set_time | off | on | status"},
          "time": {"type": "STRING", "description": "With set_time: HH:MM, e.g. 21:00"}}, "required": ["action"]})
def home_summary(args: dict, ctx: Ctx) -> str:
    import re
    from .. import access, daily, store, today
    act = str(args.get("action") or "now").lower()
    if act == "now":
        from .. import alarm
        return daily.compose(alarm._ha_states(), today.gather())
    if act in ("set_time", "off", "on") and access.enabled() and access.role(ctx.device_id) != "owner":
        return "Only the owner's devices can change the evening summary."
    if act == "set_time":
        t = str(args.get("time") or "").strip()
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", t):
            return "Give the time as HH:MM, like 21:00."
        store.put(daily.TIME, t)
        store.put(daily.ON, "on")
        return f"The home summary will come to your phone at {t} each evening."
    if act in ("off", "on"):
        store.put(daily.ON, act)
        return "The evening home summary is " + ("off." if act == "off" else f"on, at {'%d:%02d' % daily.at_time()}.")
    on = str(store.get(daily.ON) if store.get(daily.ON) is not None else "on").lower() not in ("off", "0", "false", "no")
    return f"The evening summary is {'on, at %d:%02d' % daily.at_time() if on else 'off'}."
