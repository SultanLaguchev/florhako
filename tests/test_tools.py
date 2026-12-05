from florhako.agent import CUSTOMER, FLORIST, PaymentOut, PhotoOut, Session, ToolContext


def ctx(role=CUSTOMER, chat_id=10) -> ToolContext:
    return ToolContext(Session(chat_id, role))


async def test_roles_see_their_tools(toolbox):
    customer, florist = toolbox.names(CUSTOMER), toolbox.names(FLORIST)
    assert "compose_bouquet" in customer and "restock" not in customer
    assert "restock" in florist and "create_payment" not in florist
    assert (await toolbox.execute("restock", {"item_id": "peony", "qty": 5}, ctx()))["error"]
    assert all(s["function"]["parameters"]["type"] == "object" for s in toolbox.specs(FLORIST))


async def test_compose_sends_photos_and_remembers_options(toolbox):
    c = ctx()
    result = await toolbox.execute("compose_bouquet", {"budget": 5000, "colors": ["нежные"], "occasion": None}, c)
    assert result["images_sent"] and [o["option"] for o in result["options"]] == [1, 2, 3]
    assert all(o["total"] <= 5000 for o in result["options"])
    photos = [x for x in c.outbox if isinstance(x, PhotoOut)]
    assert len(photos) == 3 and photos[0].caption.startswith("1. Букет дня")
    assert "см ×" in photos[1].caption and set(c.session.options) == {1, 2, 3}


async def test_small_budget_message(toolbox):
    result = await toolbox.execute("compose_bouquet", {"budget": 300}, ctx())
    assert result["options"] == [] and "от 920 ₽" in result["message"]


async def test_payment_flow_through_tools(toolbox, clock):
    c = ctx(chat_id=77)
    await toolbox.execute("compose_bouquet", {"budget": 7000}, c)
    assert "error" in await toolbox.execute("create_payment", {"option": 9}, c)
    res = await toolbox.execute("create_payment", {"option": 2, "address": "Казань, Кремлёвская 18",
                                                   "when": "завтра к 12", "recipient": "Анна",
                                                   "phone": "+7 900 000-00-00"}, c)
    button = [x for x in c.outbox if isinstance(x, PaymentOut)][0]
    assert button.order_id == res["order_id"] and button.total == c.session.options[2].total
    clock.now = 30
    status = await toolbox.execute("check_payment_status", {"order_id": res["order_id"]}, c)
    assert status["status"] == "оплачен"
    other = await toolbox.execute("check_payment_status", {"order_id": res["order_id"]}, ctx(chat_id=1))
    assert "error" in other
    refund = await toolbox.execute("request_refund", {"order_id": res["order_id"], "reason": "не привезли"}, c)
    assert refund["sent_to_florist"]
    assert (await toolbox.execute("my_orders", {}, c))["orders"][0]["status"] == "запрошен возврат"


async def test_florist_tools(toolbox):
    f = ctx(FLORIST)
    expiring = await toolbox.execute("expiring_stock", {}, f)
    assert expiring["discount_percent"] == 20 and expiring["items"]
    stock = await toolbox.execute("get_stock", {}, f)
    assert any(i["sale"] for i in stock["items"])
    added = await toolbox.execute("restock", {"item_id": "peony", "qty": "10"}, f)
    assert added["qty"] == 10 and added["id"].startswith("peony@")
    assert "error" in await toolbox.execute("restock", {"item_id": "cactus", "qty": 1}, f)
    report = await toolbox.execute("sales_report", {"days": 7}, f)
    assert report["orders"] == 0
    assert (await toolbox.execute("yookassa_payments", {}, f))["count"] == 0


async def test_bad_arguments_do_not_crash(toolbox):
    assert "error" in await toolbox.execute("compose_bouquet", {}, ctx())
    assert "error" in await toolbox.execute("nope", {}, ctx())


async def test_sold_out_between_offer_and_payment_reoffers(toolbox):
    c = ctx(chat_id=8)
    await toolbox.execute("compose_bouquet", {"budget": 5000}, c)
    first = c.session.options[1]
    line = first.lines[0]
    have = toolbox.shop.stock.get(line.item_id).qty
    toolbox.shop.stock.deduct({line.item_id: have - 1})  # кто-то купил почти всё
    c.outbox.clear()
    res = await toolbox.execute("create_payment", {"option": 1, "address": "самовывоз"}, c)
    assert res["sold_out"] == [line.label] and res["reoffered"] and res["new_options"]
    assert len([x for x in c.outbox if isinstance(x, PhotoOut)]) == len(res["new_options"])
    assert all(l.item_id != line.item_id or l.qty <= 1 for b in c.session.options.values() for l in b.lines)
    assert not [x for x in c.outbox if isinstance(x, PaymentOut)]


async def test_canceled_payment_status_message(toolbox):
    c = ctx(chat_id=9)
    await toolbox.execute("compose_bouquet", {"budget": 5000}, c)
    res = await toolbox.execute("create_payment", {"option": 1}, c)
    pay = [x for x in c.outbox if isinstance(x, PaymentOut)][0]
    toolbox.shop.gateway.cancel(toolbox.shop.orders.get(pay.order_id).payment_id)
    status = await toolbox.execute("check_payment_status", {"order_id": res["order_id"]}, c)
    assert status["status"] == "отменён" and "оформить заново" in status["message"]
    again = await toolbox.execute("create_payment", {"option": 1}, c)   # вариант ещё доступен
    assert again["order_id"] != res["order_id"]


async def test_budget_too_small_and_nothing_matches(toolbox):
    small = await toolbox.execute("compose_bouquet", {"budget": 500}, ctx())
    assert small["budget_too_small"] and small["min_price"] == 920
    none = await toolbox.execute("compose_bouquet", {"budget": 5000, "include": ["орхидеи"],
                                                     "colors": ["чёрный"]}, ctx())
    assert none.get("nothing_matches") or none["options"]


async def test_arguments_are_validated(toolbox):
    from florhako.agent.tools import coerce
    assert coerce({"type": "integer", "minimum": 1, "maximum": 10}, "7") == 7
    assert coerce({"type": "integer"}, "20 000") == 20000
    assert coerce({"type": "string", "maxLength": 5}, "  длинный текст ") == "длинн"
    c = ctx()
    assert "границ" in (await toolbox.execute("compose_bouquet", {"budget": -5}, c))["error"]
    assert "границ" in (await toolbox.execute("compose_bouquet", {"budget": 10**9}, c))["error"]
    assert "ожидалось" in (await toolbox.execute("compose_bouquet", {"budget": True}, c))["error"]
    assert "не хватает" in (await toolbox.execute("request_refund", {"order_id": 1}, c))["error"]
    ok = await toolbox.execute("compose_bouquet", {"budget": "5000", "colors": "белые", "extra": 1}, c)
    assert ok["options"]
    f = ctx(FLORIST)
    assert "error" in await toolbox.execute("restock", {"item_id": "peony", "qty": 999999}, f)
    assert "error" in await toolbox.execute("sales_report", {"days": 0}, f)
