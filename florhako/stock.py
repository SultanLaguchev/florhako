"""Склад: остатки цветов в CSV-файле (его удобно править в Excel).

Каждая строка — одна позиция: вид цветка определённой длины стебля и одной поставки.
Свежесть считается от даты поставки и срока жизни срезанного цветка.
"""

from __future__ import annotations

import csv
import os
import tempfile
from dataclasses import asdict, dataclass, fields, replace
from datetime import date
from pathlib import Path
from typing import Iterable, Mapping

CATEGORIES = ("flower", "filler", "green")  # главный цветок, наполнитель, зелень


class InsufficientStock(Exception):
    """На складе меньше, чем нужно. В missing — id позиции → сколько не хватает."""

    def __init__(self, missing: Mapping[str, int]):
        self.missing = dict(missing)
        super().__init__("Не хватает на складе: " + ", ".join(f"{k}: {v}" for k, v in missing.items()))


@dataclass(frozen=True)
class StockItem:
    id: str
    name: str            # «Роза красная»
    name_en: str         # для промпта картинки: «red Ecuador rose»
    category: str        # flower | filler | green
    color: str           # «красный»
    qty: int
    price: int           # ₽ за стебель
    stem_cm: int
    received: date       # дата поставки
    shelf_life_days: int

    def __post_init__(self) -> None:
        if self.category not in CATEGORIES:
            raise ValueError(f"{self.id}: неизвестная категория {self.category!r}")
        if self.qty < 0 or self.price <= 0:
            raise ValueError(f"{self.id}: количество и цена должны быть положительными")

    def days_left(self, today: date) -> int:
        """Сколько дней цветок ещё будет хорошо выглядеть (0 и меньше — списать)."""
        return self.shelf_life_days - (today - self.received).days

    def is_available(self, today: date) -> bool:
        return self.qty > 0 and self.days_left(today) > 0

    def is_expiring(self, today: date, within_days: int) -> bool:
        """Скоро завянет — такие цветы продаём первыми и со скидкой."""
        return self.is_available(today) and self.days_left(today) <= within_days

    @property
    def kind(self) -> str:
        """Вид цветка без длины: «роза красная» 50 и 70 см — один вид."""
        return self.name.casefold()

    @property
    def label(self) -> str:
        return f"{self.name} {self.stem_cm} см"


_FIELDS = [f.name for f in fields(StockItem)]


def _from_row(row: Mapping[str, str]) -> StockItem:
    return StockItem(
        id=row["id"].strip(),
        name=row["name"].strip(),
        name_en=row.get("name_en", "").strip(),
        category=row["category"].strip(),
        color=row.get("color", "").strip(),
        qty=int(row["qty"]),
        price=int(row["price"]),
        stem_cm=int(row.get("stem_cm") or 50),
        received=date.fromisoformat(row["received"].strip()),
        shelf_life_days=int(row["shelf_life_days"]),
    )


def _to_row(item: StockItem) -> dict[str, str]:
    row = asdict(item)
    row["received"] = item.received.isoformat()
    return {k: str(v) for k, v in row.items()}


class StockRepository:
    """Чтение и запись склада. Запись атомарная: файл не портится при сбое."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def all(self) -> list[StockItem]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8", newline="") as f:
            return [_from_row(r) for r in csv.DictReader(f) if r.get("id")]

    def get(self, item_id: str) -> StockItem | None:
        return next((i for i in self.all() if i.id == item_id), None)

    def available(self, today: date) -> list[StockItem]:
        return [i for i in self.all() if i.is_available(today)]

    def expiring(self, today: date, within_days: int) -> list[StockItem]:
        items = [i for i in self.all() if i.is_expiring(today, within_days)]
        return sorted(items, key=lambda i: (i.days_left(today), i.name))

    def save(self, items: Iterable[StockItem]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=_FIELDS)
                writer.writeheader()
                writer.writerows(_to_row(i) for i in items)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def deduct(self, quantities: Mapping[str, int]) -> None:
        """Списать проданное. Всё или ничего: если чего-то не хватает — склад не меняется."""
        items = {i.id: i for i in self.all()}
        missing = {}
        for item_id, qty in quantities.items():
            have = items[item_id].qty if item_id in items else 0
            if qty > have:
                missing[item_id] = qty - have
        if missing:
            raise InsufficientStock(missing)
        for item_id, qty in quantities.items():
            items[item_id] = replace(items[item_id], qty=items[item_id].qty - qty)
        self.save(items.values())

    def give_back(self, quantities: Mapping[str, int]) -> list[str]:
        """Вернуть на склад отложенные цветы (заказ не оплачен). Возвращает id, которых уже нет."""
        items = {i.id: i for i in self.all()}
        lost = [k for k in quantities if k not in items]
        for item_id, qty in quantities.items():
            if item_id in items:
                items[item_id] = replace(items[item_id], qty=items[item_id].qty + qty)
        self.save(items.values())
        return lost

    def restock(self, item_id: str, qty: int, today: date, price: int | None = None) -> StockItem:
        """Приход новой партии. Если старый остаток ещё есть, новая партия — отдельная строка
        (у неё своя дата поставки и свой срок жизни), иначе обновляем позицию на месте."""
        if qty <= 0:
            raise ValueError("Количество прихода должно быть больше нуля")
        items = self.all()
        for n, item in enumerate(items):
            if item.id != item_id:
                continue
            fresh = replace(item, qty=qty, received=today, price=price or item.price)
            if item.qty == 0 or item.received == today:
                fresh = replace(fresh, qty=item.qty + qty if item.received == today else qty)
                items[n] = fresh
            else:
                fresh = replace(fresh, id=f"{item.id}@{today:%Y%m%d}")
                existing = next((i for i in items if i.id == fresh.id), None)
                if existing:
                    fresh = replace(fresh, qty=existing.qty + qty)
                    items[items.index(existing)] = fresh
                else:
                    items.insert(n + 1, fresh)
            self.save(items)
            return fresh
        raise KeyError(item_id)


REQUIRED_COLUMNS = ("id", "name", "category", "qty", "price", "received", "shelf_life_days")


@dataclass(frozen=True)
class StockIssue:
    row: int          # номер строки в файле (1 — заголовок), 0 — файл целиком
    message: str
    fatal: bool = True


def validate_csv(path: Path, today: date) -> tuple[list[StockItem], list[StockIssue]]:
    """Проверить CSV склада нового магазина: понятные ошибки с номерами строк."""
    path = Path(path)
    if not path.exists():
        return [], [StockIssue(0, f"Файл {path} не найден")]
    items: list[StockItem] = []
    issues: list[StockIssue] = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
            if missing:
                return [], [StockIssue(1, "Нет колонок: " + ", ".join(missing)
                                       + ". Нужны: " + ", ".join(_FIELDS))]
            seen: set[str] = set()
            for n, row in enumerate(reader, start=2):
                if not (row.get("id") or "").strip():
                    continue
                try:
                    item = _from_row(row)
                except (ValueError, KeyError, TypeError) as e:
                    issues.append(StockIssue(n, f"не читается: {e}"))
                    continue
                if item.id in seen:
                    issues.append(StockIssue(n, f"повторяется id {item.id!r}"))
                    continue
                seen.add(item.id)
                if item.received > today:
                    issues.append(StockIssue(n, f"{item.id}: дата поставки в будущем ({item.received})"))
                if not item.name_en:
                    issues.append(StockIssue(n, f"{item.id}: нет name_en — картинка будет менее точной", False))
                if not item.is_available(today) and item.qty > 0:
                    issues.append(StockIssue(n, f"{item.id}: цветы уже завяли — спишите их", False))
                items.append(item)
    except UnicodeDecodeError:
        return [], [StockIssue(0, "Файл не в UTF-8. В Excel: «Сохранить как» → CSV UTF-8")]
    flowers = [i for i in items if i.category == "flower" and i.is_available(today) and i.qty >= 3]
    if len(flowers) < 1:
        issues.append(StockIssue(0, "Нет ни одного свежего цветка (category=flower) в количестве от 3 шт."))
    if not any(i.category == "green" for i in items):
        issues.append(StockIssue(0, "Нет зелени (category=green) — букеты будут без неё", False))
    return items, issues
