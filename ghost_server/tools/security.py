"""Security camera tools: show a live feed on a device, or look and answer."""
from __future__ import annotations

import time

from . import Ctx, tool
from .. import cameras, door, store, watcher
from ..hub import find_device, hub


def _names(cams) -> str:
    return ", ".join(c.name for c in cams) or "none"


@tool("list_cameras", "The household's security cameras (from Home Assistant and the camera system).")
def list_cameras(args: dict, ctx: Ctx) -> str:
    cams = cameras.all_cameras()
    if not cams:
        return ("No cameras are set up. Add them in Home Assistant, or on the Ghost Server admin page "
                "under Security cameras.")
    return f"{len(cams)} cameras: {_names(cams)}"


@tool("show_camera", """Show a LIVE security camera feed on a screen — 'show me the driveway', 'pull up the
cameras' (for the doorbell / front door use show_doorbell), 'put the driveway on the kitchen tablet'. camera = a camera name, or 'all' for a grid of every camera.
device = where to show it (a device name like 'kitchen tablet', 'office PC'); leave empty for the device the user
is talking to.""",
      {"type": "OBJECT", "properties": {
          "camera": {"type": "STRING", "description": "Camera name, or 'all'"},
          "device": {"type": "STRING", "description": "Optional: which screen; empty = this device"}}})
def show_camera(args: dict, ctx: Ctx) -> str:
    all_cams = cameras.all_cameras()
    if not all_cams:
        return "No cameras are set up yet — add them in Home Assistant or on the Ghost Server admin page."
    cams = cameras.find(str(args.get("camera") or "all"), all_cams)
    if not cams:
        return f"No camera matches '{args.get('camera')}'. Cameras: {_names(all_cams)}."
    want = str(args.get("device") or "").strip()
    dev = find_device(want) if want else {"id": ctx.device_id, "name": ctx.device_name}
    if not dev or not dev.get("id"):
        return f"No online device matches '{want}'."
    if not hub.is_online(dev["id"]):
        return f"{dev['name']} isn't connected right now."
    caps = {c.get("name") for c in hub.conns[dev["id"]].capabilities}
    path = "/cam/" + cameras.issue(cams)
    title = cams[0].name if len(cams) == 1 else "Cameras"
    if "open_camera_view" in caps:
        res = hub.call_sync(dev["id"], "open_camera_view", {"path": path, "title": title,
                            "door": len(cams) == 1 and cams[0].id in {c.id for c in door.door_cameras()}})
    elif "open_link" in caps:
        res = hub.call_sync(dev["id"], "open_link", {"url": path})
    else:
        return f"{dev['name']} can't show camera feeds yet — update its Ghost app."
    if not res.get("ok"):
        return f"{dev['name']} couldn't open it: {res.get('error', 'no answer')}"
    what = cams[0].name if len(cams) == 1 else f"all {len(cams)} cameras"
    return f"Showing {what} live on {dev['name']}. ({res.get('result', 'opened')})"


@tool("check_camera", """Look through a security camera right now and answer a question about what it sees —
'is anyone at the front door?', 'is the car in the driveway?', 'did a parcel arrive?'. This is a ONE-OFF look at
this moment. To keep watching and be told later ('let me know if someone comes to the door'), use watch_camera.""",
      {"type": "OBJECT", "properties": {
          "camera": {"type": "STRING", "description": "Camera name"},
          "question": {"type": "STRING", "description": "What to look for"}},
       "required": ["camera"]})
def check_camera(args: dict, ctx: Ctx) -> str:
    all_cams = cameras.all_cameras()
    cams = cameras.find(str(args.get("camera") or ""), all_cams)
    if not cams:
        return f"No camera matches '{args.get('camera')}'. Cameras: {_names(all_cams)}."
    out = []
    for cam in cams[:4]:
        try:
            out.append(f"{cam.name}: {cameras.describe(cam, str(args.get('question') or ''))}")
        except Exception as e:  # noqa: BLE001
            out.append(f"{cam.name}: couldn't get a picture ({e})")
    return "\n".join(out)


def _notify_list(who: str, ctx: Ctx) -> list[str]:
    """me (default) = the asking device + every tablet; everyone = all devices; or one device by name."""
    w = (who or "me").strip().lower()
    devs = store.devices()
    if w in ("everyone", "all", "house", "everywhere"):
        return [d["id"] for d in devs]
    if w not in ("me", "", "here", "this device"):
        d = find_device(w, online_only=False)
        if d:
            return [d["id"]]
    ids = [ctx.device_id] if ctx.device_id else []
    return ids + [d["id"] for d in devs if d["kind"] == "tablet" and d["id"] not in ids]


@tool("watch_camera", """Keep watching a security camera and speak up when something happens — 'watch the front
door tonight', 'let me know if a car pulls into the driveway in the next hour', 'tell me when the parcel arrives'.
Ghost checks for movement every few seconds and only alerts for things worth knowing (people, cars, parcels,
animals — or what look_for says), on the asking device and the tablets. camera = name or 'all'.""",
      {"type": "OBJECT", "properties": {
          "camera": {"type": "STRING", "description": "Camera name, or 'all'"},
          "minutes": {"type": "NUMBER", "description": "How long to watch (default 60, max 720)"},
          "until": {"type": "STRING", "description": "Or watch until a time: '7am', '23:30', 'morning'"},
          "look_for": {"type": "STRING", "description": "Optional: what matters, e.g. 'a parcel', 'cars', 'the kids'"},
          "notify": {"type": "STRING", "description": "me (default: this device + tablets) | everyone | a device name"}},
       "required": ["camera"]})
def watch_camera(args: dict, ctx: Ctx) -> str:
    all_cams = cameras.all_cameras()
    if not all_cams:
        return "No cameras are set up yet — add them in Home Assistant or on the Ghost Server admin page."
    cams = cameras.find(str(args.get("camera") or ""), all_cams)
    if not cams:
        return f"No camera matches '{args.get('camera')}'. Cameras: {_names(all_cams)}."
    if not store.get("anthropic_api_key"):
        return "Watching needs Claude to look at the pictures — add the Anthropic key on the admin page first."
    mins = watcher.minutes_from(args)
    notify = _notify_list(str(args.get("notify") or "me"), ctx)
    started = [watcher.start(c, mins, str(args.get("look_for") or ""), notify, ctx.device_id) for c in cams[:6]]
    who = store.device(notify[0])["name"] if notify and store.device(notify[0]) else "this device"
    extra = f" and {len(notify) - 1} other device(s)" if len(notify) > 1 else ""
    names = ", ".join(w.cam.name for w in started)
    return (f"Watching {names} until {watcher.until_text(started[0].until)}"
            + (f", looking for {started[0].look_for}" if started[0].look_for else "")
            + f". Alerts go to {who}{extra}. Say 'stop watching' to end it.")


@tool("guard_mode", """Security Guard mode: Ghost watches every camera and reports anyone who isn't family,
following the same person from camera to camera. 'guard mode on', 'turn on the security guard', 'stand guard',
'guard mode off', 'is guard mode on?', 'who have you seen?'. It also turns on by itself when everyone leaves home
(Home Assistant locations) and off again when someone comes back. The night guard turns it on every night for the
chosen hours and cameras ('guard the outside every night from 11 till 6'). It also reports vehicles that pull up, and a parked car driving off.""",
      {"type": "OBJECT", "properties": {
          "action": {"type": "STRING", "description": "on | off | status | settings (only change the options below)"},
          "auto_away": {"type": "BOOLEAN", "description": "Optional: turn the 'on when everyone leaves' rule on or off"},
          "night": {"type": "BOOLEAN", "description": "Optional: turn the nightly guard on or off"},
          "night_start": {"type": "STRING", "description": "Optional: night guard start time, 24-hour HH:MM"},
          "night_end": {"type": "STRING", "description": "Optional: night guard end time, 24-hour HH:MM"},
          "vehicles": {"type": "BOOLEAN", "description": "Optional: report vehicles that pull up, on or off"},
          "leaving": {"type": "BOOLEAN", "description": "Optional: also with guard mode off, warn when a family car drives off and nobody's phone left with it"}},
       "required": ["action"]})
def guard_mode(args: dict, ctx: Ctx) -> str:
    from .. import guard
    changes = {k: args[k] for k in ("auto_away", "night", "night_start", "night_end", "vehicles", "leaving")
               if args.get(k) is not None}
    if changes:
        try:
            guard.save_settings(changes)
        except ValueError as e:
            return f"I couldn't change that: {e}."
    act = str(args.get("action") or "status").lower()
    who = (store.device(ctx.device_id)["name"] if ctx.device_id and store.device(ctx.device_id) else "voice")
    if act in ("on", "start", "enable"):
        if not cameras.all_cameras():
            return "There are no cameras set up for Guard mode yet."
        st = guard.start(who)
        return (f"Guard mode is on, watching {', '.join(st['cameras']) or 'no cameras'}. "
                "I'll report anyone I don't recognise and follow them across the cameras.")
    if act in ("off", "stop", "disable"):
        guard.stop(who)
        return "Guard mode is off."
    st = guard.state()
    s = guard.settings()
    auto = "on" if s["auto_away"] else "off"
    night = f"every night {s['night_start']} to {s['night_end']}" if s["night"] else "off"
    rules = (f"Turning on by itself when everyone leaves: {auto}. Night guard: {night}. "
             f"Vehicle alerts: {'on' if s['vehicles'] else 'off'}. "
             f"Family cars leaving are watched all day: {'yes' if s['vehicles'] and s['leaving'] else 'no'}.")
    if not st["on"]:
        return f"Guard mode is off. ({rules})"
    since = time.strftime("%I:%M %p", time.localtime(st["since"])).lstrip("0")
    seen = "; ".join(f"{p['description'] or 'someone unrecognised'} — " + " then ".join(p["route"]) for p in st["people"])
    cars = "; ".join(f"{v['description'] or 'a ' + v['kind']} at the {v['camera']}" for v in st.get("vehicles", []))
    why = {"away": " (everyone left)", "night": " (night guard)"}.get(st.get("reason", ""), "")
    return (f"Guard mode has been on since {since}{why}, watching {len(st['cameras'])} cameras. "
            + (f"Seen: {seen}. " if seen else "Nobody unrecognised so far. ")
            + (f"Vehicles: {cars}. " if cars else "") + rules)


@tool("stop_watching", "Stop watching a camera (or 'all').",
      {"type": "OBJECT", "properties": {"camera": {"type": "STRING", "description": "Camera name, or empty/'all'"}}})
def stop_watching(args: dict, ctx: Ctx) -> str:
    stopped = watcher.stop(str(args.get("camera") or ""))
    return f"Stopped watching {', '.join(stopped)}." if stopped else "I wasn't watching any camera."


@tool("camera_watch_status", "Which cameras Ghost is watching right now, until when, and what it has seen.")
def camera_watch_status(args: dict, ctx: Ctx) -> str:
    ws = list(watcher.WATCHES.values())
    if not ws:
        return "Not watching any cameras."
    lines = []
    for w in ws:
        seen = "; ".join(s for _, s in w.recent[-3:]) or "nothing to report yet"
        when = "always (front door watch)" if w.door else f"until {watcher.until_text(w.until)}"
        lines.append(f"{w.cam.name}: {when}, {w.alerts} alert(s) — {seen}"
                     + (f" (problem: {w.error})" if w.error else ""))
    return "\n".join(lines)


def _door_cam():
    """The front-door camera: the admin setting, else the doorbell camera by name/room."""
    from .. import door
    cams = door.door_cameras()
    if cams:
        return cams[0]
    name = cameras.front_door()
    hits = [c for c in cameras.all_cameras() if c.name == name] if name else []
    return hits[0] if hits else None


@tool("show_doorbell", """SHOW the doorbell / front-door camera live on a screen: 'show the doorbell', 'show me the
front door', 'who's at the door?' (to look), 'bring up the doorbell camera'. This only opens the picture; it NEVER
rings, announces or plays a chime. device = which screen (empty = the one being talked to).""",
      {"type": "OBJECT", "properties": {
          "device": {"type": "STRING", "description": "Optional: which screen; empty = this device"}}})
def show_doorbell(args: dict, ctx: Ctx) -> str:
    cam = _door_cam()
    if not cam:
        return "I can't find a doorbell or front-door camera — set it on the admin page (Front door)."
    return show_camera({"camera": cam.id, "device": args.get("device") or ""}, ctx)


@tool("speak_at_door", """SAY something out loud to the person at the front door, through the doorbell's speaker: 'tell
them I'm coming', 'ask them to leave it on the mat', 'say I'll be a minute'. message = the exact words the visitor should
hear, spoken to them ('I'll be there in a minute'), not a description. Only when the user asks for it. Never mention
whether anyone is home, or read out codes, names or private details unless the user said those exact words.""",
      {"type": "OBJECT", "properties": {
          "message": {"type": "STRING", "description": "The words to say to the visitor"}}, "required": ["message"]})
def speak_at_door(args: dict, ctx: Ctx) -> str:
    from .. import door_talk
    try:
        door_talk.say(str(args.get("message") or ""))
    except door_talk.DoorError as e:
        return str(e)
    return "Sent to the doorbell's speaker."


@tool("ring_doorbell", """RING the doorbell on purpose — ONLY when the user explicitly says 'ring the doorbell' or
'test the doorbell'. It does what a real press does: takes a picture at the front door and announces it on the
speakers and tablets. Never use this to show or check the doorbell (that's show_doorbell).""",
      {"type": "OBJECT", "properties": {}})
def ring_doorbell(args: dict, ctx: Ctx) -> str:
    from .. import door
    cam = _door_cam()
    if not cam:
        return "I can't find a doorbell or front-door camera — set it on the admin page (Front door)."
    return "Rang the doorbell: " + door.ring(cam, source="test")


@tool("front_door", """The front door's history and setup: who came to the door / what was delivered today ('who was
at the door today?', 'did a parcel come?'), or 'status'. To SEE the door use show_doorbell; to ring it on purpose use
ring_doorbell.""",
      {"type": "OBJECT", "properties": {
          "action": {"type": "STRING", "description": "history (default) | status"}}})
def front_door(args: dict, ctx: Ctx) -> str:
    from .. import door
    action = str(args.get("action") or "history").lower()
    cams = door.door_cameras()
    if action == "status":
        st = door.status()
        return (f"Door camera: {', '.join(st['cameras']) or 'not set'}. Doorbell: {', '.join(st['bells']) or 'not set'}. "
                f"Watching for visitors: {'yes' if st['watching'] else 'no'}. Announce: {st['announce']}.")
    items = door.history(8)
    if not items:
        return "Nobody's come to the door recently." if cams else \
            "No front-door camera is set up yet — pick it on the admin page (Front door)."
    return "\n".join(f"{time.strftime('%a %I:%M %p', time.localtime(i['at']))}: {i['summary']}" for i in items)
