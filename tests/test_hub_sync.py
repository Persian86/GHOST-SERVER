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
