"""Call buttons: Mia's caller opens Mia Camera on the tablets."""
import pytest

from ghost_server import callers, cameras, store

MIA = cameras.Cam("camera.mia", "Mia Camera", "ha")
E = "alarm_control_panel.mia_bedroom_mia_caller"


@pytest.fixture
def env(tmp_path, monkeypatch):
    store.init(tmp_path / "c.db")
    store.put(callers.SETTING, f"{E} = Mia Camera = Mia's calling from her room")
    callers._last.clear()
    callers._fired.clear()
    sent, timers = [], []
    monkeypatch.setattr(callers.cameras, "find", lambda name, cams=None: [MIA] if "mia" in name.lower() else [])
    monkeypatch.setattr(callers.cameras, "snapshot", lambda cam, timeout=8: b"jpeg")
    from ghost_server import door
    monkeypatch.setattr(door, "deliver", lambda text, cam, jpeg=b"", urgent=False, kind="": sent.append((text, cam.name, urgent)))
    monkeypatch.setattr(callers.threading, "Timer", lambda t, f, args=(): type("T", (), {"start": lambda s: timers.append((t, f, args))})())
    return sent, timers


def test_a_press_opens_the_camera_and_says_who(env):
    sent, timers = env
    assert callers.check({E: "disarmed"}, 100) == []           # first look: just remember
    assert callers.check({E: "triggered"}, 102) == ["Mia's calling from her room"]
    assert sent == [("Mia's calling from her room", "Mia Camera", True)]
    assert timers and timers[0][0] == callers.RESET_AFTER        # reset for the next press


def test_still_triggered_is_not_a_new_call_and_a_restart_never_fires(env):
    sent, _ = env
    callers.check({E: "triggered"}, 100)                          # Ghost restarted while it was triggered
    callers.check({E: "triggered"}, 105)
    assert sent == []
    callers.check({E: "disarmed"}, 110)
    callers.check({E: "triggered"}, 111)
    callers.check({E: "disarmed"}, 112)
    callers.check({E: "triggered"}, 113)                          # a double press is one call
    assert len(sent) == 1


def test_reset_only_touches_listed_callers(env, monkeypatch):
    posted = []
    import ghost_server.tools.home as home
    monkeypatch.setattr(home, "_req", lambda m, p, **k: posted.append((p, k.get("json"))))
    callers.reset("alarm_control_panel.house_alarm")
    callers.reset(E)
    assert posted == [("/api/services/alarm_control_panel/alarm_disarm", {"entity_id": E})]


def test_rules_are_read_from_simple_lines(env):
    store.put(callers.SETTING, f"{E} = Mia Camera\nnot a rule\nevent.kitchen_button = Kitchen = Kitchen button")
    assert [(r["entity"], r["camera"], r["say"]) for r in callers.rules()] == [
        (E, "Mia Camera", ""), ("event.kitchen_button", "Kitchen", "Kitchen button")]
