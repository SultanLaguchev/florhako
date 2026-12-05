"""Подбор букетов из того, что есть на складе. Обычный код, без нейросети.

Нейросеть только переводит слова клиента в ComposeRequest; цены, наличие и
состав считаются здесь, поэтому бот не может пообещать то, чего нет.

Правила:
1. Только свежие цветы в наличии; исключения клиента не используем.
2. Три варианта — примерно 75 / 90 / 98% бюджета, вместе с упаковкой, и никогда выше бюджета.
3. «Букет дня» собирается из цветов, которые скоро завянут; на них скидка.
4. Нечётное число цветов (традиция), чётное — только для траурных букетов.
5. Число стеблей как у флориста: потолок зависит от бюджета (15 на 5 000 ₽, 101 — на 50 000 ₽+),
   поэтому бюджет не «добивают» дешёвыми гвоздиками.
6. Длина стебля учитывается, если клиент её назвал.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable

from florhako.composer.matching import color_matches, expand_colors, is_mourning, words_match
from florhako.composer.model import Bouquet, BouquetLine, ComposeRequest, ComposeResult
from florhako.stock import StockItem

MIN_FOCAL = 3
MAX_ACCENT_SHARE = 0.6             # акцентных цветов не больше 60% от главных
MIN_FILL = 0.70                    # ниже — честно говорим, что наличия не хватает
MOURNING_COLORS = ("белый", "красный")  # траурный букет без пожеланий по цвету
OVERSHOOT = 1.04                   # можно чуть выше цели стиля, но не выше бюджета


@dataclass(frozen=True)
class Style:
    key: str
    title: str
    ratio: float


STYLES = (
    Style("day", "Букет дня", 0.75),
    Style("classic", "Классический", 0.90),
    Style("premium", "Премиум", 0.98),
)


STEM_TIERS = (15, 21, 25, 35, 51, 75, 101)
MAX_STEMS = STEM_TIERS[-1]


def max_flowers(budget: int) -> int:
    """Эстетический потолок числа цветов для бюджета."""
    for limit, flowers in zip((6_000, 10_000, 15_000, 22_000, 35_000, 50_000), STEM_TIERS):
        if budget < limit:
            return flowers
    return MAX_STEMS


@dataclass(frozen=True)
class _Plan:
    """Кандидат в букет до превращения в Bouquet."""
    focal: StockItem
    focal_qty: int
    accent: StockItem | None
    accent_qty: int
    green: StockItem | None
    green_qty: int
    cost: int  # с упаковкой


class Composer:
    def __init__(self, items: Iterable[StockItem], today: date, *, packaging_price: int = 500,
                 expiring_days: int = 2, discount_percent: int = 20):
        self.today = today
        self.items = [i for i in items if i.is_available(today)]
        self.packaging = packaging_price
        self.expiring_days = expiring_days
        self.discount = discount_percent

    # ---------- цены ----------
    def expiring(self, item: StockItem) -> bool:
        return item.is_expiring(self.today, self.expiring_days)

    def unit_price(self, item: StockItem) -> int:
        if self.expiring(item):
            return round(item.price * (100 - self.discount) / 100)
        return item.price

    def min_price(self) -> int | None:
        prices = [self.unit_price(i) for i in self.items if i.category == "flower" and i.qty >= MIN_FOCAL]
        return min(prices) * MIN_FOCAL + self.packaging if prices else None

    # ---------- подбор ----------
    def compose(self, req: ComposeRequest) -> ComposeResult:
        min_price = self.min_price()
        if min_price is None or req.budget < min_price:
            return ComposeResult(min_price=min_price)

        # Если с обычным потолком стеблей бюджет не набрать (например, клиент просит только
        # длинные белые цветы), поднимаем потолок до следующего «флористского» числа.
        cap = max_flowers(req.budget)
        while True:
            result = self._compose(req, cap)
            if not result.stock_limited or cap >= MAX_STEMS:
                return result
            cap = next(c for c in STEM_TIERS if c > cap)

    def _compose(self, req: ComposeRequest, cap: int) -> ComposeResult:
        result = ComposeResult()
        pool = self._filter(req)
        mourning = is_mourning(req.occasion)
        colors = expand_colors(list(req.colors) or (list(MOURNING_COLORS) if mourning else []))

        used_focal: set[str] = set()
        seen: set[tuple] = set()
        for style in STYLES[-req.n_options:] if req.n_options < 3 else STYLES:
            target = int(req.budget * style.ratio)
            upper = min(req.budget, int(target * OVERSHOOT))
            plans = self._plans(pool, req, colors, style, target, upper, cap, mourning)
            if not plans:
                continue
            ranked = sorted(plans, key=lambda p: self._score(p, style, target, colors, used_focal))
            plan = next((p for p in ranked if self._signature(p) not in seen), None)
            if plan is None:
                continue
            seen.add(self._signature(plan))
            used_focal.add(plan.focal.kind)
            result.bouquets.append(self._bouquet(plan, style))

        if not result.bouquets:
            result.stock_limited = True
        else:
            top = max(b.total for b in result.bouquets)
            if top < req.budget * MIN_FILL:
                result.stock_limited = True
                result.max_possible = top
        return result

    def _filter(self, req: ComposeRequest) -> list[StockItem]:
        def allowed(i: StockItem) -> bool:
            text = f"{i.name} {i.color}"
            if any(words_match(x, text) for x in req.exclude):
                return False
            if i.category == "green":
                return True
            if req.min_stem_cm and i.stem_cm < req.min_stem_cm:
                return False
            if req.max_stem_cm and i.stem_cm > req.max_stem_cm:
                return False
            return True
        return [i for i in self.items if allowed(i)]

    def _variant(self, variants: list[StockItem], style: Style, req: ComposeRequest) -> StockItem:
        """Одна длина стебля на вид цветка: ближе к желаемой, а без пожелания — по стилю."""
        if req.preferred_stem_cm:
            return min(variants, key=lambda v: (abs(v.stem_cm - req.preferred_stem_cm), -v.qty))
        if style.key == "day":
            return min(variants, key=lambda v: (not self.expiring(v), self.unit_price(v)))
        if style.key == "premium":
            return max(variants, key=lambda v: (v.stem_cm, v.qty))
        ordered = sorted(variants, key=lambda v: v.stem_cm)
        return ordered[len(ordered) // 2]

    def _kinds(self, pool: list[StockItem], categories: tuple[str, ...], style: Style,
               req: ComposeRequest) -> list[StockItem]:
        groups: dict[str, list[StockItem]] = {}
        for item in pool:
            if item.category in categories:
                groups.setdefault(item.kind, []).append(item)
        return [self._variant(v, style, req) for v in groups.values()]

    def _plans(self, pool, req, colors, style, target, upper, cap, mourning) -> list[_Plan]:
        flowers = self._kinds(pool, ("flower",), style, req)
        accents = self._kinds(pool, ("flower", "filler"), style, req)
        greens = self._kinds(pool, ("green",), style, req)

        focals = [f for f in flowers if f.qty >= MIN_FOCAL]
        if colors and any(color_matches(f.color, colors) for f in focals):
            focals = [f for f in focals if color_matches(f.color, colors)]
        included = [x for x in req.include if any(words_match(x, i.name) for i in pool)]

        plans = []
        for focal in focals:
            for accent in [None, *accents]:
                if accent is not None and accent.kind == focal.kind:
                    continue
                names = focal.name + " " + (accent.name if accent else "")
                if not all(words_match(x, names) for x in included):
                    continue
                for green in [None, *greens]:
                    plans.extend(self._fit(focal, accent, green, upper, cap, mourning))
        close = [p for p in plans if p.cost >= target * 0.85]
        return close or plans  # если наличия мало — лучшее, что есть

    def _fit(self, focal, accent, green, upper, cap, mourning) -> list[_Plan]:
        """Самые дорогие букеты из этой тройки, которые влезают в upper.

        Возвращаем лучший вариант с небольшим акцентом и лучший с заметным,
        чтобы у оценки был выбор между «моно» и «микс».
        """
        fp = self.unit_price(focal)
        ap = self.unit_price(accent) if accent else 0
        gp = self.unit_price(green) if green else 0

        def greens(n: int) -> int:
            return min(green.qty, max(2, min(9, round(n / 4)))) if green else 0

        def cost(f: int, a: int) -> int:
            return f * fp + a * ap + greens(f + a) * gp + self.packaging

        a_min = (1 if accent.category == "filler" else 3) if accent else 0
        best: dict[bool, _Plan] = {}
        for f in range(min(focal.qty, cap), MIN_FOCAL - 1, -1):
            if accent is None:
                candidates = [0]
            else:
                a_hi = min(accent.qty, int(f * MAX_ACCENT_SHARE), cap - f)
                if a_hi < a_min:
                    continue
                room = upper - self.packaging - f * fp - greens(f + a_hi) * gp
                guess = max(a_min, min(a_hi, room // ap if ap else a_hi))
                candidates = range(min(a_hi, guess + 2), max(a_min, guess - 6) - 1, -1)
            for a in candidates:
                n = f + a
                if n > cap or (n % 2 == 0) != mourning:
                    continue
                c = cost(f, a)
                if c <= upper:
                    big = accent is not None and a > f * 0.3
                    if big not in best or c > best[big].cost:
                        best[big] = _Plan(focal, f, accent, a, green, greens(n), c)
                    break
            if accent is None and best:
                break
        return list(best.values())

    def _score(self, p: _Plan, style: Style, target: int, colors: set[str], used: set[str]) -> tuple:
        penalty = abs(target - p.cost) / target * 10           # близость к цели стиля
        if p.focal.kind in used:
            penalty += 1.5                                     # разные главные цветы в вариантах
        if p.accent is not None and colors and not color_matches(p.accent.color, colors):
            penalty += 1.0
        if p.green is None:
            penalty += 0.5                                     # зелень делает букет живым
        if style.key == "day":
            penalty += 0 if self.expiring(p.focal) else 4.0
            if p.accent is not None and self.expiring(p.accent):
                penalty -= 0.5
        elif style.key == "premium":
            penalty -= p.focal.price / 250                     # дорогие цветы
            penalty -= p.focal.stem_cm / 100
            penalty += 2.0 if p.focal.price < 200 else 0.0     # премиум не из гвоздик
        else:
            penalty += 1.0 if p.focal.price < 200 else 0.0
        return (round(penalty, 3), -p.cost, p.focal.id)

    @staticmethod
    def _signature(p: _Plan) -> tuple:
        return (p.focal.id, p.accent.id if p.accent else None)

    def _line(self, item: StockItem, qty: int) -> BouquetLine:
        return BouquetLine(item_id=item.id, name=item.name, name_en=item.name_en, color=item.color,
                           category=item.category, stem_cm=item.stem_cm, qty=qty,
                           unit_price=self.unit_price(item), base_price=item.price)

    def _bouquet(self, p: _Plan, style: Style) -> Bouquet:
        lines = [self._line(p.focal, p.focal_qty)]
        if p.accent:
            lines.append(self._line(p.accent, p.accent_qty))
        if p.green:
            lines.append(self._line(p.green, p.green_qty))
        note = ""
        if any(line.discounted for line in lines):
            note = f"Цветы, которые нужно продать сегодня-завтра, — со скидкой {self.discount}%"
        return Bouquet(title=style.title, lines=tuple(lines), packaging_price=self.packaging, note=note)
