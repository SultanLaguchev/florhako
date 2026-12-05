"""Картинки букетов.

Основной путь — Alice AI ART (Yandex Cloud) через OpenAI-совместимый эндпоинт
POST https://llm.api.cloud.yandex.net/v1/images/generations
с моделью art://<folder_id>/aliceai-image-art-3.0/latest; ответ приходит в b64_json.
(Старый URI art://<folder_id>/yandex-art/latest теперь отвечает 403.)

Если генерация не удалась, рисуем простую карточку с составом — клиент всё равно
видит, из чего букет, а точный состав всегда есть в подписи.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import httpx
from openai import AsyncOpenAI
from PIL import Image, ImageDraw, ImageFont

from florhako.composer import Bouquet

log = logging.getLogger(__name__)

ASSETS = Path(__file__).parent / "assets"
AVATAR = ASSETS / "avatar.jpg"      # круглый значок без текста — водяной знак и аватар бота
LOGO_FULL = ASSETS / "logo_full.jpg"

_FONT_PATHS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf", "arial.ttf")


@dataclass(frozen=True)
class BouquetImage:
    data: bytes
    source: str  # "ai" или "placeholder"


def _count_words(n: int) -> str:
    return "a single" if n == 1 else str(n)


def build_prompt(bouquet: Bouquet) -> str:
    """Подробный промпт: точное число стеблей, цвет, длина — чтобы фото было похоже на состав."""
    parts = []
    for line in bouquet.lines:
        if line.category == "green":
            parts.append(f"{line.qty} sprigs of {line.name_en}")
        else:
            parts.append(f"{_count_words(line.qty)} {line.name_en} stems ({line.stem_cm} cm)")
    tall = max(line.stem_cm for line in bouquet.lines) >= 60
    return (
        "Professional photorealistic studio photo of a florist's hand-tied bouquet: "
        + ", ".join(parts) + ". "
        + ("Tall elegant bouquet, long stems visible. " if tall else "Compact round bouquet. ")
        + "Wrapped in matte kraft and pastel paper with a satin ribbon, standing on a light wooden table, "
        "soft natural window light, shallow depth of field, high detail, fresh petals, "
        "no text, no watermark, no people."
    )


def _font(size: int) -> ImageFont.ImageFont:
    for path in _FONT_PATHS:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def placeholder(bouquet: Bouquet, size: int = 768) -> BouquetImage:
    """Карточка с составом букета (если нейросеть недоступна)."""
    img = Image.new("RGB", (size, size), (252, 246, 240))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((24, 24, size - 24, size - 24), radius=36, outline=(214, 170, 160), width=4)
    draw.text((size // 2, 90), bouquet.title, font=_font(44), fill=(120, 60, 70), anchor="mm")
    y = 170
    for line in bouquet.lines:
        draw.text((70, y), f"• {line.label} × {line.qty}", font=_font(30), fill=(60, 60, 60))
        y += 50
    draw.text((size // 2, size - 90), f"{bouquet.total:,} ₽".replace(",", " "), font=_font(48),
              fill=(120, 60, 70), anchor="mm")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return BouquetImage(buf.getvalue(), "placeholder")


@lru_cache(maxsize=4)
def _badge(path: str, size: int) -> Image.Image:
    """Круглый значок логотипа нужного размера: всё за пределами круга прозрачное."""
    logo = Image.open(path).convert("RGBA").resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)  # 4x — сглаженный край
    logo.putalpha(mask.resize((size, size), Image.LANCZOS))
    return logo


def watermark(data: bytes, badge_path: Path = AVATAR, share: float = 0.13, opacity: float = 0.8) -> bytes:
    """Полупрозрачный значок FlorHako в правом нижнем углу (≈13% ширины). Возвращает JPEG.

    Если картинку или логотип не удалось открыть — отдаём исходник: фото важнее знака.
    """
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        size = max(24, int(img.width * share))
        badge = _badge(str(badge_path), size).copy()
        badge.putalpha(badge.getchannel("A").point(lambda a: int(a * opacity)))
        margin = max(8, img.width // 40)
        img.paste(badge, (img.width - size - margin, img.height - size - margin), badge)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return buf.getvalue()
    except Exception as e:
        log.warning("Водяной знак не наложен (%s: %s)", type(e).__name__, e)
        return data


class ImageGenerator:
    def __init__(self, backend: str, *, api_key: str = "", base_url: str = "", model: str = "",
                 size: str = "1024x1024", timeout: float = 90, client: AsyncOpenAI | None = None,
                 badge: Path | None = AVATAR):
        self.backend = backend
        self.badge = badge  # None — без водяного знака
        self.model = model
        self.size = size
        self.timeout = timeout
        self.client = client
        if client is None and backend == "openai" and api_key:
            # Yandex Cloud принимает API-ключ как Bearer; max_retries — сеть бывает нестабильной
            self.client = AsyncOpenAI(api_key=api_key, base_url=base_url, max_retries=1)

    @property
    def enabled(self) -> bool:
        return self.client is not None and bool(self.model)

    async def generate(self, bouquet: Bouquet) -> BouquetImage:
        """Фото букета с водяным знаком магазина — так отправляется каждое фото букета."""
        image = await self._raw(bouquet)
        if self.badge is None:
            return image
        return BouquetImage(await asyncio.to_thread(watermark, image.data, self.badge), image.source)

    async def _raw(self, bouquet: Bouquet) -> BouquetImage:
        if not self.enabled:
            return placeholder(bouquet)
        try:
            return await asyncio.wait_for(self._generate(bouquet), self.timeout)
        except Exception as e:  # сеть, квота, модерация — показываем карточку
            log.warning("Картинка не сгенерирована (%s: %s), рисую карточку", type(e).__name__, e)
            return placeholder(bouquet)

    async def _generate(self, bouquet: Bouquet) -> BouquetImage:
        resp = await self.client.images.generate(model=self.model, prompt=build_prompt(bouquet),
                                                 size=self.size, n=1)
        item = resp.data[0]
        if getattr(item, "b64_json", None):
            return BouquetImage(base64.b64decode(item.b64_json), "ai")
        if getattr(item, "url", None):
            async with httpx.AsyncClient(timeout=60) as http:
                r = await http.get(item.url)
                r.raise_for_status()
                return BouquetImage(r.content, "ai")
        raise ValueError("пустой ответ генератора картинок")

    async def generate_many(self, bouquets: list[Bouquet]) -> list[BouquetImage]:
        """Три варианта генерируем параллельно — так клиент ждёт одну картинку, а не три."""
        return list(await asyncio.gather(*(self.generate(b) for b in bouquets)))
