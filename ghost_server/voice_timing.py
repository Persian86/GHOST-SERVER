"""How long people wait for Ghost. Only times are kept, never what was said."""
from __future__ import annotations

import math
import threading
import time
from collections import deque

from . import store

KEEP_DAYS = 30
LIMIT_MS = 120_000
KINDS = ("connect", "reply", "local")        # waking to ready; you stop talking to Ghost starting; the same without internet
_tools: dict[str, deque] = {}
_lock = threading.Lock()
_ready = ""


def _schema() -> None:
    global _ready
    here = str(id(store._con()))
    if _ready != here:
        store._con().executescript("CREATE TABLE IF NOT EXISTS voice_timing(device_id TEXT NOT NULL, kind TEXT NOT NULL, ms INTEGER NOT NULL, at REAL NOT NULL);"
                                   "CREATE INDEX IF NOT EXISTS voice_timing_at ON voice_timing(at);")
        _ready = here


def add(device_id: str, body: dict) -> int:
    _schema()
    n = 0
    for kind in KINDS:
        v = body.get(kind + "_ms")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 < v < LIMIT_MS:
            store.x("INSERT INTO voice_timing VALUES (?,?,?,?)", (device_id, kind, int(v), time.time()))
            n += 1
    store.x("DELETE FROM voice_timing WHERE at < ?", (time.time() - KEEP_DAYS * 86400,))
    return n


def tool(name: str, ms: float) -> None:
    from .tools import TOOLS
    if name in TOOLS:
        with _lock:
            _tools.setdefault(name, deque(maxlen=50)).append(ms)


def _at(values: list, share: float):
    s = sorted(values)
    return int(s[min(len(s) - 1, math.ceil(share * len(s)) - 1)]) if s else None


def report(days: int = 7) -> dict:
    _schema()
    since = time.time() - max(1, min(KEEP_DAYS, days)) * 86400
    by: dict[str, dict[str, list]] = {}
    for r in store.q("SELECT device_id, kind, ms FROM voice_timing WHERE at >= ?", (since,)):
        by.setdefault(r["device_id"], {}).setdefault(r["kind"], []).append(r["ms"])
    names = {d["id"]: d["name"] for d in store.devices()}
    devices = [{"name": names.get(did, "Removed device"), "count": len(k.get("reply", [])), "reply": _at(k.get("reply", []), .5),
                "reply_slow": _at(k.get("reply", []), .9), "connect": _at(k.get("connect", []), .5),
                "local": _at(k.get("local", []), .5)} for did, k in by.items()]
    with _lock:
        tools = [{"name": n, "ms": _at(list(v), .5), "count": len(v)} for n, v in _tools.items() if len(v) >= 3]
    return {"devices": sorted(devices, key=lambda d: d["name"].lower()), "tools": sorted(tools, key=lambda t: -t["ms"])[:5]}
