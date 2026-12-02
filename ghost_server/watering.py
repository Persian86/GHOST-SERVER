"""Taps that turn themselves off: the garden hose and sprinklers (Home Assistant valves).

The irrigation timer has no countdown of its own in Home Assistant, so a tap Ghost opens is
closed again after a while: the minutes asked for ("water the garden for 20 minutes"), else
DEFAULT_MINUTES. The close times are kept in the store, so a server restart doesn't leave a
tap running.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import store

log = logging.getLogger("ghost.watering")

DEFAULT_MINUTES = 15
MAX_MINUTES = 180
KEY = "valve_close_at"


def minutes(asked) -> int:
    """How long to leave it on: what was asked (capped), else the default."""
    try:
        m = int(float(asked))
    except (TypeError, ValueError):
        return DEFAULT_MINUTES
    return DEFAULT_MINUTES if m <= 0 else min(m, MAX_MINUTES)


def opened(entity_id: str, mins: int, now: float | None = None) -> None:
    due = dict(store.get(KEY) or {})
    due[entity_id] = (now or time.time()) + mins * 60
    store.put(KEY, due)


def closed(entity_id: str) -> None:
    due = dict(store.get(KEY) or {})
    if due.pop(entity_id, None) is not None:
        store.put(KEY, due)


def due_now(now: float | None = None) -> list[str]:
    now = now or time.time()
    return [e for e, at in (store.get(KEY) or {}).items() if float(at) <= now]


def close_due(now: float | None = None) -> list[str]:
    """Close every tap whose time is up. A failed close is tried again next time round."""
    from .tools.home import _send
    done = []
    for eid in due_now(now):
        try:
            _send("valve", "close_valve", {"entity_id": eid})
            closed(eid)
            done.append(eid)
            log.info("Turned off %s (time up)", eid)
        except Exception as e:  # noqa: BLE001
            log.warning("Couldn't turn off %s yet: %s", eid, e)
    return done


async def valve_loop() -> None:
    while True:
        await asyncio.sleep(20)
        if store.get(KEY):
            try:
                await asyncio.to_thread(close_due)
            except Exception:  # noqa: BLE001
                log.exception("watering check failed")
