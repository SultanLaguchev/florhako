"""Инструменты агента (function calling).

Нейросеть выбирает инструмент и аргументы, а выполняет его обычный код магазина.
Ответ инструмента — короткий JSON для нейросети; картинки и кнопки оплаты кладутся
в outbox и уходят клиенту напрямую, минуя нейросеть.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from florhako.agent.session import CUSTOMER, FLORIST, PaymentOut, PhotoOut, Session
from florhako.composer import Bouquet, ComposeRequest
from florhako.images import ImageGenerator
from florhako.orders import Delivery, Order
from florhako.payments import PaymentError
from florhako.shop import OutOfStock, ShopError, ShopService

log = logging.getLogger(__name__)

STATUS_RU = {"awaiting_payment": "ждёт оплаты", "paid": "оплачен", "canceled": "отменён",
             "refund_requested": "запрошен возврат", "refunded": "возвращён"}


@dataclass
class ToolContext:
    session: Session
    outbox: list[PhotoOut | PaymentOut] = field(default_factory=list)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    roles: tuple[str, ...]
    func: Callable[..., Awaitable[dict[str, Any]]]

    def spec(self) -> dict[str, Any]:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


def _obj(required: tuple[str, ...] = (), **props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(required)}


def _int(lo: int, hi: int) -> dict:
    return {"type": "integer", "minimum": lo, "maximum": hi}


def _str(max_len: int = 200) -> dict:
    return {"type": "string", "maxLength": max_len}


_STRS = {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 10}
_BUDGET = _int(1, 1_000_000)
_DAYS = _int(1, 365)
_STEM = _int(20, 120)
_ORDER = _int(1, 10_000_000)


def coerce(schema: dict, value: Any) -> Any:
    """Проверить и привести аргумент от нейросети к схеме: числа в границах, строки не длиннее нормы."""
    kind = schema.get("type")
    if kind == "integer":
        if isinstance(value, bool):
            raise ValueError("ожидалось число")
        number = int(float(str(value).replace(" ", "").replace(",", ".")))
        lo, hi = schema.get("minimum"), schema.get("maximum")
        if (lo is not None and number < lo) or (hi is not None and number > hi):
            raise ValueError(f"число {number} вне допустимых границ {lo}–{hi}")
        return number
    if kind == "string":
        return str(value).strip()[: schema.get("maxLength", 200)]
    if kind == "array":
        items = value if isinstance(value, list) else [value]
        return [coerce(schema["items"], v) for v in items[: schema.get("maxItems", 10)] if str(v).strip()]
    return value


def money(n: int) -> str:
    return f"{n:,} ₽".replace(",", " ")


def caption(number: int, b: Bouquet) -> str:
    lines = [f"{number}. {b.title} — {money(b.total)}"]
    lines += [f"• {line.label} × {line.qty}" + (" (скидка)" if line.discounted else "") for line in b.lines]
    lines.append(f"• упаковка — {money(b.packaging_price)}")
    if b.savings:
        lines.append(f"Экономия {money(b.savings)}: цветы дня со скидкой")
    return "\n".join(lines)


def order_brief(o: Order) -> dict[str, Any]:
    return {"order_id": o.id, "status": STATUS_RU.get(o.status, o.status), "total": o.total,
            "bouquet": o.bouquet.composition(), "created": o.created_at.strftime("%d.%m %H:%M")}


class Toolbox:
    def __init__(self, shop: ShopService, images: ImageGenerator):
        self.shop = shop
        self.images = images
        self._tools: dict[str, Tool] = {}
        self._register()

    # ---------- реестр ----------
    def _add(self, name: str, description: str, parameters: dict, roles: tuple[str, ...], func) -> None:
        self._tools[name] = Tool(name, description, parameters, roles, func)

    def specs(self, role: str) -> list[dict[str, Any]]:
        return [t.spec() for t in self._tools.values() if role in t.roles]

    def names(self, role: str) -> list[str]:
        return [t.name for t in self._tools.values() if role in t.roles]

    async def execute(self, name: str, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None or ctx.session.role not in tool.roles:
            return {"error": f"инструмент {name} недоступен"}
        props = tool.parameters["properties"]
        try:
            clean = {k: coerce(props[k], v) for k, v in (args or {}).items()
                     if k in props and v not in (None, "", [])}
            missing = [k for k in tool.parameters["required"] if k not in clean]
            if missing:
                return {"error": "не хватает аргументов: " + ", ".join(missing)}
            return await tool.func(ctx, **clean)
        except (ShopError, PaymentError, ValueError) as e:
            return {"error": str(e)}
        except TypeError as e:
            return {"error": f"неверные аргументы: {e}"}

    def _register(self) -> None:
        both = (CUSTOMER, FLORIST)
        self._add("get_stock", "Остатки: цветы в наличии, цена за стебель, длина, сколько дней осталось.",
                  _obj(), both, self.get_stock)
        self._add("compose_bouquet",
                  "Собрать до 3 вариантов букета из наличия под бюджет клиента. Картинки, состав и цена "
                  "уходят клиенту сами. budget — ровно сумма клиента в рублях, вместе с упаковкой.",
                  _obj(("budget",), budget=_BUDGET, colors=_STRS, exclude=_STRS, include=_STRS,
                       occasion=_str(100), preferred_stem_cm=_STEM, min_stem_cm=_STEM, max_stem_cm=_STEM),
                  (CUSTOMER,), self.compose_bouquet)
        self._add("create_payment",
                  "Оформить заказ выбранного варианта и выдать кнопку оплаты ЮKassa. Вызывать, когда известны "
                  "вариант, адрес (или самовывоз), время, получатель и телефон.",
                  _obj(("option",), option=_int(1, 3), address=_str(300), when=_str(100), recipient=_str(100),
                       phone=_str(30), card_text=_str(500)),
                  (CUSTOMER,), self.create_payment)
        self._add("check_payment_status", "Проверить оплату заказа в ЮKassa.",
                  _obj(("order_id",), order_id=_ORDER), (CUSTOMER,), self.check_payment_status)
        self._add("my_orders", "Заказы клиента и их статусы.", _obj(), (CUSTOMER,), self.my_orders)
        self._add("request_refund", "Передать флористу запрос на возврат денег за оплаченный заказ.",
                  _obj(("order_id", "reason"), order_id=_ORDER, reason=_str(500)), (CUSTOMER,), self.request_refund)
        self._add("expiring_stock", "Цветы, которые скоро завянут — их нужно продать первыми.",
                  _obj(), (FLORIST,), self.expiring_stock)
        self._add("sales_report", "Отчёт о продажах за N дней: выручка, заказы, средний чек, возвраты, топ цветов.",
                  _obj(days=_DAYS), (FLORIST,), self.sales_report)
        self._add("recent_orders", "Последние заказы магазина.", _obj(limit=_int(1, 50)), (FLORIST,), self.recent_orders)
        self._add("restock", "Приход партии: item_id из get_stock, количество и (необязательно) новая цена за стебель.",
                  _obj(("item_id", "qty"), item_id=_str(60), qty=_int(1, 10_000), price=_int(1, 100_000)), (FLORIST,), self.restock)
        self._add("yookassa_payments", "Платежи магазина прямо из ЮKassa (MCP get_payments) за N дней.",
                  _obj(days=_DAYS), (FLORIST,), self.yookassa_payments)
        self._add("reconcile_payments",
                  "Сверить заказы с платежами ЮKassa (MCP get_payments) за N дней: найти пропущенные оплаты и расхождения.",
                  _obj(days=_DAYS), (FLORIST,), self.reconcile_payments)
        self._add("stock_alerts", "Что заканчивается и что скоро завянет, плюс предложение букета дня.",
                  _obj(), (FLORIST,), self.stock_alerts)
        self._add("yookassa_refunds", "Возвраты магазина из ЮKassa (MCP get_refunds) за N дней.",
                  _obj(days=_DAYS), (FLORIST,), self.yookassa_refunds)

    # ---------- инструменты клиента ----------
    async def get_stock(self, ctx: ToolContext) -> dict[str, Any]:
        today = self.shop.today
        return {"items": [
            {"id": i.id, "name": i.name, "color": i.color, "stem_cm": i.stem_cm, "price": i.price,
             "qty": i.qty, "days_left": i.days_left(today),
             "sale": i.is_expiring(today, self.shop.settings.expiring_days)}
            for i in self.shop.stock_items()]}

    async def compose_bouquet(self, ctx: ToolContext, budget: int, colors=(), exclude=(), include=(),
                              occasion: str = "", preferred_stem_cm: int | None = None,
                              min_stem_cm: int | None = None, max_stem_cm: int | None = None) -> dict[str, Any]:
        req = ComposeRequest(budget=int(budget), colors=tuple(colors), exclude=tuple(exclude),
                             include=tuple(include), occasion=occasion, preferred_stem_cm=preferred_stem_cm,
                             min_stem_cm=min_stem_cm, max_stem_cm=max_stem_cm)
        return await self._offer(ctx, req)

    async def _offer(self, ctx: ToolContext, req: ComposeRequest) -> dict[str, Any]:
        """Собрать варианты, отправить клиенту фото и вернуть нейросети короткую сводку."""
        result = self.shop.compose(req)
        if not result.bouquets:
            if result.min_price:
                return {"options": [], "budget_too_small": True, "min_price": result.min_price,
                        "message": f"Из наличия самый скромный букет стоит от {money(result.min_price)}. "
                                   "Предложи клиенту этот бюджет или подарок поменьше."}
            relaxed = bool(req.colors or req.include or req.min_stem_cm or req.max_stem_cm)
            return {"options": [], "nothing_matches": True,
                    "message": "Под эти пожелания в наличии ничего нет"
                               + (" — предложи убрать ограничения по цвету, длине или составу" if relaxed else "")}
        ctx.session.last_request = req
        ctx.session.options = {n: b for n, b in enumerate(result.bouquets, 1)}
        images = await self.images.generate_many(result.bouquets)
        for (n, b), img in zip(ctx.session.options.items(), images):
            ctx.outbox.append(PhotoOut(img.data, caption(n, b)))
        reply: dict[str, Any] = {
            "images_sent": True,
            "options": [{"option": n, "title": b.title, "total": b.total, "stems": b.stems,
                         "composition": b.composition(), "savings": b.savings}
                        for n, b in ctx.session.options.items()],
        }
        if result.stock_limited:
            reply["stock_limit"] = True
            reply["max_possible"] = result.max_possible
        return reply

    async def create_payment(self, ctx: ToolContext, option: int, address: str = "", when: str = "",
                             recipient: str = "", phone: str = "", card_text: str = "") -> dict[str, Any]:
        bouquet = ctx.session.options.get(int(option))
        if bouquet is None:
            return {"error": "такого варианта нет — сначала подбери букеты через compose_bouquet"}
        delivery = Delivery(address, when, recipient, phone, card_text)
        try:
            order, payment = await self.shop.place_order(ctx.session.chat_id, ctx.session.customer_name,
                                                         bouquet, delivery)
        except OutOfStock as e:
            # пока клиент выбирал, цветы купили — сразу пересобираем и показываем новые варианты
            reoffer = await self._offer(ctx, ctx.session.last_request or ComposeRequest(bouquet.total))
            return {"error": str(e), "sold_out": e.labels, "reoffered": bool(reoffer.get("options")),
                    "new_options": reoffer.get("options", []),
                    "message": "Извинись, скажи что именно раскупили, и предложи выбрать из новых вариантов. "
                               "Данные доставки уже известны — переспрашивать не нужно."}
        if payment.confirmation_url:
            ctx.outbox.append(PaymentOut(order.id, payment.confirmation_url, order.total))
        return {"order_id": order.id, "total": order.total, "payment_button_sent": True}

    async def check_payment_status(self, ctx: ToolContext, order_id: int) -> dict[str, Any]:
        order = self.shop.orders.get(int(order_id))
        if order is None or order.chat_id != ctx.session.chat_id:
            return {"error": f"заказа №{order_id} нет в этом чате"}
        brief = order_brief(await self.shop.check_payment(order.id))
        if brief["status"] == STATUS_RU["canceled"]:
            brief["message"] = ("Платёж отменён или истёк, цветы вернулись на витрину. Предложи оформить заново: "
                                "вызови create_payment с тем же вариантом, если он ещё в списке.")
        elif brief["status"] == STATUS_RU["awaiting_payment"]:
            brief["message"] = "Оплата ещё не поступила. Попроси подождать минуту: бот проверит сам и пришлёт чек."
        return brief

    async def my_orders(self, ctx: ToolContext) -> dict[str, Any]:
        return {"orders": [order_brief(o) for o in self.shop.customer_orders(ctx.session.chat_id)]}

    async def request_refund(self, ctx: ToolContext, order_id: int, reason: str) -> dict[str, Any]:
        order = await self.shop.request_refund(ctx.session.chat_id, int(order_id), reason)
        return {"order_id": order.id, "status": STATUS_RU[order.status], "sent_to_florist": True}

    # ---------- инструменты флориста ----------
    async def expiring_stock(self, ctx: ToolContext) -> dict[str, Any]:
        today = self.shop.today
        return {"discount_percent": self.shop.settings.expiring_discount, "items": [
            {"id": i.id, "name": i.label, "qty": i.qty, "days_left": i.days_left(today)}
            for i in self.shop.expiring()]}

    async def sales_report(self, ctx: ToolContext, days: int = 7) -> dict[str, Any]:
        r = self.shop.sales_report(int(days))
        return {"days": int(days), "orders": r.orders, "revenue": r.revenue, "average_check": r.average,
                "refunds": r.refunds, "refunded_amount": r.refunded_amount,
                "discounts_on_expiring": r.savings_given, "top_flowers": r.top_flowers}

    async def recent_orders(self, ctx: ToolContext, limit: int = 10) -> dict[str, Any]:
        return {"orders": [order_brief(o) for o in self.shop.orders.recent(int(limit))]}

    async def restock(self, ctx: ToolContext, item_id: str, qty: int, price: int | None = None) -> dict[str, Any]:
        item = self.shop.restock(item_id, int(qty), int(price) if price else None)
        return {"id": item.id, "name": item.label, "qty": item.qty, "price": item.price}

    async def yookassa_payments(self, ctx: ToolContext, days: int = 1) -> dict[str, Any]:
        items = await self.shop.yookassa_payments(int(days))
        return {"count": len(items), "payments": [
            {"id": p.get("id"), "status": p.get("status"), "amount": (p.get("amount") or {}).get("value"),
             "description": p.get("description"), "created_at": p.get("created_at")} for p in items[:20]]}

    async def reconcile_payments(self, ctx: ToolContext, days: int = 1) -> dict[str, Any]:
        r = await self.shop.reconcile(int(days))
        return {"checked_payments": r.checked, "fixed_orders": r.fixed, "mismatches": r.mismatches,
                "paid_but_missing_in_yookassa": r.missing_in_yookassa, "payments_without_order": r.unknown_payments,
                "clean": r.clean}

    async def stock_alerts(self, ctx: ToolContext) -> dict[str, Any]:
        day = self.shop.bouquet_of_the_day()
        if day:  # букет показываем фото, как клиенту
            image = await self.images.generate(day)
            ctx.outbox.append(PhotoOut(image.data, caption(1, day)))
        return {"alerts": self.shop.stock_alerts(),
                "bouquet_of_the_day": caption(1, day) if day else None,
                "images_sent": bool(day)}

    async def yookassa_refunds(self, ctx: ToolContext, days: int = 7) -> dict[str, Any]:
        items = await self.shop.yookassa_refunds(int(days))
        return {"count": len(items), "refunds": items[:20]}
