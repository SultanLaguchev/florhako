
import httpx
import pytest

from florhako.composer import ComposeRequest
from datetime import datetime, timedelta

from florhako.orders import AWAITING, CANCELED, PAID, REFUNDED, Delivery
from florhako.payments import PaymentError
from florhako.payments import YooKassaRefunds
from florhako.shop import OutOfStock, ShopError


async def _paid_order(shop, clock, chat_id=1):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[1]
    order, payment = await shop.place_order(chat_id, "Рифат", bouquet, Delivery("Казань, Баумана 1"))
    clock.now = 30
    return await shop.check_payment(order.id)


async def test_order_reserves_stock_and_payment_completes_it(shop, clock, notifier):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[1]
    before = {i.id: i.qty for i in shop.stock.all()}
    order, payment = await shop.place_order(7, "Рифат", bouquet, Delivery())
    assert order.status == AWAITING and order.payment_id == payment.id and order.total == bouquet.total
    assert order.stock_deducted and payment.amount == f"{bouquet.total}.00"
    reserved = {i.id: i.qty for i in shop.stock.all()}
    for line in bouquet.lines:  # цветы отложены сразу — второй раз их не продадут
        assert reserved[line.item_id] == before[line.item_id] - line.qty

    assert (await shop.check_payment(order.id)).status == AWAITING
    clock.now = 30
    assert (await shop.check_payment(order.id)).status == PAID
    await shop.check_payment(order.id)
    assert await shop.poll_pending() == 0
    assert {i.id: i.qty for i in shop.stock.all()} == reserved   # после оплаты ничего не меняется
    assert notifier.events == [("paid", order.id, "")]


async def test_background_poll_marks_paid(shop, clock, notifier):
    bouquet = shop.compose(ComposeRequest(3_000)).bouquets[0]
    await shop.place_order(1, "", bouquet, Delivery())
    clock.now = 30
    assert await shop.poll_pending() == 1
    assert notifier.events[0][0] == "paid"


async def test_sold_out_before_payment(shop):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[0]
    line = bouquet.lines[0]
    before = {i.id: i.qty for i in shop.stock.all()}
    shop.stock.deduct({line.item_id: before[line.item_id] - 1})
    with pytest.raises(OutOfStock) as e:
        await shop.place_order(1, "", bouquet, Delivery())
    assert e.value.labels == [line.label]
    assert shop.orders.recent() == []


async def test_canceled_payment_returns_flowers(shop, notifier):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[0]
    before = {i.id: i.qty for i in shop.stock.all()}
    order, payment = await shop.place_order(1, "", bouquet, Delivery())
    shop.gateway.cancel(payment.id)
    assert (await shop.check_payment(order.id)).status == CANCELED
    assert {i.id: i.qty for i in shop.stock.all()} == before
    assert notifier.events == [("canceled", order.id, "платёж отменён в ЮKassa")]
    assert shop.orders.release_reservation(order.id) is False  # второй раз не вернём


async def test_unpaid_orders_expire_and_release_stock(shop, clock, notifier):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[0]
    before = {i.id: i.qty for i in shop.stock.all()}
    order, _ = await shop.place_order(1, "", bouquet, Delivery())
    assert await shop.expire_unpaid() == []                      # ещё рано
    later = datetime.now() + timedelta(minutes=31)
    expired = await shop.expire_unpaid(now=later)
    assert [o.id for o in expired] == [order.id] and expired[0].status == CANCELED
    assert {i.id: i.qty for i in shop.stock.all()} == before
    assert notifier.events[-1][0] == "canceled" and "30 мин" in notifier.events[-1][2]


async def test_expire_checks_payment_one_last_time(shop, clock, notifier):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[0]
    order, _ = await shop.place_order(1, "", bouquet, Delivery())
    clock.now = 30  # оплатили в последний момент
    assert await shop.expire_unpaid(now=datetime.now() + timedelta(hours=1)) == []
    assert shop.orders.get(order.id).status == PAID


async def test_payment_creation_failure_releases_stock(shop, monkeypatch):
    before = {i.id: i.qty for i in shop.stock.all()}

    async def down(amount, description, cart=None):
        raise PaymentError("MCP ЮKassa недоступен")

    monkeypatch.setattr(shop.gateway, "create_payment", down)
    with pytest.raises(PaymentError):
        await shop.place_order(1, "", shop.compose(ComposeRequest(5_000)).bouquets[0], Delivery())
    assert {i.id: i.qty for i in shop.stock.all()} == before
    assert shop.orders.recent()[0].status == CANCELED


async def test_reconcile_finds_missed_payment(shop, clock, monkeypatch):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[0]
    order, payment = await shop.place_order(1, "", bouquet, Delivery())
    clock.now = 30  # оплачено, но фоновая проверка ещё не успела
    result = await shop.reconcile()
    assert result.fixed == [order.id] and result.clean and result.checked == 1


async def test_reconcile_reports_mismatch(shop, clock, monkeypatch):
    order = await _paid_order(shop, clock)

    async def payments(since, limit=50):
        return [{"id": order.payment_id, "status": "canceled"}, {"id": "foreign", "status": "succeeded"}]

    monkeypatch.setattr(shop.gateway, "list_payments", payments)
    result = await shop.reconcile()
    assert not result.clean and "у нас оплачен" in result.mismatches[0] and result.unknown_payments == 1


def test_stock_alerts_and_bouquet_of_the_day(shop):
    shop.stock.deduct({"peony": 35})
    alerts = shop.stock_alerts()
    assert "Заканчивается: Пион — осталось 5 шт." in alerts
    assert any(a.startswith("Скоро завянет: Роза розовая 50 см") for a in alerts)
    day = shop.bouquet_of_the_day()
    assert day is not None and day.savings > 0 and day.total <= 4000


async def test_refund_needs_florist_and_owner(shop, clock, notifier):
    order = await _paid_order(shop, clock, chat_id=5)
    with pytest.raises(ShopError, match="не из этого чата"):
        await shop.request_refund(6, order.id, "чужой")
    await shop.request_refund(5, order.id, "не привезли")
    assert notifier.events[-1] == ("refund_requested", order.id)
    outcome = await shop.resolve_refund(order.id, approve=True)
    assert outcome.order.status == REFUNDED and not outcome.automatic
    assert "личном кабинете" in outcome.note
    with pytest.raises(ShopError):
        await shop.resolve_refund(order.id, approve=True)


async def test_refund_rejected_returns_to_paid(shop, clock):
    order = await _paid_order(shop, clock)
    await shop.request_refund(1, order.id, "передумал")
    assert (await shop.resolve_refund(order.id, approve=False)).order.status == PAID


async def test_refund_via_rest_api(shop, clock):
    calls = []
    shop.refunds = YooKassaRefunds("s", "k", transport=httpx.MockTransport(
        lambda r: calls.append(r.headers["Idempotence-Key"]) or httpx.Response(200, json={"id": "rf"})))
    order = await _paid_order(shop, clock)
    await shop.request_refund(1, order.id, "брак")
    outcome = await shop.resolve_refund(order.id, approve=True)
    assert outcome.automatic and calls == [f"florhako-refund-{order.id}"]
    assert "MCP get_refund): succeeded" in outcome.note


async def test_florist_tools(shop, clock):
    assert any(i.id == "rose_pink_50" for i in shop.expiring())
    item = shop.restock("peony", 10, price=950)
    assert item.price == 950
    with pytest.raises(ShopError):
        shop.restock("cactus", 1)
    order = await _paid_order(shop, clock)
    report = shop.sales_report(days=1)
    assert report.orders == 1 and report.revenue == order.total
    assert len(await shop.yookassa_payments()) == 1


def test_cart_matches_bouquet_total(shop):
    from florhako.shop import cart_of
    for b in shop.compose(ComposeRequest(12_000)).bouquets:
        assert sum(c.price * c.quantity for c in cart_of(b)) == b.total
