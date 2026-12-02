"""Several devices hear one "Hey Ghost": only the clearest answers."""
import asyncio

from ghost_server.wake import Arbiter


def test_clearest_device_answers_and_late_claims_lose():
    async def run():
        a = Arbiter()
        hub, screen, phone = (asyncio.create_task(a.claim(d, s, window=.05)) for d, s in
                              (("hub", 18), ("screen", 31), ("phone", 9)))
        results = await asyncio.gather(hub, screen, phone)
        late = await a.claim("tablet", 50)                  # heard it, but too late: someone's answering
        again = await a.claim("screen", 31)
        return results, late, again, a.last["device_id"]
    results, late, again, last = asyncio.run(run())
    assert results == [False, True, False] and late is False and again is True and last == "screen"


def test_alone_answers_and_next_wake_is_a_new_round():
    async def run():
        a = Arbiter(late=.1)
        first = await a.claim("hub", 5, window=.01)
        await asyncio.sleep(.15)                             # a new "Hey Ghost" later on
        second = await a.claim("phone", 2, window=.01)
        return first, second
    assert asyncio.run(run()) == (True, True)


def test_ties_go_to_whoever_claimed_first_and_bad_scores_are_safe():
    async def run():
        a = Arbiter()
        t1 = asyncio.create_task(a.claim("first", 20, window=.05))
        await asyncio.sleep(.01)
        t2 = asyncio.create_task(a.claim("second", 20, window=.05))
        t3 = asyncio.create_task(a.claim("junk", "loud", window=.05))
        return await asyncio.gather(t1, t2, t3)
    assert asyncio.run(run()) == [True, False, False]
