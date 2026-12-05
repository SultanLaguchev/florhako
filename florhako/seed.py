"""Демо-склад для показа и тестов: python -m florhako.seed

Даты поставок считаются от сегодняшнего дня, поэтому часть цветов
всегда «скоро завянет» и попадает в букет дня. Цены — розничные
цены московских цветочных магазинов на декабрь 2026, ₽ за стебель.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta

from florhako.config import load_settings
from florhako.stock import StockItem, StockRepository

#   id               название                      англ. (для картинки)        категория цвет        шт  цена см  возраст срок
_DEMO = [
    ("rose_red_50",    "Роза красная",               "red rose",                  "flower", "красный",   120, 250, 50, 2, 7),
    ("rose_red_60",    "Роза красная",               "red Ecuador rose",          "flower", "красный",   120, 340, 60, 1, 7),
    ("rose_red_70",    "Роза красная",               "red Ecuador rose",          "flower", "красный",   100, 420, 70, 1, 7),
    ("rose_white_50",  "Роза белая",                 "white rose",                "flower", "белый",      80, 250, 50, 2, 7),
    ("rose_white_60",  "Роза белая",                 "white Ecuador rose",        "flower", "белый",      80, 340, 60, 1, 7),
    ("rose_pink_50",   "Роза розовая",               "pink rose",                 "flower", "розовый",    60, 250, 50, 6, 7),
    ("rose_pink_60",   "Роза розовая",               "pink Ecuador rose",         "flower", "розовый",    60, 330, 60, 2, 7),
    ("rose_spray",     "Роза кустовая пионовидная",  "pink spray garden rose",    "flower", "розовый",    50, 420, 50, 1, 7),
    ("peony",          "Пион",                       "pink peony",                "flower", "розовый",    40, 890, 50, 1, 5),
    ("tulip_white",    "Тюльпан белый",              "white tulip",               "flower", "белый",      80, 170, 40, 1, 6),
    ("tulip_yellow",   "Тюльпан жёлтый",             "yellow tulip",              "flower", "жёлтый",     80, 170, 40, 1, 6),
    ("chrysanthemum",  "Хризантема кустовая",        "white spray chrysanthemum", "flower", "белый",      50, 250, 60, 3, 14),
    ("alstroemeria",   "Альстромерия",               "peach alstroemeria",        "flower", "персиковый", 50, 230, 60, 8, 10),
    ("eustoma",        "Эустома",                    "lilac lisianthus",          "flower", "сиреневый",  40, 350, 50, 2, 8),
    ("lily",           "Лилия белая",                "white oriental lily",       "flower", "белый",      30, 590, 70, 3, 7),
    ("hydrangea",      "Гортензия голубая",          "blue hydrangea",            "flower", "голубой",    25, 690, 50, 2, 6),
    ("carnation",      "Гвоздика",                   "red carnation",             "flower", "красный",    60, 140, 50, 3, 12),
    ("gerbera",        "Гербера",                    "orange gerbera",            "flower", "оранжевый",  40, 220, 50, 5, 7),
    ("ranunculus",     "Ранункулюс",                 "peach ranunculus",          "flower", "персиковый", 35, 390, 40, 4, 6),
    ("matthiola",      "Маттиола",                   "lilac matthiola",           "flower", "сиреневый",  30, 290, 50, 5, 6),
    ("iris",           "Ирис",                       "blue iris",                 "flower", "синий",      40, 200, 50, 2, 6),
    ("sunflower",      "Подсолнух",                  "sunflower",                 "flower", "жёлтый",     25, 320, 60, 1, 7),
    ("gypsophila",     "Гипсофила",                  "white gypsophila",          "filler", "белый",      30, 300, 50, 2, 10),
    ("eucalyptus",     "Эвкалипт",                   "eucalyptus",                "green",  "зелёный",    80, 180, 60, 3, 14),
    ("pistache",       "Фисташка",                   "pistacia leaves",           "green",  "зелёный",    60, 160, 50, 4, 14),
    ("ruscus",         "Рускус",                     "ruscus",                    "green",  "зелёный",    60, 170, 50, 4, 12),
]


def demo_stock(today: date) -> list[StockItem]:
    return [
        StockItem(id=i, name=n, name_en=en, category=cat, color=col, qty=q, price=p, stem_cm=cm,
                  received=today - timedelta(days=age), shelf_life_days=life)
        for i, n, en, cat, col, q, p, cm, age, life in _DEMO
    ]


def main() -> None:
    settings = load_settings()
    repo = StockRepository(settings.stock_file)
    repo.save(demo_stock(date.today()))
    print(f"Демо-склад записан в {settings.stock_file} ({len(_DEMO)} позиций)", file=sys.stderr)


if __name__ == "__main__":
    main()
