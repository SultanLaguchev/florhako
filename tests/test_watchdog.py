import asyncio
from types import SimpleNamespace

from florhako.watchdog import PollingWatchdog


class Bot:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0

    async def get_webhook_info(self):
        self.calls += 1
        a = self.answers.pop(0) if self.answers else 0
        if isinstance(a, Exception):
            raise a
        return SimpleNamespace(pending_update_count=a)


async def test_pending_updates_twice_means_stuck():
    w = PollingWatchdog(Bot(3, 0, 2, 2))
    assert [await w.healthy() for _ in range(4)] == [True, True, True, False]


async def test_three_failures_mean_no_connection():
    err = ConnectionError("x")
    w = PollingWatchdog(Bot(err, err, 0, err, err, err))
    assert [await w.healthy() for _ in range(6)] == [True, True, True, True, True, False]


async def test_guard_cancels_stuck_polling():
    task = asyncio.create_task(asyncio.sleep(60))
    await asyncio.wait_for(PollingWatchdog(Bot(1, 1)).guard(task, interval=0.01), 5)
    await asyncio.sleep(0)
    assert task.cancelled()


async def test_guard_leaves_healthy_polling():
    bot = Bot()
    task = asyncio.create_task(asyncio.sleep(60))
    guard = asyncio.create_task(PollingWatchdog(bot).guard(task, interval=0.01))
    await asyncio.sleep(0.1)
    assert not task.done() and bot.calls >= 3
    task.cancel()
    await asyncio.wait_for(guard, 5)
