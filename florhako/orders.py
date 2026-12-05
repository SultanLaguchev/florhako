"""Заказы в SQLite и отчёт о продажах.

Статусы заказа:
    awaiting_payment → paid → (refund_requested → refunded | paid)
    awaiting_payment → canceled
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from florhako.composer import Bouquet, BouquetLine

AWAITING = "awaiting_payment"
PAID = "paid"
CANCELED = "canceled"
REFUND_REQUESTED = "refund_requested"
REFUNDED = "refunded"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id         INTEGER NOT NULL,
    customer        TEXT NOT NULL DEFAULT '',
    bouquet         TEXT NOT NULL,
    total           INTEGER NOT NULL,
    delivery        TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL,
    payment_id      TEXT,
    payment_url     TEXT,
    stock_deducted  INTEGER NOT NULL DEFAULT 0,
    refund_reason   TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    paid_at         TEXT
);
CREATE INDEX IF NOT EXISTS orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS orders_chat ON orders(chat_id);
"""


@dataclass(frozen=True)
class Delivery:
    address: str = ""        # пусто — самовывоз
    when: str = ""           # «завтра к 12:00»
    recipient: str = ""
    phone: str = ""
    card_text: str = ""      # текст открытки

    def describe(self) -> str:
        parts = [f"📍 {self.address or 'самовывоз'}"]
        if self.when:
            parts.append(f"🕒 {self.when}")
        if self.recipient or self.phone:
            parts.append(f"👤 {self.recipient} {self.phone}".strip())
        if self.card_text:
            parts.append(f"💌 «{self.card_text}»")
        return "\n".join(parts)


@dataclass(frozen=True)
class Order:
    id: int
    chat_id: int
    customer: str
    bouquet: Bouquet
    total: int
    delivery: Delivery
    status: str
    payment_id: str | None
    payment_url: str | None
    stock_deducted: bool
    refund_reason: str
    created_at: datetime
    paid_at: datetime | None


@dataclass
class SalesReport:
    since: datetime
    orders: int = 0
    revenue: int = 0
    refunds: int = 0
    refunded_amount: int = 0
    savings_given: int = 0                 # скидки на «срочные» цветы
    top_flowers: list[tuple[str, int]] = field(default_factory=list)

    @property
    def average(self) -> int:
        return round(self.revenue / self.orders) if self.orders else 0


def bouquet_to_json(b: Bouquet) -> str:
    return json.dumps(asdict(b), ensure_ascii=False)


def bouquet_from_json(raw: str) -> Bouquet:
    data = json.loads(raw)
    data["lines"] = tuple(BouquetLine(**line) for line in data["lines"])
    return Bouquet(**data)


def _dt(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw else None


class OrderRepository:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(_SCHEMA)

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def _row(self, r: sqlite3.Row) -> Order:
        return Order(
            id=r["id"], chat_id=r["chat_id"], customer=r["customer"],
            bouquet=bouquet_from_json(r["bouquet"]), total=r["total"],
            delivery=Delivery(**json.loads(r["delivery"])), status=r["status"],
            payment_id=r["payment_id"], payment_url=r["payment_url"],
            stock_deducted=bool(r["stock_deducted"]), refund_reason=r["refund_reason"],
            created_at=_dt(r["created_at"]), paid_at=_dt(r["paid_at"]),
        )

    def _query(self, sql: str, *args) -> list[Order]:
        with closing(self._db()) as db:
            return [self._row(r) for r in db.execute(sql, args)]

    def _update(self, sql: str, *args) -> int:
        with closing(self._db()) as db, db:
            return db.execute(sql, args).rowcount

    # ---------- создание и чтение ----------
    def create(self, chat_id: int, customer: str, bouquet: Bouquet, delivery: Delivery,
               now: datetime | None = None, reserved: bool = False) -> Order:
        """reserved=True — цветы уже отложены (списаны со склада) под этот заказ."""
        now = now or datetime.now()
        with closing(self._db()) as db, db:
            cur = db.execute(
                "INSERT INTO orders (chat_id, customer, bouquet, total, delivery, status, created_at,"
                " stock_deducted) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (chat_id, customer, bouquet_to_json(bouquet), bouquet.total,
                 json.dumps(asdict(delivery), ensure_ascii=False), AWAITING, now.isoformat(), int(reserved)),
            )
            order_id = cur.lastrowid
        return self.get(order_id)

    def get(self, order_id: int) -> Order | None:
        found = self._query("SELECT * FROM orders WHERE id = ?", order_id)
        return found[0] if found else None

    def by_chat(self, chat_id: int, limit: int = 10) -> list[Order]:
        return self._query("SELECT * FROM orders WHERE chat_id = ? ORDER BY id DESC LIMIT ?", chat_id, limit)

    def awaiting_payment(self) -> list[Order]:
        return self._query("SELECT * FROM orders WHERE status = ? AND payment_id IS NOT NULL", AWAITING)

    def unpaid_older_than(self, moment: datetime) -> list[Order]:
        return self._query("SELECT * FROM orders WHERE status = ? AND created_at < ?", AWAITING,
                           moment.isoformat())

    def by_payment_ids(self, payment_ids: list[str]) -> dict[str, Order]:
        if not payment_ids:
            return {}
        marks = ",".join("?" * len(payment_ids))
        found = self._query(f"SELECT * FROM orders WHERE payment_id IN ({marks})", *payment_ids)
        return {o.payment_id: o for o in found}

    def paid_since(self, since: datetime) -> list[Order]:
        return self._query("SELECT * FROM orders WHERE paid_at >= ? AND status != ?", since.isoformat(),
                           CANCELED)

    def recent(self, limit: int = 10) -> list[Order]:
        return self._query("SELECT * FROM orders ORDER BY id DESC LIMIT ?", limit)

    # ---------- переходы статусов (каждый — атомарный UPDATE с проверкой статуса) ----------
    def attach_payment(self, order_id: int, payment_id: str, url: str | None) -> None:
        self._update("UPDATE orders SET payment_id = ?, payment_url = ? WHERE id = ?", payment_id, url, order_id)

    def mark_paid(self, order_id: int, now: datetime | None = None) -> bool:
        """True — если именно этот вызов перевёл заказ в «оплачен» (защита от двойного списания)."""
        now = now or datetime.now()
        return self._update("UPDATE orders SET status = ?, paid_at = ? WHERE id = ? AND status = ?",
                            PAID, now.isoformat(), order_id, AWAITING) == 1

    def mark_stock_deducted(self, order_id: int) -> bool:
        return self._update("UPDATE orders SET stock_deducted = 1 WHERE id = ? AND stock_deducted = 0",
                            order_id) == 1

    def release_reservation(self, order_id: int) -> bool:
        """True — если этот вызов снял резерв (цветы нужно вернуть на склад ровно один раз)."""
        return self._update("UPDATE orders SET stock_deducted = 0 WHERE id = ? AND stock_deducted = 1 "
                            "AND status = ?", order_id, CANCELED) == 1

    def cancel(self, order_id: int) -> bool:
        return self._update("UPDATE orders SET status = ? WHERE id = ? AND status = ?",
                            CANCELED, order_id, AWAITING) == 1

    def request_refund(self, order_id: int, reason: str) -> bool:
        return self._update("UPDATE orders SET status = ?, refund_reason = ? WHERE id = ? AND status = ?",
                            REFUND_REQUESTED, reason, order_id, PAID) == 1

    def resolve_refund(self, order_id: int, approved: bool) -> bool:
        return self._update("UPDATE orders SET status = ? WHERE id = ? AND status = ?",
                            REFUNDED if approved else PAID, order_id, REFUND_REQUESTED) == 1

    # ---------- отчёт ----------
    def sales_report(self, since: datetime) -> SalesReport:
        report = SalesReport(since=since)
        flowers: Counter[str] = Counter()
        for o in self._query("SELECT * FROM orders WHERE paid_at >= ?", since.isoformat()):
            if o.status == REFUNDED:
                report.refunds += 1
                report.refunded_amount += o.total
                continue
            report.orders += 1
            report.revenue += o.total
            report.savings_given += o.bouquet.savings
            for line in o.bouquet.lines:
                if line.category != "green":
                    flowers[line.name] += line.qty
        report.top_flowers = flowers.most_common(5)
        return report
