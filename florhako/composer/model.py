"""Данные подбора: запрос клиента и готовый букет."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ComposeRequest:
    budget: int                                    # максимум, ₽, вместе с упаковкой
    colors: tuple[str, ...] = ()                   # «белый», «нежные»…
    exclude: tuple[str, ...] = ()                  # «лилии»…
    include: tuple[str, ...] = ()                  # «пионы» — обязательно в букете
    occasion: str = ""                             # «юбилей», «траур»…
    preferred_stem_cm: int | None = None           # «розы 70 см», «подлиннее»
    min_stem_cm: int | None = None
    max_stem_cm: int | None = None
    n_options: int = 3


@dataclass(frozen=True)
class BouquetLine:
    item_id: str
    name: str
    name_en: str
    color: str
    category: str
    stem_cm: int
    qty: int
    unit_price: int    # цена за стебель со скидкой
    base_price: int    # цена за стебель без скидки

    @property
    def total(self) -> int:
        return self.qty * self.unit_price

    @property
    def discounted(self) -> bool:
        return self.unit_price < self.base_price

    @property
    def label(self) -> str:
        return f"{self.name} {self.stem_cm} см"


@dataclass(frozen=True)
class Bouquet:
    title: str
    lines: tuple[BouquetLine, ...]
    packaging_price: int
    note: str = ""

    @property
    def flowers_total(self) -> int:
        return sum(line.total for line in self.lines)

    @property
    def total(self) -> int:
        return self.flowers_total + self.packaging_price

    @property
    def stems(self) -> int:
        """Сколько цветов (без зелени)."""
        return sum(line.qty for line in self.lines if line.category != "green")

    @property
    def savings(self) -> int:
        return sum((line.base_price - line.unit_price) * line.qty for line in self.lines)

    def quantities(self) -> dict[str, int]:
        """Что списать со склада: id позиции → количество."""
        return {line.item_id: line.qty for line in self.lines}

    def composition(self) -> str:
        return ", ".join(f"{line.label} × {line.qty}" for line in self.lines)


@dataclass
class ComposeResult:
    bouquets: list[Bouquet] = field(default_factory=list)
    min_price: int | None = None     # самый дешёвый возможный букет — если бюджета не хватило
    stock_limited: bool = False      # по наличию нельзя набрать хотя бы 70% бюджета
    max_possible: int | None = None  # сколько максимум можно собрать из наличия
