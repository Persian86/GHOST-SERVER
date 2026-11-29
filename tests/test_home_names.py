from ghost_server.tools.home import _dedupe, match_entities


def st(eid, name, state="off"):
    return {"entity_id": eid, "state": state, "attributes": {"friendly_name": name}}


MASTER = [
    st("light.master_bedroom_backlight", "master bedroom Backlight", "on"),
    st("select.master_bedroom_power_on_behavior", "master bedroom Power-on behavior"),
    st("select.master_bedroom_indicator_light_mode", "master bedroom Indicator light mode"),
    st("switch.master_bedroom_master_bedroom_master_bedroom_light", "master bedroom Master Bedroom Light"),
    st("light.master_bathroom_backlight", "master bathroom Backlight"),
]


def test_repeated_device_names_collapse():
    assert _dedupe("master bedroom master bedroom light") == "master bedroom light"
    assert _dedupe("kitchen light") == "kitchen light"


def test_master_bedroom_light_is_the_switch_not_its_backlight():
    for said in ("master bedroom light", "the master bedroom light", "master bedroom"):
        assert match_entities(MASTER, said)[0]["entity_id"] == "switch.master_bedroom_master_bedroom_master_bedroom_light", said


def test_settings_still_reachable_when_asked_for():
    assert match_entities(MASTER, "master bedroom backlight")[0]["entity_id"] == "light.master_bedroom_backlight"


def test_locks_and_led_strips_are_not_mistaken_for_settings():
    rows = [st("lock.front_door", "Front Door Lock", "locked"), st("light.smart_led_strip", "Smart Led Strip")]
    assert match_entities(rows, "front door lock")[0]["entity_id"] == "lock.front_door"
    assert match_entities(rows, "led strip")[0]["entity_id"] == "light.smart_led_strip"
