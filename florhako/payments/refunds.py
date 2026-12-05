"""Возвраты по REST API ЮKassa: MCP-сервер возвраты не создаёт.

Вызывается только после того, как флорист нажал «Вернуть». Нужны shopId и
секретный ключ (ЛК → Интеграция → Ключи API). Без них — возврат вручную в ЛК.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from florhako.payments.base import PaymentError, rub

API_URL = "https://api.yookassa.ru/v3/refunds"


class YooKassaRefunds:
    def __init__(self, shop_id: str, secret_key: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self._auth = (shop_id, secret_key)
        self._transport = transport

    async def refund(self, payment_id: str, amount: int, reason: str, idempotence_key: str | None = None) -> dict[str, Any]:
        """idempotence_key — один и тот же для повторов, чтобы не вернуть деньги дважды."""
        async with httpx.AsyncClient(timeout=30, transport=self._transport) as http:
            resp = await http.post(
                API_URL,
                auth=self._auth,
                headers={"Idempotence-Key": idempotence_key or str(uuid.uuid4())},
                json={"payment_id": payment_id,
                      "amount": {"value": rub(amount), "currency": "RUB"},
                      "description": reason[:250]},
            )
        if resp.status_code >= 400:
            raise PaymentError(f"Возврат не прошёл: HTTP {resp.status_code} {resp.text[:300]}")
        return resp.json()
