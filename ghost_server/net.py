"""Is the internet up? Checked in the background, so asking is instant and nobody waits on a dead line."""
from __future__ import annotations

import asyncio
import socket
import time

EVERY = 15                      # seconds between checks
TIMEOUT = 2.5
# Ghost's voice, then two that are nothing to do with Google: one company's bad day isn't "the internet"
HOSTS = (("generativelanguage.googleapis.com", 443), ("one.one.one.one", 443), ("www.home-assistant.io", 443))
_state = {"up": True, "misses": 0, "since": 0.0}


def _reach(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT):
            return True
    except OSError:
        return False


def check() -> bool:
    """One look. Two in a row must fail before Ghost says the internet is down; one success brings it back."""
    ok = any(_reach(h, p) for h, p in HOSTS)
    if ok:
        if not _state["up"]:
            _state["since"] = time.time()
        _state.update(up=True, misses=0)
    else:
        _state["misses"] += 1
        if _state["misses"] >= 2 and _state["up"]:
            _state.update(up=False, since=time.time())
    return _state["up"]


def up() -> bool:
    return _state["up"]


async def loop() -> None:
    while True:
        try:
            await asyncio.to_thread(check)
        except Exception:  # noqa: BLE001 — never let the check itself stop
            pass
        await asyncio.sleep(EVERY if _state["misses"] == 0 else 4)
