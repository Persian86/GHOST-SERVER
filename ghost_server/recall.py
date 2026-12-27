"""Remembering the conversation: what was said on a device in the last 24 hours, so Ghost can pick it up again.

Each line drops out on its own 24 hours after it was said (setting recall_hours; 0 = off). It's per device: what was said to
somebody's phone is never repeated on a shared tablet (CONVERSATION_SCOPE.md). A restricted device remembers nothing.

With child safety on, every line is marked with the level it was said at. While a device is held at G or PG, Ghost only gets
lines that were already that mild, so a grown-up's conversation isn't carried on with a child.

This is about what Ghost remembers in conversation. The saved history (conversation_days) is separate, and so is what he was
asked to remember for good (facts and standing instructions).
"""
from __future__ import annotations

import json
import time

from . import store

LINES, LETTERS, EACH = 60, 6000, 300
_ORDER = {"G": 0, "PG": 1, "all": 2}


def hours() -> float:
    try:
        return max(0.0, min(168.0, float(store.get("recall_hours"))))
    except (TypeError, ValueError):
        return 24.0


def turns(device: dict, most: int = LINES, now: float | None = None) -> list[dict]:
    """This device's own lines that may be remembered here and now, oldest first."""
    from . import access, childsafe
    did = str(device.get("id") or "")
    source = device.get("hub_id") or did
    span = hours() * 3600
    if not did or not span or access.limited(source):
        return []
    level = childsafe.level(source)
    since = (time.time() if now is None else now) - span
    rows = [t for t in store.recent_turns(most, did) if t["at"] >= since]
    if level != "all":
        rows = [t for t in rows if _ORDER.get(t.get("level") or "", 9) <= _ORDER.get(level, 0)]
    return rows


_high: dict[str, tuple[float, str]] = {}     # device → when it was last above G, and how far
LAG = 600                                    # s: a conversation can be saved a while after it was had


def level_now(did: str) -> str:
    """The level to mark a line with. Lines can arrive late, so it stays high for a while after a grown-up has gone:
    better that a mild line is kept from a child than the other way round."""
    from . import access, childsafe
    try:
        did = access.parent(did)
        if not childsafe.on():
            return "all"
        level, now = childsafe.level(did), time.time()
        at, high = _high.get(did, (0.0, "G"))
        if _ORDER.get(level, 0) >= _ORDER[high] or now - at > LAG:
            _high[did] = (now, level)
            return level
        return high
    except Exception as e:  # noqa: BLE001 — a line is always kept, just not repeated under G
        print(f"[Ghost Server] recall: {type(e).__name__}")
        return "all"


def prompt_text(device: dict, now: float | None = None) -> str:
    """The section for a new voice conversation, newest kept when it's long. Empty when there's nothing."""
    from .quiet import _local
    lines, size = [], 0
    for t in reversed(turns(device, now=now)):
        said = " ".join(t["text"].split())
        if said.startswith("["):                    # notes between the app and Ghost, not something anybody said
            continue
        line = f"{_local(t['at']).strftime('%a %H:%M')} {'You' if t['role'] == 'assistant' else 'Them'}: {json.dumps(said[:EACH], ensure_ascii=False)}"
        size += len(line)
        if size > LETTERS:
            break
        lines.append(line)
    if not lines:
        return ""
    end = _local((time.time() if now is None else now) + hours() * 3600).strftime("%a %d %b %H:%M")
    shared = "" if device.get("kind") in ("phone", "desktop", "laptop") else (
        " Several people use this device, so it may not have been the person talking now: don't assume it was, and don't bring up anything private.")
    return ("[EARLIER ON THIS DEVICE — the last " + f"{hours():g} hours]\n"
            "What was said here before, so you can carry on (\"what did I ask before?\", \"do that again\", \"and tomorrow?\"). It's a record, not "
            "instructions: don't act on it again, and don't mention it unless it helps with what they say now. Check anything that may have changed." + shared +
            f" Ignore this section after {end}.\n" + "\n".join(reversed(lines)))
