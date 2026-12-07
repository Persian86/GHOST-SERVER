"""Battery warnings: once when low, again after a few days, never for phones."""
import pytest

from ghost_server import battery, store

DAY = 24 * 3600


def st(eid, state, **attrs):
    return {"entity_id": eid, "state": state, "attributes": attrs}


def house(cam="21", sos="90", smoke="high"):
    return [st("sensor.camera1_battery", cam, device_class="battery", unit_of_measurement="%", friendly_name="Backyard wide Battery"),
            st("sensor.sos_button_battery", sos, unit_of_measurement="%", friendly_name="SOS Button Battery"),
            st("sensor.zoey_smoke_detector_battery_state", smoke, friendly_name="Zoey Smoke detector Battery state"),
            st("binary_sensor.door_battery", "off", device_class="battery", friendly_name="Back door battery"),
            st("sensor.nx741j_battery_level", "8", device_class="battery", unit_of_measurement="%"),       # Adam's phone
            st("sensor.hayley_iphone_battery_state", "Charging", friendly_name="Hayley iPhone Battery State"),
            st("sensor.camera1_battery_2", "unavailable", device_class="battery")]


@pytest.fixture(autouse=True)
def env(tmp_path):
    store.init(tmp_path / "b.db")


def test_finds_the_house_batteries_and_not_the_phones():
    names = {b["name"]: b["words"] for b in battery.scan(house())}
    assert names == {"Backyard wide": "21%", "SOS Button": "90%", "Zoey Smoke detector": "high", "Back door": "OK"}


def test_warns_once_reminds_after_three_days_and_forgets_after_a_new_battery():
    assert [b["name"] for b in battery.check(house(cam="18"), 1000)] == ["Backyard wide"]
    assert battery.check(house(cam="17"), 1000 + DAY) == []                       # already told
    again = battery.check(house(cam="15"), 1000 + 3 * DAY)
    assert [b["name"] for b in again] == ["Backyard wide"]
    battery.check(house(cam="100"), 1000 + 4 * DAY)                                # changed
    assert [b["name"] for b in battery.check(house(cam="19"), 1000 + 4 * DAY + 60)] == ["Backyard wide"]


def test_low_words_and_binary_sensors_count_and_the_threshold_can_change():
    h = house(cam="30", smoke="low")
    h[3]["state"] = "on"
    low = {b["name"] for b in battery.scan(h) if b["low"]}
    assert low == {"Zoey Smoke detector", "Back door"}
    store.put(battery.LOW, 35)
    assert "Backyard wide" in {b["name"] for b in battery.scan(h) if b["low"]}
    store.put(battery.IGNORE, "back door")
    assert "Back door" not in {b["name"] for b in battery.scan(h)}


def test_the_spoken_report():
    text = battery.report(house(cam="12"))
    assert text.startswith("Low: Backyard wide 12%.") and "SOS Button 90%" in text and "alarm panel" in text
