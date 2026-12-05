from datetime import datetime, timedelta

import pytest

from florhako.composer import Bouquet, BouquetLine
from florhako.orders import AWAITING, PAID, REFUNDED, Delivery, OrderRepository

NOW = datetime(2026, 12, 5, 14, 0)


def bouquet(qty=11, price=250, base=250) -> Bouquet:
    lines = (BouquetLine("rose", "Роза красная", "red rose", "красный", "flower", 60, qty, price, base),
             BouquetLine("euc", "Эвкалипт", "eucalyptus", "зелёный", "green", 60, 3, 180, 180))
    return Bouquet("Классический", lines, 500)


@pytest.fixture
def repo(tmp_path):
    return OrderRepository(tmp_path / "o.sqlite3")


def test_create_roundtrip(repo):
    d = Delivery("ул. Баумана, 1", "завтра к 12", "Анна", "+79990000000", "С юбилеем!")
    o = repo.create(42, "Рифат", bouquet(), d, now=NOW)
    got = repo.get(o.id)
    assert got.bouquet == bouquet() and got.delivery == d and got.status == AWAITING
    assert got.total == 11 * 250 + 3 * 180 + 500
    assert "Баумана" in d.describe() and "самовывоз" in Delivery().describe()


def test_paid_only_once(repo):
    o = repo.create(1, "", bouquet(), Delivery())
    repo.attach_payment(o.id, "pay-1", "https://pay")
    assert [x.id for x in repo.awaiting_payment()] == [o.id]
    assert repo.mark_paid(o.id) is True
    assert repo.mark_paid(o.id) is False
    assert repo.mark_stock_deducted(o.id) is True and repo.mark_stock_deducted(o.id) is False
    assert repo.awaiting_payment() == [] and repo.get(o.id).status == PAID
    assert repo.cancel(o.id) is False


def test_refund_flow(repo):
    o = repo.create(1, "", bouquet(), Delivery())
    assert repo.request_refund(o.id, "не привезли") is False  # не оплачен
    repo.mark_paid(o.id)
    assert repo.request_refund(o.id, "не привезли")
    assert repo.resolve_refund(o.id, approved=True)
    assert repo.get(o.id).status == REFUNDED and repo.get(o.id).refund_reason == "не привезли"
    assert repo.resolve_refund(o.id, approved=False) is False


def test_sales_report(repo):
    a = repo.create(1, "", bouquet(price=200), Delivery())
    b = repo.create(2, "", bouquet(qty=21), Delivery())
    c = repo.create(3, "", bouquet(), Delivery())
    repo.create(4, "", bouquet(), Delivery())  # не оплачен — не считается
    for o in (a, b, c):
        repo.mark_paid(o.id, now=NOW)
    repo.request_refund(c.id, "брак")
    repo.resolve_refund(c.id, True)
    r = repo.sales_report(NOW - timedelta(days=1))
    assert r.orders == 2 and r.revenue == a.total + b.total and r.average == (a.total + b.total) // 2
    assert r.refunds == 1 and r.refunded_amount == c.total
    assert r.savings_given == 11 * 50
    assert r.top_flowers == [("Роза красная", 32)]
    assert repo.sales_report(NOW + timedelta(days=1)).orders == 0
