"""Уведомления: флористу — заказы и возвраты, клиенту — чек и решение по возврату."""

from __future__ import annotations

import logging
from typing import Any

from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from florhako.orders import Order
from florhako.telegram.texts import order_card, receipt

log = logging.getLogger(__name__)


def refund_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Вернуть деньги", callback_data=f"refund:yes:{order_id}"),
        InlineKeyboardButton(text="❌ Отказать", callback_data=f"refund:no:{order_id}"),
    ]])


class TelegramNotifier:
    def __init__(self, bot: Any, florist_chat_id: int | None):
        self.bot = bot
        self.florist_chat_id = florist_chat_id

    async def _send(self, chat_id: int | None, text: str, **kw) -> None:
        if chat_id is None:
            return
        try:
            await self.bot.send_message(chat_id, text, **kw)
        except Exception as e:  # уведомление не должно ронять оплату
            log.warning("Не удалось отправить сообщение в %s: %s", chat_id, e)

    async def order_paid(self, order: Order, warning: str = "") -> None:
        await self._send(order.chat_id, receipt(order))
        text = "💐 Новый оплаченный заказ!\n\n" + order_card(order)
        if warning:
            text += f"\n\n⚠️ {warning}"
        await self._send(self.florist_chat_id, text)

    async def order_canceled(self, order: Order, reason: str) -> None:
        await self._send(order.chat_id,
                         f"Заказ №{order.id} отменён: {reason}. Цветы вернулись на витрину — если букет "
                         "ещё нужен, напишите, соберу заново и пришлю новую ссылку на оплату.")
        await self._send(self.florist_chat_id, f"🚫 Заказ №{order.id} отменён ({reason}), цветы вернулись на склад.")

    async def florist_alert(self, text: str) -> None:
        await self._send(self.florist_chat_id, text)

    async def florist_photo(self, image: bytes, caption: str) -> None:
        if self.florist_chat_id is None:
            return
        try:
            await self.bot.send_photo(self.florist_chat_id, BufferedInputFile(image, "bouquet.jpg"),
                                      caption=caption[:1024])
        except Exception as e:  # фото не ушло — отправим хотя бы текст
            log.warning("Не удалось отправить фото флористу: %s", e)
            await self._send(self.florist_chat_id, caption)

    async def refund_requested(self, order: Order) -> None:
        await self._send(self.florist_chat_id,
                         f"↩️ Запрос на возврат\nПричина: {order.refund_reason}\n\n{order_card(order)}",
                         reply_markup=refund_keyboard(order.id))

    async def refund_resolved(self, order: Order, approved: bool, note: str = "") -> None:
        if approved:
            text = f"Возврат по заказу №{order.id} одобрен. Деньги вернутся на карту в течение нескольких дней."
        else:
            text = f"По заказу №{order.id} флорист не одобрил возврат. Напишите, пожалуйста, что случилось — разберёмся."
        await self._send(order.chat_id, text)
