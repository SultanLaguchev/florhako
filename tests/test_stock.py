from datetime import date, timedelta

import pytest

from florhako.stock import InsufficientStock, StockItem, StockRepository

TODAY = date(2026, 12, 5)


def item(id="rose", qty=10, received=TODAY, life=7, **kw) -> StockItem:
    base = dict(name="Роза красная", name_en="red rose", category="flower", color="красный",
                price=250, stem_cm=50)
    base.update(kw)
    return StockItem(id=id, qty=qty, received=received, shelf_life_days=life, **base)


@pytest.fixture
def repo(tmp_path):
    r = StockRepository(tmp_path / "stock.csv")
    r.save([item(), item("old", received=TODAY - timedelta(days=6)),
            item("dead", received=TODAY - timedelta(days=8)), item("none", qty=0)])
    return r


def test_roundtrip_and_freshness(repo):
    items = {i.id: i for i in repo.all()}
    assert items["rose"] == item()
    assert items["old"].days_left(TODAY) == 1
    assert [i.id for i in repo.available(TODAY)] == ["rose", "old"]
    assert [i.id for i in repo.expiring(TODAY, 2)] == ["old"]


def test_deduct_is_all_or_nothing(repo):
    with pytest.raises(InsufficientStock) as e:
        repo.deduct({"rose": 3, "old": 11})
    assert e.value.missing == {"old": 1}
    assert repo.get("rose").qty == 10  # ничего не списали
    repo.deduct({"rose": 3, "old": 10})
    assert repo.get("rose").qty == 7 and repo.get("old").qty == 0


def test_deduct_unknown_item(repo):
    with pytest.raises(InsufficientStock):
        repo.deduct({"nope": 1})


def test_restock_new_batch_keeps_old_freshness(repo):
    batch = repo.restock("old", 20, TODAY, price=270)
    assert batch.id == "old@20261205" and batch.qty == 20 and batch.price == 270
    assert repo.get("old").days_left(TODAY) == 1  # старые цветы не «помолодели»
    assert repo.restock("old", 5, TODAY).qty == 25  # вторая поставка за день — в ту же партию


def test_restock_empty_item_in_place(repo):
    updated = repo.restock("none", 15, TODAY)
    assert updated.id == "none" and updated.qty == 15
    with pytest.raises(KeyError):
        repo.restock("nope", 1, TODAY)
    with pytest.raises(ValueError):
        repo.restock("rose", 0, TODAY)


def test_validation():
    with pytest.raises(ValueError):
        item(category="cactus")
    with pytest.raises(ValueError):
        item(qty=-1)


def test_missing_file_is_empty(tmp_path):
    assert StockRepository(tmp_path / "no.csv").all() == []
