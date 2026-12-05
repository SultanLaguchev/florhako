import asyncio

import pytest

from florhako import app as app_module
from florhako.composer import ComposeRequest
from florhako.orders import Delivery


async def test_payment_watcher_marks_orders_paid(shop, clock, notifier):
    b = shop.compose(ComposeRequest(3000)).bouquets[0]
    order, _ = await shop.place_order(1, "", b, Delivery())
    clock.now = 30
    task = asyncio.create_task(app_module.payment_watcher(shop, 0.01))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if notifier.events:
            break
    task.cancel()
    assert notifier.events[0] == ("paid", order.id, "")


async def test_payment_watcher_survives_errors(shop, monkeypatch):
    calls = []

    async def boom():
        calls.append(1)
        raise RuntimeError("network")

    monkeypatch.setattr(shop, "poll_pending", boom)
    task = asyncio.create_task(app_module.payment_watcher(shop, 0.01))
    await asyncio.sleep(0.1)
    task.cancel()
    assert len(calls) >= 3


class FakeDispatcher:
    def __init__(self, behaviours):
        self.behaviours = list(behaviours)
        self.starts = 0

    async def start_polling(self, bot, **kw):
        self.starts += 1
        b = self.behaviours.pop(0) if self.behaviours else "hang"
        if b == "crash":
            raise RuntimeError("telegram down")
        await asyncio.sleep(3600)


class FakeBot:
    async def get_webhook_info(self):
        class Info:
            pending_update_count = 0
        return Info()


async def test_supervisor_restarts_crashed_polling(shop):
    dp = FakeDispatcher(["crash", "crash", "hang"])
    task = asyncio.create_task(app_module.run_supervised(dp, FakeBot(), shop, shop.settings,
                                                         watchdog_interval=10, restart_delay=0.01))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if dp.starts >= 3:
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert dp.starts == 3
