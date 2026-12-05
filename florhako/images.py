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

import httpx
from openai import AsyncOpenAI
from PIL import Image, ImageDraw, ImageFont

from florhako.composer import Bouquet

log = logging.getLogger(__name__)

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


class ImageGenerator:
    def __init__(self, backend: str, *, api_key: str = "", base_url: str = "", model: str = "",
                 size: str = "1024x1024", timeout: float = 90, client: AsyncOpenAI | None = None):
        self.backend = backend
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
