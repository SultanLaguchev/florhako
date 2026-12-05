"""Демо-платежи без ЮKassa: платёж «оплачивается» сам через N секунд."""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from florhako.payments.base import CANCELED, PENDING, SUCCEEDED, Payment, PaymentError, rub


class MockGateway:
    name = "mock"

    def __init__(self, autopay_seconds: int = 20, clock=time.monotonic):
        self.autopay_seconds = autopay_seconds
        self._clock = clock
        self._payments: dict[str, tuple[Payment, float]] = {}
        self._canceled: set[str] = set()

    async def check(self) -> list[str]:
        return ["create_payment", "get_payment"]

    async def create_payment(self, amount: int, description: str, cart=None) -> Payment:
        pid = str(uuid.uuid4())
        payment = Payment(pid, PENDING, rub(amount), f"https://example.com/demo-pay/{pid}")
        self._payments[pid] = (payment, self._clock())
        return payment

    def cancel(self, payment_id: str) -> None:
        """Для тестов и демо: клиент закрыл страницу оплаты, платёж отменён."""
        self._canceled.add(payment_id)

    async def get_payment(self, payment_id: str) -> Payment:
        if payment_id not in self._payments:
            raise PaymentError(f"Платёж {payment_id} не найден")
        payment, created = self._payments[payment_id]
        if payment_id in self._canceled:
            return Payment(payment.id, CANCELED, payment.amount, payment.confirmation_url)
        if self._clock() - created >= self.autopay_seconds:
            payment = Payment(payment.id, SUCCEEDED, payment.amount, payment.confirmation_url)
        return payment

    async def list_payments(self, since: datetime, limit: int = 50) -> list[dict[str, Any]]:
        result = []
        for pid in list(self._payments)[-limit:]:
            p = await self.get_payment(pid)
            result.append({"id": p.id, "status": p.status, "amount": {"value": p.amount, "currency": "RUB"}})
        return result

    async def get_refund(self, refund_id: str) -> dict[str, Any]:
        return {"id": refund_id, "status": "succeeded"}

    async def list_refunds(self, since: datetime, limit: int = 50) -> list[dict[str, Any]]:
        return []
