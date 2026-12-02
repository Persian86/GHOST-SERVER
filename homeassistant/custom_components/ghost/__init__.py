"""Ghost for Home Assistant.

* A conversation agent: pick "Ghost" in a voice assistant and every Assist
  satellite (the room screens) talks to Ghost, which knows which room it's in.
* A live link to Ghost Server, so Ghost can speak in a room ("tell the bedroom
  it's time to get up") through the satellites there.
* ghost.water: the Rooms card's tap buttons (on for N minutes, N more, or off), so
  Ghost Server keeps the turn-off time and shows it in sensor.ghost_watering.
"""
from __future__ import annotations

import asyncio
import logging

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_KEY, CONF_URL, DOMAIN

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.CONVERSATION]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from . import tls
    if not entry.data[CONF_URL].startswith("https://"):
        # move to HTTPS (with Ghost's own pinned certificate) as soon as the server offers it
        got = await tls.upgrade(async_get_clientsession(hass), entry.data[CONF_URL])
        if got:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_URL: got[0], tls.CONF_TLS_PEM: got[1]})
            _LOGGER.info("Ghost: now using HTTPS (%s)", got[0])
    await tls.async_prepare(hass, entry.data.get(tls.CONF_TLS_PEM, ""))
    link = GhostLink(hass, entry.data[CONF_URL], entry.data[CONF_KEY], entry.data.get(tls.CONF_TLS_PEM, ""))
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = link
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    link.start()
    if not hass.services.has_service(DOMAIN, "water"):
        async def _water(call: ServiceCall) -> None:
            ids = call.data.get("entity_id")
            ids = [ids] if isinstance(ids, str) else list(ids or [])
            links = [l for l in hass.data.get(DOMAIN, {}).values() if isinstance(l, GhostLink) and l.ws is not None]
            if not links:
                raise HomeAssistantError("Ghost Server isn't connected")
            for eid in ids:
                if not str(eid).startswith("valve."):
                    raise HomeAssistantError(f"{eid} isn't a tap")
                await links[0].ws.send_json({"type": "water", "entity_id": eid,
                                             "minutes": call.data.get("minutes", 15),
                                             "add": bool(call.data.get("add", False))})
        hass.services.async_register(DOMAIN, "water", _water)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    link: GhostLink = hass.data[DOMAIN].pop(entry.entry_id)
    await link.stop()
    if not hass.data[DOMAIN]:
        hass.services.async_remove(DOMAIN, "water")
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _area_name(hass: HomeAssistant, entry) -> str:
    devs, areas = dr.async_get(hass), ar.async_get(hass)
    area_id = entry.area_id
    if not area_id and entry.device_id and (d := devs.async_get(entry.device_id)):
        area_id = d.area_id
    area = areas.async_get_area(area_id) if area_id else None
    return area.name if area else ""


def speakers(hass: HomeAssistant) -> list[tuple[str, str, str]]:
    """Everything Ghost can speak through, as (kind, entity_id, area name):

    * "satellite": Assist satellites (the Ghost room screens, Voice PE)
    * "alexa":     Echo devices from Home Assistant's built-in "Alexa Devices" integration
    * "alexa_media": Echo devices from the "Alexa Media Player" add-on (HACS)
    """
    out = []
    for e in er.async_get(hass).entities.values():
        if e.disabled_by:
            continue
        if e.domain == "assist_satellite":
            kind = "satellite"
        elif e.platform == "alexa_devices" and e.domain == "notify" and str(e.unique_id).endswith("-announce"):
            kind = "alexa"
        elif e.platform == "alexa_media" and e.domain == "media_player":
            kind = "alexa_media"
        else:
            continue
        out.append((kind, e.entity_id, _area_name(hass, e)))
    return out


def speaker_name(hass: HomeAssistant, entity_id: str) -> str:
    """What people call it: the device's name ("Kitchen Echo Dot"), else the entity's."""
    e = er.async_get(hass).async_get(entity_id)
    if e and e.device_id and (d := dr.async_get(hass).async_get(e.device_id)):
        if d.name_by_user or d.name:
            return d.name_by_user or d.name
    st = hass.states.get(entity_id)
    return (st and st.name) or (e and (e.name or e.original_name)) or entity_id


def speaker_list(hass: HomeAssistant) -> list[dict]:
    return [{"id": eid, "name": speaker_name(hass, eid), "area": area, "kind": kind}
            for kind, eid, area in speakers(hass)]


PRESENCE_CLASSES = ("motion", "occupancy", "presence")


def occupied_areas(hass: HomeAssistant, within: float = 600) -> set[str]:
    """Rooms where a motion / occupancy / presence sensor sees someone now, or did in the last 10 minutes."""
    import time as _t
    now = _t.time()
    reg = er.async_get(hass)
    out: set[str] = set()
    for st in hass.states.async_all("binary_sensor"):
        if st.attributes.get("device_class") not in PRESENCE_CLASSES:
            continue
        recent = st.state == "on" or (st.state == "off" and now - st.last_changed.timestamp() < within)
        if not recent:
            continue
        e = reg.async_get(st.entity_id)
        area = _area_name(hass, e) if e else ""
        if area:
            out.add(area.lower())
    return out


def satellites(hass: HomeAssistant) -> list[tuple[str, str]]:
    return [(eid, area) for kind, eid, area in speakers(hass) if kind == "satellite"]


def pick_speakers(found: list[tuple[str, str, str]], room: str = "") -> list[tuple[str, str]]:
    """Which speakers to use: one kind per room, Ghost's own screens first, so a room
    with both a screen and an Echo doesn't hear it twice."""
    if room:
        found = [f for f in found if f[2].lower() == room.lower()]
    by_area: dict[str, list[tuple[str, str, str]]] = {}
    for f in found:
        by_area.setdefault(f[2].lower() or f"_{f[1]}", []).append(f)
    chosen = []
    for items in by_area.values():
        for kind in ("satellite", "alexa", "alexa_media"):
            hits = [(k, eid) for k, eid, _ in items if k == kind]
            if hits:
                chosen += hits
                break
    return chosen


MUSIC_ARGS = ("action", "query", "speaker", "room", "group", "near_room")


def _state(hass, entity_id: str) -> str:
    st = hass.states.get(entity_id)
    return st.state if st else ""


def speech_seconds(text: str) -> float:
    """Roughly how long Alexa takes to read an announcement out (chime included)."""
    return min(60.0, 4.0 + len(text.split()) / 2.6)


async def resume_after_announcement(hass, entity_ids: list[str], text: str, poll: float = 2.0,
                                    wait: float = 20.0) -> list[str]:
    """After an announcement on Echos that were playing, start any that stopped again.
    Only ones that were playing before; music someone paused meanwhile is a rare cost."""
    await asyncio.sleep(speech_seconds(text))
    resumed: list[str] = []
    waited = 0.0
    while True:
        for eid in entity_ids:
            if eid not in resumed and _state(hass, eid) in ("paused", "idle", "standby", "on"):
                await hass.services.async_call("media_player", "media_play", {"entity_id": eid}, blocking=False)
                resumed.append(eid)
        if len(resumed) == len(entity_ids) or waited >= wait:
            break
        await asyncio.sleep(poll)
        waited += poll
    if resumed:
        _LOGGER.info("Ghost resumed music after an announcement on %s", ", ".join(resumed))
    return resumed


def music_command(action: str, query: str = "", group: str = "") -> str:
    """What to say to the Echo, as if out loud: Alexa plays it on the named speaker group itself."""
    on = f" on {group}" if group else ""
    if action == "play":
        return f"play {query} on Spotify{on}"
    words = {"pause": "pause", "resume": "resume", "stop": "stop", "next": "next", "previous": "previous"}
    return words.get(action, "pause") + on


def pick_echo(found: list[tuple[str, str, str]], speaker: str = "", room: str = "",
              near: set[str] | None = None) -> tuple[str, str] | None:
    """The one Echo to ask: the named one, one in the room, one where you are, else any."""
    echos = [(k, eid, a) for k, eid, a in found if k in ("alexa", "alexa_media")]
    if speaker:
        echos = [e for e in echos if e[1] == speaker]
    elif room:
        echos = [e for e in echos if e[2].lower() == room.lower()] or []
    elif near:
        echos = [e for e in echos if e[2].lower() in near] or echos
    return (echos[0][0], echos[0][1]) if echos else None


class GhostLink:
    """The live WebSocket to Ghost Server (see PROTOCOL.md §4)."""

    def __init__(self, hass: HomeAssistant, url: str, key: str, pem: str = "") -> None:
        from . import tls
        self.hass, self.url, self.key = hass, url.rstrip("/"), key
        self.ssl = tls.ssl_for(self.url, pem)
        self._task: asyncio.Task | None = None
        self.ws = None

    def start(self) -> None:
        self._task = self.hass.async_create_background_task(self._run(), "ghost_link")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        delay = 1
        session = async_get_clientsession(self.hass)
        ws_url = self.url.replace("http", "ws", 1) + f"/api/v1/agent?key={self.key}"
        while True:
            try:
                async with session.ws_connect(ws_url, heartbeat=30, ssl=self.ssl) as ws:
                    self.ws = ws
                    rooms = sorted({a for _, _, a in speakers(self.hass) if a})
                    await ws.send_json({"type": "hello", "capabilities": [],
                                        "info": {"platform": "Home Assistant", "rooms": rooms,
                                                 "speakers": speaker_list(self.hass)}})
                    delay = 1
                    async for m in ws:
                        if m.type != aiohttp.WSMsgType.TEXT:
                            continue
                        msg = m.json()
                        if msg.get("type") in ("say", "task_done"):
                            text = msg.get("say") or msg.get("text") or ""
                            await self.announce(text, msg.get("room") or "", msg.get("speaker") or "",
                                                msg.get("near_room") or "")
                        elif msg.get("type") == "call" and msg.get("tool") == "alexa_music":
                            try:
                                ok, text = await self.alexa_music(**{k: str(v) for k, v in (msg.get("args") or {}).items()
                                                                     if k in MUSIC_ARGS})
                            except Exception as e:  # noqa: BLE001 — report, don't drop the link
                                _LOGGER.warning("Echo music failed: %s", e)
                                ok, text = False, f"Home Assistant couldn't send it to the Echo ({e})"
                            await ws.send_json({"type": "result", "id": msg.get("id"), "ok": ok,
                                                **({"result": text} if ok else {"error": text})})
                        elif msg.get("type") == "call":
                            await ws.send_json({"type": "result", "id": msg.get("id"), "ok": False,
                                                "error": "Home Assistant has no device actions"})
                    if ws.close_code == 4401:
                        _LOGGER.error("Ghost revoked this Home Assistant's key; remove and re-add the integration")
                        return
                    if ws.close_code == 4403:
                        _LOGGER.warning("Ghost Server: approve this Home Assistant on the admin page (Security)")
                        delay = 30
            except asyncio.CancelledError:
                self.ws = None
                raise
            except Exception as e:  # noqa: BLE001 — keep reconnecting
                _LOGGER.debug("Ghost link dropped: %s", e)
            self.ws = None
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def announce(self, text: str, room: str = "", speaker: str = "", near_room: str = "") -> None:
        if not text.strip():
            return
        found = speakers(self.hass)
        one = [(k, eid) for k, eid, _ in found if eid == speaker] if speaker else []
        if one:
            chosen = one
        elif room == "@near":
            # the room(s) you're in: occupied rooms + where you last spoke to Ghost; nobody seen → everywhere
            rooms = occupied_areas(self.hass) | ({near_room.lower()} if near_room else set())
            have = {a.lower() for _, _, a in found if a}
            rooms &= have
            chosen = [c for r in sorted(rooms) for c in pick_speakers(found, r)] if rooms else pick_speakers(found)
        else:
            chosen = pick_speakers(found, room)
        if not chosen:
            _LOGGER.warning("Ghost wanted to speak in '%s' but found no speaker there", room or "any room")
            return
        sats = [eid for k, eid in chosen if k == "satellite"]
        echos = [eid for k, eid in chosen if k == "alexa"]
        amp = [eid for k, eid in chosen if k == "alexa_media"]
        if sats:
            await self.hass.services.async_call(
                "assist_satellite", "announce", {"message": text, "preannounce": True},
                target={"entity_id": sats}, blocking=False)
        if echos:
            await self.hass.services.async_call(
                "notify", "send_message", {"message": text}, target={"entity_id": echos}, blocking=False)
        if amp:
            playing = [eid for eid in amp if _state(self.hass, eid) == "playing"]
            await self.hass.services.async_call(
                "notify", "alexa_media", {"message": text, "target": amp, "data": {"type": "announce"}},
                blocking=False)
            if playing:     # Alexa pauses the music to talk and often leaves it paused: start it again
                self.hass.async_create_task(resume_after_announcement(self.hass, playing, text))

    async def alexa_music(self, action: str = "play", query: str = "", speaker: str = "", room: str = "",
                          group: str = "", near_room: str = "") -> tuple[bool, str]:
        found = speakers(self.hass)
        near = None
        if room == "@near":
            near, room = occupied_areas(self.hass) | ({near_room.lower()} if near_room else set()), ""
        chosen = pick_echo(found, speaker, room, near)
        if not chosen:
            where = room or "Home Assistant"
            return False, f"There's no Echo in {where}."
        kind, eid = chosen
        command = music_command(action, query, group)
        if kind == "alexa":
            entry = er.async_get(self.hass).async_get(eid)
            if not entry or not entry.device_id:
                return False, "That Echo has no device in Home Assistant."
            await self.hass.services.async_call("alexa_devices", "send_text_command",
                                                {"device_id": entry.device_id, "text_command": command},
                                                blocking=True)
        else:
            await self.hass.services.async_call("media_player", "play_media",
                                                {"entity_id": eid, "media_content_id": command,
                                                 "media_content_type": "custom"}, blocking=True)
        name = group or speaker_name(self.hass, eid)
        return True, (f"Playing {query} on Spotify on {name}." if action == "play" else f"{action.title()} on {name}.")

