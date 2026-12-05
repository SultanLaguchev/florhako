"""Общий интерфейс платёжного шлюза."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

SUCCEEDED = "succeeded"
PENDING = "pending"
CANCELED = "canceled"


class PaymentError(Exception):
    """Платёжный сервис вернул ошибку или недоступен."""


class RefundNotAvailable(PaymentError):
    """Автоматический возврат невозможен — флорист делает его в личном кабинете ЮKassa."""


@dataclass(frozen=True)
class Payment:
    id: str
    status: str                       # pending | waiting_for_capture | succeeded | canceled
    amount: str                       # «4890.00»
    confirmation_url: str | None = None

    @property
    def paid(self) -> bool:
        return self.status == SUCCEEDED

    @property
    def canceled(self) -> bool:
        return self.status == CANCELED


@dataclass(frozen=True)
class CartItem:
    """Строка корзины для счёта ЮKassa (create_invoice)."""
    description: str
    price: int        # ₽ за штуку
    quantity: int


def rub(amount: int) -> str:
    """Сумма в формате ЮKassa: целые рубли → «4890.00»."""
    if amount <= 0:
        raise ValueError("Сумма должна быть больше нуля")
    return f"{amount}.00"


class PaymentGateway(Protocol):
    name: str

    async def check(self) -> list[str]: ...
    async def create_payment(self, amount: int, description: str,
                             cart: list[CartItem] | None = None) -> Payment: ...
    async def get_payment(self, payment_id: str) -> Payment: ...
    async def list_payments(self, since: datetime, limit: int = 50) -> list[dict[str, Any]]: ...
    async def get_refund(self, refund_id: str) -> dict[str, Any]: ...
    async def list_refunds(self, since: datetime, limit: int = 50) -> list[dict[str, Any]]: ...
