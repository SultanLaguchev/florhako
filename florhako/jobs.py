"""Фоновые задачи — бот работает сам, без команд флориста.

- payments:   каждые PAYMENT_POLL_SECONDS — статус неоплаченных заказов (MCP get_payment);
- expire:     раз в минуту — отмена заказов, не оплаченных за ORDER_TTL_MINUTES, цветы обратно на склад;
- reconcile:  раз в 10 минут — сверка заказов с платежами ЮKassa (MCP get_payments);
- stock:      раз в час — «заканчивается» и «скоро завянет» флористу (без повторов за день)
              и утреннее предложение «букета дня» из срочных цветов.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Awaitable, Callable

from florhako.agent.tools import caption
from florhako.images import ImageGenerator
from florhako.shop import ShopService

log = logging.getLogger(__name__)


async def periodic(name: str, interval: float, job: Callable[[], Awaitable[object]],
                   first_delay: float | None = None) -> None:
    """Запускать job каждые interval секунд; ошибка одного запуска не останавливает задачу."""
    delay = interval if first_delay is None else first_delay
    while True:
        await asyncio.sleep(delay)
        delay = interval
        try:
            await job()
        except Exception:
            log.exception("Фоновая задача %s упала, продолжаю", name)


class StockWatcher:
    """Оповещения о складе без спама: каждое — не чаще раза в день."""

    def __init__(self, shop: ShopService, images: ImageGenerator | None = None, digest_hour: int = 9):
        self.shop = shop
        self.images = images
        self.digest_hour = digest_hour
        self._sent: set[str] = set()
        self._day: date | None = None
        self._digest_day: date | None = None

    async def run_once(self, now: datetime | None = None) -> list[str]:
        now = now or datetime.now()
        if self._day != now.date():
            self._day, self._sent = now.date(), set()
        new = [a for a in self.shop.stock_alerts() if a not in self._sent]
        messages = []
        if new:
            self._sent.update(new)
            messages.append("📦 Склад:\n" + "\n".join(f"• {a}" for a in new))
            await self.shop.notifier.florist_alert(messages[-1])
        if now.hour >= self.digest_hour and self._digest_day != now.date():
            self._digest_day = now.date()
            day = self.shop.bouquet_of_the_day()
            if day:
                text = "🌅 Букет дня сегодня — бот сам предлагает его клиентам первым:\n\n" + caption(1, day)
                messages.append(text)
                if self.images is not None:  # букет показываем фото, как клиенту
                    image = await self.images.generate(day)
                    await self.shop.notifier.florist_photo(image.data, text)
                else:
                    await self.shop.notifier.florist_alert(text)
        return messages


async def reconcile_job(shop: ShopService) -> None:
    result = await shop.reconcile(days=1)
    if result.fixed:
        log.info("Сверка: найдены оплаты по заказам %s", result.fixed)
    if not result.clean:
        lines = result.mismatches + [f"заказ №{n}: оплачен у нас, но нет в списке платежей ЮKassa"
                                     for n in result.missing_in_yookassa]
        await shop.notifier.florist_alert("⚠️ Сверка с ЮKassa (MCP get_payments):\n" + "\n".join(lines))


def background_tasks(shop: ShopService, images: ImageGenerator | None = None) -> list[asyncio.Task]:
    s = shop.settings
    stock = StockWatcher(shop, images)
    return [
        asyncio.create_task(periodic("payments", s.payment_poll_seconds, shop.poll_pending), name="payments"),
        asyncio.create_task(periodic("expire", 60, shop.expire_unpaid), name="expire"),
        asyncio.create_task(periodic("reconcile", 600, lambda: reconcile_job(shop), first_delay=60), name="reconcile"),
        asyncio.create_task(periodic("stock", 3600, stock.run_once, first_delay=30), name="stock"),
    ]
