"""Сопоставление слов клиента со складом: «лилии» → «Лилия белая», «нежные» → палитра."""

from __future__ import annotations

# Окончания русских слов, от длинных к коротким — простейший «стеммер»
_ENDINGS = sorted(
    ["ами", "ями", "ого", "его", "ому", "ему", "ой", "ый", "ий", "ая", "яя", "ое", "ее", "ые",
     "ие", "ов", "ев", "ей", "ия", "ию", "ы", "и", "а", "я", "у", "ю", "е", "о"],
    key=len, reverse=True,
)

# Слова-настроения, которые клиенты пишут вместо конкретных цветов
PALETTES: dict[str, tuple[str, ...]] = {
    "нежн": ("белый", "розовый", "персиковый", "сиреневый"),
    "пастел": ("белый", "розовый", "персиковый", "сиреневый", "голубой"),
    "ярк": ("красный", "оранжевый", "жёлтый"),
    "солнечн": ("жёлтый", "оранжевый"),
    "холодн": ("белый", "голубой", "синий", "сиреневый"),
    "тёпл": ("красный", "оранжевый", "жёлтый", "персиковый"),
}

_MOURNING = ("похорон", "траур", "памят", "прощан", "соболезн")


def normalize(word: str) -> str:
    return word.casefold().replace("ё", "е").strip(" ,.!?;:«»\"'()")


def stem(word: str) -> str:
    """Отрезать окончание, оставив основу не короче трёх букв."""
    w = normalize(word)
    for ending in _ENDINGS:
        if w.endswith(ending) and len(w) - len(ending) >= 3:
            return w[: -len(ending)]
    return w


def _stems(text: str) -> list[str]:
    return [s for s in (stem(w) for w in text.replace(",", " ").replace("-", " ").split()) if len(s) >= 3]


def words_match(query: str, text: str) -> bool:
    """Похоже ли хоть одно слово запроса на слово из текста.

    Основы совпадают, если одна — начало другой и они отличаются не больше чем на букву:
    «лилии» ~ «Лилия», «розы» ~ «Роза», но «пион» не совпадает с «пионовидная».
    """
    return any(
        (q.startswith(t) or t.startswith(q)) and abs(len(q) - len(t)) <= 1
        for q in _stems(query) for t in _stems(text)
    )


def expand_colors(words: list[str]) -> set[str]:
    """Цвета и палитры клиента → набор цветов склада (в нормализованном виде)."""
    result: set[str] = set()
    for word in words:
        w = normalize(word)
        palette = next((colors for key, colors in PALETTES.items() if w.startswith(normalize(key))), None)
        if palette:
            result.update(normalize(c) for c in palette)
        elif w:
            result.add(w)
    return result


def color_matches(item_color: str, wanted: set[str]) -> bool:
    """«красный» подходит к «красные», «красного» и т.п."""
    if not wanted:
        return True
    return any(words_match(w, item_color) for w in wanted)


def is_mourning(occasion: str) -> bool:
    text = normalize(occasion)
    return any(m in text for m in _MOURNING)
