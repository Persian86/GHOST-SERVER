"""Passkey sign-in for the admin page (WebAuthn), beside the password + two-step code.

A passkey is a 256-bit key pair. The private half stays in your phone, security key or PC; Ghost
only stores the public half, so there is nothing here worth stealing. Signing in on the PC shows a
QR code: scan it with the phone, use your fingerprint, and the phone signs a one-time challenge
(Bluetooth only proves the phone is next to the PC).

  · A passkey belongs to the address it was made on. The browser refuses to use it anywhere else,
    which is what stops a fake login page. That needs HTTPS and a name (not 192.168.…): docs/PASSKEYS.md.
  · Adding or removing one needs the password (+ code) again, so an unlocked browser isn't enough.
  · The fingerprint/PIN is always required (user verification), so a passkey is both steps in one.
  · Password + code keeps working as the fallback.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
import threading
import time

from webauthn import (base64url_to_bytes, generate_authentication_options, generate_registration_options,
                      options_to_json, verify_authentication_response, verify_registration_response)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

from . import store

KEYS = "admin_passkeys"
USER = "admin_passkey_user"
MAX_KEYS = 10
TTL = 5 * 60                              # finding the phone and scanning takes a moment
_lock = threading.Lock()
_challenges: dict[str, dict] = {}         # one-time: id → {challenge, kind, who, origin, exp}


class PasskeyError(Exception):
    """Shown to the person as is."""


def site(request) -> tuple[str, str] | None:
    """(rp_id, origin) if passkeys can work on the address this page was opened at, else None."""
    host = (request.url.hostname or "").lower().rstrip(".")
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
        return None                       # passkeys need a name
    except ValueError:
        pass
    if request.url.scheme != "https" and host != "localhost":
        return None
    port = request.url.port
    usual = {"https": 443, "http": 80}.get(request.url.scheme)
    return host, f"{request.url.scheme}://{host}" + (f":{port}" if port and port != usual else "")


def _all() -> list[dict]:
    return list(store.get(KEYS) or [])


def _short(cred_id: str) -> str:
    return hashlib.sha256(cred_id.encode()).hexdigest()[:16]


def listing() -> list[dict]:
    return [{"id": _short(k["id"]), "name": k["name"], "where": k["where"], "site": k["origin"],
             "created": k["created"], "used": k.get("used") or 0} for k in _all()]


def usable(request) -> bool:
    s = site(request)
    return bool(s) and any(k["origin"] == s[1] for k in _all())


def addresses() -> list[str]:
    return sorted({k["origin"] for k in _all()})


# ── challenges: used once, five minutes ──────────────────────────────────────
def _remember(challenge: bytes, kind: str, who: str, origin: str) -> str:
    now = time.time()
    cid = secrets.token_urlsafe(24)
    with _lock:
        for k in [k for k, v in _challenges.items() if v["exp"] < now]:
            _challenges.pop(k)
        mine = [k for k, v in _challenges.items() if v["kind"] == kind and v["who"] == who]
        for k in mine[:-9]:               # at most ten waiting for one browser or address
            _challenges.pop(k)
        while len(_challenges) >= 500:
            _challenges.pop(next(iter(_challenges)))
        _challenges[cid] = {"challenge": challenge, "kind": kind, "who": who, "origin": origin, "exp": now + TTL}
    return cid


def _take(cid: str, kind: str, who: str, origin: str) -> bytes:
    with _lock:
        c = _challenges.pop(str(cid or ""), None)
    if (not c or c["exp"] < time.time() or c["kind"] != kind or c["origin"] != origin or c["who"] != who):
        raise PasskeyError("That took too long — try again")
    return c["challenge"]


def reset() -> None:                      # tests
    with _lock:
        _challenges.clear()


def _need_site(request) -> tuple[str, str]:
    s = site(request)
    if not s:
        raise PasskeyError("Passkeys need the admin page's HTTPS address with a name, not an IP address "
                           "(see docs/PASSKEYS.md)")
    return s


def _mobile(request) -> bool:
    ua = request.headers.get("user-agent", "")
    return any(x in ua for x in ("Android", "iPhone", "iPad", "Mobile"))


# ── adding one (signed in, password checked again by the route) ──────────────
def start_add(request, session: str, where: str) -> dict:
    rp, origin = _need_site(request)
    keys = _all()
    if len(keys) >= MAX_KEYS:
        raise PasskeyError(f"{MAX_KEYS} passkeys is the most — remove one first")
    user = str(store.get(USER) or "")
    if not user:
        user = bytes_to_base64url(secrets.token_bytes(32))
        store.put(USER, user)
    owner = str(store.get("owner_name") or "admin")
    opts = generate_registration_options(
        rp_id=rp, rp_name="Ghost Server", user_id=base64url_to_bytes(user), user_name=owner,
        user_display_name=f"{owner} (Ghost admin)", timeout=TTL * 1000,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(k["id"]))
                             for k in keys if k["rp"] == rp])
    out = json.loads(options_to_json(opts))
    if where == "phone" and not _mobile(request):
        out["hints"] = ["hybrid"]         # straight to the QR code
        out["authenticatorSelection"]["authenticatorAttachment"] = "cross-platform"
    elif where == "key":
        out["hints"] = ["security-key"]
        out["authenticatorSelection"]["authenticatorAttachment"] = "cross-platform"
    return {"id": _remember(opts.challenge, "add", session, origin), "options": out}


def finish_add(request, session: str, cid: str, credential: dict, name: str, where: str) -> dict:
    rp, origin = _need_site(request)
    challenge = _take(cid, "add", session, origin)
    try:
        v = verify_registration_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp,
                                         expected_origin=origin, require_user_verification=True)
    except Exception as e:  # noqa: BLE001 — anything malformed is just "no"
        raise PasskeyError("That passkey couldn't be checked — try again") from e
    where = where if where in ("phone", "key", "pc") else "phone"
    row = {"id": bytes_to_base64url(v.credential_id), "key": bytes_to_base64url(v.credential_public_key),
           "count": v.sign_count, "rp": rp, "origin": origin, "where": where, "created": time.time(), "used": 0,
           "name": " ".join(str(name or "").split())[:40]
                   or {"phone": "Phone", "key": "Security key", "pc": "This PC"}[where]}
    with _lock:
        keys = _all()
        if len(keys) >= MAX_KEYS or any(k["id"] == row["id"] for k in keys):
            raise PasskeyError("That passkey is already here, or there are too many")
        store.put(KEYS, keys + [row])
    return row


def remove(short: str) -> str:
    """The removed passkey's name, or ''."""
    with _lock:
        keys = _all()
        gone = next((k for k in keys if _short(k["id"]) == short), None)
        if gone:
            store.put(KEYS, [k for k in keys if k is not gone])
    return gone["name"] if gone else ""


# ── signing in ───────────────────────────────────────────────────────────────
def start_login(request, ip: str) -> dict:
    rp, origin = _need_site(request)
    here = [k for k in _all() if k["origin"] == origin]
    if not here:
        raise PasskeyError("There's no passkey for this address yet")
    # no list of key ids: whoever opens the login page shouldn't learn which keys exist
    opts = generate_authentication_options(rp_id=rp, timeout=TTL * 1000,
                                           user_verification=UserVerificationRequirement.REQUIRED)
    out = json.loads(options_to_json(opts))
    if all(k["where"] == "phone" for k in here) and not _mobile(request):
        out["hints"] = ["hybrid"]
    return {"id": _remember(opts.challenge, "login", ip, origin), "options": out}


def finish_login(request, ip: str, cid: str, credential: dict) -> dict:
    """The passkey that signed in. Raises PasskeyError if anything about it is wrong."""
    rp, origin = _need_site(request)
    challenge = _take(cid, "login", ip, origin)
    cred_id = str(credential.get("id") or "") if isinstance(credential, dict) else ""
    with _lock:
        keys = _all()
        row = next((k for k in keys if k["id"] == cred_id and k["origin"] == origin), None)
        if row is None:
            raise PasskeyError("Ghost doesn't know that passkey — it may have been removed")
        try:
            v = verify_authentication_response(
                credential=credential, expected_challenge=challenge, expected_rp_id=rp, expected_origin=origin,
                credential_public_key=base64url_to_bytes(row["key"]), credential_current_sign_count=row["count"],
                require_user_verification=True)
        except Exception as e:  # noqa: BLE001
            raise PasskeyError("That passkey couldn't be checked — try again") from e
        row.update(count=v.new_sign_count, used=time.time())
        store.put(KEYS, keys)
    return row
