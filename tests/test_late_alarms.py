"""Timers that came due while the server was off or restarting."""
import asyncio
import time

import pytest

from ghost_server import household as hh, store


@pytest.fixture
def rang(tmp_path, monkeypatch):
    monkeypatch.setattr(hh, "_push", lambda m: None)
    out = []

    async def ring(t):
        out.append(t["id"])

    async def push(m):
        pass
    monkeypatch.setattr(hh, "_ring", ring)
    monkeypatch.setattr(hh, "_push_async", push)
    monkeypatch.setattr(hh, "_spoken", lambda t: False)
    hh._schema()
    store.x("DELETE FROM timers")
    yield out
    store.x("DELETE FROM timers")


def run_loop(seconds=0.15):
    async def go():
        task = asyncio.create_task(hh.timer_loop(0.02))
        await asyncio.sleep(seconds)
        task.cancel()
    asyncio.run(go())


def overdue(t, seconds):
    store.x("UPDATE timers SET ends_at=? WHERE id=?", (time.time() - seconds, t["id"]))


def status(tid):
    return store.q("SELECT status, ends_at FROM timers WHERE id=?", (tid,))[0]


def test_hours_late_does_not_ring(rang, monkeypatch):
    monkeypatch.setattr(hh, "RECONNECT_GRACE", 0)
    t = hh.set_timer(60, "eggs")
    overdue(t, 3 * 3600)
    run_loop()
    assert rang == [] and status(t["id"])["status"] == "done"


def test_late_repeating_alarm_moves_to_its_next_day(rang, monkeypatch):
    monkeypatch.setattr(hh, "RECONNECT_GRACE", 0)
    hh.set_alarm("6:30am", "", "every day")
    tid = hh.timers()[0]["id"]
    overdue({"id": tid}, 3 * 3600)
    run_loop()
    row = status(tid)
    assert rang == [] and row["status"] == "running" and row["ends_at"] > time.time()


def test_due_during_a_restart_waits_for_devices_then_rings(rang, monkeypatch):
    t = hh.set_timer(60, "eggs")
    overdue(t, 30)
    monkeypatch.setattr(hh, "RECONNECT_GRACE", 30)
    run_loop()
    assert rang == [] and status(t["id"])["status"] == "running"
    monkeypatch.setattr(hh, "RECONNECT_GRACE", 0)
    run_loop()
    assert rang == [t["id"]]


def test_a_timer_due_now_rings_at_once(rang, monkeypatch):
    monkeypatch.setattr(hh, "RECONNECT_GRACE", 30)
    t = hh.set_timer(1, "tea")
    store.x("UPDATE timers SET ends_at=? WHERE id=?", (time.time() + 1.5, t["id"]))      # due well after the loop starts, even on a slow machine
    run_loop(2.5)
    assert rang == [t["id"]]
