"""Work that runs on its own. asyncio only holds a task loosely: one nobody keeps can vanish half done, and with it
the answer to "Hey Ghost" or a message to a tablet. This keeps hold of each until it has finished."""
from __future__ import annotations

import asyncio

_running: set = set()


def go(coro) -> asyncio.Task:
    task = asyncio.ensure_future(coro)
    _running.add(task)
    task.add_done_callback(_running.discard)
    return task
