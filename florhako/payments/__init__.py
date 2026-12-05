"""Платежи: MCP ЮKassa, демо-шлюз и возвраты по REST API."""

from __future__ import annotations

from florhako.config import Settings
from florhako.payments.base import CartItem, Payment, PaymentError, PaymentGateway, RefundNotAvailable, rub
from florhako.payments.refunds import YooKassaRefunds

__all__ = ["CartItem", "Payment", "PaymentError", "PaymentGateway", "RefundNotAvailable", "YooKassaRefunds",
           "build_gateway", "build_refunds", "rub"]


def build_gateway(settings: Settings) -> PaymentGateway:
    if settings.payments_backend == "mcp":
        from florhako.payments.mcp_yookassa import YooKassaMCP
        from florhako.payments.journal import MCPJournal
        return YooKassaMCP(settings.yookassa_mcp_url, settings.yookassa_mcp_token,
                           journal=MCPJournal(settings.db_file), mode=settings.yookassa_payment_mode)
    from florhako.payments.mock import MockGateway
    return MockGateway(settings.mock_autopay_seconds)


def build_refunds(settings: Settings) -> YooKassaRefunds | None:
    if not settings.refunds_via_api:
        return None
    return YooKassaRefunds(settings.yookassa_shop_id, settings.yookassa_secret_key)
