"""Locks recognition prints (faces and voices) before they go into the database.

The key is a file of its own in Ghost's data folder, readable only by Ghost and left out of backups, so a
copied database or backup holds nothing that can be matched against a person. After restoring a backup on
another machine, people are added again.
"""
from __future__ import annotations

import os
import threading

from . import config

MARK = b"GV1\0"
_lock = threading.Lock()
_held: tuple[str, bytes] | None = None


def _path():
    return config.DATA_DIR / "recognition.key"


def _key() -> bytes:
    global _held
    with _lock:
        path = _path()
        if _held and _held[0] == str(path):
            return _held[1]
        try:
            key = path.read_bytes()
        except FileNotFoundError:
            path.parent.mkdir(parents=True, exist_ok=True)
            key = os.urandom(32)
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(key)
            except FileExistsError:
                key = path.read_bytes()
        if len(key) != 32:
            raise RuntimeError("Ghost's recognition key file is damaged")
        _held = (str(path), key)
        return key


def seal(plain: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return MARK + nonce + AESGCM(_key()).encrypt(nonce, bytes(plain), MARK)


def sealed(blob: bytes) -> bool:
    return bytes(blob[:4]) == MARK


def unseal(blob: bytes) -> bytes | None:
    """The print, or None when this machine can't open it. A print from before locking is returned as it is."""
    blob = bytes(blob)
    if not sealed(blob):
        return blob
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        return AESGCM(_key()).decrypt(blob[4:16], blob[16:], MARK)
    except (InvalidTag, ValueError):
        return None
