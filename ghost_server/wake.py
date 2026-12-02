"""One answer per "Hey Ghost": when several devices hear the wake word, the clearest one answers.

A device that hears the wake word claims it with how clearly it heard it (`score`: how far the
speech rose above that microphone's own background noise, in dB, so a quiet mic and a loud one
compare fairly). The first claim opens a short window; everyone who claims inside it is told
to answer or stand down when it closes. A claim that arrives a little later still loses to the
round in progress, so a slow device never answers on top of the winner.

Devices fail open: no server, or no reply within ~0.7 s, and they answer anyway.
"""
from __future__ import annotations

import asyncio
import time

WINDOW = .25          # seconds to wait for other devices that heard the same "Hey Ghost"
LATE = 2.0            # a claim this soon after a round started belongs to that round


class Arbiter:
    def __init__(self, late: float = LATE) -> None:
        self.late = late
        self.start = -1e9
        self.claims: dict[str, tuple[float, float]] = {}      # device → (score, when)
        self.winner = ""
        self.decided = asyncio.Event()
        self.last: dict = {}                                    # the most recent winner, for "where am I"

    def _decide(self) -> None:
        if self.decided.is_set():
            return
        self.winner = max(self.claims.items(), key=lambda kv: (kv[1][0], -kv[1][1]))[0] if self.claims else ""
        if self.winner:
            self.last = {"device_id": self.winner, "at": time.time(), "score": self.claims[self.winner][0]}
        self.decided.set()

    async def claim(self, device_id: str, score: float, window: float = WINDOW) -> bool:
        """True when this device should answer."""
        now = time.monotonic()
        try:
            score = max(-20., min(90., float(score)))
        except (TypeError, ValueError):
            score = 0.
        if now - self.start > self.late:                         # a new "Hey Ghost"
            self.start, self.claims, self.winner = now, {}, ""
            self.decided = asyncio.Event()
            asyncio.get_running_loop().call_later(window, self._decide)
        if self.decided.is_set():                           # someone is already answering
            return device_id == self.winner
        self.claims[device_id] = (score, now)
        await self.decided.wait()
        return device_id == self.winner


arbiter = Arbiter()


def last_heard(within: float = 600) -> str:
    """The device that last answered "Hey Ghost", if recent (who's nearest you)."""
    w = arbiter.last
    return str(w.get("device_id") or "") if w and time.time() - float(w.get("at") or 0) < within else ""
