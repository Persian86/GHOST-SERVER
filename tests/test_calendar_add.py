import datetime as dt

import pytest

from ghost_server import access, action_feedback, calendar_add as cal, reminders, store
from ghost_server.quiet import _tz
from ghost_server.tools import Ctx, home, web

NOW = dt.datetime(2026, 12, 23, 19, 30, tzinfo=_tz()).timestamp()       # Wednesday


def t(*a):
    return dt.datetime(*a, tzinfo=_tz())


@pytest.mark.parametrize("ask, start, end", [
    (dict(date="Friday", at="10"), t(2026, 12, 25, 10), t(2026, 12, 25, 11)),
    (dict(date="Saturday", at="6", until="9"), t(2026, 12, 26, 18), t(2026, 12, 26, 21)),
    (dict(date="Saturday", at="11am", until="1"), t(2026, 12, 26, 11), t(2026, 12, 26, 13)),
    (dict(date="14 January", at="9:30am", minutes=90), t(2027, 1, 14, 9, 30), t(2027, 1, 14, 11)),
    (dict(date="tomorrow", at="11pm", minutes=120), t(2026, 12, 24, 23), t(2026, 12, 25, 1)),
    (dict(date="the 14th of January", at="", all_day=True), dt.date(2027, 1, 14), dt.date(2027, 1, 15)),
])
def test_when(ask, start, end):
    assert cal.when(now=NOW, **ask) == (start, end)


@pytest.mark.parametrize("ask", [dict(date="", at="10am"), dict(date="Friday", at=""), dict(date="today", at="9am"),
                                 dict(date="Friday", at="10am", until="9am"), dict(date="2020-01-01", at="", all_day=True),
                                 dict(date="Friday", at="10am", minutes=0), dict(date="blursday", at="10am")])
def test_unclear_is_asked_about(ask):
    with pytest.raises(reminders.Problem):
        cal.when(now=NOW, **ask)


class Reply:
    def __init__(self, rows, code=200):
        self.rows, self.status_code = rows, code

    def json(self):
        return self.rows


@pytest.fixture
def ha(monkeypatch):
    class HA:
        cals = [("calendar.family", "Family", 1), ("calendar.holidays", "Holidays in Australia", 0)]
        events, sent, code, saves = [], [], 200, True

        def call(self, dom, svc, data):
            self.sent.append((dom, svc, data))
            if self.saves and self.code == 200:
                timed = "start_date_time" in data
                self.events.append({"summary": data["summary"],
                                    "start": {"dateTime": data["start_date_time"]} if timed else {"date": data["start_date"]}})
            return self.code

        def add(self, **args):
            self.ctx = Ctx("d", "d", "live")
            return web.calendar_add(args, self.ctx)
    h = HA()
    h.events, h.sent = [], []
    monkeypatch.setattr(home, "_states", lambda: [{"entity_id": i, "state": "off", "attributes": {"friendly_name": n, "supported_features": f}}
                                                 for i, n, f in h.cals])
    monkeypatch.setattr(home, "_call", h.call)
    monkeypatch.setattr(home, "_req", lambda m, p, **k: Reply(list(h.events)))
    monkeypatch.setattr(cal, "CHECK_WAITS", (0,))
    monkeypatch.setitem(store.DEFAULTS, "calendar_add_to", "")
    return h


def phase(h):
    return action_feedback.public(h.ctx)["phase"]


def test_adds_once_and_confirms_by_reading_it_back(ha):
    out = ha.add(title="Dentist", date="tomorrow", time="10am", location="Main St")
    assert out == "Added: Dentist, tomorrow at 10am until 11am, on the Family calendar." and phase(ha) == "confirmed"
    dom, svc, data = ha.sent[0]
    assert (dom, svc, data["entity_id"], data["location"]) == ("calendar", "create_event", "calendar.family", "Main St")
    assert dt.datetime.fromisoformat(data["start_date_time"]).utcoffset() is not None
    assert "already there" in ha.add(title="dentist", date="tomorrow", time="10am") and len(ha.sent) == 1


def test_all_day(ha):
    assert "tomorrow, all day" in ha.add(title="Bins", date="tomorrow", all_day=True)
    d = ha.sent[0][2]
    assert dt.date.fromisoformat(d["end_date"]) - dt.date.fromisoformat(d["start_date"]) == dt.timedelta(days=1)


def test_missing_details_add_nothing(ha):
    assert "Which day" in ha.add(title="Dentist", time="10am")
    assert "all day?" in ha.add(title="Dentist", date="tomorrow")
    assert "called" in ha.add(title="", date="tomorrow", time="10am")
    assert not ha.sent


def test_not_confirmed_is_said_and_sent_only_once(ha):
    ha.saves = False
    out = ha.add(title="Dentist", date="tomorrow", time="10am")
    assert "not confirmed" in out and "Don't add it again" in out and phase(ha) == "unconfirmed" and len(ha.sent) == 1


def test_a_lost_connection_is_uncertain_not_retried(ha, monkeypatch):
    n = []

    def gone(*a):
        n.append(1)
        raise TimeoutError("secret address")
    monkeypatch.setattr(home, "_call", gone)
    out = ha.add(title="Dentist", date="tomorrow", time="10am")
    assert "not confirmed" in out and "secret" not in out and len(n) == 1


def test_refused(ha):
    ha.code = 400
    assert "Nothing was added" in ha.add(title="Dentist", date="tomorrow", time="10am") and phase(ha) == "failed"


def test_choosing_a_calendar(ha, monkeypatch):
    ha.cals = [("calendar.sam", "Sam", 1), ("calendar.alex", "Alex", 1), ("calendar.holidays", "Holidays", 0)]
    ask = dict(title="Dentist", date="tomorrow", time="10am")
    assert ha.add(**ask) == "Which calendar: Sam, Alex?" and not ha.sent
    assert "can't add to" in ha.add(**ask, calendar="Holidays") and not ha.sent
    assert "on the Alex calendar" in ha.add(**ask, calendar="Alex's calendar")
    monkeypatch.setitem(store.DEFAULTS, "calendar_add_to", "Sam")
    assert "on the Sam calendar" in ha.add(**{**ask, "title": "Vet"})


def test_no_writable_calendar_explains_what_to_do(ha):
    ha.cals = [("calendar.family", "Family", 0)]
    assert "read-write" in ha.add(title="Dentist", date="tomorrow", time="10am") and not ha.sent


def test_child_devices_cannot_add(monkeypatch):
    assert "calendar_add" not in access.PUBLIC_TOOLS and "calendar_add" not in access.HOUSEHOLD_TOOLS


def test_reading_any_day(monkeypatch):
    seen = []
    monkeypatch.setattr(web, "calendar_text", lambda d: seen.append(d) or "10:00 Dentist")
    web.calendar({"day": "Friday"}, Ctx("d", "d", "live"))
    web.calendar({}, Ctx("d", "d", "live"))
    assert seen[0].weekday() == 4 and seen[1] == web.today()
