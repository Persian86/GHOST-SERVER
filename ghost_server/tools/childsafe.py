"""Asking a grown-up to lift the G limit (childsafe.py)."""
from __future__ import annotations

from . import Ctx, tool


@tool("grown_up_check", """Ask for a grown-up when child safety stopped something and the person wants it allowed
('I'm Dad, let us watch it', 'can you ask Mum?', 'unlock PG'). On a tablet this opens a face and voice check on
the screen; elsewhere it asks the owner's phone. how='phone' goes straight to the phone. It never lifts anything by
itself: only its result does. Tell them in one short sentence what happens next, then stop.""",
      {"type": "OBJECT", "properties": {
          "how": {"type": "STRING", "description": "check (default) | phone"},
          "what": {"type": "STRING", "description": "What they want to do, in a few plain words"}}})
def grown_up_check(args: dict, ctx: Ctx) -> str:
    from .. import access, childsafe, store
    from ..hub import hub
    did = access.parent(ctx.device_id)
    if childsafe.level(did) == "all":
        return "Nothing is limited here right now."
    row = store.device(did)
    what = " ".join(str(args.get("what") or "").split())[:80]
    if str(args.get("how") or "").lower() != "phone" and row and row["kind"] == "tablet" and childsafe.knows(did) \
            and hub.send_sync(did, {"type": "child_check", "what": what}):
        return "The grown-up check is opening on this screen. Say so in a few words; the conversation ends while it runs."
    r = childsafe.ask(did, f"They asked for: {what}." if what else "")
    return ("The owner's phone has been asked. Say it's up to them now. Nothing is allowed until they approve it."
            if r["asked"] else "The owner's phone isn't connected, so nobody could be asked. Nothing was allowed.")
