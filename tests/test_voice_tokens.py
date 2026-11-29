"""A wake gets a ready Gemini token instead of waiting for Google; never any while unplugged."""
import time

from ghost_server import live, store


def _env(tmp_path, monkeypatch):
    store.init(tmp_path / "v.db")
    store.put("gemini_api_key", "test-key")
    minted = []
    monkeypatch.setattr(live, "_mint", lambda key: minted.append(key) or f"tok{len(minted)}")
    monkeypatch.setattr(live, "_refill_soon", lambda: None)      # tests refill by hand
    live._pool.clear()
    return minted


def test_wake_uses_a_ready_token(tmp_path, monkeypatch):
    minted = _env(tmp_path, monkeypatch)
    assert live.refill() == live.POOL_SIZE
    before = len(minted)
    c = live.credentials()
    assert c["token"] == "tok1" and len(minted) == before          # no Google round trip on the wake
    assert live.credentials()["token"] == "tok2"
    assert live.credentials()["token"] == "tok3" and len(minted) == 3   # pool empty → mints on the spot


def test_tokens_are_single_use_and_age_out(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    live.refill()
    with live._pool_lock:
        live._pool[:] = [(time.time() - live.TOKEN_FRESH - 1, n, fp) for _, n, fp in live._pool]
    assert live.credentials()["token"] == "tok3"                    # stale ones were dropped, not handed out


def test_new_key_drops_old_tokens(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    live.refill()
    store.put("gemini_api_key", "another-key")
    assert live.credentials()["token"] == "tok3"


def test_unplugged_never_makes_tokens(tmp_path, monkeypatch):
    minted = _env(tmp_path, monkeypatch)
    store.put("unplugged", True)
    assert live.refill() == 0 and not minted
    c = live.credentials()
    assert c.get("unplugged") and "token" not in c and not minted
