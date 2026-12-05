"""Общие фикстуры: магазин на демо-складе с демо-платежами, без сети и ключей."""

from __future__ import annotations

from datetime import date

import pytest

from florhako.config import Settings
from florhako.orders import OrderRepository
from florhako.payments.mock import MockGateway
from florhako.seed import demo_stock
from florhako.shop import ShopService
from florhako.stock import StockRepository

TODAY = date(2026, 12, 5)


class RecordingNotifier:
    def __init__(self):
        self.events: list[tuple] = []

    async def order_paid(self, order, warning=""):
        self.events.append(("paid", order.id, warning))

    async def order_canceled(self, order, reason):
        self.events.append(("canceled", order.id, reason))

    async def florist_alert(self, text):
        self.events.append(("alert", text))

    async def florist_photo(self, image, caption):
        self.events.append(("photo", caption, image))

    async def refund_requested(self, order):
        self.events.append(("refund_requested", order.id))

    async def refund_resolved(self, order, approved, note=""):
        self.events.append(("refund_resolved", order.id, approved, note))


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def notifier():
    return RecordingNotifier()


@pytest.fixture
def shop(tmp_path, clock, notifier) -> ShopService:
    settings = Settings(stock_file=tmp_path / "stock.csv", db_file=tmp_path / "db.sqlite3")
    stock = StockRepository(settings.stock_file)
    stock.save(demo_stock(TODAY))
    return ShopService(settings, stock, OrderRepository(settings.db_file),
                       MockGateway(autopay_seconds=20, clock=clock), notifier=notifier,
                       today=lambda: TODAY)


@pytest.fixture
def toolbox(shop):
    from florhako.agent import Toolbox
    from florhako.images import ImageGenerator
    return Toolbox(shop, ImageGenerator("placeholder"))
