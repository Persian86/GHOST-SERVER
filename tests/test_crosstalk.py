"""A phone and a tablet in one room must not hold a conversation with each other."""
import pytest

from ghost_server import childwatch, crosstalk, store

LINE = "I'm really sorry, but I can't remember what we talked about last time. Is there something specific?"


@pytest.fixture
def two(tmp_path, monkeypatch):
    store.init(tmp_path / "x.db"); crosstalk._said.clear()
    hushed, watched = [], []
    monkeypatch.setattr(crosstalk, "hush", hushed.append)
    monkeypatch.setattr(childwatch, "heard", lambda d, r, t: watched.append((d, r)))
    return hushed, watched


def test_what_another_ghost_said_isnt_remembered_and_ends_the_conversation(two):
    hushed, watched = two
    store.add_turn("tablet", "assistant", LINE)
    store.add_turn("phone", "user", LINE.replace("talked", "spoke"))
    assert hushed == ["phone"] and [t["device_id"] for t in store.recent_turns()] == ["tablet"] and ("phone", "user") in watched


def test_people_are_still_heard(two):
    store.add_turn("tablet", "assistant", LINE)
    for device, said in (("phone", "What did we talk about?"), ("phone", "Goodbye."), ("tablet", LINE),
                         ("phone", "Can you turn the kitchen lights off and remember to lock the garage?")):
        store.add_turn(device, "user", said)
    assert two[0] == [] and len(store.recent_turns()) == 5


def test_an_old_line_is_no_echo(two):
    crosstalk.is_echo("tablet", "assistant", LINE, now=100.0)
    assert crosstalk.is_echo("phone", "user", LINE, now=130.0) and not crosstalk.is_echo("phone", "user", LINE, now=141.0)
