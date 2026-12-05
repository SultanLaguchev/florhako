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
