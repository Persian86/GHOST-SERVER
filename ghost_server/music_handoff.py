"""Did a tool call just start music? Then the conversation ends after Ghost's answer, so a
room screen (or any device in a back-and-forth) doesn't hear the song as someone talking.

The same rule the apps use (MusicHandoff.kt, core/music_handoff.py): pausing, liking,
asking which speaker, or a play that failed keep the conversation going.
"""
from __future__ import annotations

import re

_MUSIC_TOOLS = {"play_music", "speaker_music", "music_follow", "spotify_extra", "morning_routine",
                "spotify_control", "media"}
_NOT_STARTED = re.compile(
    r"^\s*(status=(failed|ask)\b|couldn't|could not|i couldn't|i can|no |nothing|what |which |that |"
    r"sorry|spotify isn't|ghost needs|unknown)", re.I)


def starts_music(name: str, args: dict | None, result) -> bool:
    if name not in _MUSIC_TOOLS:
        return False
    r = str(result or "").strip()
    if r.endswith("?") or _NOT_STARTED.search(r):
        return False
    action = str((args or {}).get("action") or "").strip().lower()
    if name in ("play_music", "morning_routine"):
        return True
    if name == "speaker_music":
        return action in ("", "play", "resume", "next", "previous")
    if name in ("spotify_control", "media"):
        return action in ("play", "next", "previous")
    if name == "music_follow":
        return action in ("", "here")
    if name == "spotify_extra":
        return action == "more"
    return False
