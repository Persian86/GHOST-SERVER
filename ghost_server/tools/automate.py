"""Make, list and remove simple Home Assistant automations by asking Ghost (see automations.py)."""
from . import Ctx, tool
from .. import access, automations

_WHEN = {"type": "OBJECT", "properties": {
    "type": {"type": "STRING", "description": "time | sunset | sunrise | arrive | leave | everyone_leaves | first_home | device_on | device_off"},
    "at": {"type": "STRING", "description": "With time: HH:MM, 24-hour"},
    "offset_minutes": {"type": "INTEGER", "description": "With sunset/sunrise: minutes after (negative = before)"},
    "person": {"type": "STRING", "description": "With arrive/leave: whose phone"},
    "device": {"type": "STRING", "description": "With device_on/off: the device or sensor (e.g. front door sensor)"}},
    "required": ["type"]}
_STEP = {"type": "OBJECT", "properties": {
    "action": {"type": "STRING", "description": "turn_on | turn_off | toggle | scene"},
    "device": {"type": "STRING", "description": "The light, switch, fan, media player, climate or scene, as the user named it"},
    "brightness": {"type": "INTEGER", "description": "Optional, lights: 1–100 %"}},
    "required": ["action", "device"]}


@tool("make_automation", """Make a Home Assistant automation from what the user asked, e.g. "when I get home after
dark, turn on the porch light", "turn the fan off at 11 every night", "at sunset turn on the front lights and turn
them off after 4 hours". One trigger (when), optional conditions (only_if: after_dark, someone_home, nobody_home;
between "HH:MM-HH:MM"; days), and up to 6 steps that turn lights, switches, fans, media players or climate on or off
or set a scene. Locks, the alarm, garage doors and covers are not allowed. FIRST call with confirm false: it returns
the plan in plain words — read it to the user and ask. Only after they say yes, call again with the same details and
confirm true. Use the automations tool to list or remove them.""",
      {"type": "OBJECT", "properties": {
          "name": {"type": "STRING", "description": "Short name, e.g. Porch light when I get home"},
          "request": {"type": "STRING", "description": "What the user said, in their words"},
          "when": _WHEN,
          "only_if": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "after_dark | someone_home | nobody_home"},
          "between": {"type": "STRING", "description": "Optional time window, HH:MM-HH:MM"},
          "days": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Optional: mon … sun"},
          "steps": {"type": "ARRAY", "items": _STEP},
          "off_after_minutes": {"type": "INTEGER", "description": "Optional: turn what it switched on off again after this long"},
          "confirm": {"type": "BOOLEAN", "description": "true only after the user said yes to the plan"}},
       "required": ["name", "when", "steps"]})
def make_automation(args: dict, ctx: Ctx) -> str:
    from .home import _states
    try:
        cfg, plan, names = automations.build(
            _states(), args.get("when") or {}, list(args.get("steps") or []), list(args.get("only_if") or []),
            list(args.get("days") or []), str(args.get("between") or ""), int(args.get("off_after_minutes") or 0))
    except automations.Problem as e:
        return f"Can't make that automation: {e}"
    except (TypeError, ValueError):
        return "Can't make that automation: some of the details weren't numbers or names I could read."
    if args.get("confirm") is not True:
        return f"Plan: {plan} Read this to the user and ask if it's right; only then call again with confirm true."
    denial = access.authorize_action(ctx.device_id, "home_automation", {"plan": plan, "entities": sorted(set(names))})
    if denial:
        return denial
    name = str(args.get("name") or "Automation")
    try:
        automations.save(name, cfg, str(args.get("request") or plan))
    except Exception as e:  # noqa: BLE001
        return f"Home Assistant didn't save it: {e} (Ghost's Home Assistant token needs to belong to an admin user.)"
    return f"Done — saved in Home Assistant as \"Ghost: {name}\". {plan}"


@tool("automations", """The automations Ghost made in Home Assistant: list them, or remove one by its name. (Ones made
in Home Assistant itself aren't touched.)""",
      {"type": "OBJECT", "properties": {
          "action": {"type": "STRING", "description": "list | remove"},
          "name": {"type": "STRING", "description": "With remove: the automation's name"}}, "required": ["action"]})
def ghost_automations(args: dict, ctx: Ctx) -> str:
    from .home import _states
    have = automations.mine(_states())
    if str(args.get("action") or "list").lower() != "remove":
        if not have:
            return "Ghost hasn't made any automations yet."
        return "Automations Ghost made: " + "; ".join(f"{a['name']}{'' if a['on'] else ' (turned off)'}" for a in have)
    want = " ".join(str(args.get("name") or "").lower().split())
    hits = [a for a in have if want and want in a["name"].lower()]
    if len(hits) != 1:
        return ("No automation of Ghost's is called that." if not hits else
                "More than one matches: " + "; ".join(a["name"] for a in hits) + ". Which one?")
    denial = access.authorize_action(ctx.device_id, "home_automation_remove", {"id": hits[0]["id"]})
    if denial:
        return denial
    try:
        automations.remove(hits[0]["id"])
    except Exception as e:  # noqa: BLE001
        return f"Home Assistant didn't remove it: {e}"
    return f"Removed \"{hits[0]['name']}\" from Home Assistant."
