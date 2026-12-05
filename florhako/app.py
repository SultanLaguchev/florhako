"""Запуск Telegram-бота: python -m florhako

Что крутится одновременно:
- long polling aiogram (сообщения и кнопки);
- фоновая проверка неоплаченных заказов через MCP get_payment (клиенту не нужно жать «Я оплатил»);
- watchdog, который перезапускает зависший polling.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

from florhako.config import Settings, load_settings
from florhako.factory import build_app
from florhako.shop import ShopService
from florhako.telegram.controller import BotController
from florhako.telegram.handlers import build_router
from florhako.telegram.notifier import TelegramNotifier
from florhako.watchdog import PollingWatchdog

log = logging.getLogger("florhako")

CUSTOMER_COMMANDS = [BotCommand(command="start", description="Подобрать букет"),
                     BotCommand(command="orders", description="Мои заказы"),
                     BotCommand(command="reset", description="Начать заново")]
FLORIST_COMMANDS = [BotCommand(command="stock", description="Остатки"),
                    BotCommand(command="expiring", description="Что скоро завянет"),
                    BotCommand(command="report", description="Продажи за неделю"),
                    BotCommand(command="orders", description="Последние заказы"),
                    BotCommand(command="mcp_log", description="Журнал вызовов MCP ЮKassa"),
                    BotCommand(command="as_customer", description="Режим клиента"),
                    BotCommand(command="as_florist", description="Режим флориста")]


async def payment_watcher(shop: ShopService, interval: float) -> None:
    """Каждые interval секунд спрашиваем ЮKassa о неоплаченных заказах."""
    while True:
        await asyncio.sleep(interval)
        try:
            paid = await shop.poll_pending()
            if paid:
                log.info("Фоновая проверка: оплачено заказов — %s", paid)
        except Exception:
            log.exception("Фоновая проверка платежей упала, продолжаю")


async def run_supervised(dp: Dispatcher, bot: Bot, shop: ShopService, settings: Settings,
                         watchdog_interval: float = 30, restart_delay: float = 5) -> None:
    """Polling + фоновые задачи. Если что-то упало или зависло — пауза и перезапуск."""
    while True:
        polling = asyncio.create_task(
            dp.start_polling(bot, handle_signals=False, close_bot_session=False), name="polling")
        tasks = {
            polling,
            asyncio.create_task(payment_watcher(shop, settings.payment_poll_seconds), name="payments"),
            asyncio.create_task(PollingWatchdog(bot).guard(polling, watchdog_interval), name="watchdog"),
        }
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            for t in tasks:
                t.cancel()
            raise
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for t in done:
            if t.cancelled():
                log.warning("Задача %s остановлена (watchdog)", t.get_name())
            elif t.exception():
                log.error("Задача %s упала: %r", t.get_name(), t.exception())
        log.warning("Перезапуск polling через %s с", restart_delay)
        await asyncio.sleep(restart_delay)


async def setup_commands(bot: Bot, florist_chat_id: int | None) -> None:
    try:
        await bot.set_my_commands(CUSTOMER_COMMANDS, scope=BotCommandScopeDefault())
        if florist_chat_id is not None:
            await bot.set_my_commands(FLORIST_COMMANDS, scope=BotCommandScopeChat(chat_id=florist_chat_id))
    except Exception as e:
        log.warning("Не удалось обновить меню команд: %s", e)


async def run(env_file: Path | None = None) -> None:
    settings = load_settings(env_file)
    problems = settings.problems()
    if problems:
        print("Не хватает настроек:\n  - " + "\n  - ".join(problems)
              + "\nПроверка: python -m florhako.doctor", file=sys.stderr)
        sys.exit(1)

    bot = Bot(settings.telegram_bot_token)
    app = build_app(settings, TelegramNotifier(bot, settings.florist_chat_id))
    dp = Dispatcher()
    dp.include_router(build_router(BotController(app, settings.florist_chat_id)))
    try:
        me = await bot.get_me()
    except Exception as e:
        await bot.session.close()
        print(f"Telegram не принял токен: {e}", file=sys.stderr)
        sys.exit(1)
    log.info("Бот @%s запущен: %s, платежи %s, картинки %s, флорист %s", me.username, settings.shop_name,
             settings.payments_backend, settings.image_backend,
             "задан" if settings.florist_chat_id else "НЕ задан")
    try:
        log.info("MCP ЮKassa: доступны инструменты %s", await app.shop.gateway.check())
    except Exception as e:
        log.error("MCP ЮKassa недоступен: %s — проверьте YOOKASSA_MCP_TOKEN", e)
    await setup_commands(bot, settings.florist_chat_id)
    try:
        await run_supervised(dp, bot, app.shop, settings)
    finally:
        await bot.session.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="FlorHako — Telegram-бот цветочного магазина")
    parser.add_argument("--env", type=Path, help="файл настроек магазина (по умолчанию .env)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    asyncio.run(run(args.env))
