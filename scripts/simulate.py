"""СИМУЛЯЦИЯ на тестовых данных: сколько цветов магазин выбрасывает с FlorHako и без «сначала срочные».

    python scripts/simulate.py --days 30 --orders 25 --seed 7

Модель (упрощённая, все числа — допущения, а не данные реального магазина):
- склад — демо-склад FlorHako; каждое утро приходит одинаковая поставка (треть демо-остатка по каждой позиции);
- спрос — одинаковый для обоих вариантов: случайные бюджеты (медиана ≈ 5 000 ₽, от 1 500 до 30 000 ₽),
  клиент выбирает один из трёх предложенных вариантов (40% / 35% / 25%);
- закупочная цена цветка — 45% от розничной (допущение);
- вечером всё, у чего закончился срок, списывается.

Сравниваются два подбора одним и тем же кодом композитора:
- «FlorHako»  — цветы, которым осталось ≤ 2 дней, идут в букет дня первыми и со скидкой 20%;
- «Без приоритета» — та же логика, но без учёта сроков (expiring_days=0: нет скидки и приоритета).
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from florhako.composer import Composer, ComposeRequest  # noqa: E402
from florhako.seed import demo_stock  # noqa: E402
from florhako.stock import StockItem  # noqa: E402

PURCHASE_SHARE = 0.45
CHOICE_WEIGHTS = (0.40, 0.35, 0.25)


@dataclass
class Result:
    name: str
    orders: int = 0
    lost_orders: int = 0
    revenue: int = 0
    purchase_cost: float = 0
    wasted_stems: int = 0
    wasted_cost: float = 0
    compose_ms: list[float] = field(default_factory=list)

    @property
    def margin(self) -> float:
        return self.revenue - self.purchase_cost


def budgets(rng: random.Random, n: int) -> list[int]:
    return [int(min(30_000, max(1_500, rng.lognormvariate(8.5, 0.55))) // 100 * 100) for _ in range(n)]


def simulate(name: str, expiring_days: int, days: int, orders_per_day: int, seed: int) -> Result:
    rng = random.Random(seed)            # одинаковый спрос для обоих вариантов
    start = date(2026, 12, 1)
    template = demo_stock(start)
    stock: dict[str, StockItem] = {i.id: i for i in template}
    res = Result(name)
    res.purchase_cost = sum(i.qty * i.price * PURCHASE_SHARE for i in template)

    for day in range(days):
        today = start + timedelta(days=day)
        if day:  # утренняя поставка — новые партии со своей датой
            for t in template:
                batch = replace(t, id=f"{t.id}@{day}", qty=max(3, t.qty // 3), received=today)
                stock[batch.id] = batch
                res.purchase_cost += batch.qty * batch.price * PURCHASE_SHARE
        for budget in budgets(rng, orders_per_day):
            composer = Composer(stock.values(), today, packaging_price=500,
                                expiring_days=expiring_days, discount_percent=20)
            t0 = time.perf_counter()
            options = composer.compose(ComposeRequest(budget)).bouquets
            res.compose_ms.append((time.perf_counter() - t0) * 1000)
            if not options:
                res.lost_orders += 1
                continue
            weights = CHOICE_WEIGHTS[:len(options)]
            chosen = rng.choices(options, weights=weights)[0]
            for line in chosen.lines:
                stock[line.item_id] = replace(stock[line.item_id], qty=stock[line.item_id].qty - line.qty)
            res.orders += 1
            res.revenue += chosen.total
        for item_id, item in list(stock.items()):  # вечером — списание завявшего
            if item.days_left(today + timedelta(days=1)) <= 0:
                res.wasted_stems += item.qty
                res.wasted_cost += item.qty * item.price * PURCHASE_SHARE
                del stock[item_id]
    return res


def money(x: float) -> str:
    return f"{x:,.0f} ₽".replace(",", " ")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--orders", type=int, default=25, help="заказов в день")
    p.add_argument("--seed", type=int, default=7)
    a = p.parse_args()

    with_logic = simulate("FlorHako (сначала срочные)", 2, a.days, a.orders, a.seed)
    without = simulate("Без приоритета сроков", 0, a.days, a.orders, a.seed)

    print("=" * 72)
    print(f"СИМУЛЯЦИЯ НА ТЕСТОВЫХ ДАННЫХ: {a.days} дн., {a.orders} заказов в день, seed={a.seed}")
    print("Не данные реального магазина. Допущения — в начале scripts/simulate.py")
    print("=" * 72)
    rows = [
        ("Заказов выполнено", lambda r: f"{r.orders}"),
        ("Не нашлось букета", lambda r: f"{r.lost_orders}"),
        ("Выручка", lambda r: money(r.revenue)),
        ("Списано стеблей", lambda r: f"{r.wasted_stems}"),
        ("Списано по закупке", lambda r: money(r.wasted_cost)),
        ("Выручка − закупка", lambda r: money(r.margin)),
        ("Подбор 3 вариантов, медиана", lambda r: f"{statistics.median(r.compose_ms):.0f} мс"),
    ]
    print(f"{'':30}{with_logic.name:>22}{without.name:>24}")
    for title, fmt in rows:
        print(f"{title:30}{fmt(with_logic):>22}{fmt(without):>24}")
    if without.wasted_stems:
        saved = 1 - with_logic.wasted_stems / without.wasted_stems
        print(f"\nСписаний меньше на {saved:.0%} "
              f"({without.wasted_stems - with_logic.wasted_stems} стеблей, "
              f"{money(without.wasted_cost - with_logic.wasted_cost)} по закупке).")
    print(f"Разница «выручка − закупка»: {money(with_logic.margin - without.margin)} "
          "(поставки в модели одинаковые; скидка 20% на срочные цветы уменьшает выручку,"
          "\nа рост спроса от скидки и сокращение закупок при меньших списаниях модель не учитывает).")
    print("\nПуть клиента в боте (по демо-сценарию, не симуляция): 3 сообщения клиента до кнопки оплаты —"
          "\nзапрос → выбор варианта с адресом → оплата; подтверждение оплаты бот получает сам (MCP get_payment).")


if __name__ == "__main__":
    main()
