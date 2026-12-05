"""Оформление бота: аватар (Bot API setMyProfilePhoto), описание. Запускается один раз:

    python -m florhako.branding [--env shops/roza.env] [--photo путь/к/аватару.jpg]

Для другого магазина достаточно подставить свой --photo (квадратный JPG, лучше 640×640).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

from aiogram.types import BufferedInputFile, InputProfilePhotoStatic

from florhako.config import PROJECT_ROOT, load_settings
from florhako.images import AVATAR

MAX_PHOTO_BYTES = 10_000_000


async def set_profile_photo(bot: Any, photo: Path = AVATAR) -> bool:
    data = photo.read_bytes()
    if not data.startswith(b"\xff\xd8") or len(data) > MAX_PHOTO_BYTES:
        raise ValueError(f"{photo}: нужен JPG до 10 МБ")
    return await bot.set_my_profile_photo(
        photo=InputProfilePhotoStatic(photo=BufferedInputFile(data, photo.name)))


async def _run(env: Path, photo: Path) -> bool:
    from aiogram import Bot
    settings = load_settings(env)
    bot = Bot(settings.telegram_bot_token)
    try:
        return await set_profile_photo(bot, photo)
    finally:
        await bot.session.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Поставить аватар боту FlorHako")
    parser.add_argument("--env", type=Path, default=PROJECT_ROOT / ".env")
    parser.add_argument("--photo", type=Path, default=AVATAR)
    args = parser.parse_args(argv)
    ok = asyncio.run(_run(args.env, args.photo))
    print("✅ Аватар бота обновлён" if ok else "❌ Telegram не принял аватар")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
