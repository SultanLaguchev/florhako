"""Чат с агентом в терминале, без Telegram: python -m florhako.cli [--florist]"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from florhako.agent import CUSTOMER, FLORIST, PaymentOut, PhotoOut, Session, ToolContext
from florhako.config import load_settings
from florhako.factory import build_app


async def chat(role: str, out_dir: Path, env_file: Path | None = None) -> None:
    app = build_app(load_settings(env_file))
    session = Session(chat_id=0, role=role, customer_name="Консоль")
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"{app.settings.shop_name} — {role}. Пустая строка — выход.")
    shot = 0
    while True:
        text = input("> ").strip()
        if not text:
            return
        ctx = ToolContext(session)
        reply = await app.agent.handle(ctx, text)
        for item in reply.outbox:
            if isinstance(item, PhotoOut):
                shot += 1
                path = out_dir / f"bouquet_{shot}.jpg"
                path.write_bytes(item.image)
                print(f"[фото {path}]\n{item.caption}\n")
            elif isinstance(item, PaymentOut):
                print(f"[Оплатить {item.total} ₽: {item.url}]")
        print(reply.text, "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--florist", action="store_true", help="говорить как флорист")
    parser.add_argument("--out", default="cli_images", help="куда сохранять картинки")
    parser.add_argument("--env", type=Path, help="файл настроек магазина")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(chat(FLORIST if args.florist else CUSTOMER, Path(args.out), args.env))


if __name__ == "__main__":
    main()
