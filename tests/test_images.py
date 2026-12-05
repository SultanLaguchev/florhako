import base64
from types import SimpleNamespace

from florhako.composer import Bouquet, BouquetLine
from florhako.images import ImageGenerator, build_prompt, placeholder

BOUQUET = Bouquet("Премиум", (
    BouquetLine("r", "Роза красная", "red Ecuador rose", "красный", "flower", 70, 15, 420, 420),
    BouquetLine("e", "Эвкалипт", "eucalyptus", "зелёный", "green", 60, 4, 180, 180),
), 500)


class FakeImages:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    async def generate(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError("403 not allowed")
        return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(b"PNGDATA").decode(), url=None)])


def test_prompt_has_exact_counts_and_lengths():
    p = build_prompt(BOUQUET)
    assert "15 red Ecuador rose stems (70 cm)" in p and "4 sprigs of eucalyptus" in p
    assert "photorealistic" in p and "Tall" in p


def test_placeholder_is_png():
    img = placeholder(BOUQUET)
    assert img.source == "placeholder" and img.data.startswith(b"\x89PNG")


async def test_generates_via_openai_compatible_client():
    images = FakeImages()
    gen = ImageGenerator("openai", model="art://folder/aliceai-image-art-3.0/latest",
                         client=SimpleNamespace(images=images))
    result = await gen.generate_many([BOUQUET, BOUQUET])
    assert [r.data for r in result] == [b"PNGDATA", b"PNGDATA"] and result[0].source == "ai"
    assert images.calls[0]["model"].endswith("aliceai-image-art-3.0/latest")
    assert images.calls[0]["size"] == "1024x1024"


async def test_falls_back_to_placeholder_on_error():
    gen = ImageGenerator("openai", model="m", client=SimpleNamespace(images=FakeImages(fail=True)))
    assert (await gen.generate(BOUQUET)).source == "placeholder"


async def test_disabled_without_key():
    assert not ImageGenerator("openai", model="m").enabled
    assert (await ImageGenerator("placeholder").generate(BOUQUET)).source == "placeholder"


def _photo(w=1024, h=1024, color=(30, 120, 200)) -> bytes:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def test_watermark_puts_small_badge_in_corner():
    import io
    from PIL import Image
    from florhako.images import AVATAR, watermark
    assert AVATAR.exists()
    out = Image.open(io.BytesIO(watermark(_photo())))
    assert out.format == "JPEG" and out.size == (1024, 1024)
    blue = (30, 120, 200)

    def changed(x, y):
        return max(abs(a - b) for a, b in zip(out.getpixel((x, y)), blue)) > 30

    size, margin = int(1024 * 0.13), 1024 // 40
    cx = cy = 1024 - margin - size // 2
    assert changed(cx, cy)                                   # значок в правом нижнем углу
    assert not changed(512, 512) and not changed(60, 60)     # остальное фото не тронуто
    assert not changed(1024 - margin - size - 10, cy)        # значок не шире ≈13% ширины
    assert not changed(1024 - margin - size + 3, 1024 - margin - size + 3)  # угол квадрата прозрачен: значок круглый
    # полупрозрачный: в центре значка проступает фон
    r, g, b = out.getpixel((cx, cy))
    assert b > 60


def test_watermark_never_breaks_the_photo():
    from florhako.images import watermark
    assert watermark(b"not an image") == b"not an image"
    assert watermark(_photo(), badge_path=__import__("pathlib").Path("/nope.jpg"))[:2] in (b"\x89P",)


async def test_every_generated_photo_is_watermarked():
    class Images(FakeImages):
        async def generate(self, **kw):
            return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(_photo()).decode(), url=None)])

    gen = ImageGenerator("openai", model="m", client=SimpleNamespace(images=Images()))
    ai = await gen.generate(BOUQUET)
    assert ai.source == "ai" and ai.data[:3] == b"\xff\xd8\xff"            # JPEG со знаком
    card = await ImageGenerator("placeholder").generate(BOUQUET)
    assert card.data[:3] == b"\xff\xd8\xff"                                 # и карточка тоже
    plain = await ImageGenerator("placeholder", badge=None).generate(BOUQUET)
    assert plain.data.startswith(b"\x89PNG")
