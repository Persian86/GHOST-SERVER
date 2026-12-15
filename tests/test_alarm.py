"""The alarm on the phone: asked once everyone's gone, cleared when someone's back, arm only."""
import pytest

from ghost_server import alarm, callers, store

PANEL = "alarm_control_panel.house_security_panel"
CALLER = "alarm_control_panel.kids_caller"


def world(panel="disarmed", adam="home", hayley="not_home"):
    return [{"entity_id": PANEL, "state": panel, "attributes": {"friendly_name": "Security Panel"}},
            {"entity_id": CALLER, "state": "disarmed", "attributes": {}},
            {"entity_id": "person.adam", "state": adam, "attributes": {"friendly_name": "Adam"}},
            {"entity_id": "person.hayley", "state": hayley, "attributes": {"friendly_name": "Hayley"}}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    store.init(tmp_path / "a.db")
    store.put(callers.SETTING, f"{CALLER} = Kids Camera")
    alarm._state.update(away_since=None, asked=False, sig=None, last={})
    sent = []
    monkeypatch.setattr(alarm, "_send", lambda m, tablets_too=False: sent.append(dict(m, _tablets=tablets_too)) or 1)
    return sent


def kinds(sent):
    return [m["type"] for m in sent]


def test_the_security_panel_is_found_and_call_buttons_are_never_it(env):
    assert alarm.panel_entity(world()) == PANEL
    store.put(alarm.PANEL, "alarm_control_panel.missing")
    assert alarm.panel_entity(world()) == ""
    with pytest.raises(ValueError):
        alarm.save_panel("light.kitchen")


def test_asks_once_after_everyone_has_been_gone_a_while_and_clears_when_someone_is_back(env):
    sent = env
    assert alarm.tick(world(), 1000) == "status"               # first look: just the card
    assert alarm.tick(world(adam="not_home"), 1010) == "status"
    assert alarm.tick(world(adam="not_home"), 1010 + alarm.EVERYONE_GONE_FOR - 1) == ""   # a GPS blip isn't leaving
    assert alarm.tick(world(adam="not_home"), 1010 + alarm.EVERYONE_GONE_FOR) == "ask"
    ask = next(m for m in sent if m["type"] == "alarm_prompt")
    assert "Turn it on?" in ask["text"] and ask["status"]["everyone_away"]
    assert alarm.tick(world(adam="not_home"), 2000) == ""      # once per time everyone leaves
    assert alarm.tick(world(), 2100) == "clear"                # Adam's back
    assert kinds(sent).count("alarm_prompt") == 1


def test_never_asks_when_its_already_on_and_stops_asking_if_turned_on_elsewhere(env):
    sent = env
    alarm.tick(world(panel="armed_away", adam="not_home"), 1000)
    alarm.tick(world(panel="armed_away", adam="not_home"), 2000)
    assert "alarm_prompt" not in kinds(sent)
    alarm._state.update(away_since=None, asked=False, sig=None)
    alarm.tick(world(adam="not_home"), 3000)
    assert alarm.tick(world(adam="not_home"), 3000 + alarm.EVERYONE_GONE_FOR) == "ask"
    assert alarm.tick(world(panel="armed_away", adam="not_home"), 3500) == "clear"   # armed from its own app


def test_arm_turns_it_on_and_confirms(env, monkeypatch):
    sent = env
    calls = []

    class R:
        status_code = 200
    from ghost_server.tools import home
    monkeypatch.setattr(home, "_req", lambda m, path, **kw: calls.append((path, kw.get("json"))) or R())
    monkeypatch.setattr(alarm, "_ha_states", lambda: world(panel="armed_away"))
    monkeypatch.setattr(alarm.threading, "Thread", lambda target, args, **kw: type("T", (), {"start": lambda s: target(*args, wait=1, every=0)})())
    out = alarm.arm("away", "Adam Mobile")
    assert out["panel"] == PANEL
    assert calls == [("/api/services/alarm_control_panel/alarm_arm_away", {"entity_id": PANEL})]
    res = next(m for m in sent if m["type"] == "alarm_result")
    assert res["ok"] and res["title"] == "Alarm is on"
    with pytest.raises(ValueError):
        alarm.arm("disarm")                                   # phones can only turn it on


def test_prompts_go_to_phones_only_but_status_reaches_the_tablets(env):
    sent = env
    alarm.tick(world(adam="not_home"), now=1000)
    alarm.tick(world(adam="not_home"), now=1000 + alarm.EVERYONE_GONE_FOR)
    prompt = next(m for m in sent if m["type"] == "alarm_prompt")
    status = next(m for m in sent if m["type"] == "alarm_status")
    assert prompt["_tablets"] is False and status["_tablets"] is True


def test_security_page_lists_problems_first(env):
    states = world() + [
        {"entity_id": "binary_sensor.hall_smoke", "state": "off", "attributes": {"device_class": "smoke", "friendly_name": "Hall smoke"}},
        {"entity_id": "binary_sensor.kitchen_smoke", "state": "unavailable", "attributes": {"device_class": "smoke", "friendly_name": "Kitchen smoke"}},
        {"entity_id": "binary_sensor.sos_button", "state": "off", "attributes": {"friendly_name": "SOS"}},
        {"entity_id": "binary_sensor.front_door", "state": "on", "attributes": {"device_class": "door", "friendly_name": "Front door"}},
        {"entity_id": "binary_sensor.motion_hall", "state": "on", "attributes": {"device_class": "motion"}},
        {"entity_id": "binary_sensor.prosody", "state": "on", "attributes": {}},
        {"entity_id": "sensor.door_battery", "state": "8", "attributes": {"device_class": "battery", "unit_of_measurement": "%", "friendly_name": "Door sensor battery"}},
    ]
    out = alarm.summary(states)
    assert out["alarm"]["panel"] == PANEL
    names = [(c["name"], c["ok"], c["words"]) for c in out["checks"]]
    assert names[0] == ("Kitchen smoke", False, "Not reporting")
    assert ("Hall smoke", True, "OK") in names and ("SOS", True, "Ready") in names
    assert ("Front door", True, "Open") in names
    assert len(names) == 4                                   # motion and unrelated sensors aren't checks
    assert out["low_batteries"] == [{"name": "Door sensor", "words": "8%"}] or out["low_batteries"][0]["words"] == "8%"
    assert out["problems"] == 2


def test_a_sensor_that_goes_quiet_is_reported_once_and_again_when_back(env, monkeypatch):
    from ghost_server import security
    told = []
    monkeypatch.setattr(security, "notify", lambda text, title="", data=None: told.append(title) or 1)
    smoke = {"entity_id": "binary_sensor.hall_smoke", "state": "off", "attributes": {"device_class": "smoke", "friendly_name": "Hall smoke"}}
    gone = dict(smoke, state="unavailable")
    assert alarm.quiet_check(world() + [smoke], now=0) == []
    assert alarm.quiet_check(world() + [gone], now=100) == []                       # just dropped out
    assert alarm.quiet_check(world() + [gone], now=100 + alarm.QUIET_FOR - 1) == []
    sent = alarm.quiet_check(world() + [gone], now=100 + alarm.QUIET_FOR)
    assert len(sent) == 1 and "Hall smoke" in sent[0]
    assert alarm.quiet_check(world() + [gone], now=100 + 2 * alarm.QUIET_FOR) == []  # once, not every check
    back = alarm.quiet_check(world() + [smoke], now=200 + 2 * alarm.QUIET_FOR)
    assert back == ["Hall smoke is reporting again."]
    assert told == ["A sensor has gone quiet", "Sensor back"]


def test_a_short_dropout_is_forgotten_without_a_message(env, monkeypatch):
    from ghost_server import security
    monkeypatch.setattr(security, "notify", lambda *a, **k: pytest.fail("no message for a blip"))
    smoke = {"entity_id": "binary_sensor.hall_smoke", "state": "off", "attributes": {"device_class": "smoke"}}
    alarm.quiet_check(world() + [dict(smoke, state="unavailable")], now=0)
    assert alarm.quiet_check(world() + [smoke], now=60) == []
    assert store.get(alarm.QUIET) == {}


def test_the_alarm_panel_itself_is_watched(env, monkeypatch):
    from ghost_server import security
    monkeypatch.setattr(security, "notify", lambda *a, **k: 1)
    sent = alarm.quiet_check(world(panel="unavailable"), now=0)
    sent = alarm.quiet_check(world(panel="unavailable"), now=alarm.QUIET_FOR)
    assert sent and "Security Panel" in sent[0]
