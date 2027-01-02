"""Saying an answer while it's still being written: each sentence is spoken as soon as it's complete."""
from __future__ import annotations

import asyncio
import re
from typing import AsyncIterator, Callable

SHORT = 15                                  # "Yes." on its own sounds clipped, so it waits for the next sentence
_END = re.compile(r"[.!?…][\"”’')]*(?=\s)|\n+")
_ABBREVIATION = re.compile(r"(?:\b(?:mr|mrs|ms|dr|st|rd|ave|no|vs|etc|e\.g|i\.e|a\.m|p\.m|approx)|\b[A-Z]|\d)\.$", re.I)


class Sentences:
    """Fed words as they're written; hands each sentence to [say] once it has ended."""

    def __init__(self, say: Callable[[str], None]):
        self.say, self.held, self.text = say, "", ""

    def add(self, piece: str) -> None:
        self.held += piece
        self.text += piece
        at = 0
        while m := _END.search(self.held, at):
            at = m.end()
            one = self.held[:at].strip()
            if len(one) < SHORT or (m.group() != "\n" and _ABBREVIATION.search(one)):
                continue
            self.say(one)
            self.held, at = self.held[at:], 0

    def finish(self) -> None:
        if self.held.strip():
            self.say(self.held.strip())
        self.held = ""


async def answer(dev: dict, text: str) -> AsyncIterator[tuple[bytes, int, str] | list | dict]:
    """Ask Ghost → each piece of speech as (sound, rate, words) as soon as there is one, before them a list of (tool, arguments) if any
    were used (for a small screen's cards), and last what chat.reply returned."""
    from . import chat, pc_speech
    loop, ready = asyncio.get_running_loop(), asyncio.Queue()

    def say(words: str, used: list | None = None) -> None:
        loop.call_soon_threadsafe(ready.put_nowait, (words, list(used or [])))
    work, shown = asyncio.create_task(asyncio.to_thread(chat.reply, dev, text, True, say)), 0
    work.add_done_callback(lambda _: ready.put_nowait(None))

    async def sound(words: str):
        try:
            return *(await pc_speech.say(words)), words
        except Exception:  # noqa: BLE001 — the words still show on screen
            return None
    while (one := await ready.get()) is not None:
        words, used = one
        if len(used) > shown:
            yield used[shown:]
            shown = len(used)
        if got := await sound(words):
            yield got
    try:
        out = await work
    except RuntimeError as e:
        out = {"text": str(e)[:200]}
    if len(out.get("calls") or []) > shown:
        yield out["calls"][shown:]
    if not out.get("said") and out["text"] and (got := await sound(out["text"])):
        yield got
    yield out
