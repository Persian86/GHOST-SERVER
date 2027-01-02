import os
import tempfile

# before anything from Ghost is imported: tests never touch the real data folder (/data)
os.environ.setdefault("GHOST_DATA", tempfile.mkdtemp(prefix="ghost-tests-"))

import pytest


@pytest.fixture(autouse=True)
def _internet_is_up(monkeypatch):
    """Tests never depend on the real internet: it's "up" unless a test says otherwise."""
    from ghost_server import net
    from ghost_server.tools import web
    web._said.clear()
    monkeypatch.setattr(net, "_state", {"up": True, "misses": 0, "since": 0.0})
    monkeypatch.setattr(net, "_reach", lambda host, port: True)
