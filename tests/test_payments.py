import json
from datetime import datetime, timezone

import httpx
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from florhako.config import settings_from_env
from florhako.payments import PaymentError, build_gateway, build_refunds, rub
from florhako.payments.mcp_yookassa import YooKassaMCP, iso_utc
from florhako.payments.mock import MockGateway
from florhako.payments.refunds import YooKassaRefunds


def fake_yookassa() -> tuple[MCPServer, dict]:
    """Локальный MCP-сервер с теми же инструментами и форматом ответа, что у ЮKassa."""
    srv = MCPServer("fake-yookassa")
    calls: dict = {}

    @srv.tool()
    def create_payment(amount: dict, description: str = "") -> dict:
        calls["create_payment"] = {"amount": amount, "description": description}
        return {"id": "2f4b-1", "status": "pending", "amount": amount,
                "confirmation": {"type": "redirect", "confirmation_url": "https://yoomoney.ru/checkout/2f4b-1"}}

    @srv.tool()
    def create_invoice(amount: dict, expires_at: str, cart: list, description: str = "") -> dict:
        calls["create_invoice"] = {"amount": amount, "cart": cart, "expires_at": expires_at}
        if calls.get("invoice_forbidden"):
            raise ToolError("forbidden: Transaction forbidden")
        return {"id": "inv-1", "status": "pending", "amount": amount, "url": "https://yookassa.ru/my/i/inv-1"}

    @srv.tool()
    def get_invoice(id: str) -> dict:
        return {"id": id, "status": "succeeded", "amount": {"value": "1690.00", "currency": "RUB"},
                "payment_details": {"id": "p-9", "status": "succeeded"}}

    @srv.tool()
    def get_payment(id: str) -> dict:
        if id == "missing":
            raise ValueError("payment not found")
        return {"id": id, "status": "succeeded", "amount": {"value": "4890.00", "currency": "RUB"}}

    @srv.tool()
    def get_payments(created_at_gte: str, limit: int = 50) -> dict:
        calls["get_payments"] = {"created_at_gte": created_at_gte, "limit": limit}
        return {"items": [{"id": "p1", "status": "succeeded"}], "next_cursor": None}

    @srv.tool()
    def get_refund(id: str) -> dict:
        return {"id": id, "status": "succeeded", "payment_id": "p1"}

    @srv.tool()
    def get_refunds(created_at_gte: str, limit: int = 50) -> dict:
        return {"items": [{"id": "r1", "payment_id": "p1"}]}

    return srv, calls


def test_rub():
    assert rub(4890) == "4890.00"
    with pytest.raises(ValueError):
        rub(0)


def test_iso_utc():
    assert iso_utc(datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)) == "2026-12-05T12:00:00.000Z"


async def test_mcp_create_and_get_payment():
    srv, calls = fake_yookassa()
    gw = YooKassaMCP("unused", "unused", server=srv)
    p = await gw.create_payment(4890, "Заказ №7 " + "x" * 200)
    assert p.id == "2f4b-1" and not p.paid
    assert p.confirmation_url == "https://yoomoney.ru/checkout/2f4b-1"
    assert calls["create_payment"]["amount"] == {"value": "4890.00", "currency": "RUB"}
    assert len(calls["create_payment"]["description"]) == 128
    assert (await gw.get_payment("2f4b-1")).paid


async def test_mcp_lists_and_tools():
    srv, calls = fake_yookassa()
    gw = YooKassaMCP("unused", "unused", server=srv)
    assert {"create_payment", "get_payment", "get_payments", "get_refunds"} <= set(await gw.check())
    since = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert (await gw.list_payments(since, limit=500))[0]["id"] == "p1"
    assert calls["get_payments"] == {"created_at_gte": "2026-12-01T00:00:00.000Z", "limit": 100}
    assert (await gw.list_refunds(since))[0]["id"] == "r1"
    assert (await gw.get_refund("r1"))["status"] == "succeeded"


async def test_mcp_tool_error_becomes_payment_error():
    srv, _ = fake_yookassa()
    with pytest.raises(PaymentError):
        await YooKassaMCP("unused", "unused", server=srv).get_payment("missing")


async def test_mock_gateway_autopays():
    now = [0.0]
    gw = MockGateway(autopay_seconds=20, clock=lambda: now[0])
    p = await gw.create_payment(1000, "test")
    assert not (await gw.get_payment(p.id)).paid
    now[0] = 25
    assert (await gw.get_payment(p.id)).paid
    with pytest.raises(PaymentError):
        await gw.get_payment("nope")


async def test_refund_rest_call():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers["Idempotence-Key"]
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "rf-1", "status": "succeeded"})

    api = YooKassaRefunds("shop", "secret", transport=httpx.MockTransport(handler))
    assert (await api.refund("p1", 4890, "не привезли", idempotence_key="order-7"))["id"] == "rf-1"
    assert seen["url"] == "https://api.yookassa.ru/v3/refunds" and seen["key"] == "order-7"
    assert seen["auth"].startswith("Basic ")
    assert seen["body"] == {"payment_id": "p1", "amount": {"value": "4890.00", "currency": "RUB"},
                            "description": "не привезли"}


async def test_refund_error():
    api = YooKassaRefunds("s", "k", transport=httpx.MockTransport(lambda r: httpx.Response(400, text="bad")))
    with pytest.raises(PaymentError, match="400"):
        await api.refund("p1", 100, "x")


def test_factories():
    assert build_gateway(settings_from_env({})).name == "mock"
    assert build_gateway(settings_from_env({"PAYMENTS_BACKEND": "mcp", "YOOKASSA_MCP_TOKEN": "t"})).name == "mcp"
    assert build_refunds(settings_from_env({})) is None
    assert build_refunds(settings_from_env({"YOOKASSA_SHOP_ID": "1", "YOOKASSA_SECRET_KEY": "k"})) is not None


async def test_mcp_calls_are_journaled_and_reads_retried(tmp_path):
    from florhako.payments.journal import MCPJournal
    from florhako.telegram.texts import mcp_log

    srv, _ = fake_yookassa()
    journal = MCPJournal(tmp_path / "j.sqlite3")
    gw = YooKassaMCP("unused", "unused", server=srv, journal=journal, retry_delay=0)
    p = await gw.create_payment(1500, "Заказ №1")
    await gw.get_payment(p.id)
    with pytest.raises(PaymentError):
        await gw.get_payment("missing")  # ошибка инструмента — не сетевой сбой, без повторов
    calls = journal.recent()
    assert [c.tool for c in calls] == ["get_payment", "get_payment", "create_payment"]
    assert calls[0].ok is False and calls[2].summary.startswith("id=2f4b-1, status=pending, amount=1500.00")
    assert journal.stats() == {"get_payment": 2, "create_payment": 1}
    text = mcp_log(calls, journal.stats())
    assert "✅" in text and "❌" in text and "create_payment — 1" in text


async def test_network_errors_retry_reads_only(monkeypatch):
    gw = YooKassaMCP("unused", "unused", retry_delay=0)
    attempts = []

    async def flaky(tool, args):
        attempts.append(tool)
        raise PaymentError("MCP ЮKassa недоступен: timeout")

    monkeypatch.setattr(gw, "_call_once", flaky)
    with pytest.raises(PaymentError):
        await gw.get_payment("x")
    with pytest.raises(PaymentError):
        await gw.create_payment(100, "x")
    assert attempts == ["get_payment"] * 3 + ["create_payment"]


async def test_invoice_mode_sends_cart_and_reads_invoice():
    from florhako.payments import CartItem
    srv, calls = fake_yookassa()
    gw = YooKassaMCP("u", "t", server=srv, mode="invoice")
    cart = [CartItem("Роза красная 60 см", 340, 3), CartItem("Упаковка", 500, 1)]
    p = await gw.create_payment(1520, "Заказ №3", cart)
    assert p.id == "invoice:inv-1" and p.confirmation_url.endswith("inv-1")
    assert calls["create_invoice"]["cart"][0] == {"description": "Роза красная 60 см",
                                                  "price": {"value": "340.00", "currency": "RUB"}, "quantity": 3}
    assert calls["create_invoice"]["expires_at"].endswith("Z")
    assert (await gw.get_payment(p.id)).paid
    with pytest.raises(ValueError):
        await gw.create_payment(9999, "x", cart)


async def test_invoice_forbidden_falls_back_to_payment():
    from florhako.payments import CartItem
    srv, calls = fake_yookassa()
    calls["invoice_forbidden"] = True
    gw = YooKassaMCP("u", "t", server=srv, mode="invoice")
    p = await gw.create_payment(840, "x", [CartItem("Роза", 340, 1), CartItem("Упаковка", 500, 1)])
    assert p.id == "2f4b-1" and "create_payment" in calls
    calls.pop("create_invoice")
    await gw.create_payment(840, "x", [CartItem("Роза", 340, 1), CartItem("Упаковка", 500, 1)])
    assert "create_invoice" not in calls  # второй раз счёт уже не пробуем
