"""Everyday phrases: rooms and floors come from Home Assistant, and a kind of device is never swapped for another."""
import pytest

from ghost_server.tools import Ctx, home
from ghost_server.tools.home import match_entities


def e(eid, name, state="off", **attrs):
    return {"entity_id": eid, "state": state, "attributes": {"friendly_name": name, **attrs}}


HOUSE = [
    e("light.lamp", "Lounge Lamp"), e("light.ceiling", "Big Ceiling Light"), e("light.kitchen", "Kitchen Light"),
    e("light.bed_l", "Bedside Left"), e("light.bed_r", "Bedside Right"), e("switch.hall", "Hall Light"),
    e("light.cam_status_led", "Porch Camera Status LED", "on"), e("light.dead", "Old Lamp", "unavailable"),
    e("switch.kettle", "Kettle"), e("climate.ac", "Daikin"),
    e("cover.l", "Lounge Blind Left"), e("cover.r", "Lounge Blind Right"),
    e("cover.garage", "Garage Door", "closed", device_class="garage"),
    e("fan.bed", "Main Bedroom Fan"), e("media_player.tv", "Lounge TV"),
]
WHERE = {"light.lamp": ("Lounge Room", "Downstairs"), "light.ceiling": ("Lounge Room", "Downstairs"),
         "cover.l": ("Lounge Room", "Downstairs"), "cover.r": ("Lounge Room", "Downstairs"),
         "media_player.tv": ("Lounge Room", "Downstairs"), "climate.ac": ("Lounge Room", "Downstairs"),
         "light.kitchen": ("Kitchen", "Downstairs"), "light.bed_l": ("Main Bedroom", "Upstairs"),
         "light.bed_r": ("Main Bedroom", "Upstairs"), "fan.bed": ("Main Bedroom", "Upstairs")}
ALL_LIGHTS = {"light.lamp", "light.ceiling", "light.kitchen", "light.bed_l", "light.bed_r", "switch.hall"}


def ids(said, where=WHERE, **kw):
    return {s["entity_id"] for s in match_entities(HOUSE, said, where=where, **kw)}


@pytest.mark.parametrize("said, want", [
    ("lounge lights", {"light.lamp", "light.ceiling"}),
    ("the lights in the lounge", {"light.lamp", "light.ceiling"}),
    ("loungeroom lights", {"light.lamp", "light.ceiling"}),
    ("living room lights", {"light.lamp", "light.ceiling"}),
    ("main bedroom lights", {"light.bed_l", "light.bed_r"}),
    ("main bedroom light", {"light.bed_l", "light.bed_r"}),
    ("main bedroom fan", {"fan.bed"}),
    ("lounge lamp", {"light.lamp"}),
    ("lounge blinds", {"cover.l", "cover.r"}),
    ("all the blinds", {"cover.l", "cover.r"}),
    ("all the lights", ALL_LIGHTS), ("lights", ALL_LIGHTS), ("house lights", ALL_LIGHTS),
    ("upstairs lights", {"light.bed_l", "light.bed_r"}),
    ("downstairs lights", {"light.lamp", "light.ceiling", "light.kitchen"}),
    ("lounge", {"light.lamp", "light.ceiling"}),
    ("lounge telly", {"media_player.tv"}),
    ("air conditioner", {"climate.ac"}), ("heater", {"climate.ac"}),
    ("garage door", {"cover.garage"}), ("kettle", {"switch.kettle"}), ("hall light", {"switch.hall"}),
])
def test_everyday_phrases(said, want):
    assert ids(said) == want


def test_lights_never_become_a_fan_even_without_rooms():
    assert ids("bedroom lights", where={}) == set()
    assert ids("main bedroom light", where={}) == set()
    assert ids("lounge blinds", where={}) == {"cover.l", "cover.r"}


def test_plain_lights_means_the_room_you_are_in():
    assert ids("the lights", room="Kitchen") == {"light.kitchen"}
    assert ids("all the lights", room="Kitchen") == ALL_LIGHTS


def test_unknown_place_does_not_widen_to_the_whole_house():
    assert ids("garage lights") == set()


def test_two_air_conditioners_are_never_guessed_between():
    two = HOUSE + [e("climate.b", "Fujitsu")]
    where = {**WHERE, "climate.b": ("Main Bedroom", "Upstairs")}
    pick = lambda said, **k: [s["entity_id"] for s in match_entities(two, said, where=where, **k)]
    assert pick("air conditioner") == []
    assert pick("main bedroom air conditioner") == ["climate.b"]
    assert pick("aircon", room="Main Bedroom") == ["climate.b"]


def test_a_group_and_its_members_are_not_both_toggled():
    rows = [e("light.a", "Den One"), e("light.b", "Den Two"), e("light.all", "Den Everything", entity_id=["light.a", "light.b"])]
    where = {r["entity_id"]: ("Den", "") for r in rows}
    assert {s["entity_id"] for s in match_entities(rows, "den lights", where=where)} == {"light.a", "light.b"}


def test_rooms_come_from_home_assistant_and_a_failure_is_harmless(monkeypatch):
    class R:
        status_code, text = 200, "light.lamp|Lounge Room|Downstairs\nlight.kitchen|Kitchen|\nrubbish\n"
    monkeypatch.setitem(home._places_cache, "at", 0.0)
    monkeypatch.setattr(home, "_req", lambda *a, **k: R())
    assert home.places() == {"light.lamp": ("Lounge Room", "Downstairs"), "light.kitchen": ("Kitchen", "")}
    monkeypatch.setitem(home._places_cache, "at", 0.0)

    def down(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(home, "_req", down)
    assert home.places() == {}
    monkeypatch.setitem(home._places_cache, "at", 0.0)


def test_dimming_a_room_skips_what_cannot_dim(monkeypatch):
    sent = []
    rows = [e("light.a", "Den One", "on", brightness=128), e("switch.den_light", "Den Light")]
    monkeypatch.setattr(home, "places", lambda: {r["entity_id"]: ("Den", "") for r in rows})
    monkeypatch.setattr(home, "_states", lambda: rows)
    monkeypatch.setattr(home, "READBACK_WAITS", (0,))
    monkeypatch.setattr(home, "_call", lambda d, s, data: sent.append((d, s, data["entity_id"])) or 200)
    home._run({"action": "set", "target": "den lights", "brightness": 50}, Ctx("", "test", "chat"))
    assert sent == [("light", "turn_on", "light.a")]
