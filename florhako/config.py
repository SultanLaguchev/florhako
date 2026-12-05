"""Настройки из переменных окружения (.env).

У каждого магазина свой .env: токен бота, склад, ключи. Код один и тот же.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values, load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _Env:
    """Небольшая обёртка над словарём окружения с типизированным чтением."""

    def __init__(self, env: Mapping[str, str]):
        self._env = env

    def str(self, name: str, default: str = "") -> str:
        return (self._env.get(name) or default).strip()

    def int(self, name: str, default: int) -> int:
        raw = self.str(name)
        if not raw:
            return default
        try:
            return int(raw)
        except ValueError as e:
            raise ValueError(f"{name} должно быть целым числом, а не {raw!r}") from e

    def optional_int(self, name: str) -> int | None:
        raw = self.str(name)
        return int(raw) if raw else None

    def path(self, name: str, default: str) -> Path:
        p = Path(self.str(name, default))
        return p if p.is_absolute() else PROJECT_ROOT / p


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str = ""
    florist_chat_id: int | None = None

    shop_name: str = "FlorHako"
    stock_file: Path = PROJECT_ROOT / "data" / "stock.csv"
    db_file: Path = PROJECT_ROOT / "data" / "florhako.sqlite3"
    packaging_price: int = 500
    expiring_days: int = 2
    expiring_discount: int = 20

    llm_api_key: str = ""
    llm_base_url: str = "https://llm.api.cloud.yandex.net/v1"
    llm_model: str = ""

    image_backend: str = "placeholder"
    image_api_key: str = ""
    image_base_url: str = "https://llm.api.cloud.yandex.net/v1"
    image_model: str = ""
    image_size: str = "1024x1024"
    image_timeout: int = 90

    payments_backend: str = "mock"
    yookassa_mcp_url: str = "https://mcp.yookassa.ru"
    yookassa_mcp_token: str = ""
    yookassa_payment_mode: str = "payment"   # payment | invoice (счёт с корзиной, только боевой магазин)
    yookassa_shop_id: str = ""
    yookassa_secret_key: str = ""
    payment_poll_seconds: int = 15
    mock_autopay_seconds: int = 20
    order_ttl_minutes: int = 30         # неоплаченный заказ отменяется, цветы возвращаются на склад
    low_stock_threshold: int = 10       # предупреждать флориста, когда цветка осталось меньше

    @property
    def refunds_via_api(self) -> bool:
        """Можно ли возвращать деньги автоматически (REST API ЮKassa)."""
        return bool(self.yookassa_shop_id and self.yookassa_secret_key)

    def problems(self) -> list[str]:
        """Чего не хватает для запуска бота. Пустой список — всё в порядке."""
        issues = []
        if not self.telegram_bot_token:
            issues.append("TELEGRAM_BOT_TOKEN — токен от @BotFather")
        if not self.llm_api_key:
            issues.append("LLM_API_KEY — ключ YandexGPT")
        if not self.llm_model:
            issues.append("LLM_MODEL — например gpt://<folder_id>/yandexgpt/latest")
        if self.payments_backend not in ("mock", "mcp"):
            issues.append("PAYMENTS_BACKEND — mock или mcp")
        if self.payments_backend == "mcp" and not self.yookassa_mcp_token:
            issues.append("YOOKASSA_MCP_TOKEN — токен MCP-сервера ЮKassa")
        if self.yookassa_payment_mode not in ("payment", "invoice"):
            issues.append("YOOKASSA_PAYMENT_MODE — payment или invoice")
        if self.image_backend not in ("openai", "placeholder"):
            issues.append("IMAGE_BACKEND — openai или placeholder")
        return issues


def settings_from_env(env: Mapping[str, str]) -> Settings:
    e = _Env(env)
    llm_key = e.str("LLM_API_KEY")
    return Settings(
        telegram_bot_token=e.str("TELEGRAM_BOT_TOKEN"),
        florist_chat_id=e.optional_int("FLORIST_CHAT_ID"),
        shop_name=e.str("SHOP_NAME", "FlorHako"),
        stock_file=e.path("STOCK_FILE", "data/stock.csv"),
        db_file=e.path("DB_FILE", "data/florhako.sqlite3"),
        packaging_price=e.int("PACKAGING_PRICE", 500),
        expiring_days=e.int("EXPIRING_DAYS", 2),
        expiring_discount=e.int("EXPIRING_DISCOUNT", 20),
        llm_api_key=llm_key,
        llm_base_url=e.str("LLM_BASE_URL", "https://llm.api.cloud.yandex.net/v1"),
        llm_model=e.str("LLM_MODEL"),
        image_backend=e.str("IMAGE_BACKEND", "placeholder").lower(),
        image_api_key=e.str("IMAGE_API_KEY") or llm_key,
        image_base_url=e.str("IMAGE_BASE_URL", "https://llm.api.cloud.yandex.net/v1"),
        image_model=e.str("IMAGE_MODEL"),
        image_size=e.str("IMAGE_SIZE", "1024x1024"),
        image_timeout=e.int("IMAGE_TIMEOUT", 90),
        payments_backend=e.str("PAYMENTS_BACKEND", "mock").lower(),
        yookassa_mcp_url=e.str("YOOKASSA_MCP_URL", "https://mcp.yookassa.ru"),
        yookassa_mcp_token=e.str("YOOKASSA_MCP_TOKEN"),
        yookassa_payment_mode=e.str("YOOKASSA_PAYMENT_MODE", "payment").lower(),
        yookassa_shop_id=e.str("YOOKASSA_SHOP_ID"),
        yookassa_secret_key=e.str("YOOKASSA_SECRET_KEY"),
        payment_poll_seconds=e.int("PAYMENT_POLL_SECONDS", 15),
        mock_autopay_seconds=e.int("MOCK_AUTOPAY_SECONDS", 20),
        order_ttl_minutes=e.int("ORDER_TTL_MINUTES", 30),
        low_stock_threshold=e.int("LOW_STOCK_THRESHOLD", 10),
    )


def load_settings(env_file: Path | None = None) -> Settings:
    """Настройки магазина.

    Без аргумента: .env проекта, переменные окружения важнее файла.
    С явным файлом (--env shops/roza.env): значения файла важнее — так на одном сервере
    можно запустить несколько магазинов, каждый со своим файлом.
    """
    if env_file is None:
        load_dotenv(PROJECT_ROOT / ".env")
        return settings_from_env(os.environ)
    file_values = {k: v for k, v in dotenv_values(env_file).items() if v is not None}
    return settings_from_env({**os.environ, **file_values})
