"""Gemini answers a one-off question when Claude can't (no credit, no key, Anthropic is down).

Ghost already uses Gemini for his voice, with the key on the admin page. Without this, an empty Claude balance quietly
took away descriptions of visitors, Guard's descriptions and the child-safety look at what was said.
"""
from __future__ import annotations

import base64
import re

from . import store

MODELS = {True: ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash"),       # quick looks and short answers
          False: ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite")}
THINKING = 2048          # these models think first, and that counts towards the answer's length
_DATA = re.compile(r"data:(image/[a-z+.-]+);base64,(.+)", re.S)


def ready() -> bool:
    return bool(store.get("gemini_backup") and str(store.get("gemini_api_key") or "").strip())


def _client():
    from google import genai
    return genai.Client(api_key=str(store.get("gemini_api_key")).strip(), http_options={"timeout": 30000})


def convert(messages: list[dict]) -> tuple[str, list[dict]]:
    """OpenAI-style messages → (system text, Gemini contents). Raises for anything that isn't plain text or a picture."""
    system, out = [], []
    for m in messages:
        role, content = m.get("role"), m.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if role == "system":
            system += [b["text"] for b in blocks]
            continue
        if role not in ("user", "assistant") or m.get("tool_calls") or not isinstance(blocks, list):
            raise ValueError("can't be passed on")
        parts = []
        for b in blocks:
            pic = _DATA.fullmatch(str((b.get("image_url") or {}).get("url") or "")) if b.get("type") == "image_url" else None
            if pic:
                parts.append({"inline_data": {"mime_type": pic[1], "data": base64.b64decode(pic[2])}})
            elif b.get("type") == "text":
                parts.append({"text": b["text"]})
            else:
                raise ValueError("can't be passed on")
        out.append({"role": "model" if role == "assistant" else "user", "parts": parts})
    return "\n\n".join(system), out


def ask(messages: list[dict], fast: bool, max_tokens: int | None) -> str:
    system, contents = convert(messages)
    cfg = {"max_output_tokens": (max_tokens or 1000) + THINKING, **({"system_instruction": system} if system else {})}
    client, err = _client(), None
    for model in MODELS[bool(fast)]:
        try:
            text = client.models.generate_content(model=model, contents=contents, config=cfg).text
        except Exception as e:  # noqa: BLE001 — retired, busy or not for this key: the next one
            err = e
            continue
        if text and text.strip():
            return text.strip()
    raise RuntimeError(f"Gemini didn't answer either ({type(err).__name__ if err else 'empty'})")
