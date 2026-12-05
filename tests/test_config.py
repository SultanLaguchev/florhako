import pytest

from florhako.config import PROJECT_ROOT, settings_from_env


def test_defaults_are_demo_friendly():
    s = settings_from_env({})
    assert s.payments_backend == "mock"
    assert s.packaging_price == 500
    assert s.stock_file == PROJECT_ROOT / "data" / "stock.csv"
    assert "TELEGRAM_BOT_TOKEN — токен от @BotFather" in s.problems()


def test_image_key_falls_back_to_llm_key():
    s = settings_from_env({"LLM_API_KEY": "k1", "IMAGE_BACKEND": "OpenAI"})
    assert s.image_api_key == "k1"
    assert s.image_backend == "openai"


def test_mcp_requires_token_and_refunds_need_both_keys():
    s = settings_from_env({"TELEGRAM_BOT_TOKEN": "t", "LLM_API_KEY": "k", "LLM_MODEL": "m",
                           "PAYMENTS_BACKEND": "mcp", "YOOKASSA_SHOP_ID": "1"})
    assert s.problems() == ["YOOKASSA_MCP_TOKEN — токен MCP-сервера ЮKassa"]
    assert not s.refunds_via_api


def test_bad_int_has_clear_message():
    with pytest.raises(ValueError, match="PACKAGING_PRICE"):
        settings_from_env({"PACKAGING_PRICE": "пятьсот"})


def test_absolute_path_kept(tmp_path):
    s = settings_from_env({"DB_FILE": str(tmp_path / "x.db"), "FLORIST_CHAT_ID": "42"})
    assert s.db_file == tmp_path / "x.db"
    assert s.florist_chat_id == 42
