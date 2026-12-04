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
    monkeypatch.setattr(alarm, "_send", lambda m: sent.append(m) or 1)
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
