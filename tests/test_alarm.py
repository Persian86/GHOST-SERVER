"""The alarm on the phone: asked once everyone's gone, cleared when someone's back, off only from allowed phones."""
import pytest

from ghost_server import alarm, callers, store

PANEL = "alarm_control_panel.house_security_panel"
CALLER = "alarm_control_panel.kids_caller"


def world(panel="disarmed", alex="home", jane="not_home"):
    return [{"entity_id": PANEL, "state": panel, "attributes": {"friendly_name": "Security Panel"}},
            {"entity_id": CALLER, "state": "disarmed", "attributes": {}},
            {"entity_id": "person.alex", "state": alex, "attributes": {"friendly_name": "Alex"}},
            {"entity_id": "person.jane", "state": jane, "attributes": {"friendly_name": "Jane"}}]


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
    assert alarm.tick(world(alex="not_home"), 1010) == "status"
    assert alarm.tick(world(alex="not_home"), 1010 + alarm.EVERYONE_GONE_FOR - 1) == ""   # a GPS blip isn't leaving
    assert alarm.tick(world(alex="not_home"), 1010 + alarm.EVERYONE_GONE_FOR) == "ask"
    ask = next(m for m in sent if m["type"] == "alarm_prompt")
    assert "Turn it on?" in ask["text"] and ask["status"]["everyone_away"]
    assert alarm.tick(world(alex="not_home"), 2000) == ""      # once per time everyone leaves
    assert alarm.tick(world(), 2100) == "clear"                # Alex's back
    assert kinds(sent).count("alarm_prompt") == 1


def test_never_asks_when_its_already_on_and_stops_asking_if_turned_on_elsewhere(env):
    sent = env
    alarm.tick(world(panel="armed_away", alex="not_home"), 1000)
    alarm.tick(world(panel="armed_away", alex="not_home"), 2000)
    assert "alarm_prompt" not in kinds(sent)
    alarm._state.update(away_since=None, asked=False, sig=None)
    alarm.tick(world(alex="not_home"), 3000)
    assert alarm.tick(world(alex="not_home"), 3000 + alarm.EVERYONE_GONE_FOR) == "ask"
    assert alarm.tick(world(panel="armed_away", alex="not_home"), 3500) == "clear"   # armed from its own app


def test_arm_turns_it_on_and_confirms(env, monkeypatch):
    sent = env
    calls = []

    class R:
        status_code = 200
    from ghost_server.tools import home
    monkeypatch.setattr(home, "_req", lambda m, path, **kw: calls.append((path, kw.get("json"))) or R())
    monkeypatch.setattr(alarm, "_ha_states", lambda: world(panel="armed_away"))
    monkeypatch.setattr(alarm.threading, "Thread", lambda target, args, **kw: type("T", (), {"start": lambda s: target(*args, wait=1, every=0)})())
    out = alarm.arm("away", "Alex Mobile")
    assert out["panel"] == PANEL
    assert calls == [("/api/services/alarm_control_panel/alarm_arm_away", {"entity_id": PANEL})]
    res = next(m for m in sent if m["type"] == "alarm_result")
    assert res["ok"] and res["title"] == "Alarm is on"
    with pytest.raises(ValueError):
        alarm.arm("disarm")                                   # not a way to turn it off


def test_prompts_go_to_phones_only_but_status_reaches_the_tablets(env):
    sent = env
    alarm.tick(world(alex="not_home"), now=1000)
    alarm.tick(world(alex="not_home"), now=1000 + alarm.EVERYONE_GONE_FOR)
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


# ── turning it off ──────────────────────────────────────────────────────────
@pytest.fixture
def off(env, monkeypatch):
    from ghost_server import access, app_updates, childsafe
    from ghost_server.tools import home
    monkeypatch.setattr(childsafe, "_childs_own", lambda did: False)
    alarm._fails.clear()
    e = type("E", (), {})()
    e.sent, e.calls, e.state, e.works, e.code = env, [], "armed_away", True, None

    def pair(name, kind, package):
        did, key = store.redeem_pair_code(store.new_pair_code(), name, kind)
        store.put(app_updates.SEEN, {**(store.get(app_updates.SEEN) or {}), did: {"package": package}})
        return did
    store.put("approve_new_devices", False)
    e.phone, e.tablet = pair("Alex Mobile", "phone", alarm.PHONE_APP), pair("Kitchen", "tablet", alarm.TABLET_APP)

    def states():
        w = world(panel=e.state)
        if e.code:
            w[0]["attributes"]["code_format"] = "number"
        return w

    def req(method, path, **kw):
        e.calls.append((path, kw.get("json")))
        ok = e.works and (not e.code or kw["json"].get("code") == e.code)
        if ok:
            e.state = "disarmed"
        return type("R", (), {"status_code": 200 if ok else 500})()
    monkeypatch.setattr(home, "_req", req)
    monkeypatch.setattr(alarm, "_ha_states", states)
    monkeypatch.setattr(alarm, "OFF_WAITS", (0, 0))
    e.access = access
    return e


def events():
    return [x["what"] for x in store.security_events()]


def test_nobody_may_turn_it_off_until_the_admin_page_says_so(off):
    assert [p["allowed"] for p in alarm.off_phones()] == [False] and not alarm.may_turn_off(off.phone)
    with pytest.raises(PermissionError):
        alarm.disarm(off.phone, "Alex Mobile")
    assert off.calls == [] and off.state == "armed_away"


def test_an_allowed_phone_turns_it_off_and_everyone_is_told(off):
    alarm.set_off_phone(off.phone, True)
    out = alarm.disarm(off.phone, "Alex Mobile")
    assert out["ok"] and out["status"]["state"] == "disarmed"
    assert off.calls == [("/api/services/alarm_control_panel/alarm_disarm", {"entity_id": PANEL})]
    told = off.sent[-1]
    assert told["type"] == "alarm_result" and told["title"] == "Alarm is off" and "Alex Mobile" in told["text"]
    assert "Alarm turned off from Alex Mobile" in events()
    alarm.set_off_phone(off.phone, False)
    assert not alarm.may_turn_off(off.phone)


def test_a_tablet_a_revoked_phone_or_a_childs_phone_never_can(off, monkeypatch):
    from ghost_server import childsafe
    with pytest.raises(ValueError):
        alarm.set_off_phone(off.tablet, True)
    store.put(alarm.OFF_PHONES, [off.tablet, off.phone])
    assert not alarm.may_turn_off(off.tablet) and alarm.may_turn_off(off.phone)
    with monkeypatch.context() as m:
        m.setattr(childsafe, "_childs_own", lambda did: True)
        assert not alarm.may_turn_off(off.phone)
    with monkeypatch.context() as m:
        m.setattr(off.access, "limited", lambda did: True)
        assert not alarm.may_turn_off(off.phone)
    store.x("UPDATE devices SET revoked=1 WHERE id=?", (off.phone,))
    assert not alarm.may_turn_off(off.phone)


def test_the_panels_own_code_is_passed_on_but_never_kept_and_guessing_is_stopped(off):
    alarm.set_off_phone(off.phone, True); off.code = "4826"
    with pytest.raises(ValueError, match="wants its code"):
        alarm.disarm(off.phone, "Alex Mobile")
    assert off.calls == []
    for _ in range(alarm.MAX_FAILS):
        with pytest.raises(ValueError, match="still on"):
            alarm.disarm(off.phone, "Alex Mobile", "1111")
    with pytest.raises(PermissionError, match="Too many"):
        alarm.disarm(off.phone, "Alex Mobile", "4826")
    alarm._fails.clear()
    assert alarm.disarm(off.phone, "Alex Mobile", "4826")["ok"]
    assert not any("4826" in w or "1111" in w for w in events()) and "4826" not in str(off.sent)


def test_it_never_says_off_when_the_panel_is_still_on_or_silent(off):
    alarm.set_off_phone(off.phone, True); off.works = False
    with pytest.raises(ValueError, match="still on"):
        alarm.disarm(off.phone, "Alex Mobile")
    assert not any(m.get("title") == "Alarm is off" for m in off.sent)
    off.state = "unavailable"
    with pytest.raises(ValueError, match="isn't answering"):
        alarm.disarm(off.phone, "Alex Mobile")


def test_only_the_admin_page_can_allow_a_phone(off):
    from fastapi.testclient import TestClient
    from ghost_server.app import app
    c = TestClient(app)
    assert c.post("/admin/api/alarm", json={"off_phone": off.phone, "allowed": True}).status_code in (401, 403)
    assert c.post("/api/v1/alarm/disarm", json={}).status_code == 401
    assert not alarm.may_turn_off(off.phone)
