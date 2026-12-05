"""Память диалога одного чата (в оперативной памяти)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from florhako.composer import Bouquet, ComposeRequest

CUSTOMER = "customer"
FLORIST = "florist"
MAX_HISTORY = 30


@dataclass(frozen=True)
class PhotoOut:
    image: bytes
    caption: str


@dataclass(frozen=True)
class PaymentOut:
    order_id: int
    url: str
    total: int


@dataclass
class Session:
    chat_id: int
    role: str = CUSTOMER
    customer_name: str = ""
    history: list[dict[str, Any]] = field(default_factory=list)
    options: dict[int, Bouquet] = field(default_factory=dict)   # «вариант 2» → букет
    last_request: ComposeRequest | None = None                   # чтобы пересобрать, если цветы раскупили

    def reset(self) -> None:
        self.history.clear()
        self.options.clear()
        self.last_request = None

    def trim(self) -> None:
        """Оставляем последние сообщения, но не начинаем историю с ответа инструмента."""
        if len(self.history) <= MAX_HISTORY:
            return
        cut = len(self.history) - MAX_HISTORY
        while cut < len(self.history) and self.history[cut]["role"] != "user":
            cut += 1
        del self.history[:cut]


class SessionStore:
    def __init__(self):
        self._sessions: dict[tuple[int, str], Session] = {}
        self._roles: dict[int, str] = {}

    def role(self, chat_id: int, default: str) -> str:
        return self._roles.get(chat_id, default)

    def set_role(self, chat_id: int, role: str) -> None:
        self._roles[chat_id] = role

    def get(self, chat_id: int, role: str) -> Session:
        key = (chat_id, role)
        if key not in self._sessions:
            self._sessions[key] = Session(chat_id, role)
        return self._sessions[key]
