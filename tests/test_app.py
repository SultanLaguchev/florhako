import asyncio
from datetime import datetime

import pytest

from florhako import app as app_module
from florhako.composer import ComposeRequest
from florhako.jobs import StockWatcher, periodic, reconcile_job
from florhako.orders import Delivery


async def test_periodic_survives_errors():
    calls = []

    async def job():
        calls.append(1)
        raise RuntimeError("network")

    task = asyncio.create_task(periodic("t", 0.01, job))
    await asyncio.sleep(0.1)
    task.cancel()
    assert len(calls) >= 3


async def test_periodic_payment_check_marks_paid(shop, clock, notifier):
    order, _ = await shop.place_order(1, "", shop.compose(ComposeRequest(3000)).bouquets[0], Delivery())
    clock.now = 30
    task = asyncio.create_task(periodic("payments", 0.01, shop.poll_pending))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if notifier.events:
            break
    task.cancel()
    assert notifier.events[0] == ("paid", order.id, "")


async def test_stock_watcher_no_spam_and_daily_digest(shop, notifier):
    w = StockWatcher(shop, digest_hour=9)
    morning = datetime(2026, 12, 5, 9, 30)
    first = await w.run_once(morning)
    assert len(first) == 2 and first[0].startswith("📦") and "Букет дня" in first[1]
    assert await w.run_once(datetime(2026, 12, 5, 10, 30)) == []           # те же оповещения — молчим
    shop.stock.deduct({"peony": 35})
    again = await w.run_once(datetime(2026, 12, 5, 11, 30))
    assert len(again) == 1 and "Пион" in again[0]
    assert len(await w.run_once(datetime(2026, 12, 6, 9, 5))) == 2         # новый день
    assert [e[0] for e in notifier.events] == ["alert"] * 5


async def test_stock_watcher_digest_waits_for_morning(shop):
    msgs = await StockWatcher(shop, digest_hour=9).run_once(datetime(2026, 12, 5, 7, 0))
    assert len(msgs) == 1 and msgs[0].startswith("📦")


async def test_reconcile_job_alerts_only_on_problems(shop, clock, notifier, monkeypatch):
    await reconcile_job(shop)
    assert notifier.events == []

    async def payments(since, limit=50):
        return []

    order, _ = await shop.place_order(1, "", shop.compose(ComposeRequest(3000)).bouquets[0], Delivery())
    clock.now = 30
    await shop.check_payment(order.id)
    monkeypatch.setattr(shop.gateway, "list_payments", payments)
    await reconcile_job(shop)
    assert notifier.events[-1][0] == "alert" and f"№{order.id}" in notifier.events[-1][1]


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


async def test_bouquet_of_the_day_goes_to_florist_with_photo(shop, notifier):
    from florhako.images import ImageGenerator
    await StockWatcher(shop, ImageGenerator("placeholder")).run_once(datetime(2026, 12, 5, 9, 30))
    kinds = [e[0] for e in notifier.events]
    assert kinds == ["alert", "photo"]
    _, text, image = notifier.events[1]
    assert "Букет дня" in text and image[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xdb")
