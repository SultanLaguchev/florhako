"""aiogram-роутер: тонкая обёртка над BotController."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message
from aiogram.utils.chat_action import ChatActionSender

from florhako.agent import CUSTOMER, FLORIST
from florhako.telegram.controller import BotController


def build_router(ctl: BotController) -> Router:
    router = Router()

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        await message.answer(ctl.start_text(message.chat.id))

    @router.message(Command("reset"))
    async def reset(message: Message) -> None:
        await message.answer(ctl.reset(message.chat.id))

    @router.message(Command("as_customer"))
    async def as_customer(message: Message) -> None:
        await message.answer(ctl.switch_role(message.chat.id, CUSTOMER))

    @router.message(Command("as_florist"))
    async def as_florist(message: Message) -> None:
        await message.answer(ctl.switch_role(message.chat.id, FLORIST))

    @router.message(Command("stock", "expiring", "report", "mcp_log"))
    async def florist_command(message: Message, command: CommandObject) -> None:
        await message.answer(ctl.florist_command(message.chat.id, command.command, command.args or ""))

    @router.message(Command("orders"))
    async def orders(message: Message) -> None:
        if ctl.role(message.chat.id) == FLORIST:
            await message.answer(ctl.florist_command(message.chat.id, "orders"))
        else:
            await message.answer(ctl.customer_orders(message.chat.id))

    @router.message(Command("reconcile"))
    async def reconcile(message: Message) -> None:
        await message.answer(await ctl.reconcile(message.chat.id))

    @router.message(F.document)
    async def document(message: Message, bot: Bot) -> None:
        doc = message.document
        if not ctl.is_florist_chat(message.chat.id) or not (doc.file_name or "").lower().endswith(".csv"):
            await message.answer("Файлы принимаю только от флориста: CSV склада.")
            return
        if (doc.file_size or 0) > 1_000_000:
            await message.answer("Файл слишком большой.")
            return
        buffer = await bot.download(doc)
        await message.answer(ctl.replace_stock(message.chat.id, buffer.read()))

    @router.callback_query(F.data.startswith("check:"))
    async def check(callback: CallbackQuery) -> None:
        order_id = int(callback.data.split(":")[1])
        await callback.answer(await ctl.check_payment(callback.message.chat.id, order_id), show_alert=True)

    @router.callback_query(F.data.startswith("refund:"))
    async def refund(callback: CallbackQuery) -> None:
        _, decision, order_id = callback.data.split(":")
        result = await ctl.resolve_refund(callback.message.chat.id, decision, int(order_id))
        await callback.answer(result[:190], show_alert=True)
        if ctl.is_florist_chat(callback.message.chat.id):
            await callback.message.edit_text(f"{callback.message.text}\n\nРешение: {result}")

    @router.message(F.text)
    async def text(message: Message, bot: Bot) -> None:
        name = message.from_user.full_name if message.from_user else ""
        async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
            await ctl.handle_text(bot, message.chat.id, name, message.text)

    @router.message()
    async def other(message: Message) -> None:
        await message.answer("Я понимаю только текст. Напишите, какой букет нужен 🌷")

    return router
