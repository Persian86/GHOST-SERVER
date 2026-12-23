import pytest


@pytest.fixture(autouse=True)
def _internet_is_up(monkeypatch):
    """Tests never depend on the real internet: it's "up" unless a test says otherwise."""
    from ghost_server import net
    monkeypatch.setattr(net, "_state", {"up": True, "misses": 0, "since": 0.0})
    monkeypatch.setattr(net, "_reach", lambda host, port: True)
