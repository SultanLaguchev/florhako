"""Тексты сообщений бота (чистые функции — их легко тестировать)."""

from __future__ import annotations

from datetime import date

from florhako.agent.tools import STATUS_RU, money
from florhako.orders import Order, SalesReport
from florhako.payments.journal import MCPCall
from florhako.stock import StockItem

WELCOME = (
    "Здравствуйте! Я флорист-консультант {shop} 💐\n\n"
    "Расскажите, для кого букет, по какому поводу и на какую сумму, — соберу три варианта "
    "из свежих цветов, покажу фото и состав. Оплатить можно прямо здесь, через ЮKassa.\n\n"
    "Например: «Маме на юбилей, нежные тона, без лилий, до 7000»."
)

FLORIST_HELP = (
    "Это чат флориста {shop}. Сюда приходят оплаченные заказы и запросы на возврат.\n\n"
    "/stock — остатки\n/expiring — что скоро завянет\n/report — продажи за неделю (/report 30 — за месяц)\n"
    "/orders — последние заказы\n/reconcile — сверка с ЮKassa\n/mcp_log — журнал вызовов MCP ЮKassa\n/as_customer — поговорить с ботом как клиент\n/as_florist — вернуться\n\n"
    "Новый склад — пришлите CSV-файл (как data/stock.example.csv), я проверю и заменю остатки.\n"
    "Можно и текстом: «привезли 50 красных роз 60 см по 350», «покажи платежи в ЮKassa за 3 дня»."
)


def order_card(order: Order) -> str:
    lines = [f"🧾 Заказ №{order.id} — {money(order.total)} ({STATUS_RU.get(order.status, order.status)})",
             f"{order.bouquet.title}: {order.bouquet.composition()}"]
    if order.customer:
        lines.append(f"Клиент: {order.customer}")
    lines.append(order.delivery.describe())
    return "\n".join(lines)


def receipt(order: Order) -> str:
    rows = [f"✅ Оплата получена! Заказ №{order.id}", ""]
    for line in order.bouquet.lines:
        rows.append(f"{line.label} × {line.qty} — {money(line.total)}")
    rows.append(f"Упаковка — {money(order.bouquet.packaging_price)}")
    rows.append(f"Итого: {money(order.total)}")
    rows += ["", order.delivery.describe(), "", "Флорист уже собирает букет. Спасибо, что выбрали нас!"]
    return "\n".join(rows)


def stock_list(items: list[StockItem], today: date, expiring_days: int) -> str:
    if not items:
        return "Склад пуст."
    rows = ["📦 Остатки:"]
    for i in items:
        mark = " ⚠️" if i.is_expiring(today, expiring_days) else ""
        rows.append(f"{i.label} — {i.qty} шт. по {money(i.price)}, ещё {i.days_left(today)} дн.{mark}")
    return "\n".join(rows)


def expiring_list(items: list[StockItem], today: date, discount: int) -> str:
    if not items:
        return "Срочных цветов нет 👍"
    rows = [f"⏳ Скоро завянут (в букете дня со скидкой {discount}%):"]
    rows += [f"{i.label} — {i.qty} шт., осталось {i.days_left(today)} дн." for i in items]
    return "\n".join(rows)


def sales_report(r: SalesReport, days: int) -> str:
    rows = [f"📊 Продажи за {days} дн. (с {r.since:%d.%m})",
            f"Заказов: {r.orders}", f"Выручка: {money(r.revenue)}", f"Средний чек: {money(r.average)}"]
    if r.savings_given:
        rows.append(f"Скидки на срочные цветы: {money(r.savings_given)} — эти цветы не ушли в списание")
    if r.refunds:
        rows.append(f"Возвраты: {r.refunds} на {money(r.refunded_amount)}")
    if r.top_flowers:
        rows.append("Топ цветов: " + ", ".join(f"{name} — {qty}" for name, qty in r.top_flowers))
    return "\n".join(rows)


def orders_list(orders: list[Order]) -> str:
    if not orders:
        return "Заказов пока нет."
    return "\n".join(f"№{o.id} · {o.created_at:%d.%m %H:%M} · {money(o.total)} · "
                     f"{STATUS_RU.get(o.status, o.status)}" for o in orders)


def mcp_log(calls: list[MCPCall], stats: dict[str, int]) -> str:
    if not calls:
        return "Вызовов MCP ЮKassa пока не было."
    rows = ["🔌 Последние вызовы MCP ЮKassa:"]
    for c in calls:
        mark = "✅" if c.ok else "❌"
        rows.append(f"{mark} {c.at:%H:%M:%S} {c.tool} · {c.duration_ms} мс · {c.summary}")
    rows.append("")
    rows.append("Всего: " + ", ".join(f"{tool} — {n}" for tool, n in stats.items()))
    return "\n".join(rows)


def reconciliation(r) -> str:
    rows = [f"🔄 Сверка с ЮKassa (MCP get_payments): проверено платежей — {r.checked}"]
    if r.fixed:
        rows.append("Нашлись оплаты по заказам: " + ", ".join(f"№{n}" for n in r.fixed))
    rows += [f"⚠️ {m}" for m in r.mismatches]
    rows += [f"⚠️ заказ №{n}: оплачен у нас, нет в списке ЮKassa" for n in r.missing_in_yookassa]
    if r.unknown_payments:
        rows.append(f"Платежей без заказа в боте: {r.unknown_payments}")
    if r.clean and not r.fixed:
        rows.append("Всё сходится ✅")
    return "\n".join(rows)
