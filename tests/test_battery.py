"""Battery warnings: the house once a day, phones morning / afternoon / night."""
import time

import pytest

from ghost_server import battery, store

T = lambda d, h, m: time.mktime((2026, 12, d, h, m, 0, 0, 0, -1))   # noqa: E731


def st(eid, state, **attrs):
    return {"entity_id": eid, "state": state, "attributes": attrs}


def house(cam="21", sos="90", smoke="high", phone="8"):
    return [st("sensor.camera1_battery", cam, device_class="battery", unit_of_measurement="%", friendly_name="Backyard wide Battery"),
            st("sensor.sos_button_battery", sos, unit_of_measurement="%", friendly_name="SOS Button Battery"),
            st("sensor.zoey_smoke_detector_battery_state", smoke, friendly_name="Zoey Smoke detector Battery state"),
            st("binary_sensor.door_battery", "off", device_class="battery", friendly_name="Back door battery"),
            st("sensor.nx741j_battery_level", phone, device_class="battery", unit_of_measurement="%", friendly_name="Adam Mobile Battery level"),
            st("sensor.nx741j_battery_temperature", "31", unit_of_measurement="°C"),
            st("sensor.hayley_iphone_battery_state", "Charging", friendly_name="Hayley iPhone Battery State"),
            st("sensor.camera1_battery_2", "unavailable", device_class="battery")]


@pytest.fixture(autouse=True)
def env(tmp_path):
    store.init(tmp_path / "b.db")


def test_finds_the_batteries_and_sorts_phones_from_the_house():
    found = {b["name"]: (b["group"], b["words"]) for b in battery.scan(house())}
    assert found == {"Backyard wide": ("house", "21%"), "SOS Button": ("house", "90%"),
                     "Zoey Smoke detector": ("house", "high"), "Back door": ("house", "OK"),
                     "Adam Mobile": ("phone", "8%")}


def test_the_house_once_a_day_and_phones_three_times():
    assert battery.due_groups(T(8, 7, 0)) == []
    assert battery.due_groups(T(8, 8, 1)) == ["phone"]                 # morning
    assert battery.due_groups(T(8, 8, 30)) == []                       # once
    assert battery.due_groups(T(8, 9, 0)) == ["house"]
    assert battery.due_groups(T(8, 13, 2)) == ["phone"]                # afternoon
    assert battery.due_groups(T(8, 20, 0)) == ["phone"]                # night
    assert battery.due_groups(T(8, 23, 0)) == []
    assert battery.due_groups(T(9, 9, 5)) == ["house", "phone"]        # the PC was off at 8: still caught up
    assert battery.due_groups(T(10, 12, 30)) == []                      # missed by hours: skipped, not late
    store.put(battery.PHONE_TIMES, "07:30")
    assert battery.times("phone") == [(7, 30)]


def test_a_check_lists_whats_low_in_that_group_only():
    low = battery.check(house(cam="18", phone="12"), ["house"])
    assert [b["name"] for b in low["house"]] == ["Backyard wide"] and "phone" not in low
    low = battery.check(house(cam="18", phone="12"), ["phone"])
    assert [b["name"] for b in low["phone"]] == ["Adam Mobile"]
    assert battery.check(house(cam="80", phone="90"), ["house", "phone"]) == {}


def test_warnings_go_to_the_owner(monkeypatch):
    from ghost_server import security
    sent = []
    monkeypatch.setattr(security, "notify", lambda text, title="", data=None: sent.append((title, text)))
    battery.warn(battery.check(house(cam="15", phone="10"), ["house", "phone"]))
    assert ("Low battery", "Battery low: Backyard wide 15%. Change or charge it soon.") in sent
    assert ("Charge your phone", "Phone battery low: Adam Mobile 10%. Put it on charge.") in sent


def test_threshold_ignore_and_the_spoken_report():
    store.put(battery.LOW, 35)
    assert "Backyard wide" in {b["name"] for b in battery.scan(house(cam="30")) if b["low"]}
    store.put(battery.IGNORE, "back door")
    assert "Back door" not in {b["name"] for b in battery.scan(house())}
    store.put(battery.LOW, 20)
    text = battery.report(house(cam="12"))
    assert text.startswith("Low: Adam Mobile 8%; Backyard wide 12%.") and "alarm panel" in text
