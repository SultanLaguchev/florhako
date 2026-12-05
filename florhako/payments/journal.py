"""Журнал вызовов MCP ЮKassa: какой инструмент, с какими аргументами, сколько длился, чем закончился.

Хранится в SQLite рядом с заказами — флорист видит его командой /mcp_log, а на защите
по нему видно, как агент работает с платёжным сервисом.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_calls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    tool        TEXT NOT NULL,
    arguments   TEXT NOT NULL,
    ok          INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL,
    summary     TEXT NOT NULL
);
"""

_SUMMARY_KEYS = ("id", "status", "amount", "payment_id", "items", "error")


@dataclass(frozen=True)
class MCPCall:
    at: datetime
    tool: str
    arguments: dict
    ok: bool
    duration_ms: int
    summary: str


def summarize(data: object) -> str:
    """Короткая выжимка ответа без лишних данных: id, статус, сумма, число элементов."""
    if not isinstance(data, dict):
        return str(data)[:120]
    parts = []
    for key in _SUMMARY_KEYS:
        if key not in data:
            continue
        value = data[key]
        if key == "amount" and isinstance(value, dict):
            value = value.get("value")
        if key == "items" and isinstance(value, list):
            value = f"{len(value)} шт."
        parts.append(f"{key}={value}")
    return ", ".join(parts)[:200] or "ok"


class MCPJournal:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(_SCHEMA)

    def record(self, tool: str, arguments: dict, ok: bool, duration_ms: int, summary: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO mcp_calls (at, tool, arguments, ok, duration_ms, summary) VALUES (?,?,?,?,?,?)",
                       (datetime.now().isoformat(timespec="seconds"), tool,
                        json.dumps(arguments, ensure_ascii=False), int(ok), duration_ms, summary))

    def recent(self, limit: int = 15) -> list[MCPCall]:
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT at, tool, arguments, ok, duration_ms, summary FROM mcp_calls "
                              "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [MCPCall(datetime.fromisoformat(r[0]), r[1], json.loads(r[2]), bool(r[3]), r[4], r[5]) for r in rows]

    def stats(self) -> dict[str, int]:
        with closing(sqlite3.connect(self.path)) as db:
            return dict(db.execute("SELECT tool, COUNT(*) FROM mcp_calls GROUP BY tool ORDER BY 2 DESC").fetchall())
