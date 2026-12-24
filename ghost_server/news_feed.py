"""GNews headlines. The credential stays in server settings, never in dashboard JSON."""
from __future__ import annotations

import threading
import time
from urllib.parse import urlsplit

import httpx

from . import store

# Register this integration with the existing masked settings form.
store.DEFAULTS.setdefault("gnews_api_key", "")
store.SECRET_KEYS.add("gnews_api_key")

COUNTRIES = {"australia": "au", "new zealand": "nz", "united kingdom": "gb", "uk": "gb",
             "united states": "us", "usa": "us", "canada": "ca", "india": "in", "ireland": "ie"}


def public_url(value) -> str:
    if not isinstance(value, str):
        return ""
    try:
        url = urlsplit(value)
        return value if url.scheme == "https" and url.hostname and not url.username and not url.password else ""
    except ValueError:
        return ""


def top_headlines(category: str = "general", most: int = 6) -> list[dict]:
    api_key = str(store.get("gnews_api_key") or "").strip()
    if not api_key:
        return []
    country = str(store.get("news_country") or "Australia").strip().lower()
    code = COUNTRIES.get(country, country if len(country) == 2 and country.isalpha() else "au")
    # Do not raise/log HTTP exceptions: their URLs contain the credential.
    try:
        response = httpx.get("https://gnews.io/api/v4/top-headlines", params={
            "apikey": api_key, "lang": "en", "country": code, "category": category, "max": 10,
        }, timeout=8, follow_redirects=False, trust_env=False)
        if response.status_code != 200:
            return []
        articles = response.json().get("articles", [])
        if not isinstance(articles, list):
            return []
        rows, seen = [], set()
        for a in articles:
            if not isinstance(a, dict):
                continue
            title = str(a.get("title") or "").strip()[:300]
            url = public_url(a.get("url"))
            if not title or not url or url in seen:
                continue
            seen.add(url)
            source = a.get("source") or {}
            rows.append({"title": title, "url": url, "source": str(source.get("name") or "")[:100]
                         if isinstance(source, dict) else "", "published": str(a.get("publishedAt") or "")[:40],
                         "summary": str(a.get("description") or "")[:500], "image": public_url(a.get("image")), "provider": "GNews"})
        return rows[:most]
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return []


# ── the News page ────────────────────────────────────────────────────────────
SECTIONS = {"top": ("Top stories", "general"), "local": ("Local", ""), "world": ("World", "world"),
            "business": ("Business", "business"), "technology": ("Technology", "technology"), "sport": ("Sport", "sports"),
            "health": ("Health", "health"), "science": ("Science", "science"), "entertainment": ("Entertainment", "entertainment")}
SECTION_FOR = 2 * 3600        # a section is asked for at most this often, and only when someone opens it
# GNews's free plan allows 100 requests a day and Home's headlines use about half. Past this many, sections come from search.
A_DAY = 40
_sections: dict[str, tuple[float, list]] = {}
_used: list[float] = []
_section_lock = threading.Lock()


def _searched(section: str) -> list[dict]:
    from .tools.web import ddg_news
    country, city = str(store.get("news_country") or "Australia"), str(store.get("city") or "Melbourne")
    what = {"top": f"{country} news today", "local": f"{city} news", "world": "world news today"}.get(section, f"{country} {section} news")
    try:
        found = ddg_news(what, 12)
    except Exception:  # noqa: BLE001 — search is a fallback; an empty section says so on the page
        return []
    rows, seen = [], set()
    for r in found:
        title, url = str(r.get("title") or "").strip()[:300], public_url(r.get("url"))
        if title and url and title.lower() not in seen:
            seen.add(title.lower())
            rows.append({"title": title, "url": url, "source": str(r.get("source") or "")[:100], "published": "",
                         "summary": str(r.get("body") or "")[:500], "image": "", "provider": "News"})
    return rows


def section(name: str) -> dict:
    """One section of the News page, up to ten or so stories. Kept for two hours; an old copy beats an empty page."""
    if name not in SECTIONS:
        name = "top"
    title, category = SECTIONS[name]
    with _section_lock:
        now = time.time()
        at, rows = _sections.get(name, (0.0, []))
        if not rows or now - at > (SECTION_FOR if name != "top" else 1800):
            _used[:] = [t for t in _used if now - t < 86400]
            fresh = []
            if category and len(_used) < A_DAY and store.get("gnews_api_key"):
                _used.append(now)
                fresh = top_headlines(category, 10)
            fresh = fresh or _searched(name)
            if fresh:
                at, rows = now, fresh
                _sections[name] = (at, rows)
        return {"section": name, "title": title, "at": at, "stories": rows,
                "sections": [{"id": k, "title": v[0]} for k, v in SECTIONS.items()]}


def forget() -> None:
    """The country, city or key changed."""
    with _section_lock:
        _sections.clear()
