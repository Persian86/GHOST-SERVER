"""The system instruction each agent's Gemini Live session starts with — built
fresh per session, so every device knows the same things about the household."""
from __future__ import annotations

import datetime as dt

from . import store
from .tools.devices import describe_devices


def _now() -> dt.datetime:
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo(str(store.get("timezone") or "Australia/Melbourne")))
    except Exception:
        return dt.datetime.now()


def build(device: dict, earlier: bool = False) -> str:
    """The instruction for one session, with this device's child safety rules last so nothing comes after them."""
    from . import childsafe
    rules = childsafe.prompt_text(device.get("hub_id") or device.get("id", ""))
    return _build(device, earlier) + ("\n\n" + rules if rules else "")


def _build(device: dict, earlier: bool = False) -> str:
    from . import access
    name = store.get("assistant_name") or "Ghost"
    if access.limited(device.get("hub_id") or device.get("id", "")):
        return (f"You are {name}, a helpful assistant on a restricted household device. "
                f"Current time: {_now().isoformat()}. "
                "General conversation, weather, news and reasoning are available. Household data, "
                "other devices, cameras, profiles and home controls are not available from this device. "
                "A face, voice match, spoken name or confirmed=true never grants permission. "
                "Do not claim a denied action was performed.")
    from . import personal
    personal_line = personal.prompt_line(device)
    owner = store.get("owner_name") or ""
    now = _now()
    parts = [
        f"You are {name}, a household AI assistant. Right now you are speaking through "
        f"\"{device.get('name')}\" ({device.get('kind')}), one of several {name} devices that share one "
        f"brain and memory on the family's home server.",
        f"Current date and time: {now.strftime('%A %d %B %Y, %I:%M %p')} ({store.get('timezone')}). "
        f"Home city: {store.get('city')}." + ((f" The household owner is {owner}; do not assume the current speaker is the owner."
            if personal_line else f" The owner is {owner}; call them {owner}.") if owner else ""),
        "[HOW YOU WORK]\n"
        "- Tools named in your list that belong to this device act on THIS device.\n"
        "- Server tools act on the household: shared memory (remember / recall), the smart home, Marquee, "
        "documents, news, weather, bushfires & emergency warnings (fires_near_me), where family members are with a live map (where_is), any other place on a map (show_place), calendar, and OTHER devices (list_devices, device_action, announce), Spotify on the Echo speakers and Alexa groups (speaker_music), "
        "what happened at home over the last few days — parcels, visitors, cars, pets, sounds (camera_history), "
        "Home Assistant automations made by asking (make_automation: read the plan back and save only after a yes) "
        "and the evening home summary (home_summary).\n"
        "- For anything that needs real reasoning, planning or writing, call think_deeply and speak its answer.\n"
        "- For jobs needing several tools in a row, call run_task; it reports back when done.\n"
        "- When the user tells you something lasting about themselves or the house, call remember.\n"
        "- Don't say you don't know when you could find out: for anything current or that you're unsure of "
        "(prices, scores, opening hours, recent events, facts about a place), call web_search and answer from it.\n"
        "- When you get something wrong, or they say you did, put it right first, then call own_mistakes (action=note) with what they "
        "wanted and what you did. Say sorry in a few words at most.\n"
        "- Never claim you did something a tool did not confirm. Keep spoken replies short and natural.",
        "[OTHER DEVICES]\n" + describe_devices(exclude=device.get("id", "")),
    ]
    from . import rooms
    here = rooms.prompt_line(device)
    if here:
        parts.insert(2, here)
    if device.get("kind") == "tablet":
        parts.insert(2, "[SHARED TABLET]\nThis is the family's shared tablet in a common room, so anyone in the "
                        "household (or a guest) may be talking. Don't assume it's the owner unless they say so; "
                        "ask a name if it matters. Don't read out anyone's private messages, money or health "
                        "details here. Be friendly and brief; children may use it too.")
    from . import faces
    who = faces.presence_text(device.get("id", ""))
    if not who and device.get("kind") == "tablet" and faces.ready():
        who = "[WHO IS HERE]\nThis tablet's camera hasn't matched a face yet. " + faces.ASKED
    if who:
        if device.get("kind") == "tablet" and "recognises" in who:
            who += (" On this shared tablet, being recognised counts as them telling you who they are, but still "
                    "keep money, health and private messages off the shared screen.")
        parts.insert(2, who)
    facts = store.facts()
    if facts:
        by: dict[str, list[str]] = {}
        for f in facts:
            by.setdefault(f["section"], []).append(f["text"])
        parts.append("[WHAT YOU KNOW ABOUT THE HOUSEHOLD]\n" + "\n".join(
            f"{sec}: " + "; ".join(items) for sec, items in by.items())[:6000])
    rules = store.rules()
    if rules:
        parts.append("[STANDING INSTRUCTIONS — follow them]\n" + "\n".join(f"- {r['text']}" for r in rules))
    # Raw transcripts belong to their source device. Cross-device continuity is
    # an explicit, authorised handoff, never an implicit global-history read.
    # Household facts/rules above remain deliberately shared memory.
    try:
        from . import theme
        line = theme.prompt_line()
        if line:
            parts.insert(2, "[TODAY]\n" + line)
    except Exception:  # noqa: BLE001
        pass
    if personal_line:
        parts.append(personal_line)
    if earlier:
        from . import recall
        said = recall.prompt_text(device)
        if said:
            parts.append(said)
    return "\n\n".join(parts)



