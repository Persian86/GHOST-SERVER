"""The garden hose and sprinklers: Ghost turns them on and off, and they always turn themselves off."""
import time

from ghost_server import store, tools, watering
from ghost_server.tools import home


def _valves(state):
    return [{"entity_id": "valve.garden_dual_outlet_irrigation_timer_channel_1_valve", "state": state["hose"],
             "attributes": {"friendly_name": "Hose Valve", "device_class": "water"}},
            {"entity_id": "valve.garden_dual_outlet_irrigation_timer_channel_2_valve", "state": state["sprinklers"],
             "attributes": {"friendly_name": "Sprinklers Valve", "device_class": "water"}}]


def setup(tmp_path, monkeypatch):
    store.init(tmp_path / "w.db")
    tools.load()
    state = {"hose": "closed", "sprinklers": "closed"}
    sent = []

    def send(d, s, data):
        sent.append((d, s, data["entity_id"]))
        which = "hose" if "channel_1" in data["entity_id"] else "sprinklers"
        state[which] = "open" if s == "open_valve" else "closed"
    monkeypatch.setattr(home, "_states", lambda: _valves(state))
    monkeypatch.setattr(home, "_send", send)
    monkeypatch.setattr(home, "READBACK_WAITS", (0,))
    return state, sent


def test_sprinklers_on_for_twenty_minutes_then_off(tmp_path, monkeypatch):
    state, sent = setup(tmp_path, monkeypatch)
    out = tools.run("home_assistant", {"action": "on", "target": "sprinklers", "minutes": 20}, tools.Ctx())
    assert sent[-1] == ("valve", "open_valve", "valve.garden_dual_outlet_irrigation_timer_channel_2_valve")
    assert "Confirmed" in out and "20 minutes" in out and state["sprinklers"] == "open"
    eid = sent[-1][2]
    assert watering.due_now(time.time() + 19 * 60) == []
    assert watering.close_due(time.time() + 21 * 60) == [eid]
    assert state["sprinklers"] == "closed" and not store.get(watering.KEY)


def test_hose_defaults_to_fifteen_minutes_and_off_cancels(tmp_path, monkeypatch):
    state, sent = setup(tmp_path, monkeypatch)
    out = tools.run("home_assistant", {"action": "on", "target": "hose"}, tools.Ctx())
    assert sent[-1][1:] == ("open_valve", "valve.garden_dual_outlet_irrigation_timer_channel_1_valve")
    assert "15 minutes" in out
    tools.run("home_assistant", {"action": "off", "target": "the hose"}, tools.Ctx())
    assert sent[-1][1] == "close_valve" and state["hose"] == "closed"
    assert not store.get(watering.KEY), "turned off by hand: nothing left to close"


def test_minutes_are_sensible():
    assert watering.minutes(None) == 15 and watering.minutes("abc") == 15 and watering.minutes(0) == 15
    assert watering.minutes(45) == 45 and watering.minutes(9999) == 180


def test_a_tap_turned_on_elsewhere_still_turns_itself_off(tmp_path, monkeypatch):
    state, sent = setup(tmp_path, monkeypatch)
    state["hose"] = "open"                                   # turned on from the Rooms card
    t0 = time.time()
    watering.notice(_valves(state), now=t0)
    hose = "valve.garden_dual_outlet_irrigation_timer_channel_1_valve"
    assert list(store.get(watering.KEY)) == [hose]
    watering.notice(_valves(state), now=t0 + 60)              # still on: the time isn't pushed back
    assert watering.due_now(t0 + 14 * 60) == [] and watering.due_now(t0 + 16 * 60) == [hose]
    state["hose"] = "closed"                                 # turned off by hand
    watering.notice(_valves(state), now=t0 + 120)
    assert not store.get(watering.KEY)


def test_schedule_runs_once_at_its_time_and_skips_for_rain(tmp_path, monkeypatch):
    import datetime as dt
    state, sent = setup(tmp_path, monkeypatch)
    store.put(watering.SCHEDULE, [{"id": "a", "tap": "sprinklers", "time": "06:00", "minutes": 20, "days": [0, 2, 4]}])
    told = []
    monkeypatch.setattr("ghost_server.security.notify", lambda text, **k: told.append(text))
    monkeypatch.setattr(watering, "rain_check", lambda: "")
    wed = dt.datetime(2026, 12, 2, 6, 3)                        # a Wednesday
    assert watering.due_runs(wed.replace(hour=5), {}) == []
    watering.run_schedule(wed)
    assert sent[-1][1:] == ("open_valve", "valve.garden_dual_outlet_irrigation_timer_channel_2_valve")
    assert len(store.get(watering.KEY)) == 1
    n = len(sent)
    watering.run_schedule(wed.replace(minute=30))               # same morning: not again
    assert len(sent) == n
    assert watering.due_runs(dt.datetime(2026, 12, 3, 6, 5), {}) == [], "Thursday isn't a watering day"
    monkeypatch.setattr(watering, "rain_check", lambda: "6 mm of rain yesterday and today")
    said = watering.run_schedule(dt.datetime(2026, 12, 4, 6, 1))   # Friday, but it rained
    assert len(sent) == n and "Skipped watering the sprinklers: 6 mm" in said[0] and told


def test_rain_reason_and_days():
    f = lambda rain, chance: {"daily": {"precipitation_sum": rain, "precipitation_probability_max": chance}}
    assert watering.rain_reason(f([2.5, 1.0], [80, 20])) == "4 mm of rain yesterday and today"
    assert watering.rain_reason(f([0, 0.2], [0, 75])) == "a 75% chance of rain today"
    assert watering.rain_reason(f([0, 0.5], [10, 30])) == ""
    assert watering.parse_days("weekdays") == [0, 1, 2, 3, 4] and watering.parse_days("mon wed fri") == [0, 2, 4]
    assert watering.parse_days("every day") == list(range(7)) and watering.parse_days("weekends") == [5, 6]
    assert watering.parse_days("every other day") == [0, 2, 4, 6]


def test_watering_by_voice(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    out = tools.run("watering_schedule", {"action": "add", "time": "6", "minutes": 20, "days": "weekdays"}, tools.Ctx())
    assert "sprinklers at 06:00 for 20 minutes, weekdays" in out
    assert "06:00" in tools.run("watering_schedule", {}, tools.Ctx())
    assert "Removed 1" in tools.run("watering_schedule", {"action": "remove", "time": "6:00"}, tools.Ctx())


def test_rooms_card_buttons_on_more_and_off(tmp_path, monkeypatch):
    state, sent = setup(tmp_path, monkeypatch)
    posted = []
    monkeypatch.setattr(home, "_req", lambda m, p, **kw: posted.append((p, kw.get("json"))))
    eid = "valve.garden_dual_outlet_irrigation_timer_channel_1_valve"
    t0 = 1_000_000.0
    watering.request(eid, 5, now=t0)
    assert sent[-1] == ("valve", "open_valve", eid) and store.get(watering.KEY)[eid] == t0 + 300
    n = len(sent)
    watering.request(eid, 10, add=True, now=t0 + 60)        # +10 min: no second "open"
    assert len(sent) == n and store.get(watering.KEY)[eid] == t0 + 300 + 600
    assert posted[-1][0] == "/api/states/sensor.ghost_watering"
    assert posted[-1][1]["attributes"]["close_at"] == {eid: round(t0 + 900)}
    watering.request(eid, 0, now=t0 + 120)
    assert sent[-1] == ("valve", "close_valve", eid) and not store.get(watering.KEY)
    assert posted[-1][1]["state"] == "0"
    try:
        watering.request("switch.kettle", 5)
        assert False
    except ValueError:
        pass
