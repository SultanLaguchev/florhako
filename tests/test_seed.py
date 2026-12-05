from datetime import date

from florhako.seed import demo_stock

TODAY = date(2026, 12, 5)


def test_demo_stock_has_expiring_flowers_and_greens():
    items = demo_stock(TODAY)
    assert len({i.id for i in items}) == len(items)
    assert all(i.is_available(TODAY) for i in items)
    expiring = {i.id for i in items if i.is_expiring(TODAY, 2)}
    assert {"rose_pink_50", "alstroemeria", "ranunculus", "matthiola"} <= expiring
    assert {i.category for i in items} == {"flower", "filler", "green"}
