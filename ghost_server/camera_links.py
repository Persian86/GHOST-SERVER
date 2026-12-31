"""The cameras' direct video links, one at a time: see where each points, test it, give it a new name or a new address.

The links hold the cameras' passwords, so the admin page only shows them masked, and changing one used to mean typing them
all again. Here only the name and the address are ever shown. A new password goes in once for each address, as a hub gives out many cameras.
"""
from __future__ import annotations

import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urlsplit

from . import cameras, store

BOXES = {"camera_direct_streams": "Live picture", "camera_main_streams": "Enlarged picture", "rtsp_cameras": "Extra camera"}
_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")
_lock = threading.Lock()


def _id(name: str) -> str:
    """What tells one link from another: its Home Assistant id as written, else the name without the parts that vary."""
    return str(name).strip().lower() if cameras.is_entity(name) else cameras.key(name)


def _parts(line: str) -> tuple[str, str] | None:
    if "=" not in line or line.lstrip().startswith("#"):
        return None
    name, url = (p.strip() for p in line.split("=", 1))
    return (name, url) if name and url.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")) else None


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _rows() -> list[tuple[str, int, str, str]]:
    return [(box, n, *p) for box in BOXES for n, line in enumerate(str(store.get(box) or "").splitlines()) if (p := _parts(line))]


def links() -> list[dict]:
    """One entry for each camera name: its address, and the camera in Ghost it belongs to."""
    cams, out = cameras.all_cameras(), {}
    for box, _, name, url in _rows():
        r = out.setdefault(_id(name), {"name": name, "hosts": [], "uses": [], "camera": ""})
        if (h := _host(url)) and h not in r["hosts"]:
            r["hosts"].append(h)
        if BOXES[box] not in r["uses"]:
            r["uses"].append(BOXES[box])
        own = next((c for c in cams if c.source == "ha" and cameras.same(c, name)), None)
        r["camera"] = own.name if own else ""
    return list(out.values())


def _new_host(url: str, host: str) -> str:
    """The same link at another address. Everything else is kept to the letter: user, password, port and path."""
    scheme, rest = url.split("://", 1)
    end = re.search(r"[/?#]", rest)
    at = end.start() if end else len(rest)
    where, path = rest[:at], rest[at:]
    login, _, spot = where.rpartition("@")
    port = re.search(r":\d+$", spot)
    return f"{scheme}://{login + '@' if login else ''}{host}{port.group(0) if port else ''}{path}"


def change(name: str, new_name: str = "", new_host: str = "") -> None:
    new_name, new_host = re.sub(r"\s+", " ", str(new_name or "")).strip(), str(new_host or "").strip()
    want = _id(name)
    if new_name and (len(new_name) > 60 or re.search(r"[=#\x00-\x1f]", new_name) or not _id(new_name)):
        raise ValueError("Use a short name without = or #.")
    if new_host and not _HOST.match(new_host):
        raise ValueError("That address isn't right. It should look like 192.168.1.50.")
    with _lock:
        rows = _rows()
        if not want or not any(_id(n) == want for _, _, n, _ in rows):
            raise ValueError("That camera link has gone. Reload the page.")
        if new_name and _id(new_name) != want and any(_id(n) == _id(new_name) for _, _, n, _ in rows):
            raise ValueError("Another camera link already has that name.")
        for box in BOXES:
            lines, touched = str(store.get(box) or "").splitlines(), False
            for n, line in enumerate(lines):
                p = _parts(line)
                if p and _id(p[0]) == want:
                    lines[n] = f"{new_name or p[0]} = {_new_host(p[1], new_host) if new_host else p[1]}"
                    touched = True
            if touched:
                store.put(box, "\n".join(lines))
        if new_name and _id(new_name) != want and not cameras.is_entity(name) and not cameras.is_entity(new_name):   # Guard, Frigate and the front door go on knowing it by the old name
            aliases = store.get(cameras.ALIASES)
            aliases = dict(aliases) if isinstance(aliases, dict) else {}
            aliases = {k: (new_name if _id(v) == want else v) for k, v in aliases.items() if k != _id(new_name)}
            aliases[want] = new_name
            store.put(cameras.ALIASES, aliases)


def _new_login(url: str, password: str, user: str = "") -> str:
    """The same link with a new password (and user name, when given). Everything else is kept to the letter."""
    scheme, rest = url.split("://", 1)
    end = re.search(r"[/?#]", rest)
    at = end.start() if end else len(rest)
    where, path = rest[:at], rest[at:]
    login, _, spot = where.rpartition("@")
    secret, name = quote(password, safe=""), quote(user, safe="")
    asked = re.search(r"[?&]password=", path, re.I)   # some links carry the login after the path instead
    if asked:
        path = re.sub(r"([?&]password=)[^&#]*", lambda m: m[1] + secret, path, flags=re.I)
        if name:
            path = re.sub(r"([?&]user(?:name)?=)[^&#]*", lambda m: m[1] + name, path, flags=re.I)
    if login or not asked:
        spot = f"{name or login.split(':', 1)[0] or 'admin'}:{secret}@{spot}"
    return f"{scheme}://{spot}{path}"


def new_login(host: str, password: str, user: str = "") -> int:
    """Put a new password in every link at one address. It's tried on one camera first: a refused one is never saved,
    and never sent for every camera, as a hub can lock itself after a few wrong tries."""
    host, password, user = str(host or "").strip().lower(), str(password or ""), str(user or "").strip()
    if not password or len(password) > 128 or re.search(r"[\x00-\x1f]", password + user) or len(user) > 64:
        raise ValueError("Type the password.")
    here = [url for _, _, _, url in _rows() if host and _host(url).lower() == host]
    if not here:
        raise ValueError("No camera link uses that address. Reload the page.")
    link = _new_login(here[0], password, user)
    if probe(link) == REFUSED:
        try:
            who = unquote(urlsplit(link).username or "")
        except ValueError:
            who = ""
        raise ValueError(f"The camera or hub refused that password{f' for the user “{who}”' if who else ''}, so nothing was changed. Capital letters matter in both. Check it before trying again: too many wrong tries can lock it for a while.")
    changed = 0
    with _lock:
        for box in BOXES:
            lines, touched = str(store.get(box) or "").splitlines(), False
            for n, line in enumerate(lines):
                p = _parts(line)
                if p and _host(p[1]).lower() == host:
                    lines[n], touched, changed = f"{p[0]} = {_new_login(p[1], password, user)}", True, changed + 1
            if touched:
                store.put(box, "\n".join(lines))
    return changed


REFUSED = "It refused the user name or password."
# what ffmpeg says → what's wrong, in words. Its own words can hold the link, so they never leave here.
WHY = ((r"\b40[13]\b|unauthori[sz]ed|forbidden", REFUSED),
       (r"refused", "It's there, but its video service (RTSP) is switched off."),
       (r"\b4[05]4\b|not found", "It's there, but has no video at that link: the camera may have moved to another channel."),
       (r"\b(453|503)\b|bandwidth|service unavailable", "It's busy: too many things are watching at once."),
       (r"no route|unreachable|host is down", "Nothing answers at that address."),
       (r"timed out|timeout", "It didn't answer in time."))


def probe(url: str, timeout: float = 15) -> str:
    """"" when the link sends a picture now, else why not."""
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error"] + (["-rtsp_transport", "tcp"] if url.lower().startswith("rtsp") else [])
    try:
        r = subprocess.run([*args, "-i", url, "-frames:v", "1", "-vf", "scale=320:-2", "-f", "image2", "pipe:1"], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "It didn't answer in time."
    except OSError:
        return "Ghost Server couldn't run the test."
    if len(r.stdout) > 500:
        return ""
    # links, ports and memory addresses can hold "401" by chance, so they go first
    said = re.sub(r"\S+://\S+|0x[0-9a-f]+|:\d{4,5}\b", " ", cameras.redact(r.stderr.decode("utf-8", "replace")).lower()).replace(_host(url).lower() or "\0", "")
    return next((words for pattern, words in WHY if re.search(pattern, said)), "It answered, but sent no picture.")


def check() -> dict[str, str]:
    """{name: "" if its live link sends a picture, else why not}. Two at a time: many cameras can share one hub."""
    first: dict[str, tuple[str, str]] = {}
    for _, _, name, url in _rows():
        first.setdefault(_id(name), (name, url))
    with ThreadPoolExecutor(2) as pool:
        return dict(pool.map(lambda item: (item[0], probe(item[1])), first.values()))
