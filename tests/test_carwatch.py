"""A family car driving off with Guard off is news only when none of the family went with it."""
import pytest

from ghost_server import cameras, carwatch, guard, store


def who(**states):
    return [{"entity_id": f"person.{n}", "state": s} for n, s in states.items()]


@pytest.fixture(autouse=True)
def db(tmp_path):
    store.init(tmp_path / "c.db"); carwatch._home.clear(); carwatch.note(who(a="home", b="home"), 1000)


def test_somebody_leaving_with_it_is_fine_even_when_their_phone_is_late():
    assert carwatch.decide(who(a="home", b="home"), 5000, True, 5010) == "wait"
    carwatch.note(who(a="home", b="not_home"), 5200)
    assert carwatch.decide(who(a="home", b="not_home"), 5000, True, 5201) == "fine"


def test_everybody_still_home_is_an_alarm_after_the_wait():
    assert carwatch.decide(who(a="home", b="home"), 5000, True, 5299) == "wait" and carwatch.decide(who(a="home", b="home"), 5000, True, 5301) == "alert"


def test_nobody_home_is_an_alarm_at_once():
    carwatch.note(who(a="not_home", b="Work"), 2000)
    assert carwatch.decide(who(a="not_home", b="Work"), 5000, True, 5005) == "alert"


def test_phones_that_drop_out_are_no_reason_for_an_alarm_or_a_departure():
    carwatch.note(who(a="unknown", b="unavailable"), 4900); carwatch.note(who(a="home", b="home"), 4950)
    assert not store.get(carwatch.MOVES) and carwatch.decide(who(a="unknown"), 5000, True, 9000) == "fine" and carwatch.decide([], 5000, True, 9000) == "fine"


def test_a_visitors_car_is_not_ours():
    assert not carwatch.belongs("", 3000, 9000) and carwatch.decide(who(a="home"), 9000, False, 9999) == "fine"
    assert carwatch.belongs("Jane's car", 3000, 3100) and carwatch.belongs("", 3000, 3000 + 9 * 3600)
    carwatch.note(who(a="not_home", b="home"), 2000); carwatch.note(who(a="home", b="home"), 3300); assert carwatch.belongs("", 3000, 9000)


@pytest.mark.parametrize("left,told", [(True, 0), (False, 1)])
def test_it_is_said_urgently_or_not_at_all(monkeypatch, left, told):
    clock, said = [50000.0], []
    monkeypatch.setattr(carwatch.time, "time", lambda: clock[0]); monkeypatch.setattr(carwatch.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(carwatch, "_people", lambda: (lambda p: (carwatch.note(p, clock[0]), p)[1])(who(a="home", b="not_home" if left and clock[0] > 50100 else "home")))
    monkeypatch.setattr(guard, "_alert", lambda cam, frame, text, event, data, urgent=False: said.append((text, urgent)))
    carwatch.follow(cameras.Cam("camera.d", "Driveway", "ha"), b"", "car", "Jane's car", "", 1000, 50000.0)
    assert len(said) == told and all(u and "Jane's car left the Driveway" in t and "phone is still home" in t for t, u in said)
