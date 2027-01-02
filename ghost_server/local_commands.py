"""Everyday commands understood by plain rules, with no AI and no internet.

"Turn off the lounge lights", "blinds halfway", "a bit brighter", "set a ten minute timer", "wake me at 6:30",
"remind me tomorrow at 5 to call Mum". Used for everything when the internet is down, and as a fast path
for typed chat and room speakers when it's up.

parse() accepts only whole, unambiguous sentences and returns None for anything else: a wrong guess is
worse than "I can't do that right now". It produces ordinary tool calls, so every permission, approval
and confirmation rule still applies; unlocking and opening doors is refused here because nobody can be
asked "are you sure?" along this path.
"""
from __future__ import annotations

import datetime as dt
import re

from . import store, tools
from .quick_commands import _duration, timer_request

HELP = "I can still do lights, blinds, fans, timers, alarms and reminders."
_KIND = r"(?:lights?|lamps?|fans?|blinds?|curtains?|shutters?)"
_LEVEL = r"(?:(?P<pct>\d{1,3})\s*(?:%|percent)?|(?P<word>half(?:way)?|low|medium|high|full|max(?:imum)?|min(?:imum)?))"
_DAY = (r"(?:today|tonight|tomorrow(?: morning| night)?|(?:(?:on|this|next) )?(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
        r"(?:on )?(?:the )?\d{1,2}(?:st|nd|rd|th)?(?: of)? (?:january|february|march|april|may|june|july|august|september|october|november|december))")
_TIME = r"(?:\d{1,2}(?:[:.]\d\d)?\s*(?:am|pm)?|noon|midday)"
_NUMS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_NUMS.update({"twenty": "20", "thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90"})


def _clean(text: str) -> str:
    t = str(text or "").lower().replace("’", "'").replace("per cent", "percent")
    t = re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", t)
    t = re.sub(r"[,!?;]+", " ", t)
    t = re.sub(r"\.(?!\d)", " ", t)
    t = " ".join(t.split())
    tens = "|".join(k for k in _NUMS if len(_NUMS[k]) == 2 and _NUMS[k].endswith("0") and k != "ten")
    ones = "|".join(list(_NUMS)[1:10])
    t = re.sub(rf"\b({tens})[ -]({ones})\b", lambda m: str(int(_NUMS[m[1]]) + int(_NUMS[m[2]])), t)
    t = re.sub(r"\b(" + "|".join(_NUMS) + r")\b", lambda m: _NUMS[m[1]], t)
    t = re.sub(r"\bhalf an hour\b", "30 minutes", t)
    t = re.sub(r"\b(an|a) (hour|minute)\b(?! \w+ timer)", r"1 \2", t)
    for _ in range(3):
        t = re.sub(r"^(?:hey |ok |okay |hi )?ghost\b\s*|^(?:please|can you|could you|would you|will you|just|um|uh|and)\s+", "", t)
        t = re.sub(r"\s+(?:please|thanks|thank you|ghost|for me|now)$", "", t)
    return t.strip()


def _named(x: str) -> str:
    return re.sub(r"^(?:the|my|our|all the|all of the)\s+", lambda m: "all " if "all" in m[0] else "", x.strip())


def _target(x: str) -> str | None:
    """A device or place, or None when it's really two requests or something vague."""
    x = _named(x)
    if not x or len(x) > 60 or re.search(r"\b(and|then|if|when|unless|until|except|but|not|it|them|that|everything|why|what|who|how|is|are|was|were|don't|didn't|never|in \d+|at \d+|for \d+)\b", x):
        return None
    return x


def _home(**a) -> tuple[str, dict]:
    return "home_assistant", a


def parse(text: str) -> tuple[str, dict] | None:
    """→ (tool, arguments), ("say", {...}) for things answered here, or None."""
    if not isinstance(text, str) or len(text) > 300:
        return None
    t = _clean(text)
    if not t:
        return None
    return _brushing(t) or _new_year(t, text) or _timers(t) or _reminder(t) or _say(t) or _house(t)


def _brushing(t: str):
    if re.fullmatch(r"(?:(?:start|open|do|begin|turn on|go (?:in)?to|it's|time for) )?(?:the |my |a )?(?:2 minute )?(?:tooth ?brush(?:ing)?|teeth brush(?:ing)?)(?: (?:mode|time|timer|song|party))?"
                    r"|(?:(?:(?:it's )?time to|let's|help me|start|i need to|i want to|can we) )?brush(?:ing)? (?:my |our |your |the )?teeth(?: with me)?", t):
        return "toothbrush_mode", {}
    return None


def _new_year(t: str, said: str = ""):
    if m := re.fullmatch(r"(?:(?:start|show|open|do|begin|play|let's do) )?(?:the |a |our )?(early |practice |kids |kids' )?(?:new year(?:'?s)?(?: eve)? count ?down|count ?down (?:to|for) (?:midnight|(?:the )?new year(?:'?s)?(?: eve)?))", t):
        return "new_year_countdown", {"when": "now" if m[1] or re.search(r"\bnow\b", said, re.I) else "midnight"}
    return None


def _timers(t: str):
    direct = timer_request(t)
    if direct:
        return "timer", direct
    if t in ("stop", "stop it", "dismiss", "quiet", "stop the alarm", "turn off the alarm", "stop the timer"):
        return "timer", {"action": "stop"}
    if m := re.fullmatch(r"(?:set |start )?(?:a |an )?(\d+(?:\.\d+)?)[ -](hour|minute|second)s? (?:([a-z ]{2,30}) )?timer", t):
        return "timer", {"action": "set", m[2] + "s": float(m[1]), **({"label": m[3]} if m[3] else {})}
    if m := re.fullmatch(r"(?:(?:set |start )?(?:a |the )?)?timer (?:for |of )?(.+)", t):
        d = _duration(m[1])
        return ("timer", {"action": "set", **d}) if d else None
    if re.fullmatch(r"(?:how (?:long|much time)(?: is| s|'s)? left(?: on (?:the|my) (?:[a-z ]+ )?timer)?|what timers (?:are|do i have).*|(?:list|show) (?:my |the )?(?:timers|alarms))", t):
        return "timer", {"action": "list"}
    if m := re.fullmatch(rf"(?:wake me(?: up)?|set (?:an |my )?alarm)(?: (?:at|for))? ({_TIME})(?: (tomorrow(?: morning)?|(?:on )?weekdays|every (?:day|weekday|morning)|(?:on )?weekends))?", t):
        days = {"weekdays": "weekdays", "weekday": "weekdays", "weekends": "weekends", "day": "every day", "morning": "every day"}.get((m[2] or "").split(" ")[-1], "") \
            if m[2] and not m[2].startswith("tomorrow") else ""
        at = m[1]
        if re.fullmatch(r"\d{1,2}(?:[:.]\d\d)?", at):                 # "wake me at 7" is the morning
            h = int(re.split(r"[:.]", at)[0])
            at += "am" if 1 <= h <= 11 else ""
        return "timer", {"action": "alarm", "time": at, "days": days}
    if re.fullmatch(r"cancel (?:the |my )?alarm", t):
        return "timer", {"action": "stop", "kind": "alarm"}
    return None


def _reminder(t: str):
    if t in ("what reminders do i have", "what are my reminders", "list my reminders", "show my reminders"):
        return "reminder", {"action": "list"}
    m = re.fullmatch(r"remind me (.+)", t)
    if not m:
        return None
    rest = m[1]
    if g := re.fullmatch(r"in (.+?) (?:to|that|about) (.+)", rest):
        d = _duration(g[1])
        return ("reminder", {"action": "set", "text": g[2], **_mins(d)}) if d else None
    if g := re.fullmatch(r"(?:to|that|about) (.+) in (.+)", rest):
        d = _duration(g[2])
        if d:
            return "reminder", {"action": "set", "text": g[1], **_mins(d)}
    when = rf"(?:(?P<d1>{_DAY})(?: at (?P<t1>{_TIME}))?|at (?P<t2>{_TIME})(?: (?P<d2>{_DAY}))?)"
    g = re.fullmatch(rf"{when} (?:to|that|about) (?P<what>.+)", rest) or re.fullmatch(rf"(?:to|that|about) (?P<what>.+?) {when}", rest)
    if not g:
        return None
    return "reminder", {"action": "set", "text": g["what"], "date": g["d1"] or g["d2"] or "", "time": g["t1"] or g["t2"] or ""}


def _mins(d: dict) -> dict:
    return {"minutes": d.get("hours", 0) * 60 + d.get("minutes", 0) + d.get("seconds", 0) / 60}


def _say(t: str):
    if re.fullmatch(r"what(?:'s| is| s)? the time|what time is it|time", t):
        return "say", {"what": "time"}
    if re.fullmatch(r"what(?:'s| is| s)? (?:the date|today's date|the day)(?: today)?|what day is it(?: today)?", t):
        return "say", {"what": "date"}
    return None


_SECURITY = re.compile(r"\b(unlock|disarm)\b|\b(open|lift|raise)\b.*\b(garage|gate|door|roller)\b")


def _house(t: str):
    if _SECURITY.search(t):
        return "say", {"what": "security"}
    # a bit brighter / make the lounge a lot dimmer / brighten the lights
    amount = r"(?:a )?(?P<a>bit|little|lot|touch|much)? ?"
    if m := re.fullmatch(rf"(?:make|turn) (?:(?P<x>.+?) )?{amount}(?P<d>brighter|dimmer|darker|faster|slower)", t) \
            or re.fullmatch(rf"{amount}(?P<d>brighter|dimmer|darker|faster|slower)", t):
        x = m.groupdict().get("x")
        x = "" if x in (None, "it", "them", "the lights", "lights") else _target(x)
        if x is None or (not x and m["d"] in ("faster", "slower")):
            return None
        return _home(action="adjust", target=x, direction=m["d"], **({"amount": "a lot"} if m["a"] in ("lot", "much") else {}))
    if m := re.fullmatch(rf"(?P<v>dim|brighten) (?P<x>.+?)(?: to {_LEVEL})?", t):
        x = _target(m["x"])
        if x is None:
            return None
        if m["pct"] or m["word"]:
            return _home(action="set", target=x, brightness=m["pct"] or m["word"])
        return _home(action="adjust", target=x, direction="down" if m["v"] == "dim" else "up")
    if m := re.fullmatch(rf"turn (?:(?P<x>.*\b{_KIND}) (?P<d>up|down)|(?P<d2>up|down) (?P<x2>.*\b{_KIND}))", t):
        x = _target(m["x"] or m["x2"])
        return _home(action="adjust", target=x, direction=m["d"] or m["d2"]) if x else None
    # blinds halfway / open the blinds halfway / lounge lights to 30% / fan on low
    if m := re.fullmatch(rf"(?:(?:set|put|turn|open|close) )?(?P<x>.*\b(?P<k>{_KIND}))(?: (?:to|at|on|on to))? {_LEVEL}(?: open)?", t):
        x, k = _target(m["x"]), m["k"]
        if x is None:
            return None
        key = "speed" if k.startswith("fan") else "brightness" if k[:2] in ("li", "la") else "position"
        return _home(action="set", target=x, **{key: m["pct"] or m["word"]})
    if m := re.fullmatch(r"set (?P<x>(?:.+ )?(?:air ?con(?:ditioner|ditioning)?|ac|heater|heating|cooling|thermostat)) to (?P<n>\d{1,2})(?: degrees)?", t):
        x = _target(m["x"])
        return _home(action="set", target=x, temperature=float(m["n"])) if x and 10 <= int(m["n"]) <= 32 else None
    if m := re.fullmatch(r"stop (?P<x>.*\b(?:blinds?|curtains?|shutters?))", t):
        x = _target(m["x"])
        return _home(action="stop", target=x) if x else None
    if m := re.fullmatch(r"(?P<v>open|close|shut) (?P<x>.+)", t):
        x = _target(m["x"])
        return _home(action="open" if m["v"] == "open" else "close", target=x) if x else None
    if m := re.fullmatch(r"lock (?P<x>.+)", t):
        x = _target(m["x"])
        return _home(action="lock", target=x) if x else None
    if m := re.fullmatch(r"(?:turn|switch|put) (?:(?P<s>on|off) (?P<x>.+)|(?P<x2>.+) (?P<s2>on|off))", t) \
            or re.fullmatch(rf"(?P<x>.*\b{_KIND}) (?P<s>on|off)", t):
        g = m.groupdict()
        x = _target(g.get("x") or g.get("x2") or "")
        return _home(action=g.get("s") or g.get("s2"), target=x) if x else None
    return None


# ── doing it ─────────────────────────────────────────────────────────────────
def _finds(args: dict, room: str) -> bool:
    """Whether the house has what was named. Checked first, so nothing is passed on as a guess."""
    from .tools import home
    if args["action"] == "adjust" and not args.get("target"):
        return bool(room)
    hits = home.match_entities(home._states(), args["target"], where=home.places(), room=room)
    # "open Spotify" isn't switching on a speaker that happens to share the name
    only = {"open": ("cover.", "valve."), "close": ("cover.", "valve."), "lock": ("lock.",)}.get(args["action"])
    return bool(hits) and (only is None or all(h["entity_id"].startswith(only) for h in hits))


def mend(heard: str, room: str = "") -> str:
    """"Master bidgen light off" → "master bedroom light off": a room's name that was nearly heard. Only for lights, fans and
    blinds that couldn't be found as said, and only when one room is clearly meant."""
    from difflib import SequenceMatcher
    from .tools import home
    got = parse(heard)
    target = str(got[1].get("target") or "") if got and got[0] == "home_assistant" else ""
    m = re.fullmatch(rf"(?P<place>.+?) {_KIND}", target)
    if not m or m["place"].startswith("all "):
        return heard
    said = m["place"]
    try:
        if _finds(got[1], room):
            return heard
        names = {n.lower() for n, _ in home.places().values()} | ({room.lower()} if room else set())
    except Exception:  # noqa: BLE001 — Home Assistant is down
        return heard
    score = sorted(((SequenceMatcher(None, said.replace(" ", ""), n.replace(" ", "")).ratio(), n) for n in names), reverse=True)
    best = ""
    if score and score[0][0] >= 0.72 and (len(score) < 2 or score[0][0] - score[1][0] >= 0.1):
        best = score[0][1]
    elif " " in said and room and [n for n in names if n.split()[0] == said.split()[0]] == [room.lower()]:
        best = room.lower()                             # "master vision", said in the master bedroom
    fixed = _clean(heard).replace(said, best, 1) if best else ""
    again = parse(fixed) if fixed else None
    return fixed if again and again[0] == "home_assistant" and _finds(again[1], room) else heard


def _spoken(args: dict, result: str, ctx) -> str:
    """The tool's answer is written for an AI to read; say something short instead."""
    from . import action_feedback
    phase = (action_feedback.public(ctx) or {}).get("phase")
    if phase == "confirmed":
        return "Done."
    if phase == "accepted" and result.startswith("Moving"):
        return "On its way."
    if phase == "blocked":
        return "That one needs a yes from you, and I can't take it right now." if "CONFIRMATION" in result else "This device isn't allowed to do that by itself."
    if phase == "unconfirmed":
        return "I've sent that, but I haven't seen it happen yet."
    if result.startswith(("Nothing to change", "Done (nothing")):
        return "It's already there."
    if result.startswith("Which room"):
        return "Which room? Say it with the room's name."
    why = result.split(": ", 1)[-1] if result.startswith("Couldn't") else ""
    return f"I couldn't do that: {why}." if why and len(why) < 90 else "I couldn't do that."


def run(text: str, device: dict, only_sure: bool = False) -> dict | None:
    """Carry it out → {"text", "tool"}. only_sure (the internet is up): None unless it's certain, so the AI answers."""
    got = parse(text)
    if got is None:
        return None if only_sure else {"text": "I can't help with that right now. " + HELP, "tool": ""}
    name, args = got
    if only_sure and name == "reminder":
        return None                                 # the AI keeps names and capitals nicer
    room = str(device.get("room") or "")
    ctx = tools.Ctx(device["id"], device["name"], "chat", {"room": room})
    if name == "say":
        if args["what"] == "security":
            return None if only_sure else {"text": "I can't unlock or open that right now, because I need to check with you first and that needs the internet.", "tool": ""}
        from .quiet import _clock_words, _local
        now: dt.datetime = _local()
        said = f"It's {_clock_words(now.hour, now.minute)}." if args["what"] == "time" else f"It's {now.strftime('%A')} {now.day} {now.strftime('%B')}."
        return {"text": said, "tool": ""}
    if only_sure and name == "timer" and args == {"action": "stop"}:
        from . import household
        if not any(x["status"] == "ringing" for x in household.timers()):
            return None                             # "stop" with nothing ringing means something else
    if name == "home_assistant":
        try:
            found = _finds(args, room)
        except Exception:  # noqa: BLE001 — Home Assistant is down
            return None if only_sure else {"text": "I can't reach Home Assistant right now.", "tool": ""}
        if not found:
            if only_sure:
                return None
            return {"text": "Which room? Say it with the room's name." if args["action"] == "adjust" and not args.get("target")
                    else f"I couldn't find {args['target']}.", "tool": ""}
        result = tools.run(name, args, ctx)
        if only_sure:
            from . import action_feedback
            phase = (action_feedback.public(ctx) or {}).get("phase")
            if phase == "failed" or "CONFIRMATION NEEDED" in result:
                return None                         # nothing was sent: the AI can ask or explain
        return {"text": _spoken(args, result, ctx), "tool": name}
    return {"text": tools.run(name, args, ctx), "tool": name}


def available() -> bool:
    return store.get("local_commands") is not False
