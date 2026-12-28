"""Two Ghosts talking to each other.

A phone and a tablet in one room can both be in a conversation. Each then hears the other's voice and answers it, on and on.
When what a device "heard" is what another Ghost just said, that line isn't remembered, and that device stops listening.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque

SPAN = 40            # s: lines are saved once an answer is finished, so an echo can turn up a while after it was said
LEAST, ALIKE = 5, .7  # words needed to be sure, and how many of them must match
_said: deque = deque(maxlen=40)       # (when, device, its words)
_lock = threading.Lock()


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_][\w']{2,}", str(text).lower()))


def is_echo(device_id: str, role: str, text: str, now: float | None = None) -> bool:
    """True when this device heard another Ghost, not a person. Everything said has to come through here to be known."""
    from . import access
    now, words = time.time() if now is None else now, _words(text)
    me = access.parent(device_id)
    with _lock:
        if role == "assistant":
            _said.append((now, me, words))
            return False
        return len(words) >= LEAST and any(who != me and 0 <= now - at <= SPAN and len(words & said) >= ALIKE * len(words)
                                           for at, who, said in _said)


def hush(device_id: str) -> None:
    """Tell it to stop listening. In its own thread: a line can be saved from the server's own loop, which mustn't wait."""
    def go() -> None:
        from .hub import hub
        if hub.is_online(device_id):
            hub.send_sync(device_id, {"type": "hush"})
    threading.Thread(target=go, name="hush", daemon=True).start()
