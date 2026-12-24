"""send_sync/broadcast_sync: safe from worker threads, the loop's own thread, and a dead loop."""
import asyncio
import threading
import warnings

from ghost_server.hub import Hub


def test_sync_helpers_never_leave_coroutines_unawaited_or_block_the_loop():
    hub = Hub()
    sent = []

    async def send(did, msg):
        sent.append(did)
        return True
    hub.send = send
    assert hub.send_sync("x", {}) is False                    # no loop yet

    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True); t.start()
    hub.loop = loop
    assert hub.send_sync("a", {}) is True and sent == ["a"]    # from a worker thread: waits for it

    async def on_loop():
        return hub.send_sync("b", {})                         # on the loop itself: scheduled, no 5 s stall
    assert asyncio.run_coroutine_threadsafe(on_loop(), loop).result(2) is False   # "b" isn't connected
    loop.call_soon_threadsafe(loop.stop); t.join(2); loop.close()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert hub.send_sync("c", {}) is False                # closed loop: no un-awaited coroutine


def test_items_sent_one_by_one_stay_whole(tmp_path):
    from fastapi.testclient import TestClient
    from ghost_server import app as appmod, store
    store.init(tmp_path / "whole.db")
    appmod.app.dependency_overrides[appmod.device_auth] = lambda: {"id": "dev_1", "name": "Kitchen", "kind": "tablet"}
    try:
        c = TestClient(appmod.app)
        sent = c.post("/api/v1/lists", json={"list": "to do", "text": "x", "items": ["buy paint and brushes", " "]}).json()
        assert sent["added"] == ["buy paint and brushes"]
        assert c.post("/api/v1/lists", json={"list": "to do", "text": "sweep and mop"}).json()["added"] == ["sweep", "mop"]
    finally:
        appmod.app.dependency_overrides.clear()
