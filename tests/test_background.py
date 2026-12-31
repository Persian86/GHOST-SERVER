"""Work nobody waits for still gets finished."""
import asyncio
import gc

from ghost_server import background


def test_it_is_kept_until_it_has_finished():
    async def run():
        done = []

        async def work():
            await asyncio.sleep(.02)
            done.append(1)
        background.go(work())
        gc.collect()
        assert len(background._running) == 1
        await asyncio.sleep(.06)
        return done
    assert asyncio.run(run()) == [1] and not background._running
