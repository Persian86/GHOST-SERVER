"""A device's "last seen" is written at most every few seconds, not on every request."""
from ghost_server import store


def test_last_seen_is_not_written_every_time(tmp_path, monkeypatch):
    store.init(tmp_path / "t.db")
    store.x("INSERT INTO devices (id, name, kind, key_hash, created_at, last_seen) VALUES ('d','Hub','tablet','k',1,1)")
    now, writes, real = [1000.0], [], store.x
    monkeypatch.setattr(store.time, "time", lambda: now[0])
    monkeypatch.setattr(store, "x", lambda *a: (writes.append(a[0]), real(*a))[1])
    for _ in range(20):
        store.touch_device("d")
    assert len(writes) == 1 and store.device("d")["last_seen"] == 1000
    store.touch_device("d", info={"app": "2"})                      # what it says about itself is always kept
    assert "2" in store.device("d")["info"]
    now[0] += store.TOUCH_EVERY; store.touch_device("d"); assert store.device("d")["last_seen"] == now[0]
