"""Ghost's own mistakes: writing one down, and sending them to Claude."""
from __future__ import annotations

from . import Ctx, tool


@tool("own_mistakes", """Your own mistakes, so you can be improved. action = note: write one down, with what they wanted and what you
did instead. Do it when somebody says you got something wrong or did the wrong thing, or when you realise it yourself; first
put it right, and don't make a speech about it. action = send: send the new ones to Claude for suggestions, only when asked
("send your mistakes to Claude"). action = list: "what have you got wrong lately?".""",
      {"type": "OBJECT", "properties": {
          "action": {"type": "STRING", "description": "note | send | list"},
          "wanted": {"type": "STRING", "description": "For note: what they wanted"},
          "did": {"type": "STRING", "description": "For note: what you did instead, naming the tool you used and with what"}},
       "required": ["action"]})
def own_mistakes(args: dict, ctx: Ctx) -> str:
    from .. import learn
    if not learn.on():
        return "Learning from mistakes is switched off on the admin page. Nothing was written down."
    if learn._private(ctx.device_id):
        return "Nothing is written down on this device just now."
    action = str(args.get("action") or "").strip().lower()
    if action == "note":
        wanted, did = str(args.get("wanted") or "").strip(), str(args.get("did") or "").strip()
        if not wanted and not did:
            return "Say what they wanted and what you did instead."
        learn.note(ctx.device_id, "noticed", wanted=wanted, did_text=did)
        return "Written down. Now put it right for them."
    if action == "send":
        try:
            r = learn.review()
        except Exception as e:  # noqa: BLE001 — no key, no credit, no internet
            return f"That didn't work, and the mistakes are kept for next time: {str(e)[:160]}"
        if not r["sent"]:
            return "There are no new mistakes to send."
        return (f"Sent {r['sent']} to Claude. It suggests {r['lessons']} lessons and found {r['problems']} problems in the app. "
                "Nothing changes until they're accepted on the admin page, under Learning from mistakes.")
    if action == "list":
        items = learn.mistakes(limit=8)
        if not items:
            return "Nothing written down lately."
        return "\n".join(f"- {i['label']}: " + "; ".join(x for x in (i.get("wanted") and "wanted " + i["wanted"], i.get("did") and "did " + i["did"], i.get("said"), i.get("tool")) if x)
                         for i in items)
    return "action must be note, send or list."
