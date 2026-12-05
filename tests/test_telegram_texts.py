from datetime import date, datetime

from florhako.composer import ComposeRequest
from florhako.orders import Delivery, SalesReport
from florhako.telegram import texts
from florhako.telegram.notifier import TelegramNotifier

TODAY = date(2026, 12, 5)


class FakeBot:
    def __init__(self, fail_for=None):
        self.sent = []
        self.fail_for = fail_for

    async def send_message(self, chat_id, text, **kw):
        if chat_id == self.fail_for:
            raise RuntimeError("blocked by user")
        self.sent.append((chat_id, text, kw))

    async def send_photo(self, chat_id, photo, caption=None, **kw):
        if chat_id == self.fail_for:
            raise RuntimeError("blocked by user")
        self.sent.append((chat_id, caption, {"photo": photo, **kw}))


async def _order(shop):
    b = shop.compose(ComposeRequest(5000)).bouquets[0]
    order, _ = await shop.place_order(5, "Анна", b, Delivery("Казань, Баумана 1", "завтра к 12", "Мама",
                                                            "+7 900", "С юбилеем!"))
    return order


async def test_order_card_and_receipt(shop):
    order = await _order(shop)
    card = texts.order_card(order)
    assert f"Заказ №{order.id}" in card and "Баумана" in card and "С юбилеем!" in card
    rec = texts.receipt(order)
    assert "Итого:" in rec and "Упаковка — 500 ₽" in rec


def test_stock_and_expiring(shop):
    s = texts.stock_list(shop.stock_items(), TODAY, 2)
    assert "Роза красная 70 см" in s and "⚠️" in s
    e = texts.expiring_list(shop.expiring(), TODAY, 20)
    assert "скидкой 20%" in e and "Роза розовая 50 см" in e
    assert texts.expiring_list([], TODAY, 20).startswith("Срочных")
    assert texts.stock_list([], TODAY, 2) == "Склад пуст."


def test_sales_report_text():
    r = SalesReport(since=datetime(2026, 11, 29), orders=3, revenue=15000, refunds=1, refunded_amount=4000,
                    savings_given=900, top_flowers=[("Пион", 12), ("Роза белая", 9)])
    t = texts.sales_report(r, 7)
    assert "Заказов: 3" in t and "Выручка: 15 000 ₽" in t and "Средний чек: 5 000 ₽" in t
    assert "Возвраты: 1 на 4 000 ₽" in t and "Пион — 12" in t and "900 ₽" in t
    empty = texts.sales_report(SalesReport(since=datetime(2026, 12, 5)), 1)
    assert "Заказов: 0" in empty and "Топ" not in empty


async def test_notifier(shop):
    order = await _order(shop)
    bot = FakeBot()
    n = TelegramNotifier(bot, florist_chat_id=100)
    await n.order_paid(order, warning="Не хватает на складе: Пион")
    assert [c for c, *_ in bot.sent] == [5, 100] and "Оплата получена" in bot.sent[0][1]
    assert "⚠️ Не хватает" in bot.sent[1][1]
    await n.refund_requested(order)
    markup = bot.sent[-1][2]["reply_markup"]
    assert [b.callback_data for b in markup.inline_keyboard[0]] == [f"refund:yes:{order.id}", f"refund:no:{order.id}"]
    await n.refund_resolved(order, approved=True)
    assert bot.sent[-1][0] == 5 and "одобрен" in bot.sent[-1][1]


async def test_notifier_survives_blocked_customer(shop):
    order = await _order(shop)
    bot = FakeBot(fail_for=5)
    await TelegramNotifier(bot, 100).order_paid(order)
    assert [c for c, *_ in bot.sent] == [100]


async def test_cancel_and_alert_messages(shop):
    order = await _order(shop)
    bot = FakeBot()
    n = TelegramNotifier(bot, 100)
    await n.order_canceled(order, "не оплачен за 30 мин")
    await n.florist_alert("Заканчивается: Пион")
    assert [c for c, *_ in bot.sent] == [5, 100, 100]
    assert "соберу заново" in bot.sent[0][1] and bot.sent[2][1] == "Заканчивается: Пион"


async def test_florist_photo_with_caption():
    bot = FakeBot()
    await TelegramNotifier(bot, 100).florist_photo(b"img", "Букет дня")
    assert bot.sent[0][0] == 100 and bot.sent[0][1] == "Букет дня" and "photo" in bot.sent[0][2]
