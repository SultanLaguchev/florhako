from datetime import date

import pytest

from florhako.composer import Composer, ComposeRequest, max_flowers, words_match
from florhako.composer.matching import expand_colors, is_mourning
from florhako.seed import demo_stock

TODAY = date(2026, 12, 5)


@pytest.fixture(scope="module")
def stock():
    return demo_stock(TODAY)


@pytest.fixture(scope="module")
def composer(stock):
    return Composer(stock, TODAY, packaging_price=500, expiring_days=2, discount_percent=20)


@pytest.mark.parametrize("budget", [1_500, 3_000, 5_000, 7_500, 12_000, 20_000, 35_000, 50_000])
def test_never_over_budget_and_respects_stock(composer, stock, budget):
    by_id = {i.id: i for i in stock}
    result = composer.compose(ComposeRequest(budget))
    assert len(result.bouquets) == 3
    for b in result.bouquets:
        assert b.total <= budget
        assert b.stems <= max_flowers(budget)
        assert b.stems % 2 == 1  # нечётное число цветов
        for line in b.lines:
            assert line.qty <= by_id[line.item_id].qty


@pytest.mark.parametrize("budget", [5_000, 20_000, 50_000])
def test_options_fill_75_90_98_percent(composer, budget):
    totals = [b.total / budget for b in composer.compose(ComposeRequest(budget)).bouquets]
    for got, want in zip(totals, (0.75, 0.90, 0.98)):
        assert want - 0.06 <= got <= min(1.0, want + 0.04), totals


def test_big_budget_is_not_underused(composer):
    # регрессия: на 20 000 ₽ раньше предлагались букеты за 6 500 ₽
    best = max(b.total for b in composer.compose(ComposeRequest(20_000)).bouquets)
    assert best >= 19_000


def test_bouquet_of_the_day_uses_expiring_flowers_with_discount(composer, stock):
    day = composer.compose(ComposeRequest(5_000)).bouquets[0]
    assert day.title == "Букет дня"
    focal = next(i for i in stock if i.id == day.lines[0].item_id)
    assert focal.is_expiring(TODAY, 2)
    assert day.lines[0].unit_price == round(focal.price * 0.8)
    assert day.savings > 0 and "скидкой 20%" in day.note


def test_exclude_and_include(composer):
    no_roses = composer.compose(ComposeRequest(10_000, exclude=("розы",))).bouquets
    assert no_roses and all("Роза" not in line.name for b in no_roses for line in b.lines)
    with_peony = composer.compose(ComposeRequest(7_000, include=("пионы",))).bouquets
    assert with_peony and all(any(line.name == "Пион" for line in b.lines) for b in with_peony)


def test_colors_and_palettes(composer):
    red = composer.compose(ComposeRequest(8_000, colors=("красные",))).bouquets
    assert all(b.lines[0].color == "красный" for b in red)
    tender = composer.compose(ComposeRequest(5_000, colors=("нежные",))).bouquets
    assert all(b.lines[0].color in {"белый", "розовый", "персиковый", "сиреневый"} for b in tender)


def test_stem_length_preferences(composer):
    long = composer.compose(ComposeRequest(15_000, colors=("красные",), preferred_stem_cm=70)).bouquets
    roses = [line for b in long for line in b.lines if line.name == "Роза красная"]
    assert roses and all(line.stem_cm == 70 for line in roses)
    short = composer.compose(ComposeRequest(6_000, max_stem_cm=50)).bouquets
    assert all(line.stem_cm <= 50 for b in short for line in b.lines if line.category != "green")


def test_mourning_bouquets_are_even(composer):
    for b in composer.compose(ComposeRequest(8_000, occasion="на похороны")).bouquets:
        assert b.stems % 2 == 0
        assert b.lines[0].color in {"белый", "красный"}


def test_too_small_budget_returns_min_price(composer):
    result = composer.compose(ComposeRequest(600))
    assert result.bouquets == [] and result.min_price == 3 * 140 + 500


def test_stock_limit_is_reported(composer):
    result = composer.compose(ComposeRequest(400_000))
    assert result.stock_limited and result.max_possible == max(b.total for b in result.bouquets)


def test_options_differ(composer):
    bouquets = composer.compose(ComposeRequest(12_000)).bouquets
    assert len({b.composition() for b in bouquets}) == 3


def test_words_match():
    assert words_match("лилии", "Лилия белая")
    assert words_match("розы", "Роза красная")
    assert not words_match("пионы", "Роза кустовая пионовидная")
    assert expand_colors(["нежные"]) >= {"белый", "розовый"}
    assert is_mourning("Траурный венок")


def test_stem_cap_rises_when_only_long_light_flowers_requested(composer):
    # «нежные, больше белого, подлиннее» на 20 000 ₽: с потолком 35 стеблей набиралось только 13 800 ₽
    req = ComposeRequest(20_000, colors=("нежные", "белый"), exclude=("лилии",),
                         preferred_stem_cm=70, min_stem_cm=60)
    result = composer.compose(req)
    assert not result.stock_limited
    assert max(b.total for b in result.bouquets) >= 19_000
    assert all(line.stem_cm >= 60 for b in result.bouquets for line in b.lines)
