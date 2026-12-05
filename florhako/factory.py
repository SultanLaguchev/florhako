"""Сборка частей магазина из настроек (общая для Telegram-бота и консоли)."""

from __future__ import annotations

from dataclasses import dataclass

from openai import AsyncOpenAI

from florhako.agent import FlowerAgent, Toolbox
from florhako.config import Settings
from florhako.images import ImageGenerator
from florhako.orders import OrderRepository
from florhako.payments import build_gateway, build_refunds
from florhako.seed import demo_stock
from florhako.shop import Notifier, ShopService
from florhako.stock import StockRepository


@dataclass
class App:
    settings: Settings
    shop: ShopService
    images: ImageGenerator
    agent: FlowerAgent


def build_images(s: Settings) -> ImageGenerator:
    return ImageGenerator(s.image_backend, api_key=s.image_api_key, base_url=s.image_base_url,
                          model=s.image_model, size=s.image_size, timeout=s.image_timeout)


def build_app(s: Settings, notifier: Notifier | None = None) -> App:
    stock = StockRepository(s.stock_file)
    if not s.stock_file.exists():  # первый запуск — демо-склад, чтобы было что показать
        from datetime import date
        stock.save(demo_stock(date.today()))
    shop = ShopService(s, stock, OrderRepository(s.db_file), build_gateway(s), build_refunds(s), notifier)
    images = build_images(s)
    llm = AsyncOpenAI(api_key=s.llm_api_key, base_url=s.llm_base_url, max_retries=2, timeout=60)
    agent = FlowerAgent(llm, s.llm_model, Toolbox(shop, images), s.shop_name)
    return App(s, shop, images, agent)
