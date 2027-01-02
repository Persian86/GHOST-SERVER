"""Bounded PCM voice conversations for small room devices.

Cloud credentials remain on the server. Device approval and household tool
ceilings are the same as the existing phone/desktop session API.
"""
from __future__ import annotations

import asyncio
import json
import time

import numpy as np
from fastapi import WebSocketDisconnect

from . import music_handoff, access, cards, childsafe, live, local_brain, prompt, store, tools

# Screens running the continuous protocol show cards. Without this the model
# believes it is a speaker and answers "show me the weather" with "I'm audio only".
SCREEN_NOTE = ("\n\n[THIS DEVICE HAS A SCREEN]\nThis device has a touchscreen. Whenever you call the "
               "weather tool here, a forecast card (temperature, conditions and the next 3 days) "
               "appears on the screen automatically. So when asked to show, display or check the "
               "weather or forecast, call the weather tool, then give a short spoken summary - "
               "never say this device is audio-only or cannot show things.")

MAX_INPUT_SECONDS = 20
MAX_SESSION_SECONDS = 100
MAX_CONVERSATION_SECONDS = 300
MAX_CONVERSATION_TURNS = 12
# A long answer ("count to 100") streams for well over a minute. The device
# sends nothing while it plays, so the reply phase must not use the 70 s
# between-turns wait, and the spoken-reply cap must allow long answers.
REPLY_WAIT_SECONDS = 240
MAX_REPLY_AUDIO_SECONDS = 180
BETWEEN_TURNS_WAIT_SECONDS = 70

# Saying goodbye ends the conversation: after "thanks", "that's all", "bye",
# "goodnight" and friends (or a turn where nothing was actually said) the room
# screen stops listening. A short reply made only of these words counts, so
# "ok thanks Ghost, that's all" and "nah I'm good mate" end it, while anything
# with a real request in it ("thanks, now turn off the lights") carries on.
_CLOSING = {                      # at least one of these must be said
    "thanks", "thank", "thankyou", "ta", "cheers", "bye", "byebye", "goodbye", "goodnight",
    "night", "nite", "later", "laters", "all", "it", "nothing", "no", "nope", "nah",
    "stop", "cancel", "nevermind", "mind", "done", "finished", "enough",
}
_FILLER = {                       # may surround them
    "ok", "okay", "alright", "right", "cool", "great", "awesome", "perfect", "lovely",
    "brilliant", "good", "fine", "sweet", "yeah", "yep", "yes", "so", "and", "just",
    "you", "very", "much", "heaps", "mate", "ghost", "hey", "please", "for", "now",
    "thats", "that", "is", "ill", "be", "will", "thatll", "im", "i", "am", "were", "we",
    "else", "see", "ya", "soon", "never", "have", "a", "nice", "night", "sleep",
    "well", "tonight", "today", "really", "appreciate", "it", "the", "help", "go",
}


def conversation_over(heard: str) -> bool:
    """True when the user's last turn means the conversation should end:
    nothing was transcribed (room noise, not speech) or it was a goodbye."""
    words = "".join(c for c in (heard or "").lower().replace("'", "")
                    if c.isalnum() or c.isspace()).split()
    if not words:
        return True
    if len(words) > 10:
        return False
    return (all(w in _CLOSING or w in _FILLER for w in words)
            and any(w in _CLOSING for w in words))
_active: set[str] = set()


class PCM16k:
    """Streaming 24 kHz -> 16 kHz linear resampler, invariant to packet cuts."""
    def __init__(self):
        self.tail = np.empty(0, dtype=np.float64)
        self.position = 0.0

    def feed(self, pcm: bytes) -> bytes:
        if len(pcm) % 2:
            raise ValueError("unaligned PCM")
        samples = np.concatenate((self.tail, np.frombuffer(pcm, dtype="<i2").astype(np.float64)))
        points = np.arange(self.position, max(0, len(samples) - 1), 1.5)
        out = np.interp(points, np.arange(len(samples)), samples) if len(points) else np.empty(0)
        self.position = (float(points[-1]) + 1.5 if len(points) else self.position)
        drop = max(0, len(samples) - 1)
        self.tail = samples[drop:]
        self.position -= drop
        return np.rint(out).clip(-32768, 32767).astype("<i2").tobytes()


def check_pcm(data: bytes, total: int, elapsed: float) -> int:
    if not data or len(data) > 4096 or len(data) % 2:
        raise ValueError("invalid audio frame")
    total += len(data)
    if total > 32000 * MAX_INPUT_SECONDS or total > 8192 + max(0, elapsed) * 40000:
        raise ValueError("audio limit exceeded")
    return total


def policy(row):
    """A credential, not a claimed room or voice identity, selects permissions."""
    if row is None or row["revoked"] or not row["approved"]:
        raise PermissionError("device is no longer approved")
    access.check_route(row["id"], "GET", "/api/v1/session")


# Hint the transcript toward Australian English so short phrases aren't heard
# as another language. Dropped for good if a model or SDK refuses it.
_LANGUAGE_HINT = {"on": True}


def _transcription(types):
    if _LANGUAGE_HINT["on"]:
        try:
            return types.AudioTranscriptionConfig(language_codes=["en-AU", "en-US"])
        except Exception:
            _LANGUAGE_HINT["on"] = False
    return {}


def _duck(did):
    try:
        from . import duck
        return duck.duck(did)
    except Exception as exc:  # noqa: BLE001 — music staying loud must never stop an answer
        print(f"[room-voice] couldn't turn the music down: {type(exc).__name__}", flush=True)
        return []


async def _unduck_after(ducking, did):
    """Once the music was turned down (that may still be under way), turn it back up."""
    try:
        if not await ducking:
            return
        from . import duck
        await asyncio.get_running_loop().run_in_executor(None, duck.restore, did)
    except Exception as exc:  # noqa: BLE001
        print(f"[room-voice] couldn't turn the music back up: {type(exc).__name__}", flush=True)


async def _on_this_pc(ws, row, event, current, send_lock, continuous):
    """The same conversation, heard, answered and spoken by the AI on this PC (local_brain.py). Nothing goes to Gemini."""
    import base64

    from . import aloud, local_commands, pc_speech, rooms, voices
    did, name = row["id"], row["name"]
    dev = {"id": did, "name": name, "kind": row["kind"]}
    dev["room"] = rooms.device_room(dev)

    def whose(pcm):
        try:
            voices.identify(base64.b64encode(pcm[-12 * 32000:]).decode(), did)
        except Exception:  # noqa: BLE001 — too short, or nobody has recorded a voice: child safety stays on
            pass

    async def ready():
        await event("ready", input_rate=16000, output_rate=16000, max_seconds=MAX_INPUT_SECONDS, **({"continuous": True} if continuous else {}))

    async def control(wait):
        """The next frame: bytes of sound, or a command's name. None when it was cancelled."""
        message = await asyncio.wait_for(ws.receive(), wait)
        current()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect()
        if message.get("bytes") is not None:
            return message["bytes"]
        raw = message.get("text") or ""
        if len(raw) > 128:
            raise ValueError("control frame too large")
        said = json.loads(raw).get("type")
        return None if said == "cancel" else said

    async def show(used):
        """Cards for what was looked up, before he talks about it."""
        for tool, args in used[:3] if continuous else []:
            try:
                card = await asyncio.wait_for(asyncio.to_thread(cards.for_tool, tool, args, store.get("city")), 4)
                if card:
                    async with send_lock:
                        await asyncio.wait_for(ws.send_json(card), 5)
            except Exception as exc:  # noqa: BLE001 — a card never breaks the spoken answer
                print(f"[room-voice] card for {tool} skipped: {type(exc).__name__}", flush=True)

    async def answer(pcm):
        """Sends the answer as it's ready → what was heard, and what chat.reply returned."""
        who = asyncio.create_task(asyncio.to_thread(whose, pcm))
        heard = (await pc_speech.transcribe(pcm)).strip()
        if heard:
            heard = await asyncio.to_thread(local_commands.mend, heard, dev["room"])
        await asyncio.wait([who], timeout=1.5)              # child safety goes by who is talking
        if not heard:
            return "", {"text": ""}
        if await asyncio.to_thread(local_brain.overheard, dev, heard):
            await asyncio.to_thread(local_brain.ignore, dev, heard)
            return "", {"text": ""}
        out, sent = {"text": ""}, 0
        async for got in aloud.answer(dev, heard):
            if isinstance(got, dict):
                out = got
                break
            current()
            if isinstance(got, list):
                await show(got)
                continue
            sound = pc_speech._resample(*got[:2])[:32000 * MAX_REPLY_AUDIO_SECONDS - sent]
            if sound and not sent:
                await event("speaking")
            sent += len(sound)
            for i in range(0, len(sound), 2048):
                async with send_lock:
                    await asyncio.wait_for(ws.send_bytes(sound[i:i + 2048]), 5)
        local_brain.read_ahead_soon(dev)
        return heard, out

    async with asyncio.timeout(MAX_CONVERSATION_SECONDS if continuous else MAX_SESSION_SECONDS):
        await ready()
        for turn in range(1, MAX_CONVERSATION_TURNS + 1):
            pcm, began = bytearray(), time.monotonic()
            while True:
                got = await control(MAX_INPUT_SECONDS + 5)
                if got is None:
                    return
                if isinstance(got, bytes):
                    check_pcm(got, len(pcm), time.monotonic() - began)
                    pcm += got
                elif got == "stop" and pcm:
                    break
                else:
                    raise ValueError("empty recording" if got == "stop" else "unexpected control frame")
            await event("thinking")
            work, gone = asyncio.create_task(answer(bytes(pcm))), asyncio.create_task(control(REPLY_WAIT_SECONDS))
            try:
                await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
                if gone.done():
                    if gone.result() is None:               # cancelled, or it raises because the screen went away
                        return
                    raise ValueError("unexpected control frame")
                heard, out = await work
                current()
            finally:
                work.cancel()
                gone.cancel()
                await asyncio.gather(work, gone, return_exceptions=True)
            if not continuous or turn >= MAX_CONVERSATION_TURNS or out.get("music_started") or conversation_over(heard):
                await event("done", **({"follow_up": False} if continuous else {}))
                return
            await event("done", follow_up=True)
            got = await control(BETWEEN_TURNS_WAIT_SECONDS)
            if got is None:
                return
            if got != "start":
                raise ValueError("unexpected control frame")
            await ready()


async def serve(ws, row, reauthorize, *, client_factory=None, continuous=False, wake=None):
    """An explicit voice session, optionally retaining context for bounded follow-ups."""
    did = row["id"]
    # row is a database row (sqlite3.Row has no .get) or, in tests, a dict
    who = (row["name"] if "name" in row.keys() else "") or did
    if did in _active or len(_active) >= 4:
        await ws.close(code=4429, reason="voice session busy")
        return
    _active.add(did)
    client = None
    tasks = []
    ducking = None
    send_lock = asyncio.Lock()

    async def event(kind, **extra):
        async with send_lock:
            await asyncio.wait_for(ws.send_json({"type": kind, **extra}), 5)

    def current():
        fresh = store.device(did)
        policy(fresh)
        if access.role(did) != original_role or bool(store.get("household_access")) != original_access:
            raise PermissionError("access changed")
        reauthorize(fresh)
        return fresh

    try:
        policy(row)
        if wake is not None:
            # A room screen woken by "Hey Ghost" (wake = how clearly it heard it, dB above its
            # noise): one answer per "Hey Ghost", the same arbitration the apps use.
            from .wake import arbiter
            if not await arbiter.claim(did, wake):
                print(f"[room-voice] {who}: another device is answering", flush=True)
                await event("done", follow_up=False, stand_down=True)
                return
            from . import follow
            asyncio.get_running_loop().run_in_executor(None, follow.on_wake, did)
        original_role = access.role(did)
        original_access = bool(store.get("household_access"))
        # Music in this room drops while Ghost listens and comes back afterwards (like an Echo).
        # In the background: Home Assistant being slow never delays the conversation.
        ducking = asyncio.get_running_loop().run_in_executor(None, _duck, did)
        if local_brain.chosen(who) and not access.limited(did):
            await _on_this_pc(ws, row, event, current, send_lock, continuous)
            return
        key = str(store.get("gemini_api_key") or "").strip()
        model = live.model_for(row["name"])
        if not key or not model:
            await event("error", message="Voice is not configured on Ghost Server.")
            return
        from google import genai
        from google.genai import types
        factory = client_factory or genai.Client
        client = factory(api_key=key, http_options={"api_version": "v1alpha", "timeout": 20000})
        declarations = live.blocking([t for t in tools.declarations("live") if access.tool_allowed(did, t["name"])
                                      and not childsafe.hidden(did, t["name"])], model)
        cfg = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=prompt.build(dict(row), earlier=True) + (SCREEN_NOTE if continuous else ""),
            tools=[{"function_declarations": declarations}] if declarations else [],
            speech_config={"voice_config": {"prebuilt_voice_config": {
                "voice_name": store.get("gemini_voice") or "Fenrir"}}},
            input_audio_transcription=_transcription(types), output_audio_transcription={},
            realtime_input_config={"automatic_activity_detection": {"disabled": True}},
        )
        async def ready():
            extra = {"continuous": True} if continuous else {}
            await event("ready", input_rate=16000, output_rate=16000,
                        max_seconds=MAX_INPUT_SECONDS, **extra)

        # Faster start: tell the device to start listening now and hold what it sends while
        # the AI session opens (often a second or more), instead of making you wait for it.
        early: asyncio.Queue = asyncio.Queue()

        async def pump():
            while True:
                message = await ws.receive()
                await early.put(message)
                if message["type"] == "websocket.disconnect":
                    return
        pump_task = asyncio.create_task(pump())
        tasks = [pump_task]                 # cancelled in `finally` even if the AI session never opens
        await ready()
        began_early = time.monotonic()
        async with asyncio.timeout(MAX_CONVERSATION_SECONDS if continuous else MAX_SESSION_SECONDS):
            async with client.aio.live.connect(model=model, config=cfg) as session:
                await session.send_realtime_input(activity_start=types.ActivityStart())
                phase = "recording"
                began = began_early
                waiting_since = began
                turns = 0
                resampler = PCM16k()
                heard, said = [], []
                music_started = False

                async def input_audio():
                    total = 0
                    nonlocal phase, began, turns
                    while True:
                        wait = (MAX_INPUT_SECONDS + 5 if phase == "recording"
                                else REPLY_WAIT_SECONDS if phase == "reply"
                                else BETWEEN_TURNS_WAIT_SECONDS)
                        message = await asyncio.wait_for(early.get(), wait)
                        current()
                        if message["type"] == "websocket.disconnect":
                            raise WebSocketDisconnect()
                        if message.get("bytes") is not None:
                            if phase != "recording":
                                raise ValueError("recording already ended")
                            data = message["bytes"]
                            total = check_pcm(data, total, time.monotonic() - began)
                            await session.send_realtime_input(audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000"))
                        else:
                            raw = message.get("text") or ""
                            if len(raw) > 128:
                                raise ValueError("control frame too large")
                            command = json.loads(raw)
                            if command.get("type") == "stop" and phase == "recording":
                                if not total:
                                    raise ValueError("empty recording")
                                phase = "reply"
                                turns += 1
                                await event("thinking")
                                await session.send_realtime_input(activity_end=types.ActivityEnd())
                                # Keep detecting disconnect/cancel while the reply is generated.
                            elif command.get("type") == "cancel":
                                return
                            elif continuous and command.get("type") == "start" and phase == "await_start":
                                phase = "recording"
                                began = time.monotonic()
                                total = 0
                                await session.send_realtime_input(activity_start=types.ActivityStart())
                                await ready()
                            else:
                                raise ValueError("unexpected control frame")

                card_tasks = []

                async def send_card(name, args):
                    """Best effort: a card never delays or breaks the spoken answer."""
                    try:
                        card = await asyncio.wait_for(asyncio.to_thread(
                            cards.for_tool, name, args, store.get("city")), 8)
                        if not card:
                            print(f"[room-voice] {row['name']}: no card for {name}", flush=True)
                            return
                        async with send_lock:
                            await asyncio.wait_for(ws.send_json(card), 5)
                        print(f"[room-voice] {row['name']}: sent {card.get('kind')} card "
                              f"({len(json.dumps(card))} bytes)", flush=True)
                    except Exception as exc:
                        print(f"[room-voice] card for {name} skipped: {type(exc).__name__}", flush=True)

                async def output_audio():
                    nonlocal phase, waiting_since, resampler, music_started
                    speaking = False
                    output_bytes = 0
                    while True:
                        async for msg in session.receive():
                            current()
                            sc = msg.server_content
                            if sc and sc.input_transcription and sc.input_transcription.text:
                                heard.append(sc.input_transcription.text)
                            if sc and sc.output_transcription and sc.output_transcription.text:
                                said.append(sc.output_transcription.text)
                            if sum(map(len, heard)) + sum(map(len, said)) > 16000:
                                raise ValueError("transcript limit exceeded")
                            if msg.tool_call:
                                if phase != "reply":
                                    raise ValueError("premature tool call")
                                if len(msg.tool_call.function_calls) > 8:
                                    raise ValueError("tool batch too large")
                                responses = []
                                for fc in msg.tool_call.function_calls:
                                    current()
                                    if fc.name not in {t["name"] for t in declarations}:
                                        raise PermissionError("tool was not offered to this device")
                                    if len(json.dumps(dict(fc.args or {}))) > 16384:
                                        raise ValueError("tool arguments too large")
                                    print(f"[room-voice] {row['name']}: tool {fc.name}", flush=True)
                                    ctx = tools.Ctx(did, row["name"], "live")
                                    result = await asyncio.wait_for(asyncio.to_thread(
                                        tools.run, fc.name, dict(fc.args or {}), ctx), 40)
                                    current()
                                    responses.append(types.FunctionResponse(id=fc.id, name=fc.name,
                                        response={"result": result}))
                                    if music_handoff.starts_music(fc.name, dict(fc.args or {}), result):
                                        music_started = True
                                    if continuous:   # only screens that speak the newer protocol get cards
                                        card_tasks.append(asyncio.create_task(send_card(fc.name, dict(fc.args or {}))))
                                await session.send_tool_response(function_responses=responses)
                            if msg.data:
                                if phase != "reply":
                                    raise ValueError("premature audio reply")
                                audio = resampler.feed(msg.data)
                                if audio:
                                    output_bytes += len(audio)
                                    if output_bytes > 32000 * MAX_REPLY_AUDIO_SECONDS:
                                        raise ValueError("reply too long")
                                    if not speaking:
                                        await event("speaking")
                                        speaking = True
                                    # Bounded packets prevent a large cloud message exhausting device RAM.
                                    for offset in range(0, len(audio), 2048):
                                        async with send_lock:
                                            await asyncio.wait_for(ws.send_bytes(audio[offset:offset + 2048]), 5)
                            if sc and sc.turn_complete:
                                if phase != "reply":
                                    raise ValueError("premature turn completion")
                                current()
                                for role, parts in (("user", heard), ("assistant", said)):
                                    if parts:
                                        store.add_turn(did, role, "".join(parts))
                                if (not continuous or turns >= MAX_CONVERSATION_TURNS or music_started
                                        or conversation_over("".join(heard))):
                                    await event("done", **({"follow_up": False} if continuous else {}))
                                    return
                                # Wait for the device to finish playback and explicitly
                                # start its next recording; keep this provider's context.
                                phase = "await_start"
                                waiting_since = time.monotonic()
                                heard.clear(); said.clear()
                                speaking = False
                                output_bytes = 0
                                resampler = PCM16k()
                                await event("done", follow_up=True)
                                break

                async def watch_access():
                    while True:
                        await asyncio.sleep(1)
                        current()
                        if phase == "recording" and time.monotonic() - began > MAX_INPUT_SECONDS + 2:
                            raise TimeoutError("recording timed out")
                        if phase == "await_start" and time.monotonic() - waiting_since > BETWEEN_TURNS_WAIT_SECONDS:
                            raise TimeoutError("follow-up timed out")

                tasks = [pump_task] + [asyncio.create_task(fn()) for fn in (input_audio, output_audio, watch_access)]
                done, pending = await asyncio.wait(tasks[1:], return_when=asyncio.FIRST_COMPLETED)
                pending = {*pending, pump_task}
                for task in [*pending, *card_tasks]:
                    task.cancel()
                await asyncio.gather(*pending, *card_tasks, return_exceptions=True)
                for task in done:
                    task.result()
    except WebSocketDisconnect:
        pass
    except PermissionError:
        await ws.close(code=4403, reason="device access changed")
    except json.JSONDecodeError:
        print(f"[room-voice] {who}: rejected (4400): control frame was not JSON", flush=True)
        await ws.close(code=4400, reason="invalid voice input")
    except ValueError as exc:
        # These are Ghost Server's own short reasons ("reply too long", ...).
        print(f"[room-voice] {who}: rejected (4400): {str(exc)[:80]}", flush=True)
        await ws.close(code=4400, reason="invalid voice input")
    except Exception as exc:
        # Provider exceptions may contain URLs or credentials; never forward or
        # log their text - only the exception type, so failures are diagnosable.
        print(f"[room-voice] {who}: session ended by {type(exc).__name__}", flush=True)
        if _LANGUAGE_HINT["on"] and "language" in str(exc).lower():
            _LANGUAGE_HINT["on"] = False   # the model refused the English hint; next tap connects without it
        try:
            await event("error", message="Voice could not connect. Tap Ghost to try again.")
        except Exception:
            pass
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        _active.discard(did)
        if ducking is not None:
            from . import background
            background.go(_unduck_after(ducking, did))
        if client is not None:
            try:
                await client.aio.aclose()
            except Exception:
                pass
        try:
            await ws.close()
        except Exception:
            pass
