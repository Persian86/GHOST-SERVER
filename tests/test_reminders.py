import asyncio
import datetime as dt
import time

import pytest

from ghost_server import household as hh, reminders as rm, store
from ghost_server.hub import hub
from ghost_server.quiet import _local, _tz
from ghost_server.tools import Ctx, household as tool


def at(y, m, d, h, mi=0):
    return dt.datetime(y, m, d, h, mi, tzinfo=_tz()).timestamp()


NOW = at(2026, 12, 23, 19, 30)            # a Wednesday evening


@pytest.mark.parametrize("date, clock, want", [
    ("Tuesday", "5", (2026, 12, 29, 17, 0)), ("next tuesday", "5pm", (2026, 12, 29, 17, 0)),
    ("tomorrow", "8am", (2026, 12, 24, 8, 0)), ("tomorrow", "morning", (2026, 12, 24, 9, 0)),
    ("today", "9pm", (2026, 12, 23, 21, 0)), ("tonight", "", (2026, 12, 23, 20, 0)),
    ("wednesday", "7pm", (2026, 12, 30, 19, 0)), ("wednesday", "9pm", (2026, 12, 23, 21, 0)),
    ("", "7pm", (2026, 12, 24, 19, 0)), ("", "9:15pm", (2026, 12, 23, 21, 15)),
    ("14 January", "10am", (2027, 1, 14, 10, 0)), ("January 14th", "10am", (2027, 1, 14, 10, 0)),
    ("the 14th of January", "10am", (2027, 1, 14, 10, 0)), ("14/1", "10am", (2027, 1, 14, 10, 0)),
    ("2026-12-29", "17:00", (2026, 12, 29, 17, 0)), ("tomorrow", "05:00", (2026, 12, 24, 5, 0)),
    ("2027-04-04", "6:30am", (2027, 4, 4, 6, 30)),          # the day daylight saving ends
])
def test_days_and_times(date, clock, want):
    t = _local(rm.when(date, clock, now=NOW))
    assert (t.year, t.month, t.day, t.hour, t.minute) == want


@pytest.mark.parametrize("date, clock", [("today", "9am"), ("tomorrow", ""), ("", ""), ("someday", "5pm"),
                                         ("31 February", "5pm"), ("2031-01-01", "5pm"), ("2025-01-01", "5pm")])
def test_unclear_or_past_times_are_asked_about(date, clock):
    with pytest.raises(rm.Problem):
        rm.when(date, clock, now=NOW)


class Conn:
    def __init__(self, kind, name="x"):
        self.kind, self.name, self.info, self.sent = kind, name, {"rings_timers": True}, []
        self.ws = self

    async def send_json(self, m):
        self.sent.append(m)


@pytest.fixture
def house(monkeypatch):
    hh._schema()
    store.x("DELETE FROM timers")
    pushed = []
    monkeypatch.setattr(hh, "_push", pushed.append)
    monkeypatch.setattr(hh, "RECONNECT_GRACE", 0)
    conns = {"phone": Conn("phone"), "tab": Conn("tablet")}
    monkeypatch.setattr(hub, "conns", conns)
    yield type("H", (), {"conns": conns, "pushed": pushed})
    store.x("DELETE FROM timers")


def say(did="phone", **a):
    return tool.reminder(a, Ctx(did, did, "live"))


def due(seconds_ago, label=None):
    store.x("UPDATE timers SET ends_at=?" + (" WHERE label=?" if label else ""),
            (time.time() - seconds_ago, label) if label else (time.time() - seconds_ago,))


def loop(seconds=0.12):
    async def go():
        t = asyncio.create_task(hh.timer_loop(0.02))
        await asyncio.sleep(seconds)
        t.cancel()
    asyncio.run(go())


def rings(conn):
    return [m["text"] for m in conn.sent if m.get("event") == "ring"]


def test_set_list_cancel(house):
    assert say(action="set", text="to call Mum", date="tomorrow", time="5pm") == "Reminder set for tomorrow at 5pm: call Mum."
    assert say(action="list") == "call Mum, tomorrow at 5pm"
    assert "couldn't find" in say(action="cancel", text="dentist")
    assert say(action="cancel", text="the call mum reminder") == "Cancelled the reminder: call Mum."
    assert "no reminders" in say(action="list")


def test_asks_instead_of_guessing(house):
    assert "What time" in say(action="set", text="call Mum", date="tomorrow")
    assert "What should" in say(action="set", time="5pm")
    assert "at least a minute" in say(action="set", text="x", minutes=0.1)
    say(action="set", text="call Mum", minutes=5)
    say(action="set", text="call Dad", minutes=5)
    assert say(action="cancel", text="call").startswith("Which one") and len(rm.mine("phone")) == 2


def test_other_devices_never_see_or_hear_it(house):
    say(action="set", text="buy the present", minutes=5)
    hh.set_timer(60, "pasta", "phone")
    snap = hh.timers_snapshot()
    assert {t["label"] for t in hh.for_device(snap, "phone")["items"]} == {"buy the present", "pasta"}
    assert {t["label"] for t in hh.for_device(snap, "tab")["items"]} == {"pasta"}
    assert "no reminders" in say("tab", action="list")
    due(1, "buy the present")
    loop()
    assert rings(house.conns["phone"]) == ["Reminder: buy the present."]
    assert not any("present" in str(m) for m in house.conns["tab"].sent)


def test_waits_for_a_phone_that_is_off_and_says_when_it_was_for(house):
    say(action="set", text="call Mum", minutes=5)
    due(2 * 3600)
    phone = house.conns.pop("phone")
    loop()
    assert hh.timers()[0]["status"] == "running" and not rings(house.conns["tab"])
    house.conns["phone"] = phone
    loop()
    assert len(rings(phone)) == 1 and rings(phone)[0].startswith("Reminder from ")


def test_gives_up_after_twelve_hours(house):
    say(action="set", text="call Mum", minutes=5)
    due(13 * 3600)
    loop()
    assert hh.timers() == [] and not rings(house.conns["phone"])


def test_two_at_once_on_a_tablet_come_one_after_the_other(house):
    say("tab", action="set", text="bins", minutes=5)
    say("tab", action="set", text="tablets", minutes=5)
    due(1)
    loop()
    assert len(rings(house.conns["tab"])) == 1
    assert say("tab", action="done") == "Done."
    loop()
    assert len(rings(house.conns["tab"])) == 2


def test_repeats_and_moves_on(house):
    assert "then every mon, tue, wed, thu, fri" in say(action="set", text="bins", time="8am", days="weekdays")
    due(1)
    loop()
    assert say(action="done") == "Done."
    t = rm.mine("phone")[0]
    assert t["status"] == "running" and t["ends_at"] > time.time() and _local(t["ends_at"]).hour == 8


def test_cancelling_timers_leaves_reminders_alone(house):
    say(action="set", text="call Mum", minutes=5)
    hh.set_timer(60, "", "phone")
    tool.timer({"action": "stop", "label": "all"}, Ctx("phone", "phone", "live"))
    assert [t["label"] for t in hh.timers()] == ["call Mum"]
    due(1)
    loop()
    assert "Stopped" in tool.timer({"action": "stop"}, Ctx("phone", "phone", "live")) and hh.timers() == []


def test_snooze(house):
    say(action="set", text="call Mum", minutes=5)
    due(1)
    loop()
    assert say(action="snooze") == "I'll remind you again in 10 minutes."
    assert 590 < hh.timers()[0]["remaining"] <= 600


def test_for_another_device_and_never_a_guess_between_phones(house, monkeypatch):
    row = lambda i, n, k: {"id": i, "name": n, "kind": k, "approved": 1, "revoked": 0}
    monkeypatch.setattr(store, "devices", lambda: [row("p1", "Sam Phone", "phone"), row("p2", "Alex Phone", "phone")])
    monkeypatch.setattr(tool, "_who", lambda c: "")
    assert say("tab", action="set", text="x", minutes=5, on="my phone") == "Which one: Sam Phone, Alex Phone?"
    assert "on Alex Phone" in say("tab", action="set", text="x", minutes=5, on="Alex's phone")
    assert rm.mine("p2") and not rm.mine("tab")
    monkeypatch.setattr(tool, "_who", lambda c: "Sam")
    assert "on Sam Phone" in say("tab", action="set", text="y", minutes=5, on="my phone")


@pytest.mark.parametrize("days", ["", "every day"])
def test_ten_more_minutes_after_the_ringing_timed_out(house, monkeypatch, days):
    say(action="set", text="bins", time="8am", days=days, date="" if days else "tomorrow")
    due(1)
    loop()
    monkeypatch.setattr(hh, "RING_FOR", 0)
    loop()
    assert any(m.get("timed_out") for m in house.pushed)
    left = hh.timers()
    assert len(left) == (1 if days else 0)
    tid = store.q("SELECT id FROM timers")[0]["id"]
    assert hh.add_time(tid, 600)
    again = [t for t in hh.timers() if t["id"] != tid]
    assert [t["label"] for t in again] == ["bins"] and 590 < again[0]["remaining"] <= 600
    if days:
        assert store.q("SELECT ends_at FROM timers WHERE id=?", (tid,))[0]["ends_at"] == left[0]["ends_at"]
