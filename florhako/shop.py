"""Правила магазина: подбор, заказ, оплата, списание, возврат, отчёты.

Здесь нет ни Telegram, ни нейросети — только бизнес-логика, поэтому её легко тестировать.
Деньги считает код: сумма платежа берётся из букета, а не из ответа нейросети.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Callable, Protocol

from florhako.composer import Bouquet, Composer, ComposeRequest, ComposeResult
from florhako.config import Settings
from florhako.orders import AWAITING, PAID, Delivery, Order, OrderRepository, SalesReport
from florhako.payments import Payment, PaymentError, PaymentGateway, YooKassaRefunds
from florhako.stock import InsufficientStock, StockItem, StockRepository

log = logging.getLogger(__name__)


class ShopError(Exception):
    """Понятная клиенту ошибка: нет цветов, чужой заказ и т.п."""


class Notifier(Protocol):
    async def order_paid(self, order: Order, warning: str = "") -> None: ...
    async def refund_requested(self, order: Order) -> None: ...
    async def refund_resolved(self, order: Order, approved: bool, note: str = "") -> None: ...


class _SilentNotifier:
    async def order_paid(self, order: Order, warning: str = "") -> None: ...
    async def refund_requested(self, order: Order) -> None: ...
    async def refund_resolved(self, order: Order, approved: bool, note: str = "") -> None: ...


@dataclass(frozen=True)
class RefundOutcome:
    order: Order
    approved: bool
    automatic: bool    # деньги ушли через API ЮKassa
    note: str


class ShopService:
    def __init__(self, settings: Settings, stock: StockRepository, orders: OrderRepository,
                 gateway: PaymentGateway, refunds: YooKassaRefunds | None = None,
                 notifier: Notifier | None = None, today: Callable[[], date] = date.today):
        self.settings = settings
        self.stock = stock
        self.orders = orders
        self.gateway = gateway
        self.refunds = refunds
        self.notifier: Notifier = notifier or _SilentNotifier()
        self._today = today

    @property
    def today(self) -> date:
        return self._today()

    def composer(self) -> Composer:
        s = self.settings
        return Composer(self.stock.all(), self.today, packaging_price=s.packaging_price,
                        expiring_days=s.expiring_days, discount_percent=s.expiring_discount)

    # ---------- клиент ----------
    def compose(self, req: ComposeRequest) -> ComposeResult:
        return self.composer().compose(req)

    def _check_available(self, bouquet: Bouquet) -> None:
        items = {i.id: i for i in self.stock.available(self.today)}
        short = [line.label for line in bouquet.lines
                 if line.item_id not in items or items[line.item_id].qty < line.qty]
        if short:
            raise ShopError("Пока вы выбирали, часть цветов раскупили: " + ", ".join(short)
                            + ". Давайте соберу букет заново.")

    async def place_order(self, chat_id: int, customer: str, bouquet: Bouquet,
                          delivery: Delivery) -> tuple[Order, Payment]:
        self._check_available(bouquet)
        order = self.orders.create(chat_id, customer, bouquet, delivery)
        description = f"{self.settings.shop_name}: заказ №{order.id}, {bouquet.title.lower()}"
        try:
            payment = await self.gateway.create_payment(bouquet.total, description)
        except PaymentError:
            self.orders.cancel(order.id)
            raise
        self.orders.attach_payment(order.id, payment.id, payment.confirmation_url)
        return self.orders.get(order.id), payment

    async def check_payment(self, order_id: int) -> Order:
        """Спросить ЮKassa о статусе. Если оплачено — списать цветы и сообщить флористу."""
        order = self._order(order_id)
        if order.status != AWAITING or not order.payment_id:
            return order
        payment = await self.gateway.get_payment(order.payment_id)
        if payment.paid and self.orders.mark_paid(order.id):
            warning = self._deduct(order)
            order = self.orders.get(order.id)
            await self.notifier.order_paid(order, warning)
        elif payment.canceled:
            self.orders.cancel(order.id)
        return self.orders.get(order.id)

    async def poll_pending(self) -> int:
        """Фоновая проверка всех неоплаченных заказов. Возвращает число новых оплат."""
        paid = 0
        for order in self.orders.awaiting_payment():
            try:
                if (await self.check_payment(order.id)).status == PAID:
                    paid += 1
            except PaymentError as e:
                log.warning("Не удалось проверить заказ №%s: %s", order.id, e)
        return paid

    def _deduct(self, order: Order) -> str:
        """Списать проданные цветы. Если чего-то уже нет — списываем, что есть, и предупреждаем флориста."""
        if not self.orders.mark_stock_deducted(order.id):
            return ""
        wanted = order.bouquet.quantities()
        try:
            self.stock.deduct(wanted)
            return ""
        except InsufficientStock as e:
            partial = {k: v - e.missing.get(k, 0) for k, v in wanted.items()}
            self.stock.deduct({k: v for k, v in partial.items() if v > 0})
            names = {line.item_id: line.label for line in order.bouquet.lines}
            return "Не хватает на складе: " + ", ".join(f"{names[k]} — {v} шт." for k, v in e.missing.items())

    def customer_orders(self, chat_id: int) -> list[Order]:
        return self.orders.by_chat(chat_id)

    async def request_refund(self, chat_id: int, order_id: int, reason: str) -> Order:
        order = self._order(order_id)
        if order.chat_id != chat_id:
            raise ShopError(f"Заказ №{order_id} оформлен не из этого чата")
        if not self.orders.request_refund(order_id, reason.strip() or "без причины"):
            raise ShopError(f"Заказ №{order_id} нельзя вернуть: статус «{order.status}»")
        order = self.orders.get(order_id)
        await self.notifier.refund_requested(order)
        return order

    # ---------- флорист ----------
    async def resolve_refund(self, order_id: int, approve: bool) -> RefundOutcome:
        """Решение флориста. Деньги уходят только здесь и только после его кнопки."""
        order = self._order(order_id)
        automatic, note = False, ""
        if approve and order.status == "refund_requested":
            if self.refunds and order.payment_id:
                refund = await self.refunds.refund(order.payment_id, order.total, order.refund_reason or "возврат",
                                                   idempotence_key=f"florhako-refund-{order.id}")
                automatic, note = True, "Возврат создан через API ЮKassa."
                note += await self._refund_status_via_mcp(refund.get("id"))
            else:
                note = "Автовозврат не настроен: верните деньги в личном кабинете ЮKassa (Платежи → Возврат)."
        if not self.orders.resolve_refund(order_id, approve):
            raise ShopError(f"По заказу №{order_id} нет активного запроса на возврат")
        order = self.orders.get(order_id)
        await self.notifier.refund_resolved(order, approve, note)
        return RefundOutcome(order, approve, automatic, note)

    async def _refund_status_via_mcp(self, refund_id: str | None) -> str:
        """Подтверждаем возврат через MCP get_refund: так флорист видит статус из ЮKassa."""
        if not refund_id:
            return ""
        try:
            data = await self.gateway.get_refund(refund_id)
        except PaymentError as e:
            log.warning("MCP get_refund %s: %s", refund_id, e)
            return ""
        return f" Статус в ЮKassa (MCP get_refund): {data.get('status', 'неизвестен')}."

    def stock_items(self) -> list[StockItem]:
        return sorted(self.stock.available(self.today), key=lambda i: (i.category, i.name, i.stem_cm))

    def expiring(self) -> list[StockItem]:
        return self.stock.expiring(self.today, self.settings.expiring_days)

    def restock(self, item_id: str, qty: int, price: int | None = None) -> StockItem:
        try:
            return self.stock.restock(item_id, qty, self.today, price)
        except KeyError:
            raise ShopError(f"Позиции {item_id!r} нет на складе") from None

    def sales_report(self, days: int = 7) -> SalesReport:
        since = datetime.combine(self.today - timedelta(days=days - 1), datetime.min.time())
        return self.orders.sales_report(since)

    async def yookassa_payments(self, days: int = 1) -> list[dict[str, Any]]:
        return await self.gateway.list_payments(datetime.now() - timedelta(days=days))

    async def yookassa_refunds(self, days: int = 7) -> list[dict[str, Any]]:
        return await self.gateway.list_refunds(datetime.now() - timedelta(days=days))

    def _order(self, order_id: int) -> Order:
        order = self.orders.get(order_id)
        if order is None:
            raise ShopError(f"Заказа №{order_id} нет")
        return order
