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
