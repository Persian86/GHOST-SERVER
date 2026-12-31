"""Passkey sign-in: a pretend phone (real keys and signatures) against a real server."""
from __future__ import annotations

import hashlib
import json
import os
import socket
import ssl
import struct
import sys
import threading
import time
from pathlib import Path

import cbor2
import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import base64url_to_bytes as unb64
from webauthn.helpers import bytes_to_base64url as b64

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ghost_server import backup, passkeys, security, store, tls  # noqa: E402

PW = "ghost-pass"


class Phone:
    def __init__(self, uv=True):
        self.key, self.id, self.uv, self.count = ec.generate_private_key(ec.SECP256R1()), os.urandom(32), uv, 0

    def _auth(self, rp, extra=b"", at=0):
        self.count += 1
        flags = 1 | (4 if self.uv else 0) | at
        return hashlib.sha256(rp.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count) + extra

    @staticmethod
    def _client(kind, options, origin):
        return json.dumps({"type": kind, "challenge": options["challenge"], "origin": origin, "crossOrigin": False}).encode()

    def create(self, options, origin):
        n = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        data = self._auth(options["rp"]["id"], bytes(16) + struct.pack(">H", 32) + self.id + cose, 0x40)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data})
        return {"id": b64(self.id), "rawId": b64(self.id), "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": b64(self._client("webauthn.create", options, origin)),
                             "attestationObject": b64(att)}}

    def get(self, options, origin, rp=None, key=None):
        client, data = self._client("webauthn.get", options, origin), self._auth(rp or options["rpId"])
        sig = (key or self.key).sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.id), "rawId": b64(self.id), "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": b64(client), "authenticatorData": b64(data), "signature": b64(sig)}}


@pytest.fixture()
def origin(tmp_path, monkeypatch):
    old = store._db_path
    store.init(tmp_path / "ghost.db")
    security.reset_all(); security.end_all(); passkeys.reset()
    monkeypatch.setattr("ghost_server.app.time.sleep", lambda s: None)
    import uvicorn
    from ghost_server.app import app
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    th = threading.Thread(target=srv.run, daemon=True); th.start()
    while not srv.started:
        time.sleep(0.02)
    yield f"http://localhost:{port}"
    srv.should_exit = True; th.join(5)
    security.reset_all(); security.end_all()
    if old:
        store.init(old)


def browser(origin):
    return httpx.Client(base_url=origin, headers={"X-Ghost-Admin": "1"})


@pytest.fixture()
def admin(origin):
    c = browser(origin)
    assert c.post("/admin/login", json={"password": PW}).status_code == 200
    return c


def add(admin, origin, phone, **kw):
    r = admin.post("/admin/api/passkeys/start", json={"password": PW, "where": "phone", **kw})
    assert r.status_code == 200, r.text
    j = r.json()
    return admin.post("/admin/api/passkeys", json={"id": j["id"], "name": "My phone", "where": "phone",
                                                   "credential": phone.create(j["options"], origin)})


def begin(c):
    r = c.post("/admin/login/passkey/start")
    assert r.status_code == 200, r.text
    return r.json()


def finish(c, j, cred):
    return c.post("/admin/login/passkey", json={"id": j["id"], "credential": cred})


def test_add_then_sign_in(origin, admin):
    assert admin.get("/admin/state").json()["passkey"] is False
    phone = Phone()
    r = admin.post("/admin/api/passkeys/start", json={"password": PW, "where": "phone"}).json()["options"]
    assert r["hints"] == ["hybrid"] and r["rp"]["id"] == "localhost"
    assert r["authenticatorSelection"]["userVerification"] == "required"
    assert add(admin, origin, phone).status_code == 200
    c = browser(origin)
    assert c.get("/admin/state").json()["passkey"] is True
    j = begin(c)
    assert not j["options"].get("allowCredentials")            # strangers don't learn which keys exist
    assert finish(c, j, phone.get(j["options"], origin)).status_code == 200
    assert c.get("/admin/state").json()["logged_in"] is True
    k = c.get("/admin/api/security").json()["passkeys"][0]
    assert k["name"] == "My phone" and k["used"] and "key" not in k


def test_password_and_code_still_work_as_the_fallback(origin, admin):
    add(admin, origin, Phone())
    s = admin.post("/admin/api/2fa/start").json()["secret"]
    codes = admin.post("/admin/api/2fa/enable", json={"code": security.totp_now(s)}).json()["backup_codes"]
    c = browser(origin)
    assert c.post("/admin/login", json={"password": PW}).json() == {"ok": False, "need_code": True}
    assert c.post("/admin/login", json={"password": PW, "code": codes[0]}).status_code == 200
    # a passkey is both steps: no code asked for; but adding one needs the code
    assert admin.post("/admin/api/passkeys/start", json={"password": PW, "where": "phone"}).status_code == 403
    assert admin.post("/admin/api/passkeys/start",
                      json={"password": PW, "code": codes[1], "where": "phone"}).status_code == 200


def test_forged_replayed_and_phished_sign_ins_are_refused(origin, admin):
    phone = Phone()
    add(admin, origin, phone)
    c = browser(origin)
    bad = [lambda o: phone.get(o, origin, key=ec.generate_private_key(ec.SECP256R1())),       # wrong key
           lambda o: phone.get(o, "https://ghost-login.example"),                              # made on a fake page
           lambda o: phone.get(o, origin, rp="ghost-login.example"),
           lambda o: phone.get({**o, "challenge": b64(os.urandom(64))}, origin),               # another challenge
           lambda o: Phone().get(o, origin),                                                   # unknown phone
           lambda o: {}, lambda o: {"id": 5}, lambda o: "x"]
    for make in bad:
        j = begin(c)
        assert finish(c, j, make(j["options"])).status_code == 401
    phone.uv = False                                                                           # no fingerprint
    j = begin(c)
    assert finish(c, j, phone.get(j["options"], origin)).status_code == 401
    phone.uv = True
    j = begin(c)
    good = phone.get(j["options"], origin)
    assert finish(c, j, good).status_code == 200
    assert finish(browser(origin), j, good).status_code == 401                                 # the same answer twice
    j = begin(c)
    passkeys._challenges[j["id"]]["exp"] = 0
    assert finish(c, j, phone.get(j["options"], origin)).status_code == 401                    # too late


def test_cloned_key_is_refused(origin, admin):
    phone = Phone(); add(admin, origin, phone)
    c = browser(origin)
    j = begin(c); assert finish(c, j, phone.get(j["options"], origin)).status_code == 200
    phone.count = 0
    j = begin(c); assert finish(c, j, phone.get(j["options"], origin)).status_code == 401


def test_adding_and_removing_need_the_password(origin, admin):
    out = browser(origin)
    assert out.post("/admin/api/passkeys/start", json={"password": PW}).status_code == 401
    assert admin.post("/admin/api/passkeys/start", json={"password": "wrong"}).status_code == 403
    assert admin.post("/admin/api/passkeys", json={"id": "nope", "credential": {}}).status_code == 400
    phone = Phone(); add(admin, origin, phone)
    # a sign-in challenge can't be used to add a key
    j = begin(admin)
    fake = Phone().create({"challenge": j["options"]["challenge"], "rp": {"id": "localhost"}}, origin)
    assert admin.post("/admin/api/passkeys", json={"id": j["id"], "credential": fake}).status_code == 400
    # the settings form can't touch them either, and backups leave them out
    admin.put("/admin/api/settings", json={"admin_passkeys": []})
    assert len(passkeys.listing()) == 1
    assert "admin_passkeys" not in admin.get("/admin/api/overview").json()["settings"]
    pid = passkeys.listing()[0]["id"]
    assert admin.post(f"/admin/api/passkeys/{pid}/remove", json={"password": "wrong"}).status_code == 403
    assert len(passkeys.listing()) == 1
    assert admin.post(f"/admin/api/passkeys/{pid}/remove", json={"password": PW}).status_code == 200
    assert passkeys.listing() == [] and admin.get("/admin/state").json()["passkey"] is False
    assert {"admin_passkeys", "admin_passkey_user"} <= store.PROTECTED_KEYS and backup.store is store


def test_passkey_works_while_passwords_are_locked_out(origin, admin):
    phone = Phone(); add(admin, origin, phone)
    c = browser(origin)
    for _ in range(5):
        c.post("/admin/login", json={"password": "nope"})
    assert c.post("/admin/login", json={"password": PW}).status_code == 429
    j = begin(c)
    assert finish(c, j, phone.get(j["options"], origin)).status_code == 200


def test_not_offered_by_ip_or_without_the_page_header(origin, admin):
    add(admin, origin, Phone())
    by_ip = browser(origin.replace("localhost", "127.0.0.1"))
    s = by_ip.get("/admin/state").json()
    assert s["passkey"] is False and s["passkey_at"] == [origin]
    assert by_ip.post("/admin/login/passkey/start").status_code == 400
    assert httpx.post(origin + "/admin/login/passkey/start").status_code == 403
    # a page on another name is refused even if it passes the request along
    fake = httpx.post(origin + "/admin/login/passkey/start",
                      headers={"X-Ghost-Admin": "1", "Host": "ghost-login.example"})
    assert fake.status_code == 400
    # and nothing about passkeys gets through the Cloudflare tunnel
    assert httpx.post(origin + "/admin/login/passkey/start",
                      headers={"X-Ghost-Admin": "1", "Cf-Ray": "1"}).status_code in (403, 404)


def _certificate(name, crt, key):
    import datetime as dt
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.x509.oid import NameOID
    k = ec.generate_private_key(ec.SECP256R1())
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
         .not_valid_after(now + dt.timedelta(days=90))
         .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False).sign(k, hashes.SHA256()))
    key.write_bytes(k.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    crt.write_bytes(c.public_bytes(ser.Encoding.PEM))
    return hashlib.sha256(c.public_bytes(ser.Encoding.DER)).hexdigest().upper()


def test_apps_keep_their_pinned_certificate(tmp_path, monkeypatch):
    """Only a browser asking for the passkey name gets the public certificate."""
    from ghost_server import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert tls.ensure()
    import uvicorn
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off",
                                        ssl_certfile=str(tls.cert_path()), ssl_keyfile=str(tls.key_path()),
                                        ssl_context_factory=tls.ssl_context))
    th = threading.Thread(target=srv.run, daemon=True); th.start()
    while not srv.started:
        time.sleep(0.02)

    def shown(name):
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", port)) as raw, ctx.wrap_socket(raw, server_hostname=name) as w:
            return hashlib.sha256(w.getpeercert(True)).hexdigest().upper()
    try:
        own = tls.fingerprint()
        assert shown("home.example.com") == own                   # no public certificate yet
        first = _certificate("home.example.com", *tls.site_paths())
        assert shown("home.example.com") == first != own
        assert shown(None) == shown("127.0.0.1") == shown("localhost") == own
        tls.site_paths()[0].write_text("half a file")             # a bad renewal keeps the last good one
        assert shown("home.example.com") == first
        second = _certificate("home.example.com", *tls.site_paths())
        assert shown("home.example.com") == second                # renewed without a restart
        assert tls.site_info()["names"] == ["home.example.com"]
    finally:
        srv.should_exit = True; th.join(5)
