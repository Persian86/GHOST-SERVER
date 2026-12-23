"""Dimming, blinds and fan speeds."""
import pytest

from ghost_server import access, action_feedback, levels, store
from ghost_server.tools import Ctx, home


def e(eid, name, state="on", **attrs):
    return {"entity_id": eid, "state": state, "attributes": {"friendly_name": name, **attrs}}


def lamp(eid="light.lamp", name="Den Lamp", pct=50, **a):
    return e(eid, name, "on" if pct else "off", brightness=round(pct * 2.55) if pct else None, supported_color_modes=["brightness"], **a)


def blind(eid="cover.blind", name="Den Blind", pos=100, cls="blind", state=None, **a):
    return e(eid, name, state or ("open" if pos else "closed"), current_position=pos, device_class=cls, supported_features=15, **a)


def fan(pct=33, step=100 / 3):
    return e("fan.den", "Den Fan", "on" if pct else "off", percentage=pct, percentage_step=step, supported_features=1)


@pytest.fixture
def ha(monkeypatch):
    """A tiny Home Assistant that does what it's told."""
    class HA:
        rows, calls, room = [], [], ""

        def call(self, dom, svc, data):
            self.calls.append((svc, {k: v for k, v in data.items() if k != "entity_id"}, data["entity_id"]))
            s = next(r for r in self.rows if r["entity_id"] == data["entity_id"])
            a = s["attributes"] = dict(s["attributes"])
            if svc == "turn_on":
                s["state"] = "on"
                a["brightness"] = round(data.get("brightness_pct", 100) * 2.55)
            elif svc == "turn_off":
                s["state"] = "off"
            elif svc == "set_percentage":
                s["state"], a["percentage"] = "on", data["percentage"]
            elif svc in ("set_cover_position", "open_cover", "close_cover"):
                a["current_position"] = data.get("position", 100 if svc == "open_cover" else 0)
                s["state"] = "open" if a["current_position"] else "closed"
            return 200

        def say(self, **args):
            self.calls.clear()
            self.ctx = Ctx("d", "d", "live", extra={"room": self.room})
            return home.home_assistant(args, self.ctx)
    h = HA()
    h.calls = []
    monkeypatch.setattr(home, "_states", lambda: [dict(r) for r in h.rows])
    monkeypatch.setattr(home, "_call", h.call)
    monkeypatch.setattr(home, "READBACK_WAITS", (0,))
    monkeypatch.setattr(home, "places", lambda: {r["entity_id"]: ("Den", "") for r in h.rows})
    monkeypatch.setattr(access, "authorize_action", lambda *a, **k: None)
    return h


def sent(h):
    return [(s, *d.values()) for s, d, _ in h.calls]


def test_a_bit_brighter_and_dimmer(ha):
    ha.rows = [lamp(pct=50)]
    assert "Confirmed" in ha.say(action="adjust", target="den lights", direction="up") and sent(ha) == [("turn_on", 70)]
    ha.say(action="adjust", target="den lights", direction="down", amount="a lot")
    assert sent(ha) == [("turn_on", 30)]
    ha.say(action="adjust", target="den lights", direction="down", amount="10")
    assert sent(ha) == [("turn_on", 20)]


def test_dimmer_never_turns_a_light_off_and_the_ends_say_so(ha):
    ha.rows = [lamp(pct=10)]
    ha.say(action="adjust", target="den lamp", direction="down")
    assert sent(ha) == [("turn_on", 1)]
    assert "already" in ha.say(action="adjust", target="den lamp", direction="down") and not ha.calls
    ha.rows = [lamp(pct=100)]
    assert "already" in ha.say(action="adjust", target="den lamp", direction="up") and not ha.calls


def test_brighter_changes_only_the_lamps_that_are_on_and_can_dim(ha):
    ha.rows = [lamp(pct=40), lamp("light.two", "Den Two", 0), e("light.plain", "Den Plain", supported_color_modes=["onoff"]),
               e("switch.den_light", "Den Light")]
    ha.say(action="adjust", target="den lights", direction="up")
    assert [c[2] for c in ha.calls] == ["light.lamp"]


def test_dimming_a_dark_room_leaves_it_dark_and_brighter_turns_it_on_low(ha):
    ha.rows = [lamp(pct=0)]
    ha.say(action="adjust", target="den lights", direction="down")
    assert not ha.calls
    ha.say(action="adjust", target="den lights", direction="up")
    assert sent(ha) == [("turn_on", 20)]


def test_no_target_means_this_room_and_otherwise_asks(ha):
    ha.rows = [lamp()]
    assert "Which room" in ha.say(action="adjust", direction="up") and not ha.calls
    ha.room = "Den"
    ha.say(action="adjust", direction="up")
    assert sent(ha) == [("turn_on", 70)]


@pytest.mark.parametrize("position", [50, "halfway", "50%"])
def test_blinds_halfway(ha, position):
    ha.rows = [blind(), blind("cover.two", "Den Blind Two")]
    assert "Confirmed" in ha.say(action="set", target="den blinds", position=position)
    assert sent(ha) == [("set_cover_position", 50)] * 2


def test_blinds_a_bit_more_open_and_plain_open_need_no_question(ha):
    ha.rows = [blind(pos=50)]
    ha.say(action="adjust", target="den blinds", direction="up")
    assert sent(ha) == [("set_cover_position", 75)]
    assert "Confirmed" in ha.say(action="open", target="den blinds") and sent(ha) == [("open_cover",)]


@pytest.mark.parametrize("cover", [
    blind("cover.garage", "Garage Door", 0, "garage"), blind("cover.g", "Side Gate", 0, "gate"),
    blind("cover.front", "Front Entry", 0, "door"), blind("cover.x", "Mystery", 0, None),
    blind("cover.roller", "Roller Shutter", 0, "shutter"), blind("cover.w", "Skylight", 0, "window"),
    blind("cover.wrong", "Garage Roller", 0, "blind")])        # mislabelled: the name still counts
@pytest.mark.parametrize("ask", [dict(action="set", position=50), dict(action="set", position=1), dict(action="open"),
                                 dict(action="adjust", direction="up"), dict(action="toggle"), dict(action="set", brightness=50)])
def test_position_is_never_a_way_round_the_question_for_doors(ha, cover, ask):
    ha.rows = [cover]
    assert "CONFIRMATION NEEDED" in ha.say(target=cover["entity_id"], **ask) and not ha.calls


def test_a_blind_without_positions_says_so_but_still_opens(ha):
    b = e("cover.b", "Den Blind", "closed", device_class="blind", supported_features=3)
    ha.rows = [b]
    assert "only be fully open or closed" in ha.say(action="set", target="den blinds", position=50) and not ha.calls
    ha.say(action="set", target="den blinds", position=100)
    assert sent(ha) == [("open_cover",)]


def test_moving_blinds_are_reported_as_moving(ha, monkeypatch):
    ha.rows = [blind(pos=0)]
    monkeypatch.setattr(home, "_call", lambda d, s, data: ha.rows[0].update(state="opening") or 200)
    assert ha.say(action="set", target="den blinds", position=50).startswith("Moving now")
    assert action_feedback.public(ha.ctx)["phase"] == "accepted"


def test_stop_is_for_covers_only(ha):
    ha.rows = [blind(state="opening", pos=40), lamp()]
    ha.say(action="stop", target="den blinds")
    assert sent(ha) == [("stop_cover",)]
    assert "isn't a blind" in ha.say(action="stop", target="den lamp") and not ha.calls


@pytest.mark.parametrize("speed, pct", [("low", 33), ("medium", 66), ("high", 100), (100, 100), ("1", 33)])
def test_three_speed_fan(ha, speed, pct):
    ha.rows = [fan(0)]
    assert "Confirmed" in ha.say(action="set", target="den fan", speed=speed)
    assert sent(ha) == [("set_percentage", pct)]


def test_fan_steps_one_speed_at_a_time(ha):
    ha.rows = [fan(33)]
    for want in (66, 100):
        ha.say(action="adjust", target="den fan", direction="up")
        assert sent(ha) == [("set_percentage", want)]
    ha.say(action="adjust", target="den fan", direction="up")
    assert not ha.calls
    ha.say(action="set", target="den fan", speed="off")
    assert sent(ha) == [("turn_off",)]


def test_things_without_levels_and_nonsense_change_nothing(ha):
    ha.rows = [e("switch.kettle", "Kettle"), lamp()]
    assert "only turns on and off" in ha.say(action="adjust", target="kettle", direction="up")
    assert "level should be" in ha.say(action="set", target="den lamp", brightness="purple")
    assert "up or down" in ha.say(action="adjust", target="den lamp", direction="sideways")
    assert not ha.calls


def test_approval_only_skips_blinds_the_caller_vouched_for(monkeypatch):
    monkeypatch.setattr(access, "enabled", lambda: True)
    monkeypatch.setattr(access, "parent", lambda d: d)
    monkeypatch.setattr(access, "role", lambda d: "adult")
    monkeypatch.setattr(access, "limited", lambda d: d == "kid")
    monkeypatch.setattr(store, "device", lambda d: {"id": d, "revoked": 0, "approved": 1})
    plan = lambda eid, svc: {"services": [{"domain": "cover", "service": svc, "data": {"entity_id": eid}}]}
    for svc in ("open_cover", "set_cover_position"):
        assert "OWNER APPROVAL" in access.authorize_action("tab", "home_service", plan("cover.den", svc))
        assert access.authorize_action("tab", "home_service", plan("cover.den", svc), everyday_blinds=True) is None
        assert "OWNER APPROVAL" in access.authorize_action("tab", "home_service", plan("cover.garage", svc), everyday_blinds=True)
        assert "denied" in access.authorize_action("kid", "home_service", plan("cover.den", svc), everyday_blinds=True)


def test_levels_from_words():
    assert [levels.number(x) for x in ("halfway", "25%", 140, -3, "low", None, True, "nan", "blue")] == [50, 25, 100, 0, 33, None, None, None, None]
