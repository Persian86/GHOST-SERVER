"""Adding events to the family's calendar, through Home Assistant.

Ghost's own calendar links (iCal) can only be read. Home Assistant can add events to a calendar it's
connected to with permission to change it, so Ghost asks it to, and never holds a Google sign-in itself.
Ghost can only add: it has no way to change or delete an event.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from urllib.parse import quote

from . import reminders, store
from .quiet import _local

SETTING = "calendar_add_to"            # admin page: the calendar to use when nobody names one
CREATE_EVENT = 1                       # Home Assistant's "events can be added" feature bit
CHECK_WAITS = (0.5, 1.0, 1.5, 2.0)     # seconds between looks for the new event

SETUP = ("Ghost can't add to a calendar yet. In Home Assistant, connect Google Calendar and give it "
         "read-write access; then this works.")


def _ha():
    from .tools import home
    return home


def writable() -> list[dict]:
    """[{id, name}] of calendars Home Assistant may add events to."""
    out = []
    for s in _ha()._states():
        a = s.get("attributes", {})
        try:
            can = int(a.get("supported_features") or 0) & CREATE_EVENT
        except (TypeError, ValueError):
            can = 0
        if s["entity_id"].startswith("calendar.") and can and s.get("state") != "unavailable":
            out.append({"id": s["entity_id"], "name": a.get("friendly_name") or s["entity_id"].split(".", 1)[1]})
    return out


def choose(said: str = "") -> dict:
    cals = writable()
    if not cals:
        raise reminders.Problem(SETUP)

    def named(text: str) -> list[dict]:
        want = [w for w in re.findall(r"[a-z0-9]+", text.lower().replace("'s", "")) if w not in ("my", "the", "our", "calendar")]
        full = [c for c in cals if text.strip().lower() in (c["id"], c["name"].lower())]
        return full or ([c for c in cals if want and all(w in f"{c['name']} {c['id']}".lower() for w in want)])
    if str(said or "").strip():
        hits = named(said)
        if not hits:
            raise reminders.Problem(f"I can't add to a calendar called '{said}'. I can use: " + ", ".join(c["name"] for c in cals) + ".")
    else:
        default = str(store.get(SETTING) or "").strip()
        hits = named(default) if default else cals
        if not hits:
            raise reminders.Problem(f"The calendar set on the admin page ('{default}') isn't one I can add to. "
                                    "I can use: " + ", ".join(c["name"] for c in cals) + ".")
    if len(hits) > 1:
        raise reminders.Problem("Which calendar: " + ", ".join(c["name"] for c in hits[:8]) + "?")
    return hits[0]


def when(date: str, at: str, minutes=None, until: str = "", all_day: bool = False, now: float | None = None):
    """→ (start, end): dates for an all-day event (end is the day after), otherwise times."""
    now = time.time() if now is None else now
    if not str(date or "").strip():
        raise reminders.Problem("Which day is it?")
    if all_day:
        day, _ = reminders._day(date, _local(now))
        if day < _local(now).date():
            raise reminders.Problem("That day has already passed. Which day is it?")
        return day, day + dt.timedelta(days=1)
    if not str(at or "").strip():
        raise reminders.Problem("What time is it, or is it all day?")
    start = _local(reminders.when(date, at, now=now))
    if str(until or "").strip():
        h, m = reminders._clock(until)
        end = start.replace(hour=h, minute=m)
        if end <= start and h < 12 and start.hour >= 12 and not re.search(r"am\b", str(until).lower()):
            end = start.replace(hour=h + 12, minute=m)
        if end <= start:
            raise reminders.Problem("That finishes before it starts. What time does it finish?")
        return start, end
    try:
        length = float(minutes) if minutes not in (None, "") else 60.0
    except (TypeError, ValueError):
        length = 60.0
    if not 1 <= length <= 14 * 1440:
        raise reminders.Problem("How long does it go for?")
    return start, _local(start.timestamp() + length * 60)


def _there(cal: str, title: str, start, end) -> bool:
    """Is that event on the calendar?"""
    def iso(x):
        return x.isoformat() if isinstance(x, dt.datetime) else dt.datetime.combine(x, dt.time(), _local().tzinfo).isoformat()
    r = _ha()._req("GET", f"/api/calendars/{quote(cal, safe='.')}?start={quote(iso(start))}&end={quote(iso(end))}")
    if not 200 <= r.status_code < 300:
        raise RuntimeError("calendar could not be read")
    for e in r.json():
        if str(e.get("summary") or "").strip().lower() != title.lower():
            continue
        s = e.get("start") or {}
        if isinstance(start, dt.datetime):
            try:
                if s.get("dateTime") and abs(dt.datetime.fromisoformat(s["dateTime"]).timestamp() - start.timestamp()) < 60:
                    return True
            except ValueError:
                continue
        elif s.get("date") == start.isoformat():
            return True
    return False


def spoken(start, end) -> str:
    if isinstance(start, dt.datetime):
        t = f"{reminders.spoken_time(start.timestamp())}"
        same = start.date() == end.date()
        until = reminders._clock_words(end.hour, end.minute) if same else reminders.spoken_time(end.timestamp())
        return f"{t} until {until}"
    midday = dt.datetime.combine(start, dt.time(12), _local().tzinfo)
    return reminders.spoken_time(midday.timestamp()).replace(" at 12pm", "") + ", all day"


def add(title: str, start, end, cal: dict, location: str = "") -> str:
    """→ 'added' (seen on the calendar), 'already', 'refused', or 'unsure' (sent, but not seen)."""
    try:
        if _there(cal["id"], title, start, end):
            return "already"
    except Exception:  # noqa: BLE001 — looking first is a courtesy
        pass
    kind = "date_time" if isinstance(start, dt.datetime) else "date"
    data = {"entity_id": cal["id"], "summary": title, f"start_{kind}": start.isoformat(), f"end_{kind}": end.isoformat()}
    if location:
        data["location"] = location
    try:
        code = _ha()._call("calendar", "create_event", data)
    except Exception:  # noqa: BLE001 — it may have arrived; look, never send twice
        code = 0
    if 400 <= code < 500 and code != 408:
        return "refused"
    for wait in CHECK_WAITS:
        time.sleep(wait)
        try:
            if _there(cal["id"], title, start, end):
                _refresh()
                return "added"
        except Exception:  # noqa: BLE001
            continue
    return "unsure"


def _refresh() -> None:
    """Let Ghost's own calendar screens read the calendar again."""
    from . import dashboard, family_calendar
    with family_calendar._lock:
        family_calendar._cache.clear()
    with dashboard._lock:
        dashboard._cache.pop("calendar", None)
