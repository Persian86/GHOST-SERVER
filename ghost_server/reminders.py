"""Reminders: "remind me Tuesday at 5 to call Mum".

They live beside timers and alarms (household.py, kind = 'reminder') so they ring the same way, and the
phone and tablets keep their own copy in case the server is down. Two differences:
  · a reminder is private to the device it's for: other screens never see or hear it;
  · one that comes due while its device is off or out of reach waits for it (up to 12 hours).
"""
from __future__ import annotations

import datetime as dt
import re
import secrets
import time

from . import household as hh, store
from .quiet import _clock_words, _local, parse_clock

MAX_DAYS = 730
_WEEKDAYS = {n: i for i, names in enumerate((("mon", "monday"), ("tue", "tues", "tuesday"), ("wed", "weds", "wednesday"),
             ("thu", "thur", "thurs", "thursday"), ("fri", "friday"), ("sat", "saturday"), ("sun", "sunday"))) for n in names}
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_TIMES = {"morning": "9:00am", "noon": "12pm", "midday": "12pm", "lunchtime": "12pm", "lunch": "12pm",
          "afternoon": "3pm", "evening": "6pm", "dinner": "6pm", "night": "8pm", "tonight": "8pm"}


class Problem(Exception):
    """Said back to the person."""


def _clock(said: str) -> tuple[int, int]:
    s = re.sub(r"^(at|in the|this)\s+", "", str(said or "").strip().lower())
    s = _TIMES.get(s, s)
    hm = parse_clock(s)
    if hm is None:
        raise Problem("What time should I remind you?")
    # "at 5" means 5 in the afternoon; "05:00" and "5am" mean the morning
    if re.fullmatch(r"[1-7]([:.]\d\d)?", s.replace(" ", "")):
        hm = (hm[0] + 12, hm[1])
    return hm


def _day(said: str, now: dt.datetime) -> tuple[dt.date, bool]:
    """→ (date, whether a time already gone means a week later)."""
    s = re.sub(r"\b(on|the|of|this|coming|next)\b", " ", str(said or "").strip().lower())
    s = " ".join(re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s.replace(",", " ")).split())
    today = now.date()
    if s in ("today", "tonight"):
        return today, False
    if s in ("tomorrow", "tomorrow night", "tomorrow morning"):
        return today + dt.timedelta(days=1), False
    if s in _WEEKDAYS:
        return today + dt.timedelta(days=(_WEEKDAYS[s] - today.weekday()) % 7), True
    y = m = d = 0
    if g := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s):
        y, m, d = map(int, g.groups())
    elif g := re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?", s):              # Australian order
        d, m, y = int(g[1]), int(g[2]), int(g[3] or 0)
    elif g := re.fullmatch(r"(?:[a-z]+day )?(\d{1,2}) ([a-z]{3})[a-z]*(?: (\d{4}))?", s):
        d, m, y = int(g[1]), _MONTHS.get(g[2], 0), int(g[3] or 0)
    elif g := re.fullmatch(r"([a-z]{3})[a-z]* (\d{1,2})(?: (\d{4}))?", s):
        m, d, y = _MONTHS.get(g[1], 0), int(g[2]), int(g[3] or 0)
    try:
        day = dt.date(y or today.year, m, d)
        if not y and day < today:
            day = dt.date(today.year + 1, m, d)
        return day, False
    except ValueError:
        raise Problem("I didn't catch the day. Say it like 'tomorrow', 'Tuesday' or '14 January'.") from None


def when(date: str = "", at: str = "", after: float = 0, now: float | None = None) -> float:
    """The moment to remind, as epoch seconds. `after` = seconds from now ("in two hours")."""
    now = time.time() if now is None else now
    if after:
        due = now + after
    else:
        here = _local(now)
        if not str(at or "").strip() and str(date or "").strip().lower() == "tonight":
            at = "tonight"
        h, m = _clock(at)
        if str(date or "").strip():
            day, weekly = _day(date, here)
        else:
            day, weekly = here.date(), False
        target = here.replace(year=day.year, month=day.month, day=day.day, hour=h, minute=m, second=0, microsecond=0)
        if target <= here:
            if not str(date or "").strip():
                target += dt.timedelta(days=1)                 # "at 7" said at 8 → tomorrow
            elif weekly:
                target += dt.timedelta(days=7)
            else:
                raise Problem("That time has already passed. When should I remind you?")
        due = target.timestamp()
    if due - now > MAX_DAYS * 86400:
        raise Problem("I can set reminders up to two years ahead.")
    return due


def spoken_time(ts: float, now: float | None = None) -> str:
    here, t = _local(now), _local(ts)
    clock = _clock_words(t.hour, t.minute)
    gap = (t.date() - here.date()).days
    if gap == 0:
        return f"today at {clock}"
    if gap == 1:
        return f"tomorrow at {clock}"
    return f"{t.strftime('%A')} {t.day} {t.strftime('%B')}{'' if t.year == here.year else f' {t.year}'} at {clock}"


def clean(text: str) -> str:
    t = re.sub(r"^\s*(please\s+)?(remind (me|us)\s+)?(to|that|about)\s+", "", str(text or "").strip(), flags=re.I)
    return " ".join(t.split())[:120].rstrip(".")


def add(text: str, due: float, device_id: str, room: str = "", at: str = "", days: str = "") -> dict:
    hh._schema()
    rid = "rm_" + secrets.token_hex(4)
    store.x("INSERT INTO timers (id, kind, label, ends_at, device_id, room, status, alarm_time, days, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)", (rid, "reminder", text, due, device_id, room, "running", at, days, time.time()))
    hh._push(hh.timers_snapshot())
    return {"id": rid, "ends_at": due, "days": days}


def mine(device_id: str) -> list[dict]:
    return [t for t in hh.timers() if t["kind"] == "reminder" and t["device_id"] == device_id]


def find(text: str, device_id: str) -> list[dict]:
    want = set(re.findall(r"[a-z0-9]+", clean(text).lower())) - {"the", "my", "a", "to", "reminder", "about", "for"}
    return [t for t in mine(device_id) if want and want <= set(re.findall(r"[a-z0-9]+", t["label"].lower()))]
