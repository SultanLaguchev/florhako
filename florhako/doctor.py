"""Проверка настроек нового магазина: python -m florhako.doctor [--env shops/roza.env] [--online]

Без --online проверяются только файлы (.env и CSV склада) — ничего не отправляется.
С --online дополнительно: токен Telegram и чат флориста, YandexGPT, генерация картинок,
MCP-сервер ЮKassa (tools/list). Платежи не создаются, сообщения не отправляются.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from florhako.config import PROJECT_ROOT, Settings, load_settings
from florhako.stock import validate_csv

REQUIRED_MCP_TOOLS = {"create_payment", "get_payment", "get_payments", "get_refunds"}


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)
    errors: int = 0

    def ok(self, text: str) -> None:
        self.lines.append(f"✅ {text}")

    def warn(self, text: str) -> None:
        self.lines.append(f"⚠️  {text}")

    def fail(self, text: str) -> None:
        self.errors += 1
        self.lines.append(f"❌ {text}")


def check_files(s: Settings, today: date, report: Report) -> None:
    problems = s.problems()
    for p in problems:
        report.fail(f".env: не задано {p}")
    if not problems:
        report.ok(f".env: обязательные настройки заданы (магазин «{s.shop_name}»)")
    if s.florist_chat_id is None:
        report.warn("FLORIST_CHAT_ID не задан — заказы и возвраты некому подтверждать")
    if s.payments_backend == "mock":
        report.warn("PAYMENTS_BACKEND=mock — оплата демонстрационная, деньги не принимаются")
    if not s.refunds_via_api:
        report.warn("Нет YOOKASSA_SHOP_ID/SECRET_KEY — возвраты флорист делает в личном кабинете ЮKassa")
    if s.packaging_price < 0 or not 0 <= s.expiring_discount < 100 or s.expiring_days < 0:
        report.fail("PACKAGING_PRICE, EXPIRING_DAYS и EXPIRING_DISCOUNT должны быть разумными (скидка 0–99%)")

    items, issues = validate_csv(s.stock_file, today)
    for issue in issues:
        where = f"строка {issue.row}" if issue.row else "файл"
        (report.fail if issue.fatal else report.warn)(f"{s.stock_file.name}, {where}: {issue.message}")
    if items:
        fresh = [i for i in items if i.is_available(today)]
        expiring = [i for i in fresh if i.is_expiring(today, s.expiring_days)]
        report.ok(f"Склад: {len(items)} позиций, в наличии {len(fresh)}, срочных {len(expiring)}")


async def check_online(s: Settings, report: Report) -> None:
    from aiogram import Bot
    from openai import AsyncOpenAI

    from florhako.payments import build_gateway

    bot = Bot(s.telegram_bot_token)
    try:
        me = await bot.get_me()
        report.ok(f"Telegram: бот @{me.username}")
        if s.florist_chat_id is not None:
            try:
                await bot.get_chat(s.florist_chat_id)
                report.ok("Telegram: чат флориста доступен")
            except Exception as e:
                report.fail(f"Telegram: чат флориста недоступен ({e}). Флорист должен написать боту /start")
    except Exception as e:
        report.fail(f"Telegram: токен не принят ({e})")
    finally:
        await bot.session.close()

    llm = AsyncOpenAI(api_key=s.llm_api_key, base_url=s.llm_base_url, timeout=30, max_retries=1)
    try:
        r = await llm.chat.completions.create(model=s.llm_model, max_tokens=5,
                                              messages=[{"role": "user", "content": "Ответь одним словом: да"}])
        report.ok(f"YandexGPT: отвечает ({(r.choices[0].message.content or '').strip()[:20]!r})")
    except Exception as e:
        report.fail(f"YandexGPT: {e}")

    if s.image_backend == "openai":
        try:
            images = AsyncOpenAI(api_key=s.image_api_key, base_url=s.image_base_url, timeout=90, max_retries=0)
            r = await images.images.generate(model=s.image_model, prompt="a single red rose, studio photo",
                                             size=s.image_size, n=1)
            report.ok("Картинки: модель отвечает" if r.data else "Картинки: пустой ответ")
        except Exception as e:
            report.warn(f"Картинки: {e} — бот покажет карточки с составом")

    if s.payments_backend == "mcp":
        try:
            tools = set(await build_gateway(s).check())
            missing = REQUIRED_MCP_TOOLS - tools
            if missing:
                report.fail(f"MCP ЮKassa: нет инструментов {sorted(missing)}")
            else:
                report.ok(f"MCP ЮKassa: токен принят, инструменты {sorted(tools)}")
        except Exception as e:
            report.fail(f"MCP ЮKassa: {e}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Проверка настроек магазина FlorHako")
    parser.add_argument("--env", type=Path, default=PROJECT_ROOT / ".env", help="файл настроек магазина")
    parser.add_argument("--online", action="store_true", help="проверить ключи у сервисов")
    args = parser.parse_args(argv)
    if not args.env.exists():
        print(f"❌ Файл {args.env} не найден. Скопируйте .env.example и заполните.")
        return 1
    settings = load_settings(args.env)
    report = Report()
    check_files(settings, date.today(), report)
    if args.online and report.errors == 0:
        asyncio.run(check_online(settings, report))
    print("\n".join(report.lines))
    print("\nГотово к запуску: python -m florhako --env", args.env) if report.errors == 0 else \
        print(f"\nОшибок: {report.errors}. Исправьте и запустите проверку снова.")
    return 0 if report.errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
