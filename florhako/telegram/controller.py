"""Логика бота без привязки к aiogram-роутеру: кто пишет, что ответить, что отправить."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any

from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from florhako.agent import CUSTOMER, FLORIST, PaymentOut, PhotoOut, SessionStore, ToolContext
from florhako.agent.tools import STATUS_RU, money
from florhako.factory import App
from florhako.payments import PaymentError
from florhako.shop import ShopError
from florhako.stock import validate_csv
from florhako.telegram import texts

log = logging.getLogger(__name__)

TG_LIMIT = 4000
MAX_STOCK_FILE = 1_000_000
MAX_MESSAGE = 2000  # длинные простыни обрезаем: дешевле и безопаснее для промпта
SORRY = "Извините, у меня временные неполадки. Попробуйте, пожалуйста, ещё раз через минуту 🙏"


def payment_keyboard(item: PaymentOut) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💳 Оплатить {money(item.total)}", url=item.url)],
        [InlineKeyboardButton(text="✅ Я оплатил — проверить", callback_data=f"check:{item.order_id}")],
    ])


def split(text: str, limit: int = TG_LIMIT) -> list[str]:
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > 0 else limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + [text] if text else parts


class BotController:
    def __init__(self, app: App, florist_chat_id: int | None, sessions: SessionStore | None = None):
        self.app = app
        self.shop = app.shop
        self.florist_chat_id = florist_chat_id
        self.sessions = sessions or SessionStore()
        self._locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    # ---------- роли ----------
    def is_florist_chat(self, chat_id: int) -> bool:
        return self.florist_chat_id is not None and chat_id == self.florist_chat_id

    def role(self, chat_id: int) -> str:
        default = FLORIST if self.is_florist_chat(chat_id) else CUSTOMER
        return self.sessions.role(chat_id, default)

    def switch_role(self, chat_id: int, role: str) -> str:
        if not self.is_florist_chat(chat_id):
            return "Эта команда только для флориста."
        self.sessions.set_role(chat_id, role)
        self.sessions.get(chat_id, role).reset()
        if role == CUSTOMER:
            return "Теперь я говорю с вами как с клиентом. Напишите, какой нужен букет. /as_florist — вернуться."
        return "Снова режим флориста. " + texts.FLORIST_HELP.format(shop=self.app.settings.shop_name)

    # ---------- команды ----------
    def start_text(self, chat_id: int) -> str:
        shop = self.app.settings.shop_name
        if self.role(chat_id) == FLORIST:
            return texts.FLORIST_HELP.format(shop=shop)
        return texts.WELCOME.format(shop=shop)

    def reset(self, chat_id: int) -> str:
        self.sessions.get(chat_id, self.role(chat_id)).reset()
        return "Начнём сначала. Для кого собираем букет?"

    def florist_command(self, chat_id: int, command: str, arg: str = "") -> str:
        if not self.is_florist_chat(chat_id):
            return "Эта команда только для флориста."
        s = self.app.settings
        if command == "stock":
            return texts.stock_list(self.shop.stock_items(), self.shop.today, s.expiring_days)
        if command == "expiring":
            return texts.expiring_list(self.shop.expiring(), self.shop.today, s.expiring_discount)
        if command == "report":
            days = int(arg) if arg.strip().isdigit() and int(arg) > 0 else 7
            return texts.sales_report(self.shop.sales_report(days), days)
        if command == "orders":
            return texts.orders_list(self.shop.orders.recent(15))
        if command == "mcp_log":
            journal = getattr(self.shop.gateway, "journal", None)
            if journal is None:
                return "Журнал ведётся только при PAYMENTS_BACKEND=mcp."
            return texts.mcp_log(journal.recent(15), journal.stats())
        return "Не знаю такой команды."

    async def reconcile(self, chat_id: int) -> str:
        if not self.is_florist_chat(chat_id):
            return "Эта команда только для флориста."
        try:
            return texts.reconciliation(await self.shop.reconcile(days=1))
        except PaymentError as e:
            return f"ЮKassa не ответила: {e}"

    def replace_stock(self, chat_id: int, data: bytes) -> str:
        """Флорист прислал CSV склада: проверяем и заменяем (старый файл — в резервную копию)."""
        if not self.is_florist_chat(chat_id):
            return "Загружать склад может только флорист."
        if len(data) > MAX_STOCK_FILE:
            return "Файл слишком большой."
        path = self.app.settings.stock_file
        tmp = path.with_suffix(".upload.csv")
        tmp.write_bytes(data)
        items, issues = validate_csv(tmp, self.shop.today)
        fatal = [i for i in issues if i.fatal]
        if fatal or not items:
            tmp.unlink(missing_ok=True)
            return "Склад не заменён, исправьте файл:\n" + "\n".join(
                f"• {'строка ' + str(i.row) if i.row else 'файл'}: {i.message}" for i in (fatal or issues)[:15])
        if path.exists():
            path.replace(path.with_suffix(".backup.csv"))
        tmp.replace(path)
        warnings = [f"• {i.message}" for i in issues if not i.fatal][:10]
        fresh = sum(1 for i in items if i.is_available(self.shop.today))
        text = f"✅ Склад обновлён: {len(items)} позиций, в наличии {fresh}. Старый файл сохранён как резервная копия."
        return text + ("\nЗамечания:\n" + "\n".join(warnings) if warnings else "")

    def customer_orders(self, chat_id: int) -> str:
        orders = self.shop.customer_orders(chat_id)
        return texts.orders_list(orders) if orders else "У вас пока нет заказов. Подберём букет?"

    # ---------- сообщения ----------
    async def handle_text(self, bot: Any, chat_id: int, name: str, text: str) -> None:
        text = text.strip()[:MAX_MESSAGE]
        if not text:
            return
        async with self._locks[chat_id]:  # сообщения одного чата — строго по очереди
            session = self.sessions.get(chat_id, self.role(chat_id))
            session.customer_name = session.customer_name or name
            ctx = ToolContext(session)
            try:
                reply = await self.app.agent.handle(ctx, text)
            except Exception:
                log.exception("Агент не ответил в чате %s", chat_id)
                await self.send_outbox(bot, chat_id, ctx.outbox)
                await bot.send_message(chat_id, SORRY)
                return
            await self.send_outbox(bot, chat_id, [x for x in reply.outbox if isinstance(x, PhotoOut)])
            for part in split(reply.text):
                await bot.send_message(chat_id, part)
            await self.send_outbox(bot, chat_id, [x for x in reply.outbox if isinstance(x, PaymentOut)])

    async def send_outbox(self, bot: Any, chat_id: int, items: list) -> None:
        for item in items:
            if isinstance(item, PhotoOut):
                await bot.send_photo(chat_id, BufferedInputFile(item.image, "bouquet.jpg"),
                                     caption=item.caption[:1024])
            elif isinstance(item, PaymentOut):
                await bot.send_message(
                    chat_id, f"Заказ №{item.order_id} на {money(item.total)}. Оплата через ЮKassa — "
                             "банковской картой или СБП. После оплаты я пришлю чек сюда.",
                    reply_markup=payment_keyboard(item))

    # ---------- кнопки ----------
    async def check_payment(self, chat_id: int, order_id: int) -> str:
        order = self.shop.orders.get(order_id)
        if order is None or order.chat_id != chat_id:
            return "Заказ не найден"
        try:
            order = await self.shop.check_payment(order_id)
        except PaymentError as e:
            log.warning("Проверка оплаты №%s: %s", order_id, e)
            return "ЮKassa сейчас не отвечает, попробуйте через минуту"
        if order.status == "awaiting_payment":
            return "Оплата пока не поступила. Если вы уже оплатили — подождите минуту, я проверю сам."
        return f"Заказ №{order.id}: {STATUS_RU.get(order.status, order.status)}"

    async def resolve_refund(self, chat_id: int, decision: str, order_id: int) -> str:
        if not self.is_florist_chat(chat_id):
            return "Возвраты подтверждает только флорист"
        try:
            outcome = await self.shop.resolve_refund(order_id, approve=decision == "yes")
        except (ShopError, PaymentError) as e:
            return str(e)
        if outcome.approved:
            return "Возврат одобрен. " + outcome.note
        return "Возврат отклонён, клиент получил сообщение."
