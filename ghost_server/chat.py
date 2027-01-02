"""Text conversation with Claude and every tool — for agents without Gemini
Live (a quick text box, a watch, a script) and as a fallback when Live is down."""
from __future__ import annotations

import json

from . import music_handoff, store, tools
from .hub import hub
from .prompt import build

MAX_ROUNDS = 8
SELF = "this_device__"


VOICE_NOTE = ("This reply will be SPOKEN ALOUD by a small room speaker: plain sentences only - no markdown, "
              "lists, links or emoji. Keep it to one to three short sentences unless they ask for detail.")


def room_device(device: dict, room: str = "", satellite: str = "") -> dict:
    """A room speaker behind a hub (Home Assistant): its own name and conversation history."""
    label = (room or satellite or "room").strip()
    slug = "".join(ch for ch in label.lower() if ch.isalnum() or ch in "-_ ").strip().replace(" ", "-")[:40]
    return {"id": f"{device['id']}~{slug or 'room'}", "name": satellite or f"{label} speaker",
            "kind": "room", "room": room, "hub_id": device["id"]}


def reply(device: dict, text: str, voice: bool = False, say=None) -> dict:
    """[say] is given each sentence as soon as it's written, when the AI on this PC answers; the reply then has "said"."""
    store.add_turn(device["id"], "user", text)
    from . import access, childsafe, recall
    source = device.get("hub_id") or device["id"]
    from .quick_commands import timer_request
    direct = timer_request(text)
    if direct is not None:
        # The dispatcher resolves the parent's access profile while the full
        # room identity is retained for ringing the correct existing speaker.
        answer = tools.run('timer',direct,tools.Ctx(device['id'],device['name'],'chat',{'room':device.get('room','')}))
        store.add_turn(device['id'],'assistant',answer)
        return {'text':answer,'tools':['timer']}
    from . import local_commands, net
    offline = not net.up()
    if local_commands.available() and (offline or not access.limited(source)):
        # Plain rules first: instant for the everyday things, and all there is when the internet is down.
        quick = local_commands.run(text, device, only_sure=not offline)
        if quick is not None:
            store.add_turn(device["id"], "assistant", quick["text"])
            return {"text": quick["text"], "tools": [quick["tool"]] if quick["tool"] else []}
    from . import local_brain
    if local_brain.on_for(device):
        try:
            out = local_brain.reply(device, text, voice, say)
        except local_brain.Down:
            out = None                              # nothing was done: Claude answers this one
        if out is not None:
            store.add_turn(device["id"], "assistant", out["text"])
            local_brain.read_ahead_soon(device)
            return out
    from .claude import route
    from .tools.brain import claude
    decls = [d for d in tools.declarations("chat") if access.tool_allowed(source,d["name"]) and not childsafe.hidden(source,d["name"])]
    own = hub.conns[device["id"]].capabilities if hub.is_online(device["id"]) and not access.limited(source) else []
    blocked = set(childsafe.own_blocked(source))
    own = [c for c in own if c["name"] not in blocked]
    decls += [{"name": SELF + c["name"], "description": "[on THIS device] " + c.get("description", ""),
               "parameters": c.get("parameters") or {"type": "OBJECT", "properties": {}}} for c in own]
    system = build(device)
    if device.get("room"):
        r = device["room"]
        system += (f"\n\n[WHERE YOU ARE]\nThe person is talking to you from the {r}. 'Here', 'in here', 'this room' "
                   f"and things like 'the lights' or 'the fan' with no room named mean the {r} - pass "
                   f"'{r}' as the area/room when you use the smart home.")
    system += "\n\n" + (VOICE_NOTE if voice else "This is a TEXT chat; markdown is fine.")
    history = [{"role": "system", "content": system}]
    for t in recall.turns(device, 13)[:-1]:
        history.append({"role": "assistant" if t["role"] == "assistant" else "user", "content": t["text"]})
    history.append({"role": "user", "content": text})
    llm = claude(fast=route(history) == "fast")
    used = []
    music_started = False
    for _ in range(MAX_ROUNDS):
        answer, calls = llm.complete(history, tools=tools.to_claude(decls), timeout=120, max_tokens=3000)
        if not calls:
            break
        history.append({"role": "assistant", "content": answer or None, "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.args)}}
            for c in calls]})
        for c in calls:
            used.append(c.name)
            if c.name.startswith(SELF):
                denial = childsafe.REFUSED if c.name[len(SELF):] in childsafe.own_blocked(source) else access.authorize_action(source,"device_action",{"device_id":device["id"],"action":c.name[len(SELF):],"args":c.args})
                if denial:
                    result = denial
                    history.append({"role":"tool","tool_call_id":c.id,"content":result})
                    continue
                r = hub.call_sync(device["id"], c.name[len(SELF):], c.args)
                result = str(r.get("result")) if r.get("ok") else f"failed: {r.get('error')}"
            else:
                result = tools.run(c.name, c.args, tools.Ctx(device["id"], device["name"], "chat",
                                                             {"room": device.get("room", "")}))
            if music_handoff.starts_music(c.name, c.args, result):
                music_started = True
            history.append({"role": "tool", "tool_call_id": c.id, "content": result[:6000]})
    else:
        answer = "I got stuck in a loop of tool calls — try rephrasing."
    store.add_turn(device["id"], "assistant", answer)
    return {"text": answer, "tools": used, "music_started": music_started}

