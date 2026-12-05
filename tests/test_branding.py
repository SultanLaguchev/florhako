import pytest

from florhako.branding import set_profile_photo
from florhako.images import AVATAR


class FakeBot:
    def __init__(self):
        self.calls = []

    async def set_my_profile_photo(self, photo):
        self.calls.append(photo)
        return True


async def test_sets_round_logo_as_bot_avatar():
    bot = FakeBot()
    assert await set_profile_photo(bot) is True
    sent = bot.calls[0]
    assert sent.type == "static" and sent.photo.data == AVATAR.read_bytes()


async def test_rejects_non_jpeg(tmp_path):
    bad = tmp_path / "logo.png"
    bad.write_bytes(b"\x89PNG....")
    with pytest.raises(ValueError):
        await set_profile_photo(FakeBot(), bad)
