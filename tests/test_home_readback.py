"""A light that reports its new state a second late must still be confirmed, not 'still off'."""
from ghost_server import store, tools
from ghost_server.tools import home


def test_action_waits_for_the_light_to_report(tmp_path, monkeypatch):
    store.init(tmp_path / "h.db")
    tools.load()
    reads = {"n": 0}
    off = {"entity_id": "light.kitchen", "state": "off", "attributes": {"friendly_name": "Kitchen light"}}
    on = {"entity_id": "light.kitchen", "state": "on", "attributes": {"friendly_name": "Kitchen light"}}

    def states():
        reads["n"] += 1
        return [off] if reads["n"] <= 2 else [on]      # resolve + first read-back still say off

    sent = []
    monkeypatch.setattr(home, "_states", states)
    monkeypatch.setattr(home, "_send", lambda d, s, data: sent.append((d, s, data)))
    monkeypatch.setattr(home, "READBACK_WAITS", (0, 0.01, 0.01))
    out = tools.run("home_assistant", {"action": "on", "target": "light.kitchen"}, tools.Ctx())
    assert sent and "Confirmed" in out and "on" in out
