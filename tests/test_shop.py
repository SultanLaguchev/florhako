
import httpx
import pytest

from florhako.composer import ComposeRequest
from florhako.orders import AWAITING, PAID, REFUNDED, Delivery
from florhako.payments import YooKassaRefunds
from florhako.shop import ShopError


async def _paid_order(shop, clock, chat_id=1):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[1]
    order, payment = await shop.place_order(chat_id, "Рифат", bouquet, Delivery("Казань, Баумана 1"))
    clock.now = 30
    return await shop.check_payment(order.id)


async def test_order_payment_deducts_stock_once(shop, clock, notifier):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[1]
    before = {i.id: i.qty for i in shop.stock.all()}
    order, payment = await shop.place_order(7, "Рифат", bouquet, Delivery())
    assert order.status == AWAITING and order.payment_id == payment.id and order.total == bouquet.total
    assert payment.amount == f"{bouquet.total}.00"

    assert (await shop.check_payment(order.id)).status == AWAITING  # ещё не оплачен
    clock.now = 30
    assert (await shop.check_payment(order.id)).status == PAID
    await shop.check_payment(order.id)                              # повтор ничего не меняет
    assert await shop.poll_pending() == 0

    after = {i.id: i.qty for i in shop.stock.all()}
    for line in bouquet.lines:
        assert after[line.item_id] == before[line.item_id] - line.qty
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
    shop.stock.deduct({line.item_id: shop.stock.get(line.item_id).qty})
    with pytest.raises(ShopError, match="раскупили"):
        await shop.place_order(1, "", bouquet, Delivery())


async def test_sold_out_during_payment_warns_florist(shop, clock, notifier):
    bouquet = shop.compose(ComposeRequest(5_000)).bouquets[0]
    order, _ = await shop.place_order(1, "", bouquet, Delivery())
    line = bouquet.lines[0]
    shop.stock.deduct({line.item_id: shop.stock.get(line.item_id).qty - 1})
    clock.now = 30
    await shop.check_payment(order.id)
    assert "Не хватает" in notifier.events[0][2]
    assert shop.stock.get(line.item_id).qty == 0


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
