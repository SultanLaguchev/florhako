import json
from types import SimpleNamespace


from florhako.agent import FlowerAgent, Toolbox
from florhako.factory import App
from florhako.images import ImageGenerator
from florhako.orders import Delivery
from florhako.composer import ComposeRequest
from florhako.telegram.controller import BotController, split

FLORIST = 100
CLIENT = 5


class Bot:
    def __init__(self):
        self.messages, self.photos = [], []

    async def send_message(self, chat_id, text, **kw):
        self.messages.append((chat_id, text, kw))

    async def send_photo(self, chat_id, photo, caption=""):
        self.photos.append((chat_id, caption))


def llm_reply(content="", calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=calls))])


def tool_call(id, name, args):
    return SimpleNamespace(id=id, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


class LLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        if not self.replies:
            raise RuntimeError("down")
        return self.replies.pop(0)


def controller(shop, *replies) -> BotController:
    images = ImageGenerator("placeholder")
    agent = FlowerAgent(LLM(*replies), "m", Toolbox(shop, images), "FlorHako")
    return BotController(App(shop.settings, shop, images, agent), FLORIST)


def test_roles_and_commands(shop):
    ctl = controller(shop)
    assert "флорист-консультант" in ctl.start_text(CLIENT)
    assert "/report" in ctl.start_text(FLORIST)
    assert ctl.florist_command(CLIENT, "stock") == "Эта команда только для флориста."
    assert "Остатки" in ctl.florist_command(FLORIST, "stock")
    assert "Продажи за 30 дн." in ctl.florist_command(FLORIST, "report", "30")
    assert "Продажи за 7 дн." in ctl.florist_command(FLORIST, "report", "abc")
    assert ctl.switch_role(CLIENT, "customer").startswith("Эта команда")
    ctl.switch_role(FLORIST, "customer")
    assert ctl.role(FLORIST) == "customer" and "флорист-консультант" in ctl.start_text(FLORIST)
    ctl.switch_role(FLORIST, "florist")
    assert ctl.role(FLORIST) == "florist"


async def test_text_sends_photos_then_text_then_payment(shop):
    ctl = controller(shop,
                     llm_reply(calls=[tool_call("1", "compose_bouquet", {"budget": 5000})]),
                     llm_reply("Какой нравится?"),
                     llm_reply(calls=[tool_call("2", "create_payment", {"option": 1, "address": "самовывоз"})]),
                     llm_reply("Вот кнопка оплаты."))
    bot = Bot()
    await ctl.handle_text(bot, CLIENT, "Анна", "букет на 5000")
    assert len(bot.photos) == 3 and bot.messages[-1][1] == "Какой нравится?"
    await ctl.handle_text(bot, CLIENT, "Анна", "беру первый, самовывоз")
    pay = bot.messages[-1]
    buttons = pay[2]["reply_markup"].inline_keyboard
    assert buttons[0][0].url.startswith("https://") and buttons[1][0].callback_data.startswith("check:")
    assert bot.messages[-2][1] == "Вот кнопка оплаты."
    order = shop.customer_orders(CLIENT)[0]
    assert order.customer == "Анна"
    assert "пока не поступила" in await ctl.check_payment(CLIENT, order.id)
    assert await ctl.check_payment(999, order.id) == "Заказ не найден"


async def test_llm_down_gives_polite_message(shop):
    bot = Bot()
    await controller(shop).handle_text(bot, CLIENT, "", "привет")
    assert "неполадки" in bot.messages[-1][1]


async def test_refund_buttons_only_for_florist(shop, clock):
    ctl = controller(shop)
    b = shop.compose(ComposeRequest(5000)).bouquets[0]
    order, _ = await shop.place_order(CLIENT, "", b, Delivery())
    clock.now = 30
    await shop.check_payment(order.id)
    await shop.request_refund(CLIENT, order.id, "не привезли")
    assert "только флорист" in await ctl.resolve_refund(CLIENT, "yes", order.id)
    assert (await ctl.resolve_refund(FLORIST, "no", order.id)).startswith("Возврат отклонён")
    assert "нет активного запроса" in await ctl.resolve_refund(FLORIST, "yes", order.id)


def test_split_long_text():
    parts = split("строка\n" * 1500, limit=4000)
    assert len(parts) == 3 and all(len(p) <= 4000 for p in parts)
    assert split("") == []


async def test_reconcile_command(shop):
    ctl = controller(shop)
    assert (await ctl.reconcile(CLIENT)).startswith("Эта команда")
    assert "Всё сходится" in await ctl.reconcile(FLORIST)


def test_florist_uploads_stock_csv(shop):
    ctl = controller(shop)
    header = "id,name,name_en,category,color,qty,price,stem_cm,received,shelf_life_days\n"
    good = header + "rose,Роза белая,white rose,flower,белый,40,260,60,2026-12-05,7\n" \
                    "euc,Эвкалипт,eucalyptus,green,зелёный,20,180,60,2026-12-05,14\n"
    assert ctl.replace_stock(CLIENT, good.encode()).startswith("Загружать")
    bad = header + "rose,Роза,rose,cactus,белый,1,100,60,2026-12-05,7\n"
    reply = ctl.replace_stock(FLORIST, bad.encode())
    assert reply.startswith("Склад не заменён") and "строка 2" in reply
    assert len(shop.stock.all()) == 26  # старый склад на месте
    reply = ctl.replace_stock(FLORIST, good.encode())
    assert reply.startswith("✅ Склад обновлён: 2 позиций")
    assert [i.id for i in shop.stock.all()] == ["rose", "euc"]
    assert shop.settings.stock_file.with_suffix(".backup.csv").exists()


async def test_florist_reconcile_tool(toolbox):
    from florhako.agent import Session, ToolContext
    r = await toolbox.execute("reconcile_payments", {"days": 1}, ToolContext(Session(1, "florist")))
    assert r["clean"] is True
    ctx = ToolContext(Session(1, "florist"))
    alerts = await toolbox.execute("stock_alerts", {}, ctx)
    assert alerts["alerts"] and "Букет дня" in alerts["bouquet_of_the_day"]
    assert len(ctx.outbox) == 1 and "Букет дня" in ctx.outbox[0].caption  # с фото


async def test_long_message_is_trimmed(shop):
    ctl = controller(shop, llm_reply("ок"))
    await ctl.handle_text(Bot(), CLIENT, "", "а" * 10_000)
    assert len(ctl.sessions.get(CLIENT, "customer").history[0]["content"]) == 2000
