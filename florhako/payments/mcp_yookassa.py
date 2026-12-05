"""Клиент MCP-сервера ЮKassa (https://mcp.yookassa.ru).

- транспорт Streamable HTTP, авторизация `Authorization: Bearer <MCP-токен>`;
  токен выпускается в ЛК ЮKassa: Интеграция → Доступы к магазину → Токены для MCP-сервера;
- используем инструменты create_payment, get_payment, get_payments, get_refunds, get_refund,
  а в режиме invoice — create_invoice (корзина с составом букета) и get_invoice;
- возвраты через MCP не создаются (tools/list на 05.12.2026: нет create_refund и чеков) —
  создаём их по REST (refunds.py), а статус проверяем через MCP get_refund.

На каждый вызов открывается своя MCP-сессия: проще и надёжнее при обрывах связи.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from florhako.payments.base import PENDING, CartItem, Payment, PaymentError, rub
from florhako.payments.journal import MCPJournal, summarize

log = logging.getLogger(__name__)


def iso_utc(dt: datetime) -> str:
    """2026-12-05T09:00:00.000Z — формат дат в фильтрах ЮKassa."""
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _flatten(error: BaseException) -> list[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        return [leaf for inner in error.exceptions for leaf in _flatten(inner)]
    return [error]


def parse_payment(data: dict[str, Any]) -> Payment:
    try:
        pid = data["id"]
    except (KeyError, TypeError) as e:
        raise PaymentError(f"Неожиданный ответ ЮKassa: {data!r:.300}") from e
    confirmation = data.get("confirmation") or {}
    return Payment(
        id=pid,
        status=data.get("status", PENDING),
        amount=(data.get("amount") or {}).get("value", ""),
        confirmation_url=data.get("confirmation_url") or confirmation.get("confirmation_url"),
    )


INVOICE_PREFIX = "invoice:"


def parse_invoice(data: dict[str, Any]) -> Payment:
    """Счёт оплачен, когда оплачен связанный с ним платёж (payment_details)."""
    if "id" not in data:
        raise PaymentError(f"Неожиданный ответ ЮKassa: {data!r:.300}")
    details = data.get("payment_details") or {}
    status = data.get("status", PENDING)
    if details.get("status") == "succeeded":
        status = "succeeded"
    elif status == "expired":
        status = "canceled"
    return Payment(id=INVOICE_PREFIX + data["id"], status=status,
                   amount=(data.get("amount") or {}).get("value", ""),
                   confirmation_url=data.get("url") or data.get("confirmation_url"))


class YooKassaMCP:
    name = "mcp"

    def __init__(self, url: str, token: str, *, server: Any = None, timeout: float = 60,
                 journal: MCPJournal | None = None, retries: int = 2, retry_delay: float = 1.0,
                 mode: str = "payment", invoice_ttl_hours: int = 24):
        """server — только для тестов: локальный MCP-сервер вместо URL."""
        self.url = url
        self.token = token
        self.timeout = timeout
        self.journal = journal
        self.retries = retries
        self.retry_delay = retry_delay
        self.mode = mode
        self.invoice_ttl_hours = invoice_ttl_hours
        self._invoices_allowed = True
        self._server = server

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[Client]:
        if self._server is not None:
            async with Client(self._server) as client:
                yield client
            return
        try:
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {self.token}"},
                                          timeout=httpx2.Timeout(30.0, read=self.timeout)) as http:
                async with Client(streamable_http_client(self.url, http_client=http)) as client:
                    yield client
        except BaseExceptionGroup as group:
            reasons = "; ".join(str(e) for e in _flatten(group))
            raise PaymentError(f"MCP ЮKassa недоступен: {reasons}") from group

    async def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Вызвать инструмент. Читающие инструменты (get_*) повторяем при сбое сети;
        create_payment не повторяем — у MCP нет ключа идемпотентности, можно создать два платежа."""
        attempts = self.retries + 1 if tool.startswith("get") else 1
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
            try:
                data = await self._call_once(tool, arguments)
            except PaymentError as e:
                self._journal(tool, arguments, False, started, f"error={e}")
                if attempt == attempts or "MCP ЮKassa недоступен" not in str(e):
                    raise
                await asyncio.sleep(self.retry_delay * attempt)
                continue
            self._journal(tool, arguments, True, started, summarize(data))
            return data
        raise AssertionError("unreachable")

    async def _call_once(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        log.info("MCP → %s %s", tool, arguments)
        async with self._session() as client:
            result = await client.call_tool(tool, arguments)
        text = "\n".join(getattr(part, "text", "") for part in result.content)
        if result.is_error:
            raise PaymentError(f"{tool}: {text or 'ошибка MCP-сервера'}")
        data = result.structured_content
        if data is None:
            try:
                data = json.loads(text) if text else {}
            except json.JSONDecodeError:
                data = {"text": text}
        log.info("MCP ← %s %s", tool, summarize(data))
        return data

    def _journal(self, tool: str, arguments: dict, ok: bool, started: float, summary: str) -> None:
        if self.journal is None:
            return
        try:
            self.journal.record(tool, arguments, ok, int((time.monotonic() - started) * 1000), summary)
        except Exception as e:  # журнал не должен ломать оплату
            log.warning("Не удалось записать журнал MCP: %s", e)

    async def check(self) -> list[str]:
        """tools/list — какие инструменты доступны магазину (заодно проверка токена)."""
        async with self._session() as client:
            tools = await client.list_tools()
        return [t.name for t in tools.tools]

    async def create_payment(self, amount: int, description: str,
                             cart: list[CartItem] | None = None) -> Payment:
        """mode=invoice — счёт с корзиной (create_invoice): клиент видит состав букета построчно.
        Если магазину счета недоступны (в тестовом магазине — «forbidden»), создаём обычный платёж."""
        if self.mode == "invoice" and cart and self._invoices_allowed:
            try:
                return await self._create_invoice(amount, description, cart)
            except PaymentError as e:
                if "forbidden" not in str(e).lower():
                    raise
                log.warning("Счета магазину недоступны, перехожу на create_payment")
                self._invoices_allowed = False
        data = await self.call("create_payment", {
            "amount": {"value": rub(amount), "currency": "RUB"},
            "description": description[:128],
        })
        return parse_payment(data)

    async def _create_invoice(self, amount: int, description: str, cart: list[CartItem]) -> Payment:
        if sum(c.price * c.quantity for c in cart) != amount:
            raise ValueError("Сумма корзины не совпадает с суммой заказа")
        data = await self.call("create_invoice", {
            "amount": {"value": rub(amount), "currency": "RUB"},
            "description": description[:128],
            "expires_at": iso_utc(datetime.now(timezone.utc) + timedelta(hours=self.invoice_ttl_hours)),
            "cart": [{"description": c.description[:128], "price": {"value": rub(c.price), "currency": "RUB"},
                      "quantity": c.quantity} for c in cart],
        })
        return parse_invoice(data)

    async def get_payment(self, payment_id: str) -> Payment:
        if payment_id.startswith(INVOICE_PREFIX):
            return parse_invoice(await self.call("get_invoice", {"id": payment_id[len(INVOICE_PREFIX):]}))
        return parse_payment(await self.call("get_payment", {"id": payment_id}))

    async def list_payments(self, since: datetime, limit: int = 50) -> list[dict[str, Any]]:
        data = await self.call("get_payments", {"created_at_gte": iso_utc(since), "limit": min(limit, 100)})
        return data.get("items", [])

    async def get_refund(self, refund_id: str) -> dict[str, Any]:
        """Статус возврата через MCP (сам возврат создаётся по REST — MCP этого не умеет)."""
        return await self.call("get_refund", {"id": refund_id})

    async def list_refunds(self, since: datetime, limit: int = 50) -> list[dict[str, Any]]:
        data = await self.call("get_refunds", {"created_at_gte": iso_utc(since), "limit": min(limit, 100)})
        return data.get("items", [])
