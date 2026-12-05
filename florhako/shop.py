"""Правила магазина: подбор, заказ, оплата, списание, возврат, отчёты.

Здесь нет ни Telegram, ни нейросети — только бизнес-логика, поэтому её легко тестировать.
Деньги считает код: сумма платежа берётся из букета, а не из ответа нейросети.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable, Protocol

from florhako.composer import Bouquet, Composer, ComposeRequest, ComposeResult
from florhako.config import Settings
from florhako.orders import AWAITING, PAID, Delivery, Order, OrderRepository, SalesReport
from florhako.payments import CartItem, Payment, PaymentError, PaymentGateway, YooKassaRefunds
from florhako.stock import InsufficientStock, StockItem, StockRepository

log = logging.getLogger(__name__)


class ShopError(Exception):
    """Понятная клиенту ошибка: нет цветов, чужой заказ и т.п."""


class OutOfStock(ShopError):
    """Пока клиент выбирал, часть цветов раскупили."""

    def __init__(self, labels: list[str]):
        self.labels = labels
        super().__init__("Пока вы выбирали, раскупили: " + ", ".join(labels) + ". Соберу букет заново.")


class Notifier(Protocol):
    async def order_paid(self, order: Order, warning: str = "") -> None: ...
    async def order_canceled(self, order: Order, reason: str) -> None: ...
    async def florist_alert(self, text: str) -> None: ...
    async def florist_photo(self, image: bytes, caption: str) -> None: ...
    async def refund_requested(self, order: Order) -> None: ...
    async def refund_resolved(self, order: Order, approved: bool, note: str = "") -> None: ...


class _SilentNotifier:
    async def order_paid(self, order: Order, warning: str = "") -> None: ...
    async def order_canceled(self, order: Order, reason: str) -> None: ...
    async def florist_alert(self, text: str) -> None: ...
    async def florist_photo(self, image: bytes, caption: str) -> None: ...
    async def refund_requested(self, order: Order) -> None: ...
    async def refund_resolved(self, order: Order, approved: bool, note: str = "") -> None: ...


@dataclass
class Reconciliation:
    checked: int = 0
    fixed: list[int] = field(default_factory=list)            # оплату нашли при сверке
    mismatches: list[str] = field(default_factory=list)
    missing_in_yookassa: list[int] = field(default_factory=list)
    unknown_payments: int = 0

    @property
    def clean(self) -> bool:
        return not self.mismatches and not self.missing_in_yookassa


@dataclass(frozen=True)
class RefundOutcome:
    order: Order
    approved: bool
    automatic: bool    # деньги ушли через API ЮKassa
    note: str


def cart_of(bouquet: Bouquet) -> list[CartItem]:
    """Корзина для счёта ЮKassa: каждая строка букета и упаковка."""
    cart = [CartItem(line.label, line.unit_price, line.qty) for line in bouquet.lines]
    if bouquet.packaging_price:
        cart.append(CartItem("Упаковка и работа флориста", bouquet.packaging_price, 1))
    return cart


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

    async def place_order(self, chat_id: int, customer: str, bouquet: Bouquet,
                          delivery: Delivery) -> tuple[Order, Payment]:
        """Отложить цветы под заказ и создать платёж в ЮKassa через MCP.

        Цветы списываются сразу (резерв), чтобы их не продали второй раз, пока клиент платит.
        Если оплаты не будет — резерв вернётся на склад (отмена или истечение срока).
        """
        try:
            self.stock.deduct(bouquet.quantities())
        except InsufficientStock as e:
            names = {line.item_id: line.label for line in bouquet.lines}
            raise OutOfStock([names.get(k, k) for k in e.missing]) from None
        order = self.orders.create(chat_id, customer, bouquet, delivery, reserved=True)
        description = f"{self.settings.shop_name}: заказ №{order.id}, {bouquet.title.lower()}"
        try:
            payment = await self.gateway.create_payment(bouquet.total, description, cart_of(bouquet))
        except PaymentError:
            self._cancel(order.id)
            raise
        self.orders.attach_payment(order.id, payment.id, payment.confirmation_url)
        return self.orders.get(order.id), payment

    async def check_payment(self, order_id: int) -> Order:
        """Спросить ЮKassa (MCP get_payment) о статусе и довести заказ до конца."""
        order = self._order(order_id)
        if order.status != AWAITING or not order.payment_id:
            return order
        payment = await self.gateway.get_payment(order.payment_id)
        if payment.paid and self.orders.mark_paid(order.id):
            order = self.orders.get(order.id)
            await self.notifier.order_paid(order)
        elif payment.canceled and self._cancel(order.id):
            await self.notifier.order_canceled(self.orders.get(order.id), "платёж отменён в ЮKassa")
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

    async def expire_unpaid(self, now: datetime | None = None) -> list[Order]:
        """Отменить заказы, не оплаченные за ORDER_TTL_MINUTES, и вернуть цветы на склад.

        Перед отменой ещё раз спрашиваем ЮKassa — вдруг оплата прошла в последнюю минуту.
        """
        now = now or datetime.now()
        expired = []
        for order in self.orders.unpaid_older_than(now - timedelta(minutes=self.settings.order_ttl_minutes)):
            if order.payment_id:
                try:
                    if (await self.check_payment(order.id)).status != AWAITING:
                        continue
                except PaymentError as e:
                    log.warning("Заказ №%s: ЮKassa не ответила, отменю позже (%s)", order.id, e)
                    continue
            if self._cancel(order.id):
                order = self.orders.get(order.id)
                expired.append(order)
                await self.notifier.order_canceled(order, f"не оплачен за {self.settings.order_ttl_minutes} мин")
        return expired

    def _cancel(self, order_id: int) -> bool:
        """Отменить неоплаченный заказ и ровно один раз вернуть отложенные цветы."""
        if not self.orders.cancel(order_id):
            return False
        if self.orders.release_reservation(order_id):
            lost = self.stock.give_back(self.orders.get(order_id).bouquet.quantities())
            if lost:
                log.warning("Заказ №%s: позиций %s уже нет на складе, вернуть некуда", order_id, lost)
        return True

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

    async def reconcile(self, days: int = 1) -> Reconciliation:
        """Сверка заказов с платежами ЮKassa (MCP get_payments).

        - оплачено в ЮKassa, а заказ ждёт оплаты → доводим заказ (get_payment, списание уже в резерве);
        - заказ оплачен у нас, а в ЮKassa платёж не succeeded → расхождение для флориста;
        - платёж в ЮKassa без заказа → чужой или тестовый платёж, просто считаем.
        """
        since = datetime.now() - timedelta(days=days)
        payments = await self.gateway.list_payments(since, limit=100)
        by_id = {p.get("id"): p for p in payments if p.get("id")}
        orders = self.orders.by_payment_ids(list(by_id))
        result = Reconciliation(checked=len(by_id))
        for pid, payment in by_id.items():
            order = orders.get(pid)
            status = payment.get("status")
            if order is None:
                result.unknown_payments += 1
            elif status == "succeeded" and order.status == AWAITING:
                if (await self.check_payment(order.id)).status == PAID:
                    result.fixed.append(order.id)
            elif order.status in (PAID, "refund_requested", "refunded") and status not in ("succeeded", None):
                result.mismatches.append(f"заказ №{order.id}: у нас оплачен, в ЮKassa «{status}»")
        for order in self.orders.paid_since(since):
            if order.payment_id and order.payment_id not in by_id and order.paid_at and order.paid_at >= since:
                result.missing_in_yookassa.append(order.id)
        return result

    def stock_alerts(self) -> list[str]:
        """Что флористу важно знать по складу: заканчивается и скоро завянет."""
        today = self.today
        totals: dict[str, int] = {}
        for item in self.stock.available(today):
            if item.category == "flower":
                totals[item.name] = totals.get(item.name, 0) + item.qty
        alerts = [f"Заканчивается: {name} — осталось {qty} шт."
                  for name, qty in sorted(totals.items()) if qty < self.settings.low_stock_threshold]
        alerts += [f"Скоро завянет: {i.label} — {i.qty} шт., осталось {i.days_left(today)} дн. "
                   f"(в букете дня со скидкой {self.settings.expiring_discount}%)" for i in self.expiring()]
        return alerts

    def bouquet_of_the_day(self, budget: int = 4000) -> Bouquet | None:
        """Предложение дня из срочных цветов — для рассылки/витрины."""
        result = self.compose(ComposeRequest(budget, n_options=3))
        day = [b for b in result.bouquets if b.title == "Букет дня" and b.savings > 0]
        return day[0] if day else None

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
