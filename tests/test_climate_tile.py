"""Heaters and aircon as favourites: on, off, a mode or a temperature, never past what the unit allows."""
import pytest

from ghost_server import dashboard, store
from ghost_server.tools import home

UNIT = {"entity_id": "climate.zoey", "state": "off", "attributes": {
    "friendly_name": "Zoey aircon", "current_temperature": 24.5, "temperature": 21, "min_temp": 16, "max_temp": 30,
    "target_temp_step": 1, "hvac_modes": ["off", "heat", "cool"]}}


@pytest.fixture
def unit(monkeypatch):
    state = {**UNIT, "attributes": dict(UNIT["attributes"])}
    calls = []

    class R:
        def __init__(self, d): self.d = d
        def json(self): return self.d
    monkeypatch.setattr(home, "_req", lambda m, p, *a, **k: R(state if p.endswith("climate.zoey") else [state]))
    monkeypatch.setattr(home, "_call", lambda d, s, data: calls.append((d, s, data)) or 200)
    monkeypatch.setattr(dashboard.time, "sleep", lambda s: None)
    return state, calls


def test_temperature_stays_inside_the_units_limits(unit):
    _, calls = unit
    assert dashboard.switch("climate.zoey", "temp:22.5")["ok"]
    assert calls == [("climate", "set_temperature", {"entity_id": "climate.zoey", "temperature": 22.5})]
    for bad in ("temp:31", "temp:5"):
        r = dashboard.switch("climate.zoey", bad)
        assert not r["ok"] and "16° to 30°" in r["error"]
    assert len(calls) == 1


def test_modes(unit):
    _, calls = unit
    assert dashboard.switch("climate.zoey", "mode:cool")["ok"]
    assert calls[-1][1:] == ("set_hvac_mode", {"entity_id": "climate.zoey", "hvac_mode": "cool"})
    assert not dashboard.switch("climate.zoey", "mode:dry")["ok"] and len(calls) == 1


def test_on_and_off(unit):
    state, calls = unit
    dashboard.switch("climate.zoey", "toggle")
    assert calls[-1][1] == "turn_on"                                   # two ways to run it: not ours to guess
    state["attributes"]["hvac_modes"] = ["off", "heat"]
    dashboard.switch("climate.zoey", "on")
    assert calls[-1][2]["hvac_mode"] == "heat"
    state["state"] = "heat"
    dashboard.switch("climate.zoey", "toggle")
    assert calls[-1][2]["hvac_mode"] == "off"


def test_can_be_pinned_but_a_plain_tile_tap_still_does_nothing(unit):
    before = store.get("ha_token")
    store.put("ha_token", "x")
    try:
        t = dashboard.entities()["entities"][0]
    finally:
        store.put("ha_token", before or "")
    assert t["entity_id"] == "climate.zoey" and t["switchable"] is False
    assert t["climate"] == {"current": 24.5, "target": 21.0, "min": 16.0, "max": 30.0, "step": 1.0, "modes": ["off", "heat", "cool"]}


def test_a_unit_that_says_nothing_about_itself():
    assert dashboard._climate({"temperature": None, "min_temp": "?"})["min"] == 7.0
