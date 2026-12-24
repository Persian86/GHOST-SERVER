import time

import pytest

from ghost_server import store
from ghost_server.tools import Ctx, memory

DAY = 86400


@pytest.fixture
def talk():
    store.x("DELETE FROM turns")
    for age in (1, 60, 89.9, 90.1, 200):
        store.x("INSERT INTO turns (device_id, role, text, at) VALUES ('d','user',?,?)", (f"porch {age}", time.time() - age * DAY))
    yield lambda: [r["text"] for r in store.q("SELECT text FROM turns ORDER BY at DESC")]
    store.x("DELETE FROM turns")


def test_ninety_days_by_default_and_only_conversations(talk):
    store.add_fact("Likes tea", "Taste", "test")
    facts = len(store.q("SELECT id FROM facts"))
    assert store.prune_turns() == 2 and talk() == ["porch 1", "porch 60", "porch 89.9"]
    assert store.prune_turns() == 0 and len(store.q("SELECT id FROM facts")) == facts


@pytest.mark.parametrize("value", [0, "0", "", None, "ninety", "-5", "9.5", [], False])
def test_off_or_unreadable_deletes_nothing(talk, monkeypatch, value):
    monkeypatch.setattr(store, "get", lambda k: value)
    assert store.prune_turns() == 0 and len(talk()) == 5


def test_never_shorter_than_a_week(talk, monkeypatch):
    monkeypatch.setattr(store, "get", lambda k: 1)
    assert store.conversation_days() == 7


def test_looking_back_says_how_far_it_can_go(talk):
    out = memory.past_conversations({"words": "camera", "days": 365}, Ctx("d", "d", "live"))
    assert "last 90 days" in out and "only kept for 90 days" in out
